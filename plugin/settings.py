#!/usr/libexec/platform-python -B
"""WeAreBoss: alerts by email and Telegram, the weekly report, and the history of changes with Undo.
Used by the server itself: cron (looks for new problems) | weekly (sends the report) | off (stops both)"""

import os, re, json, time, socket, subprocess
import urllib.request, urllib.error
import core, tasks, ui, checks
from core import Problem, many, read, save, lock

ME = core.HOME + '/settings.py'
CRON = '/etc/cron.d/weareboss-settings'
FILE = core.DIR + '/settings.json'
TELEGRAM = core.DIR + '/telegram.json'
SENT = core.DIR + '/alerts.json'
WEEKLY = core.DIR + '/weekly.json'
SPARE = '/run/weareboss-alerts.json'
API = 'https://api.telegram.org'
DAY = 86400
TABS = ('alerts', 'weekly', 'history')
DAYS = ['Sunday', 'Monday', 'Tuesday', 'Wednesday', 'Thursday', 'Friday', 'Saturday']
EVERY = [('15', '15 minutes'), ('30', '30 minutes'), ('60', 'hour')]
LEVELS = [('all', 'Everything'), ('bad', 'Urgent only'), ('off', 'Nothing')]
REPORTED = [(a, n) for a, n in checks.AREAS if a != 'settings']
USUAL = {
    'alerts': {
        'on': False,
        'every': '30',
        'levels': {},
        'solved': True,
        'quiet': False,
        'from': '22:00',
        'to': '07:00',
    },
    'send': {'mail': True, 'to': [], 'telegram': False},
    'weekly': {'on': False, 'day': 1, 'hour': 8},
}
DONE = {
    'saved': 'Saved.',
    'on': 'Alerts are on. The first check runs within the hour at the latest.',
    'off': 'Alerts are off.',
    'test': 'Saved, and the test is on its way. Look in your inbox or in Telegram.',
    'telegram': 'The bot is saved. Now send a test.',
    'gone': 'The bot was removed from this server.',
    'weekon': 'The weekly report is on.',
    'weekoff': 'The weekly report is off.',
}


CRON_MINUTE = {'15': '*/15', '30': '*/30', '60': '10'}


WAYS = {'mail': 'Email', 'telegram': 'Telegram'}


def load():
    kept = read(FILE, {})
    out = {}
    for part, usual in USUAL.items():
        mine = kept.get(part) if isinstance(kept, dict) else None
        out[part] = dict(usual, **(mine if isinstance(mine, dict) else {}))
    return out


def level(s, area):
    return s['alerts']['levels'].get(area, 'all')


def store(new, title, before):
    """Writes the choices and the cron file together. Without a cron file nothing runs."""
    if new == before:
        return
    save(FILE, new)
    try:
        cron_file(new)
    except OSError as e:
        save(FILE, before)
        raise Problem('The scheduled job could not be written (%s), so nothing was changed.' % (e.strerror or 'error'))
    core.record('settings', title, 'choices', {'old': before, 'new': new})


def cron_file(s):
    lines = ''
    if s['alerts']['on']:
        minute = CRON_MINUTE[s['alerts']['every']]
        lines += '%s * * * * root [ -x %s ] && %s cron >/dev/null 2>&1\n' % (minute, ME, ME)
    if s['weekly']['on']:
        when = (s['weekly']['hour'], s['weekly']['day'])
        lines += '5 %d * * %d root [ -x %s ] && %s weekly >/dev/null 2>&1\n' % (when + (ME, ME))
    if lines:
        core.put(CRON, '# Written by WeAreBoss. Change it in WHM > Plugins > WeAreBoss > Settings\n' + lines, 0o644)
    elif os.path.exists(CRON):
        os.unlink(CRON)


def undo_choices(a):
    held = lock('settings')
    if load() != dict(USUAL, **a['new']):
        raise Problem('These settings were changed again since, so they stay as they are.')
    save(FILE, a['old'])
    cron_file(load())
    return 'The earlier alert settings are back.'


def is_address(v):
    return len(v) <= 254 and bool(re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._%+-]{0,63}@[A-Za-z0-9-]+(\.[A-Za-z0-9-]+)+', v))


def owner():
    try:
        return [v for v in re.split(r'[\s,;]+', core.contact()) if is_address(v)]
    except OSError:
        return []


def recipients(s):
    return s['send']['to'] or owner()


def flat(t):
    return ' '.join(str(t).split())


def is_ascii(t):
    return all(ord(c) < 128 for c in t)


def send_mail(to, subject, body):
    # Not EmailMessage: in Python 3.6 it never ends on a long subject with accents
    from email.mime.text import MIMEText
    from email.header import Header

    host = socket.gethostname()
    body = body.encode('utf-8', 'replace').decode()
    subject = flat('[%s] %s' % (host, subject))[:200].encode('utf-8', 'replace').decode()
    short_lines = max(map(len, body.split('\n'))) < 900
    m = MIMEText(body, 'plain', 'us-ascii' if is_ascii(body) and short_lines else 'utf-8')
    m['From'] = 'WeAreBoss <root@%s>' % host
    m['To'] = ', '.join(to)
    m['Subject'] = Header(subject, 'us-ascii' if is_ascii(subject) else 'utf-8')
    m['Auto-Submitted'] = 'auto-generated'
    try:
        p = subprocess.run(
            ['/usr/sbin/sendmail', '-oi', '-f', 'root@' + host] + to,
            input=m.as_bytes(),
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=60,
        )
    except (OSError, subprocess.TimeoutExpired):
        raise Problem('The mail server of this server did not answer.')
    if p.returncode:
        raise Problem('The mail server of this server did not take the message.')


# the token is part of the address, so it goes to Telegram and nowhere else
class Stay(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a):
        return None


def post(url, data):
    """Returns (HTTP status, answer). Status 0: not reached."""
    q = urllib.request.Request(url, json.dumps(data).encode(), {'Content-Type': 'application/json'})
    try:
        with urllib.request.build_opener(Stay).open(q, timeout=15) as r:
            return r.status, r.read(100000)
    except urllib.error.HTTPError as e:
        return e.code, b''
    except Exception:
        return 0, b''  # the error text could hold the address, so it is not passed on


def bot():
    b = read(TELEGRAM, {})
    return b if isinstance(b, dict) and b.get('token') and b.get('chat') else None


TELEGRAM_SAYS = {
    0: 'Telegram could not be reached from this server.',
    400: 'Telegram does not know this chat id. Open your bot in Telegram, press Start, then try again.',
    401: 'Telegram does not accept this bot token.',
    403: 'The bot may not write to this chat. Open your bot in Telegram and press Start.',
    404: 'Telegram does not accept this bot token.',
    429: 'Telegram takes no more messages right now. Try again later.',
}


def send_telegram(text):
    b = bot()
    if not b:
        raise Problem('Telegram is not connected yet.')
    data = {'chat_id': b['chat'], 'text': text[:4000], 'disable_web_page_preview': True}
    code = post('%s/bot%s/sendMessage' % (API, b['token']), data)[0]
    if code != 200:
        raise Problem(TELEGRAM_SAYS.get(code, 'Telegram answered with error %d.' % code))


def find_chat(token):
    """The chat that pressed Start in a new bot. With more than one, the owner has to say which."""
    code, said = post('%s/bot%s/getUpdates' % (API, token), {'timeout': 0})
    if code in (401, 404):
        raise Problem('Telegram does not accept this bot token.')
    if code != 200:
        raise Problem('Telegram could not be asked for the chat id. Try again, or fill it in.')
    try:
        ids = {
            str(u['message']['chat']['id'])
            for u in json.loads(said.decode())['result']
            if u.get('message') and u['message']['chat'].get('type') == 'private'
        }
    except (ValueError, KeyError, TypeError, AttributeError):
        ids = set()
    if not ids:
        raise Problem('Nobody wrote to this bot yet. Open it in Telegram, press Start, then save again.')
    if len(ids) > 1:
        raise Problem('More than one person wrote to this bot, so fill in your own chat id.')
    return ids.pop()


def ways(s):
    out = []
    if s['send']['mail'] and recipients(s):
        out.append('mail')
    if s['send']['telegram'] and bot():
        out.append('telegram')
    return out


def deliver(s, subject, body, short=None):
    """Sends by every chosen way. Returns (ways that worked, sentences about the others)."""
    ok = []
    bad = []
    for way in ways(s):
        try:
            if way == 'mail':
                send_mail(recipients(s), subject, body)
            else:
                send_telegram('%s: %s\n\n%s' % (socket.gethostname(), flat(subject), short or body))
            ok.append(way)
        except Problem as e:
            bad.append('%s: %s' % (WAYS[way], e))
        except Exception as e:
            bad.append('%s: unexpected problem (%s).' % (WAYS[way], type(e).__name__))
    if not ok and not bad:
        bad.append('There is no address and no Telegram bot to send to.')
    return ok, bad


def sent():
    """What was sent already. While the disk is full it is kept in memory, or every check would send the same again."""
    s = read(SPARE, None) or read(SENT, {})
    return s if isinstance(s, dict) else {}


def keep_sent(st):
    try:
        save(SENT, st)
    except OSError:
        save(SPARE, st)
        return
    if os.path.exists(SPARE):
        os.unlink(SPARE)


def minutes(v):
    return int(v[:2]) * 60 + int(v[3:])


def is_quiet(a, now):
    if not a['quiet']:
        return False
    t = time.localtime(now)
    minute = t.tm_hour * 60 + t.tm_min
    start = minutes(a['from'])
    end = minutes(a['to'])
    if start < end:
        return start <= minute < end
    return minute >= start or minute < end


def decide(s, seen, active, present, unknown, now):
    """Compares what is wrong now with what was sent. Returns (new, still, solved) and updates seen.
    present: every problem that is there, also those that are hidden or not wanted.
    seen: {id: {title, text, level, area, since, sent, told, missed, closed}}"""
    quiet = is_quiet(s['alerts'], now)
    new = []
    still = []
    for i in active:
        e = seen.setdefault(i['id'], {'since': now, 'sent': 0, 'told': False, 'was': ''})
        if e.pop('closed', None):
            e['since'] = now
        e.update(title=i['title'], text=i['text'], level=i['level'], area=i['area'], missed=0)
        urgent = i['level'] == 'bad'
        # After a "solved" message silence would mean that it is still fine, so an urgent one is sent again at once
        at_once = urgent and (e['was'] == 'warn' or e.get('good_news'))
        if now - e['sent'] < DAY and not at_once:
            continue
        if quiet and not at_once and (e['sent'] or not urgent):
            continue
        if e['told'] and not at_once:
            still.append(i['id'])
        else:
            new.append(i['id'])
    return new, still, solved_now(s, seen, present, unknown, quiet, now)


def solved_now(s, seen, present, unknown, quiet, now):
    """Problems that were missing in two checks. Forgets those that nobody has to hear about."""
    solved = []
    hidden = checks.hidden()
    for id, e in list(seen.items()):
        if id in present or e['area'] in unknown:
            continue  # no answer is not good news
        e['missed'] = e.get('missed', 0) + 1
        if e['missed'] < 2:
            continue
        if e['told'] and s['alerts']['solved'] and level(s, e['area']) != 'off' and id not in hidden:
            if not quiet:
                solved.append(id)
        elif now - e['sent'] >= DAY:
            del seen[id]
        else:
            e.update(told=False, closed=True)
    return solved


def issue_line(i):
    urgent = 'URGENT: ' if i['level'] == 'bad' else ''
    return '%s%s\n  %s' % (urgent, core.hide(i['title']), core.hide(i['text']))


def message(seen, new, still, solved):
    parts = []
    for head, ids in (('New:', new), ('Still there:', still)):
        if ids:
            urgent_first = sorted((seen[k] for k in ids), key=lambda e: e['level'] != 'bad')
            parts.append(head + '\n' + '\n'.join('- ' + issue_line(e) for e in urgent_first))
    if solved:
        parts.append('Solved:\n' + '\n'.join('- ' + core.hide(seen[k]['title']) for k in solved))
    parts.append('Open WHM > Plugins > WeAreBoss > Dashboard to see what to do.')
    active = new + still
    subject = core.hide(seen[(active or solved)[0]]['title'])
    if len(active) > 1:
        subject += ' and %d more' % (len(active) - 1)
    elif not active:
        subject = 'Solved: ' + (subject if len(solved) == 1 else many(len(solved), 'problem'))
    return subject, '\n\n'.join(parts)


def wanted(s, i):
    choice = level(s, i['area'])
    if choice == 'all':
        return i['area'] != 'settings'
    return choice == 'bad' and i['level'] == 'bad'


def send_news(s, st, new, still, solved, now):
    """Sends one message and keeps in st what the owner knows now."""
    seen = st['seen']
    ok, bad = deliver(s, *message(seen, new, still, solved))
    st['error'] = ' '.join(bad)
    if ok:
        st['last'] = now
        for id in new + still:
            seen[id].update(sent=now, told=True, was=seen[id]['level'], good_news=False)
        for id in solved:
            seen[id].update(told=False, closed=True, good_news=True)
    keep_sent(st)
    said = 'not sent'
    if ok:
        said = 'sent, %d new, %d still there, %d solved' % (len(new), len(still), len(solved))
    if bad:
        said += ' ' + core.hide(st['error'])
    core.log('Alerts: ' + said)


def cron():
    held = lock('alerts', wait=False)
    if not held:
        return
    s = load()
    if not s['alerts']['on']:
        return
    now = int(time.time())
    st = sent()
    seen = st.get('seen') if isinstance(st.get('seen'), dict) else {}
    try:
        r = checks.collect()
        active = [i for i in checks.shown(r['issues']) if wanted(s, i)]
        new, still, solved = decide(s, seen, active, {i['id'] for i in r['issues']}, checks.unknown(r), now)
        st.update(seen=seen, ran=now)
        if new or still or solved:
            send_news(s, st, new, still, solved, now)
        else:
            keep_sent(st)
    except Exception as e:
        core.log('Alerts: the check did not finish (%s) %s' % (type(e).__name__, core.hide(e)[:200]))
        raise SystemExit(1)


def security_line(r):
    g = r.get('guard')
    if not g:
        return 'Security: not known, it could not be checked'
    return 'Security: %d of %d protections on' % (g['on'], g['of'])


def state_lines(r):
    total, free = checks.memory()
    out = [
        'Running for %s' % many(checks.uptime() // DAY, 'day'),
        'Load %.1f with %s' % (os.getloadavg()[2], many(os.cpu_count() or 1, 'CPU thread')),
        'Memory: %s free of %s' % (core.size(free), core.size(total)),
        '%s in %s' % (many(len(core.sites()), 'site'), many(len(core.accounts()), 'cPanel account')),
        security_line(r),
    ]
    if r.get('queue') is not None:
        out.append('Mail: %s waiting' % many(r['queue'], 'message'))
    return out


def change_lines(done):
    if not done:
        return ['Nothing was changed in WeAreBoss']
    out = []
    if len(done) > 40:
        out.append('%d earlier changes are in Settings > History' % (len(done) - 40))
    for e in done[-40:]:
        day = time.strftime('%d %b', time.localtime(e['at']))
        page = checks.NAMES.get(e['page'], e['page'])
        undone = ' (taken back)' if e.get('undone') else ''
        out.append('%s  %s: %s%s' % (day, page, core.hide(e.get('title', '')), undone))
    return out


def short_report(head, todo, facts):
    """For Telegram: the first eight problems, urgent ones first, and a few facts."""
    out = [head + '.']
    out += ['- ' + core.hide(i['title']) for i in sorted(todo, key=lambda i: i['level'] != 'bad')[:8]]
    if len(todo) > 8:
        out.append('and %d more' % (len(todo) - 8))
    return '\n'.join(out + [''] + facts)


def report(r, now=None):
    """(subject, text, short text) from the last check, the history and a few facts."""
    now = now or time.time()
    todo = checks.shown(r['issues'])
    unknown = checks.unknown(r)
    disks = checks.disks()
    home = checks.home_disk(disks)
    run = checks.backup_run()
    last_run = 'Last run started %s' % core.when(run) if run else 'No run was found'
    done = [e for e in checks.history() if e.get('at', 0) > now - 7 * DAY]
    if todo:
        head = many(len(todo), 'thing needs', 'things need') + ' attention'
    elif unknown:
        head = 'Nothing found that needs attention'
    else:
        head = 'Everything is fine'
    issues = [issue_line(i) for i in todo] or ['Nothing']
    if unknown:
        issues.append('Not fully checked: ' + ', '.join(sorted(checks.NAMES.get(a, a) for a in unknown)))
    backups = ['cPanel backups are %s' % ('on' if checks.backups_on() else 'off'), last_run]
    backups += [core.hide(i['title']) for i in todo if i['area'] == 'backups']
    disk = [
        '%s: %d%% in use, %s free of %s' % (mount, percent, core.size(free), core.size(size))
        for mount, size, free, percent in disks
    ]
    parts = (
        ('State', state_lines(r)),
        ('Needs attention', issues),
        ('Changed in the last 7 days', change_lines(done)),
        ('Backups', backups),
        ('Disk', disk or ['Not known']),
    )
    text = '\n\n'.join(title + '\n' + '\n'.join('- ' + line for line in lines) for title, lines in parts)
    facts = [security_line(r), last_run]
    if home:
        facts.append('Disk: %d%% in use' % home[3])
    facts.append('Changed this week: %d' % len(done))
    return (
        'Weekly report: ' + head[0].lower() + head[1:],
        '%s.\nChecked %s.\n\n%s\n\nMore is in WHM > Plugins > WeAreBoss.' % (head, core.when(r['at']), text),
        short_report(head, todo, facts),
    )


def weekly():
    held = lock('weekly', wait=False)
    if not held:
        return
    s = load()
    if not s['weekly']['on']:
        return
    try:
        ok, bad = deliver(s, *report(checks.collect()))
        error = ' '.join(bad)
        at = int(time.time()) if ok else read(WEEKLY, {}).get('at')
        save(WEEKLY, {'at': at, 'error': error})
        core.log('Weekly report: %s' % ('sent' if ok else 'not sent') + (' ' + core.hide(error) if bad else ''))
    except Exception as e:
        core.log('Weekly report: not finished (%s) %s' % (type(e).__name__, core.hide(e)[:200]))
        raise SystemExit(1)


def off():
    held = lock('settings')
    s = load()
    s['alerts']['on'] = s['weekly']['on'] = False
    save(FILE, s)
    cron_file(s)


def is_late(s, st):
    """Counted from the last check, the start of the server or the moment alerts were turned on."""
    changed = os.stat(CRON).st_mtime if os.path.exists(CRON) else 0
    since = max(st.get('ran', 0), time.time() - checks.uptime(), changed)
    return since < time.time() - 60 * int(s['alerts']['every']) * 3 - 600


def issues():
    s = load()
    if not s['alerts']['on']:
        return []
    st = sent()
    out = []
    if not ways(s):
        out.append(
            core.issue(
                'nobody',
                'bad',
                'Alerts have nobody to go to',
                'There is no email address and no Telegram bot, so nothing is sent.',
                'settings',
                tab='alerts',
            )
        )
    elif st.get('error'):
        out.append(
            core.issue('send', 'bad', 'The last alert was not sent everywhere', st['error'], 'settings', tab='alerts')
        )
    if is_late(s, st):
        out.append(
            core.issue(
                'late',
                'warn',
                'The alert check does not run',
                'It should run every %s. Look if the service crond is running.' % dict(EVERY)[s['alerts']['every']],
                'settings',
                tab='alerts',
            )
        )
    return out


def entry(id):
    e = next((x for x in checks.history() if x['id'] == id), None)
    if not e:
        raise Problem('This change is not in the history.')
    if e.get('undone'):
        raise Problem('This change was already taken back.')
    if not e.get('undo') or e['page'] not in checks.PAGES:
        raise Problem('This change cannot be taken back here.')
    if not os.path.exists('%s/%s.py' % (core.HOME, e['page'])):
        raise Problem('The page that made this change is not part of this version.')
    return e


def finished(page, began):
    """Some pages only start the work of an undo. Waits for it. False: there was nothing to wait for."""
    j = core.job(page)
    if not j or j.get('at', 0) < began:
        return False
    end = time.time() + 2700
    while j and j.get('running') and time.time() < end:
        time.sleep(3)
        j = core.job(page)
    wrong = [step for step in (j or {}).get('steps', []) if step.get('result') == 'failed']
    if not j or j.get('running') or j.get('stopped') or wrong:
        why = wrong[0].get('why', '') if wrong else ''
        raise Problem('It did not finish. %s Look at the %s page.' % (why, checks.NAMES[page]))
    return True


def undo_job(id):
    held = lock('undo', wait=False)
    if not held:
        raise Problem('Another undo is still running.')
    e = entry(id)
    page = e['page']
    began = int(time.time())
    try:
        a = core.ask(page, 'undo', {'undo': e['undo'], 'args': e.get('args')}, limit=1800)
    except Problem:
        raise Problem(
            'The %s page gave no clear answer. Look there whether the earlier setting is back.' % checks.NAMES[page]
        )
    if a.get('bad') or not a.get('ok'):
        raise Problem(a.get('bad') or 'It was not taken back.')
    said = a['ok']
    if page != 'settings' and finished(page, began):
        said = 'The earlier setting is back.'
    history_lock = lock('history')
    h = read(core.HISTORY, [])
    for x in h:
        if isinstance(x, dict) and x.get('id') == id:
            x.update(undone=True, undone_at=int(time.time()))
    save(core.HISTORY, h)
    history_lock.close()
    core.log('%s: taken back: %s' % (page.capitalize(), core.hide(e['title'])))
    return core.hide(said)


def clock(v):
    if not re.fullmatch(r'([01]\d|2[0-3]):[0-5]\d', v or ''):
        raise Problem('Choose a time like 22:00.')
    return v


def pick(v, allowed, what):
    if v not in allowed:
        raise Problem('Unknown choice: %s.' % what)
    return v


def addresses_from(text):
    to = [v for v in re.split(r'[\s,;]+', text) if v]
    for v in to:
        if not is_address(v):
            raise Problem('%s is not an email address.' % v[:60])
    if len(to) > 5:
        raise Problem('Five addresses at most.')
    to = list(dict.fromkeys(to))
    return [] if to == owner() else to


def from_form(s, f):
    s['send'] = {
        'mail': bool(f.get('mail')),
        'to': addresses_from(str(f.get('to') or '')),
        'telegram': bool(f.get('telegram') and bot()),
    }
    a = s['alerts']
    a['every'] = pick(f.get('every'), dict(EVERY), 'how often')
    a['levels'] = {k: pick(f.get('l-' + k), dict(LEVELS), n) for k, n in REPORTED}
    a['solved'] = bool(f.get('solved'))
    a['quiet'] = bool(f.get('quiet'))
    a['from'] = clock(f.get('from'))
    a['to'] = clock(f.get('until'))
    if a['quiet'] and a['from'] == a['to']:
        raise Problem('Quiet hours need two different times.')
    return s


NOBODY = 'There is nobody to send to. Turn on email with an address, or connect Telegram first.'


def start_undo(id):
    e = entry(id)
    core.start('settings', [{'name': 'Undo: ' + core.hide(e['title'])[:200], 'call': 'undo', 'args': [e['id']]}])


def send_test(s):
    ok, bad = deliver(s, 'Test from WeAreBoss', 'This is only a test. Alerts reach you this way.')
    st = sent()
    st['error'] = ' '.join(bad)
    keep_sent(st)
    if bad:
        raise Problem(('The other test was sent. ' if ok else '') + ' '.join(bad))


def save_alerts(do, f):
    before = load()
    s = from_form(load(), f)
    if do == 'on':
        s['alerts']['on'] = True
    if (s['alerts']['on'] or do == 'test') and not ways(s):
        raise Problem(NOBODY)
    turned_on = s['alerts']['on'] and not before['alerts']['on']
    store(s, 'Alerts: turned on' if turned_on else 'Alerts: settings changed', before)
    if do == 'test':
        send_test(s)


def stop_alerts():
    s = load()
    s['alerts']['on'] = False
    store(s, 'Alerts: turned off', load())


def save_bot(f):
    token = str(f.get('token') or '').strip()
    chat = str(f.get('chat') or '').strip()
    if not re.fullmatch(r'\d{5,15}:[A-Za-z0-9_-]{30,64}', token):
        raise Problem('This is not a bot token. BotFather shows it as numbers, a colon and a long text.')
    chat = chat or find_chat(token)
    if not re.fullmatch(r'-?\d{1,20}|@[A-Za-z][A-Za-z0-9_]{3,31}', chat):
        raise Problem('This is not a chat id. It is a number, or the @name of a channel.')
    s = load()
    save(TELEGRAM, {'token': token, 'chat': chat})
    s['send']['telegram'] = True
    save(FILE, s)
    core.log('Alerts: a Telegram bot was saved')


def remove_bot():
    s = load()
    if os.path.exists(TELEGRAM):
        os.unlink(TELEGRAM)
    s['send']['telegram'] = False
    save(FILE, s)
    core.log('Alerts: the Telegram bot was removed')


def save_weekly(f):
    s = load()
    day = int(pick(f.get('day'), [str(i) for i in range(7)], 'day'))
    hour = int(pick(f.get('hour'), [str(i) for i in range(24)], 'hour'))
    s['weekly'] = {'on': True, 'day': day, 'hour': hour}
    if not ways(s):
        raise Problem('There is nobody to send to. Set an address or Telegram on the Alerts tab first.')
    store(s, 'Weekly report: every %s at %d:00' % (DAYS[day], hour), load())


def stop_weekly():
    s = load()
    s['weekly']['on'] = False
    store(s, 'Weekly report: turned off', load())


def change(do, f):
    """Does what a button says. Returns the tab to show and the key of the sentence in DONE."""
    held = lock('settings')
    if do == 'undo':
        start_undo(str(f.get('id', '')))
        return 'history'
    if do in ('save', 'on', 'test'):
        save_alerts(do, f)
        return 'alerts&done=' + ('saved' if do == 'save' else do)
    if do == 'off':
        stop_alerts()
        return 'alerts&done=off'
    if do == 'bot':
        save_bot(f)
        return 'alerts&done=telegram'
    if do == 'nobot':
        remove_bot()
        return 'alerts&done=gone'
    if do == 'week':
        save_weekly(f)
        return 'weekly&done=weekon'
    if do == 'weekoff':
        stop_weekly()
        return 'weekly&done=weekoff'
    raise Problem('Unknown choice.')


def state_card(s, st):
    body = ui.hint(
        'Looks for problems on a schedule and sends a message when it finds a new one. The same problem is sent at'
        ' most once a day. If the whole server is down, it cannot send anything.'
    )
    if s['alerts']['on']:
        goes = []
        if 'mail' in ways(s):
            goes += recipients(s)
        if 'telegram' in ways(s):
            goes.append('Telegram')
        body += ui.facts([
            ('Goes to', ', '.join(goes) or 'Nobody yet'),
            ('Last check', core.when(st['ran']) if st.get('ran') else 'Not yet'),
            ('Last message', core.when(st['last']) if st.get('last') else 'None yet'),
        ])
    on = s['alerts']['on']
    ask = 'Turn off all alerts?' if on else ''
    return ui.card('Alerts', body, side=ui.toggle('off' if on else 'on', 'Alerts', on, ask))


def where_card(s, b):
    mine = ', '.join(owner())
    said = 'Leave the field empty to use the contact address of WHM%s.' % (
        ', ' + mine if mine else ', which is not set'
    )
    mail = ui.check('mail', 'Email', said, s['send']['mail'])
    to = ui.field(
        'to',
        'Send to',
        ', '.join(s['send']['to']),
        wide=True,
        placeholder=mine or 'name@example.com',
        autocomplete='off',
        spellcheck='false',
        maxlength=600,
    )
    if b:
        said = 'Your bot is saved, its token ends with ..%s.' % b['token'][-4:]
        telegram = ui.check('telegram', 'Telegram', said, s['send']['telegram'])
    else:
        telegram = ui.hint('Telegram: connect a bot below first.')
    return ui.card('Where to', mail + to + telegram)


def when_card(a):
    times = ui.field('from', 'From', a['from'], 'time') + ui.field('until', 'To', a['to'], 'time')
    return ui.card(
        'When',
        ui.choose('every', 'Check every', EVERY, a['every'])
        + ui.check('solved', 'Also tell me when it is solved', '', a['solved'])
        + ui.check('quiet', 'Quiet hours', 'New urgent problems still come through. The rest waits.', a['quiet'])
        + '<div class="in">%s</div>' % times,
    )


def telegram_card(b):
    fields = ui.field('token', 'Bot token', type='password', autocomplete='off', maxlength=90) + ui.field(
        'chat', 'Chat id', autocomplete='off', maxlength=40, placeholder='Found by itself'
    )
    body = ui.hint(
        '1. In Telegram, write to @BotFather, send /newbot and copy the token. 2. Open your new bot and press'
        ' Start. 3. Leave the chat id empty, then the chat you just started is used. The token is kept in a file'
        ' that only root can read, and it is not shown again.'
    ) + ui.form(
        'settings',
        '<div class="in">%s</div>' % fields + ui.acts(ui.button('bot', 'Save another bot' if b else 'Save bot')),
        tab='alerts',
    )
    if not b:
        return ui.card('Connect Telegram', body)
    question = 'Remove the token and the chat id from this server?'
    remove = ui.button('nobot', 'Remove the saved bot', plain=True, ask=question)
    body += ui.form('settings', remove, tab='alerts')
    return ui.card('Connect Telegram', body, ui.pill('good', 'Saved, ends with ..' + b['token'][-4:]))


def alerts_tab():
    s = load()
    st = sent()
    b = bot()
    top = state_card(s, st)
    if st.get('error'):
        top += ui.note('bad', 'The last message was not sent everywhere. ' + core.hide(st['error']))
    levels = ''.join(ui.choose('l-' + k, n, LEVELS, level(s, k)) for k, n in REPORTED)
    form = (
        ui.two(where_card(s, b), when_card(s['alerts']))
        + ui.card('What to report', '<div class="lv">%s</div>' % levels)
        + ui.acts(ui.button('save', 'Save', main=True), ui.button('test', 'Save and send a test'))
    )
    return ui.form('settings', top + form, tab='alerts') + telegram_card(b)


def weekly_card(s, st):
    on = s['weekly']['on']
    goes = []
    if 'mail' in ways(s):
        goes += recipients(s)
    if 'telegram' in ways(s):
        goes.append('Telegram (short form)')
    hours = [(i, '%02d:05' % i) for i in range(24)]
    fields = ui.choose('day', 'On', list(enumerate(DAYS)), s['weekly']['day']) + ui.choose(
        'hour', 'At', hours, s['weekly']['hour']
    )
    ask = 'Turn off the weekly report?' if on else ''
    card = ui.card(
        'Weekly report',
        ui.hint(
            'One message a week: the state of the server, what needs attention, what was changed, backups and disk'
            ' space.'
        )
        + ui.facts([
            ('Goes to', ', '.join(goes) or 'Nobody yet, set it on the Alerts tab'),
            ('Last report', core.when(st['at']) if st.get('at') else 'None yet'),
        ])
        + ui.acts(fields, ui.button('week', 'Save') if on else ''),
        side=ui.toggle('weekoff' if on else 'week', 'Weekly report', on, ask),
    )
    return ui.form('settings', card, tab='weekly')


def preview(show):
    if not show:
        link = ui.page_link('settings', 'Show it now', tab='weekly', show=1).replace('<a ', '<a class="btn-link" ', 1)
        said = 'Shows the report as it would be sent now. Nothing is sent.'
        return ui.hint(said) + ui.acts(link)
    r = checks.last()
    old = not r or r['at'] < time.time() - 3600
    if old and checks.refresh():
        said = 'Checking the server first. This takes a few seconds.'
        return ui.hint(said) + '<span class="job" data-run="1"></span>'
    if not r:
        return ui.hint(
            'The check of the server did not finish, so there is nothing to show. Open the Dashboard and press'
            ' Check again.'
        )
    subject, text, short = report(r)
    return ui.hint('Subject: ' + subject) + ui.code(text) + ui.more('The short form for Telegram', ui.code(short))


def weekly_tab(f):
    st = read(WEEKLY, {})
    out = weekly_card(load(), st)
    if st.get('error'):
        out += ui.note('bad', 'The last report was not sent everywhere. ' + core.hide(st['error']))
    return out + ui.card('Preview', preview(f.get('show')))


def page_menu(pages, current):
    """Links that show only the changes of one page."""
    out = []
    for page, name in [('', 'All')] + [(p, checks.NAMES[p]) for p in pages]:
        if page == current:
            out.append(ui.pill('good', name))
        else:
            link = ui.page_link('settings', name, tab='history', area=page)
            out.append(link)
    return ui.acts(*out)


def undo_cell(e, busy):
    if e.get('undone'):
        return 'Taken back' + (', ' + core.when(e['undone_at']) if e.get('undone_at') else '')
    if not e.get('undo') or e['page'] not in checks.PAGES:
        return ''
    title = core.hide(e.get('title', ''))
    button = ui.button('undo', 'Undo', ask='Take this back? ' + title, off=busy, label='Undo: ' + title)
    return ui.Html(ui.form('settings', button, tab='history', id=e['id']))


def log_card():
    lines = [core.hide(line) for line in core.peek(tasks.LOG).splitlines()[-50:]][::-1]
    if lines:
        body = ui.more('Last %s' % many(len(lines), 'line'), ui.code('\n'.join(lines)))
    else:
        body = ui.hint('The log is empty.')
    return ui.card('Log', ui.hint('What the plugin did, scheduled work too.') + body)


def history_tab(f):
    h = checks.history()[::-1]
    used = {e['page'] for e in h if isinstance(e['page'], str)}
    pages = [p for p in checks.NAMES if p in used]
    current = f.get('area') if f.get('area') in pages else ''
    j = core.job('settings')
    busy = bool(j and j.get('running'))
    rows = [
        (
            core.when(e.get('at', 0)),
            checks.NAMES.get(e['page'], str(e['page'])),
            core.hide(e.get('title', '')),
            undo_cell(e, busy),
        )
        for e in h
        if current in ('', e['page'])
    ]
    table = ui.table(
        ['When', 'Page', 'Change', ''],
        rows,
        find='Search changes' if len(rows) > 8 else '',
        empty='Nothing was changed yet.',
    )
    said = (
        'Every change that WeAreBoss made, newest first. The last 300 are kept. Undo works only while nobody'
        ' changed the setting again since.'
    )
    menu = page_menu(pages, current) if len(pages) > 1 else ''
    return ui.progress(j) + ui.card('What was changed', ui.hint(said) + menu + table) + log_card()


def page(req):
    f = req['form']
    if req['do']:
        return {'go': 'settings&tab=' + change(req['do'], f)}
    tab = f.get('tab') if f.get('tab') in TABS else 'alerts'
    if tab == 'alerts':
        body = alerts_tab()
    elif tab == 'weekly':
        body = weekly_tab(f)
    else:
        body = history_tab(f)
    out = {'tab': tab, 'html': '<div class="set">%s</div>' % body}
    if not req['post'] and f.get('done') in DONE:
        out['ok'] = DONE[f['done']]
    return out


if __name__ == '__main__':
    core.serve(
        page,
        issues=issues,
        jobs={'undo': undo_job},
        undo={'choices': undo_choices},
        more={'cron': cron, 'weekly': weekly, 'off': off},
    )
