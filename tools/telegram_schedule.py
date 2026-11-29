#!/usr/bin/env python3
"""Send the day's itinerary from the encrypted site to a Telegram chat.

Modes:
  today     plan for today (Japan time)
  tomorrow  plan for tomorrow
  changed   resend today's plan only if it differs from the last one sent
  find-chat list chats the bot has seen, to get TELEGRAM_CHAT_ID

Environment: TRIP_KEY, TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_ID.
Optional: STATE_FILE (default .tg-state/state.json), DRY_RUN=1 prints instead of sending,
PLAIN_HTML=path skips decryption (local testing), TODAY=YYYY-MM-DD overrides the date.
"""
import base64, datetime as dt, hashlib, html, json, os, re, sys, urllib.parse, urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BACKEND = 'https://japan-trip-2026.jp-trip-2611.workers.dev'
SITE = 'https://allisplov-netizen.github.io/japan-trip-site/'
AAD = b'trip-private-pages:v1'
JST = dt.timezone(dt.timedelta(hours=9))
LIMIT = 3900
ICONS = {'meal': '🍽️', 'visit': '📍', 'transport': '🚆', 'rest': '☕', 'buffer': '⏳', 'logistics': '🧳', 'walk': '🚶'}
WEEKDAYS = ['Пн', 'Вт', 'Ср', 'Чт', 'Пт', 'Сб', 'Вс']


def b64(s):
    return base64.urlsafe_b64decode(s + '=' * (-len(s) % 4))


def page_html():
    if os.environ.get('PLAIN_HTML'):
        return open(os.environ['PLAIN_HTML'], encoding='utf-8').read()
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    src = open(os.path.join(ROOT, 'index.html'), encoding='utf-8').read()
    enc = json.loads(re.search(r'const encrypted=(\{.*?\});', src, re.S).group(1))
    key = b64(os.environ['TRIP_KEY'].strip())
    return AESGCM(key).decrypt(b64(enc['nonce']), b64(enc['ciphertext']), AAD).decode('utf-8')


def js_const(page, name):
    m = re.search(r'\bconst ' + name + r'\s*=\s*', page)
    if not m:
        raise SystemExit(f'{name} not found in page')
    return json.JSONDecoder().raw_decode(page[m.end():])[0]


def placements():
    """Manual moves saved from the site's schedule table, shared by both travellers."""
    try:
        req = urllib.request.Request(BACKEND + '/api/state', headers={
            'Authorization': 'Bearer ' + os.environ['TRIP_KEY'].strip(), 'User-Agent': 'trip-schedule-bot'})
        with urllib.request.urlopen(req, timeout=20) as r:
            return (json.load(r).get('calendar') or {}).get('placements') or {}, True
    except Exception as e:  # the static plan is still useful without the shared edits
        print('state unavailable:', e, file=sys.stderr)
        return {}, False


def day_events(cal, scen, place, day):
    """Mirror of events() in the page with the default scenario and default outings."""
    active = set(cal['scenarioIds'].get(cal['defaultScenario'], []))
    outings = set((scen.get('kyotoPlan') or {}).get('selectedOutingIds') or [])
    out = []
    for e in cal['events']:
        selected = e['id'] in active
        if e.get('outingId') and e.get('group') == 'Киото' and outings and e['outingId'] not in outings:
            selected = False
        if e.get('locked'):
            selected = True
        x = {**e, 'day': e['day'] if selected else None, **(place.get(e['id']) or {})}
        if x.get('day') == day:
            out.append(x)
    return sorted(out, key=lambda e: (e['start'], e['id']))


def hm(n):
    return f'{n // 60:02d}:{n % 60:02d}'


def maps_link(e):
    q = e.get('place') or (e.get('step') or {}).get('place') or (e.get('step') or {}).get('location')
    if not q or e.get('kind') == 'transport':
        return ''
    url = 'https://www.google.com/maps/search/?api=1&query=' + urllib.parse.quote(q)
    return f' <a href="{html.escape(url)}">карта</a>'


def render(page, day, synced):
    cal, scen = js_const(page, 'TRIP_CALENDAR_DATA'), js_const(page, 'TRIP_SCENARIOS')
    info = next((d for d in cal['days'] if d['day'] == day), None)
    if not info:
        return None, None
    place, ok = synced
    events = day_events(cal, scen, place, day)
    ddmm = day[8:] + '.' + day[5:7]
    plan = next((d for d in scen.get('commonDays', []) if d.get('date') == ddmm), {})
    wd = WEEKDAYS[dt.date.fromisoformat(day).weekday()]
    head = [f'<b>{wd}, {ddmm} · {html.escape(info["title"])}</b>']
    cash = cal.get('cash', {}).get(ddmm)
    if cash:
        amount = f'{cash["yen"]:,}'.replace(',', ' ')
        head.append(f'💴 ≈ {amount} ¥ на двоих · {html.escape(cash.get("note", ""))}')
    if plan.get('note'):
        head.append(f'<i>{html.escape(plan["note"])}</i>')
    lines = []
    for e in events:
        step = e.get('step') or {}
        title = e.get('name') or step.get('title') or ''
        icon = '🚶' if title.startswith('Пешком') else ICONS.get(e.get('kind'), '•')
        star = '★ ' if e.get('main') else ''
        cash_mark = ' 💴?' if step.get('cashNote') == 'Возможно, наличные' else (' 💴' if step.get('cashNote') else '')
        line = f'<b>{hm(e["start"])}–{hm(e["start"] + e["duration"])}</b> {icon} {star}{html.escape(title)}{cash_mark}{maps_link(e)}'
        note = e.get('note') or step.get('note')
        if note:
            line += f'\n<i>{html.escape(note)}</i>'
        lines.append(line)
    if not lines:
        lines.append('Событий в расписании нет.')
    tail = [f'<a href="{SITE}">Открыть на сайте</a>' + ('' if ok else ' · ручные правки с сайта не загрузились')]
    text = '\n'.join(h for h in head if h) + '\n\n' + '\n\n'.join(lines) + '\n\n' + '\n'.join(tail)
    digest = hashlib.sha256(json.dumps([[e['id'], e['start'], e['duration'], e.get('name'), e.get('note')] for e in events]
                                       + [plan.get('note')], ensure_ascii=False).encode()).hexdigest()
    return text, digest


def chunks(text):
    parts, cur = [], ''
    for block in text.split('\n\n'):
        if cur and len(cur) + 2 + len(block) > LIMIT:
            parts.append(cur)
            cur = block
        else:
            cur = cur + '\n\n' + block if cur else block
    return parts + [cur] if cur else parts


def tg(method, payload):
    req = urllib.request.Request(
        f'https://api.telegram.org/bot{os.environ["TELEGRAM_BOT_TOKEN"].strip()}/{method}',
        data=json.dumps(payload).encode(), headers={'Content-Type': 'application/json'})
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.load(r)


def send(text, prefix=''):
    for i, part in enumerate(chunks(text)):
        body = (prefix + part) if i == 0 else part
        if os.environ.get('DRY_RUN'):
            print(body, '\n------', len(body))
            continue
        tg('sendMessage', {'chat_id': os.environ['TELEGRAM_CHAT_ID'].strip(), 'text': body,
                           'parse_mode': 'HTML', 'disable_web_page_preview': True})


def main():
    mode = (sys.argv[1] if len(sys.argv) > 1 else 'today').strip()
    if mode == 'find-chat':
        seen = {}
        for u in tg('getUpdates', {}).get('result', []):
            for k in ('message', 'my_chat_member', 'channel_post'):
                c = (u.get(k) or {}).get('chat')
                if c:
                    seen[c['id']] = f'{c.get("type")}: {c.get("title") or c.get("username") or ""}'
        print('\n'.join(f'{k}  {v}' for k, v in seen.items()) or 'Нет сообщений: добавьте бота в группу и напишите в ней что-нибудь.')
        return
    now = dt.datetime.now(JST)
    today = os.environ.get('TODAY') or now.date().isoformat()
    day = (dt.date.fromisoformat(today) + dt.timedelta(days=1)).isoformat() if mode == 'tomorrow' else today
    page = page_html()
    text, digest = render(page, day, placements())
    if text is None:
        print('No trip day', day)
        return
    state_file = os.environ.get('STATE_FILE', os.path.join(ROOT, '.tg-state', 'state.json'))
    try:
        state = json.load(open(state_file))
    except Exception:
        state = {}
    if mode == 'changed':
        last = state.get(day)
        if last == digest:
            print('No change for', day)
            return
        if last is None:
            # Nothing sent for today yet (or the saved state expired): remember silently, the morning run sends it.
            print('No previous plan stored for', day)
        else:
            send(text, '🔄 <b>Расписание на сегодня изменилось</b>\n\n')
    elif mode in ('today', 'tomorrow'):
        send(text, '🌙 <b>План на завтра</b>\n\n' if mode == 'tomorrow' else '')
    else:
        raise SystemExit('unknown mode ' + mode)
    state[day] = digest
    os.makedirs(os.path.dirname(state_file), exist_ok=True)
    json.dump(state, open(state_file, 'w'))


if __name__ == '__main__':
    main()
