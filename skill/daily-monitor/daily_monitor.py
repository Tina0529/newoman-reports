#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""ニュウマン高輪 bot 日次監視（年末年始の休み中の見守り用。2026-12-11 作成）

毎日 2 回（GitHub Actions）:
  09:00 JST … 前日 0:00〜24:00 の本番メッセージを点検
  18:00 JST … 当日 0:00〜18:00 の本番メッセージを点検
点検内容:
  1. 稼働確認：本番 bot に is_test=true で 1 問投げ、回答が返るか
  2. 件数：検証用アカウント・テストを除き、widget・share のみ（月次レポートと同じ設定）
  3. 未回答：月次レポートと同じルール（analyze.is_unanswered）
  4. 重複表示：[TOOL_CALL] より前に本文が 20 字超書かれている回答
  5. エラー：空回答・「問題が発生」などのシステムエラー文言
結果は Lark（LARK_WEBHOOK_URL）へカードで通知。
※ 公開リポジトリの Actions ログには件数だけを出し、質問・回答の本文は出さない（本文は Lark のみ）。

usage:
  python3 daily_monitor.py --window yesterday|today [--dry-run out.json] [--force]
env: GBASE_API_TOKEN（必須）, LARK_WEBHOOK_URL（dry-run 以外で必須）, MONITOR_UNTIL（既定 2027-01-06。これ以降は何もしない）
"""
import argparse, datetime as dt, json, os, re, sys, time, uuid
from pathlib import Path
import requests

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent.parent
sys.path.insert(0, str(ROOT / 'skill' / 'chatbot-message-analyzer' / 'scripts'))
try:
    from analyze import is_unanswered  # 月次レポートと同じ判定
except Exception:  # pandas が無い環境用の簡易版
    _KW = ["見つかりませんでした", "情報が見つかりません", "お答えできません", "<NO_ANSWER>", "確認できておりません",
           "could not find", "couldn't find", "没有找到", "未找到", "찾을 수 없"]
    def is_unanswered(a):
        if not a or not a.strip():
            return True, "情報なし"
        low = a.lower()
        return (any(k.lower() in low for k in _KW), "情報なし")

B = 'https://api.gbase.ai'
BOT = 'b50d5b21-262a-4802-a8c4-512af224c72f'
JST = dt.timezone(dt.timedelta(hours=9))
EXCLUDE_FILE = ROOT / 'docs' / 'clients' / 'newoman-takanawa' / 'exclude_users.json'
ERROR_WORDS = ['問題が発生しました', 'エラーが発生', 'システム接続', 'Internal Server Error', 'もう一度お試しください']
HEALTH_Q = 'サービスカウンターはどこ？'
SOURCES = {'widget', 'share'}  # 月次レポートの既定と同じ


def H():
    return {'Authorization': 'Bearer ' + os.environ['GBASE_API_TOKEN']}


def visible(ans):
    a = ans or ''
    return a.split('[ANSWER]')[-1] if '[ANSWER]' in a else a


def strip_tags(s):
    return re.sub(r'<[^>]+>', '', s or '').strip()


def is_duplicate(ans):
    a = ans or ''
    if '[TOOL_CALL]' not in a:
        return False
    return len(strip_tags(a.split('[TOOL_CALL]')[0])) > 20


def fetch(start_utc, end_utc):
    out, page = [], 1
    while True:
        for k in range(3):
            try:
                r = requests.post(f'{B}/questions/{BOT}/session.messages.history.list', headers=H(),
                                  params={'start_time': start_utc, 'end_time': end_utc, 'page': page, 'size': 100,
                                          'include_test': 'false'}, json={}, timeout=180)
                r.raise_for_status(); break
            except Exception:
                if k == 2: raise
                time.sleep(5)
        d = r.json(); items = d.get('items', [])
        out += items
        if page >= (d.get('pages') or 1) or not items:
            break
        page += 1
    return list({m['id']: m for m in out}.values())


def health():
    t0 = time.time()
    try:
        r = requests.post(f'{B}/questions/{BOT}', headers=H(), stream=True, timeout=300,
                          json={'question': HEALTH_Q, 'session_id': str(uuid.uuid4()), 'stream': True,
                                'is_test': True, 'language': 'ja'})
        txt = []
        for line in r.iter_lines(decode_unicode=True):
            if not line:
                continue
            try:
                d = json.loads(line)
                if d.get('message_type') == 'PLAIN_TEXT' and d.get('content'):
                    txt.append(d['content'])
            except Exception:
                txt.append(line)
        a = visible(''.join(txt))
        ok = r.status_code == 200 and '4F' in a.upper() and not any(w in a for w in ERROR_WORDS)
        return ok, round(time.time() - t0, 1), f'HTTP {r.status_code}・{len(a)}字'
    except Exception as e:
        return False, round(time.time() - t0, 1), type(e).__name__


def short(s, n):
    s = re.sub(r'\s+', ' ', strip_tags(s or ''))
    return s if len(s) <= n else s[:n] + '…'


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--window', choices=['yesterday', 'today'], default='yesterday')
    ap.add_argument('--dry-run', metavar='OUT_JSON')
    ap.add_argument('--force', action='store_true')
    a = ap.parse_args()

    now = dt.datetime.now(JST)
    until = dt.date.fromisoformat(os.environ.get('MONITOR_UNTIL') or '2027-01-06')
    if now.date() > until and not a.force:
        print(f'監視期間（〜{until}）を過ぎたので何もしない'); return

    if a.window == 'yesterday':
        day = now.date() - dt.timedelta(days=1)
        s = dt.datetime.combine(day, dt.time(0), JST); e = s + dt.timedelta(days=1)
        label = f'{day.month}/{day.day}（終日）'
    else:
        day = now.date(); s = dt.datetime.combine(day, dt.time(0), JST); e = now
        label = f'{day.month}/{day.day}（0:00〜{now:%H:%M}）'
    fmt = lambda x: x.astimezone(dt.timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')

    excl = {u['user_id']: u.get('label', '') for u in json.load(open(EXCLUDE_FILE, encoding='utf-8'))['users']}
    ok_h, sec_h, info_h = health()
    try:
        msgs = fetch(fmt(s), fmt(e)); fetch_err = None
    except Exception as ex:
        msgs, fetch_err = [], type(ex).__name__
    uid = lambda m: str(m.get('user_id') or (m.get('session') or {}).get('user_id') or '')
    src = lambda m: ((m.get('session') or {}).get('source') or '').lower()
    msgs = [m for m in msgs if src(m) in SOURCES]  # 月次レポートと同じ（widget・share のみ）
    real = [m for m in msgs if uid(m) not in excl]
    n_ex = len(msgs) - len(real)

    una, dup, err = [], [], []
    for m in sorted(real, key=lambda x: x['created_at']):
        ans = m.get('answer') or ''
        v = visible(ans)
        t = dt.datetime.fromisoformat(m['created_at'].replace('Z', '+00:00')).astimezone(JST).strftime('%m/%d %H:%M')
        row = (t, short(m.get('question'), 50), short(v, 70))
        if not v.strip() or any(w in v for w in ERROR_WORDS):
            err.append(row)
        elif is_unanswered(v)[0]:
            una.append(row)
        if is_duplicate(ans):
            dup.append(row)

    problems = []
    if not ok_h: problems.append('稼働確認 NG')
    if fetch_err: problems.append('履歴取得 NG')
    if err: problems.append(f'エラー {len(err)}件')
    if dup: problems.append(f'重複表示 {len(dup)}件')
    color = 'red' if (not ok_h or fetch_err or err) else ('orange' if dup else 'green')
    title = f"【ニュウマン高輪】日次監視 {label}：" + ('、'.join(problems) if problems else '異常なし')

    L = [f"**稼働確認**：{'✅ OK' if ok_h else '❌ NG'}（「{HEALTH_Q}」→ {info_h}・{sec_h}秒）",
         f"**メッセージ**：{len(real)} 件" + (f"（検証用 {n_ex} 件は除外）" if n_ex else '') + (f" ⚠️ 取得失敗 {fetch_err}" if fetch_err else ''),
         f"**未回答**：{len(una)} 件" + (f"（{len(una) * 100 / len(real):.0f}%）" if real else ''),
         f"**重複表示**：{len(dup)} 件　**エラー**：{len(err)} 件"]
    def block(name, rows, n=12):
        if not rows: return
        L.append(f'\n**{name}**')
        for t, q, v in rows[:n]:
            L.append(f'・{t}「{q}」→ {v}')
        if len(rows) > n: L.append(f'…ほか {len(rows) - n} 件')
    block('エラー', err); block('重複表示', dup); block('未回答（館内にない店・情報も含む）', una)
    L.append('\n※ 未回答は月次レポートと同じ判定。館内にない店や未公表情報（年末年始の営業時間など）も含むので、要対応かは中身で判断')

    card = {'msg_type': 'interactive', 'card': {
        'config': {'wide_screen_mode': True},
        'header': {'title': {'tag': 'plain_text', 'content': title}, 'template': color},
        'elements': [{'tag': 'markdown', 'content': '\n'.join(L)}]}}

    # ログには件数だけ（公開リポジトリのため本文は出さない）
    print(f'window={a.window} 件数={len(real)} 除外={n_ex} 未回答={len(una)} 重複={len(dup)} エラー={len(err)} 稼働={ok_h}')
    if a.dry_run:
        json.dump(card, open(a.dry_run, 'w', encoding='utf-8'), ensure_ascii=False, indent=1); print('dry-run:', a.dry_run); return
    wh = os.environ.get('LARK_WEBHOOK_URL')
    if not wh:
        print('LARK_WEBHOOK_URL 未設定'); sys.exit(1)
    r = requests.post(wh, json=card, timeout=30)
    ok = r.status_code == 200 and (r.json().get('code', r.json().get('StatusCode', 0)) == 0)
    print('Lark 通知', 'OK' if ok else f'NG {r.status_code}')
    if not ok: sys.exit(1)


if __name__ == '__main__':
    main()
