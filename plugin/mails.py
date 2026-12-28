#!/usr/libexec/platform-python -B
"""WeAreBoss: mail. Waiting messages, who sends, DNS records for mail and blocklists.
Addresses are masked, and neither the subject nor the text of a message is ever read out."""

import os, re, json, time, glob, stat, base64, socket, sqlite3, ipaddress, subprocess
from concurrent.futures import ThreadPoolExecutor
import core, ui
from core import Problem, run, read, save, lock, hide, many, ago
from ui import Html, esc, quote

STATS = '/var/cpanel/eximstats_db.sqlite3'
MAINLOG = '/var/log/exim_mainlog'
NAMED = '/var/named/'
KEYS = '/var/cpanel/domain_keys/'
USERS = '/var/cpanel/users/'
VIEW = core.DIR + '/mails-view-'
SAID = core.DIR + '/mails-said.json'
DNS = core.DIR + '/mails-dns.json'
SLOW = core.DIR + '/mails-slow.json'
UNIT = 'weareboss-mailrun'
DAY = 86400
TABS = ('home', 'queue', 'send', 'dns', 'lists')
ID = re.compile(r'^[0-9A-Za-z]{6}-(?:[0-9A-Za-z]{11}-[0-9A-Za-z]{4}|[0-9A-Za-z]{6}-[0-9A-Za-z]{2})$')
GROUP = re.compile(r'^(?:a-[a-z][a-z0-9_-]{0,31}|bounce|server|in|w-[a-z]+)$')
HOST = re.compile(
    r'^(?=.{4,253}$)[a-z0-9_](?:[a-z0-9_-]{0,61}[a-z0-9_])?(?:\.[a-z0-9_](?:[a-z0-9_-]{0,61}[a-z0-9_])?)+$'
)
MOST = 5000


def say(text):
    save(SAID, {'at': time.time(), 'text': text})


def said():
    s = read(SAID, {})
    if not s:
        return ''
    try:
        os.unlink(SAID)
    except OSError:
        pass
    return s['text'] if s.get('at', 0) > time.time() - 120 else ''


def mask(address):
    """An address as people may see it: j***@example.com"""
    local, _at, domain = str(address).strip('<> ').rpartition('@')
    if local:
        return (local[:1] + '***@' + domain)[:120]
    return str(address)[:1] + '***' if address else ''


def owners():
    """{domain: account} for every domain on this server."""
    out = {}
    for l in core.text('/etc/userdomains').splitlines():
        d, _s, u = l.partition(':')
        if d.strip() not in ('', '*'):
            out[d.strip().lower()] = u.strip()
    return out


def exim():
    def make():
        try:
            t = run('exim', '-bP', 'spool_directory', 'primary_hostname', 'message_logs', limit=10)
        except Problem:
            t = ''

        def setting(name, default):
            m = re.search(r'(?m)^%s = (\S+)$' % name, t)
            return m.group(1) if m else default

        return {
            'spool': setting('spool_directory', '/var/spool/exim'),
            'name': setting('primary_hostname', socket.gethostname()).lower(),
            'notes': not re.search(r'(?m)^no_message_logs', t),
        }

    return core.cached('mails-exim', DAY, make)


WHY = [
    ('limit', r'exceeded the max (?:emails|defers)', 'The account has reached its sending limit'),
    ('hold', r'outgoing mail hold', 'Outgoing mail of the account is on hold'),
    ('later', r'gr[ae]y-?list', 'The other server asks to come back later (greylisting)'),
    (
        'trust',
        (
            r'\bspam|reputation|black ?list|block ?list|\bblocked\b|\brbl\b|\bptr\b|reverse'
            r' dns|\bspf\b|\bdkim\b|\bdmarc\b|unauthenticated|unsolicited|suspicious|complaint'
        ),
        'The other server does not trust mail from here',
    ),
    (
        'rate',
        r'rate.?limit|too many|throttl|temporarily deferred|try again later|421[ -]4\.7',
        'The other server only takes a few messages at a time',
    ),
    (
        'full',
        r'\b452\b|over ?quota|quota exceeded|mailbox (?:is )?full|insufficient (?:system )?storage',
        'The mailbox of the recipient is full',
    ),
    (
        'name',
        r'host lookup|lookup.{0,40}(?:defer|fail)|non-existent hosts|no ip address|unrouteable',
        'The mail server of the recipient cannot be found',
    ),
    (
        'down',
        (
            r'timed? ?out|refused|unreachable|no route|connection (?:reset|closed)|closed connection|lost'
            r' connection|\btls\b'
        ),
        'The other server does not answer',
    ),
]
REASONS = dict(
    {k: t for k, _r, t in WHY},
    frozen='Frozen: Exim has stopped trying',
    new='Not tried yet',
    other='Another reason',
    unread='Reason not read',
)


def why(text):
    return next((k for k, r, _t in WHY if re.search(r, text, re.I)), 'other')


def born(id):
    n = 0
    for c in id[:6]:
        n = n * 62 + '0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz'.index(c)
    return n


def waiting():
    """{message id: folder below input} from file names alone, so it stays quick with any number of messages."""
    base = exim()['spool'] + '/input'
    out = {}

    def names(sub):
        try:
            with os.scandir(base + '/' + sub if sub else base) as it:
                found = [e.name for e in it]
        except OSError:
            return []
        for n in found:
            if n.endswith('-H') and ID.match(n[:-2]):
                out[n[:-2]] = sub
        return found

    for n in names(''):
        if len(n) == 1:
            names(n)
    return out


def head(path, n=32768):
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except OSError:
        return b''
    with os.fdopen(fd, 'rb') as f:
        return f.read(n) if stat.S_ISREG(os.fstat(f.fileno()).st_mode) else b''


def envelope(raw):
    """Sender, recipients and login of a spool header file. Stops before the headers of the message."""
    pos = 0

    def line():
        nonlocal pos
        e = raw.find(b'\n', pos)
        if e < 0:
            raise ValueError
        l = raw[pos:e].decode('utf-8', 'replace')
        pos = e + 1
        return l

    try:
        line()
        login = line().split(' ')[0]
        sender = line().strip('<>')
        line()
        opt = {}
        l = line()
        while l.startswith('-'):
            k, _s, v = re.sub(r'^-+(\([^)]*\))?', '', l).partition(' ')
            opt[k] = v
            if k in ('aclc', 'aclm', 'acl'):
                pos += int(v.split(' ')[-1]) + 1
            l = line()
        done = set()
        while not re.match(r'^\d+$', l):
            if l != 'XX':
                done.add(l[3:].lower())
            l = line()
        to = [line().split(' ')[0] for _ in range(min(int(l), 200))]
        more = int(l) - len(to)
    except (ValueError, IndexError):
        return None
    return {'login': login, 'sender': sender, 'opt': opt, 'to': [t for t in to if t.lower() not in done], 'more': more}


def sent_by(e, own, accts):
    login = e['opt'].get('auth_id', '')
    if '@' in login or '+' in login:
        user = own.get(re.split(r'[@+%]', login)[-1].lower(), '')
    else:
        user = login or (e['login'] if 'local' in e['opt'] else '')
    if user in accts:
        return 'a-' + user
    if not e['sender']:
        return 'bounce'
    if login or 'local' in e['opt']:
        return 'server'
    return 'in'


NOT_A_REASON = re.compile(
    r'retry time not reached|^\*\*\* Frozen|^Message is frozen|^Unfrozen|no immediate delivery|error ignored'
)


def last_words(id, sub):
    """The last thing Exim noted about a message: (reason, text)"""
    notes = core.peek('%s/msglog/%s/%s' % (exim()['spool'], sub, id), 4000).splitlines()
    lines = [l[20:] for l in notes if re.match(r'^\d{4}-\d\d-\d\d ', l)]
    lines = [l for l in lines if not l.startswith('Received from ')]
    if not lines:
        return 'new' if exim().get('notes', True) else 'unread', ''
    real = [l for l in lines if not NOT_A_REASON.search(l)]
    if not real:
        return 'other', lines[-1]
    return why(real[-1]), real[-1]


def look(ids, folders, limit=2.4):
    """Reads what is known about these messages, within a time limit. Newest first."""
    own = owners()
    accts = core.accounts()
    base = exim()['spool']
    end = time.time() + limit
    out = {}
    for i in ids:
        if time.time() > end - limit / 3:
            break
        f = '%s/input/%s/%s-H' % (base, folders[i], i)
        e = envelope(head(f)) or envelope(head(f, 4000000))
        if e:
            out[i] = {
                't': born(i),
                'frozen': 'frozen' in e['opt'],
                'who': sent_by(e, own, accts),
                'from': mask(e['sender']) or 'Returned mail',
                'to': [mask(t) for t in e['to'][:3]],
                'n': len(e['to']) + e['more'],
                'why': 'unread',
                'said': '',
            }
    for i, m in out.items():
        if time.time() > end:
            break
        m['why'], m['said'] = last_words(i, folders[i])
        if m['frozen']:
            m['why'] = 'frozen'
    return out


def groups_of(m):
    return [m['who'], 'w-' + m['why']]


def snapshot(seen):
    """What the page showed. A button only touches messages that were on it, so nobody deletes more than the question
    said."""
    token = '%d%05d' % (time.time() * 1000, os.getpid() % 100000)
    save(VIEW + token + '.json', {i: groups_of(m) for i, m in seen.items()})
    for p in sorted(glob.glob(VIEW + '*.json'))[:-8]:
        try:
            os.unlink(p)
        except OSError:
            pass
    return token


def picked(token, group='', one=''):
    """The messages of a shown group (or a single one) that still wait and still belong to it."""
    shown = read(VIEW + token + '.json', None) if re.match(r'^\d{10,24}$', token) else None
    if shown is None:
        raise Problem('This list is no longer current. Look at it again.')
    if one:
        if not ID.match(one) or one not in shown:
            raise Problem('Unknown message.')
        ids = [one]
    else:
        if not GROUP.match(group) or group == 'w-unread':
            raise Problem('Unknown group.')
        ids = [i for i, groups in shown.items() if group in groups and ID.match(i)]
    folders = waiting()
    ids = [i for i in ids if i in folders]
    if ids and not one:
        now = look(ids, folders, 60)
        ids = [i for i in ids if i in now and group in groups_of(now[i])]
    if not ids:
        raise Problem('Nothing was done. These messages no longer wait, or they no longer belong to this group.')
    return ids


def drop(token, group='', one=''):
    held = lock('mails')
    ids = picked(token, group, one)
    for n in range(0, len(ids), 50):
        try:
            run('exim', '-Mrm', *ids[n : n + 50], limit=300)
        except Problem:
            pass  # it also fails when one of them is being delivered. The count below is what matters
    left = set(waiting()) & set(ids)
    gone = len(ids) - len(left)
    if gone:
        if one:
            what = 'one message'
        elif group.startswith('a-'):
            what = group_name(group)
        else:
            what = group_name(group).lower()
        core.record('mails', 'Deleted %s (%s)' % (many(gone, 'waiting message'), what))
    held.close()
    t = '%s deleted.' % many(gone, 'message')
    if left:
        t += ' %s could not be deleted, probably because Exim is sending it right now.' % many(len(left), 'message')
    if left and not gone:
        raise Problem(t)
    return t


def again(*args):
    """Exim delivers in a unit of its own. KillMode=process, so a delivery that it handed on is not cut off at the
    end."""
    if core.is_active(UNIT):
        raise Problem('The server is still working on the last attempt. Wait until it has finished.')
    run(
        'systemd-run',
        '--quiet',
        '--collect',
        '--unit=' + UNIT,
        '--description=WeAreBoss: waiting mail',
        '-p',
        'KillMode=process',
        '/usr/sbin/exim',
        *args,
    )


def group_name(g):
    names = {
        'bounce': 'Returned mail (bounces)',
        'server': 'This server itself',
        'in': 'Mail from outside for accounts here',
    }
    if g in names:
        return names[g]
    elif g.startswith('w-'):
        return REASONS.get(g[2:], g)
    else:
        return g[2:]


def query(ask, limit=3):
    c = sqlite3.connect('file:%s?mode=ro' % STATS, uri=True, timeout=1)
    end = time.time() + limit
    c.set_progress_handler(lambda: time.time() > end, 20000)
    try:
        return ask(lambda q, *a: c.execute(q, a).fetchall())
    finally:
        c.close()


REJECT = "transport_method = '**rejected**'"


def from_db(q):
    now = time.time()
    since = int(now - 3600), int(now - DAY), int(now - 7 * DAY)
    _hour, day, week = since
    out = {
        'src': 'db',
        'at': now,
        'since': q('select min(sendunixtime) from sends')[0][0] or int(now),
        'users': db_users(q, *since),
        'domains': db_domains(q, *since),
        'envelope': dict(
            q(
                "select lower(substr(email, instr(email,'@')+1)), count(*) from sends where user not in"
                " ('-remote-','') group by 1 order by 2 desc limit 5000"
            )
        ),
    }
    for user, in_day, in_week in q(
        'select s.user, count(distinct case when s.sendunixtime>=? then f.msgid end), count(distinct f.msgid) from'
        ' failures f join sends s on s.msgid=f.msgid where f.sendunixtime>=? and s.sendunixtime>=? and not f.%s group'
        ' by 1' % REJECT,
        day,
        week,
        week,
    ):
        if user in out['users']:
            out['users'][user].update(badd=in_day, badw=in_week)

    def number(sql):
        return q(sql, day)[0][0]

    out['ok'] = number('select count(*) from smtp where sendunixtime>=?')
    out['late'] = number('select count(distinct msgid) from defers where sendunixtime>=?')
    out['turned'] = number('select count(*) from failures where sendunixtime>=? and ' + REJECT)
    out['bad'] = number('select count(*) from failures where sendunixtime>=? and not ' + REJECT)
    newest = q(
        'select message from failures where sendunixtime>=? and not %s order by sendunixtime desc limit 3000' % REJECT,
        day,
    )
    out['trust'] = sum(why(message) == 'trust' for message, in newest)
    return out


def db_users(q, hour, day, week):
    rows = q(
        'select user, sum(sendunixtime>=?), sum(sendunixtime>=?), sum(sendunixtime>=?), sum(sendunixtime<?),'
        ' max(sendunixtime) from sends where user not in (\'-remote-\',\'\') group by user',
        hour,
        day,
        week,
        day,
    )
    return {
        user: {'h': h, 'd': d, 'w': w, 'old': old, 'last': last, 'badd': 0, 'badw': 0}
        for user, h, d, w, old, last in rows
    }


def db_domains(q, hour, day, week):
    out = {}
    for domain, user, n, h, d, w in q(
        "select lower(case when instr(sender,'@') then substr(sender, instr(sender,'@')+1) when domain not in"
        " ('','-system-') then domain else substr(email, instr(email,'@')+1) end), user, count(*),"
        " sum(sendunixtime>=?), sum(sendunixtime>=?), sum(sendunixtime>=?) from sends where user not in ('-remote-','')"
        " group by 1, 2 order by 3 desc limit 5000",
        hour,
        day,
        week,
    ):
        x = out.setdefault(domain, {'u': user, 'n': 0, 'h': 0, 'd': 0, 'w': 0})
        x['n'] += n
        x['h'] += h
        x['d'] += d
        x['w'] += w
    return out


def from_log():
    """The last part of the current Exim log: scripts that called sendmail, and the same numbers as from_db()."""
    now = time.time()
    homes = {home.rstrip('/'): user for user, home in passwd()}
    accts = core.accounts()
    own = owners()
    server = exim()['name']
    out = {
        'src': 'log',
        'at': now,
        'since': None,
        'users': {},
        'domains': {},
        'envelope': {},
        'scripts': {},
        'ok': 0,
        'late': 0,
        'turned': 0,
        'bad': 0,
        'trust': 0,
    }
    hours = {}
    sent = {}
    late = set()
    failed = set()
    for line in core.peek(MAINLOG, 24000000).splitlines()[1:]:
        t = log_time(line, hours)
        if not t:
            continue
        if out['since'] is None:
            out['since'] = t
        today = t >= now - DAY
        call = re.match(r'(?:\[\d+\] )?cwd=(/.+?) \d+ args: (\S+)(.*)$', line[20:])
        if call:
            folder, program, args = call.groups()
            user = home_owner(folder, homes)
            if user in accts and (program.endswith('sendmail') or ' -t' in args):
                x = out['scripts'].setdefault(folder, {'u': user, 'd': 0, 'n': 0, 'last': 0})
                x['n'] += 1
                x['d'] += today
                x['last'] = t
            continue
        f = re.sub(r'^\[\d+\] ', '', line[20:]).split(' ', 3)
        if len(f) < 3:
            continue
        id, mark = f[:2]
        if mark == '<=' and len(f) > 3:
            user = log_user(f[2], f[3], own)
            if user:
                sent[id] = user, t
                domain = f[2].rpartition('@')[2].lower()
                out['envelope'][domain] = out['envelope'].get(domain, 0) + 1
                count_sent(out, user, accts[user] if domain == server and user in accts else domain, t)
        elif mark in ('=>', '->'):
            out['ok'] += today
        elif mark == '==' and today:
            late.add(id)
        elif mark == '**':
            out['bad'] += today
            out['trust'] += today and why(line) == 'trust'
            if id in sent and id not in failed:
                failed.add(id)
                user, t = sent[id]
                out['users'][user]['badd'] += t >= now - DAY
                out['users'][user]['badw'] += t >= now - 7 * DAY
        elif ' rejected ' in line:
            out['turned'] += today
    out['late'] = len(late)
    out['since'] = out['since'] or now
    return out


def log_time(line, hours):
    """The time of a log line or None. hours remembers each full hour, because mktime is slow."""
    hour = line[:13]
    try:
        if hour not in hours:
            hours[hour] = time.mktime(time.strptime(hour, '%Y-%m-%d %H'))
        return hours[hour] + int(line[14:16]) * 60 + int(line[17:19])
    except ValueError:
        return None


def home_owner(folder, homes):
    while folder and folder not in homes:
        folder = folder.rpartition('/')[0]
    return homes.get(folder)


def log_user(sender, rest, own):
    """Who handed over the message of a '<=' line, '' for mail from outside."""
    # the subject and a quoted sender are free text of a stranger
    facts = '' if sender[:1] == '"' else re.split(r' S=\d| id=| T="', ' ' + rest)[0]
    m = re.search(r' A=[^\s:]+:(\S+)', facts) or re.search(r' U=(\S+) P=local', facts)
    user = m.group(1) if m else ''
    return own.get(user.split('@')[-1].lower(), user) if '@' in user else user


def count_sent(out, user, domain, t):
    now = out['at']
    periods = {'h': t >= now - 3600, 'd': t >= now - DAY, 'w': t >= now - 7 * DAY}
    x = out['users'].setdefault(user, {'h': 0, 'd': 0, 'w': 0, 'old': 0, 'last': 0, 'badd': 0, 'badw': 0})
    x['old'] += not periods['d']
    x['last'] = t
    y = out['domains'].setdefault(domain, {'u': user, 'n': 0, 'h': 0, 'd': 0, 'w': 0})
    y['n'] += 1
    for k, within in periods.items():
        x[k] += within
        y[k] += within


def passwd():
    import pwd

    return [(p.pw_name, p.pw_dir) for p in pwd.getpwall() if p.pw_dir.count('/') > 1]


def db_stats():
    """The numbers of cPanel, or None. A database that was too slow is left alone for half an hour."""
    if not os.path.exists(STATS) or read(SLOW, {}).get('at', 0) >= time.time() - 1800:
        return None
    try:
        return query(from_db)
    except sqlite3.OperationalError:
        save(SLOW, {'at': time.time()})
    except (sqlite3.Error, TypeError):
        pass
    return None


def stats():
    def make():
        log = from_log()
        s = db_stats()
        if not s or (not s['users'] and log['users']):
            s = dict(log, slow=os.path.exists(STATS) and not s)
        busiest = sorted(log['scripts'].items(), key=lambda x: (-x[1]['d'], -x[1]['n']))
        s['scripts'] = dict(busiest[:200])
        s['logsince'] = log['since']
        return s

    return core.cached('mails-sent', 120, make)


def no_db(s):
    return (
        'the statistics of cPanel could not be read'
        if s.get('slow')
        else 'cPanel keeps no mail statistics on this server'
    )


def usual(s, u):
    """Average messages a day before the last 24 hours, or None when less than three days are known."""
    days = (s['at'] - DAY - s['since']) / DAY
    return s['users'][u]['old'] / days if days >= 3 else None


def average(n):
    if n >= 0.5:
        return '%d a day' % round(n)
    elif n:
        return 'less than 1 a day'
    else:
        return 'nothing'


def rising(s, u, least=50):
    n = s['users'][u]['d']
    av = usual(s, u)
    return av is not None and n >= least and n >= 5 * max(av, 1)


def signs(s, accts):
    out = []
    for u, x in s['users'].items():
        if u not in accts:
            continue
        if rising(s, u):
            out.append('%s sent %d messages in 24 hours. Usual is %s.' % (u, x['d'], average(usual(s, u))))
        if x['d'] >= 20 and x['badd'] * 2 > x['d']:
            out.append('%s: %d of %d messages in 24 hours could not be delivered.' % (u, x['badd'], x['d']))
    if s['trust']:
        out.append('Other servers refused %s in 24 hours because they do not trust them.' % many(s['trust'], 'message'))
    return out


FLOW = {
    'hold': ('OUTGOING_MAIL_HOLD', 'hold_outgoing_email', 'release_outgoing_email'),
    'stop': ('OUTGOING_MAIL_SUSPENDED', 'suspend_outgoing_email', 'unsuspend_outgoing_email'),
}


def account(u, accts=None):
    if u not in (core.accounts() if accts is None else accts):
        raise Problem('Unknown account.')
    c = dict(l.split('=', 1) for l in core.text(USERS + u).splitlines() if '=' in l and l[0] != '#')
    return {
        'hold': bool(c.get('OUTGOING_MAIL_HOLD')),
        'stop': bool(c.get('OUTGOING_MAIL_SUSPENDED')),
        'off': c.get('SUSPENDED') == '1',
        'limit': c.get('MAX_EMAIL_PER_HOUR') or 'default',
        'own': any(k.startswith('MAX_EMAIL_PER_HOUR-') for k in c),
    }


def server_limit():
    v = core.text('/var/cpanel/maxemailsperhour').strip()
    return int(v) if v.isdigit() else 0


def limit_text(v):
    n = server_limit()
    if v in ('default', '0'):
        return 'The limit of the server: %s' % ('%d an hour for each domain' % n if n else 'none')
    elif v == 'unlimited':
        return 'No limit'
    else:
        return '%s an hour for each domain' % v


def flow(u, what, on, note=True):
    held = lock('mails')
    a = account(u)
    _key, turn_on, turn_off = FLOW[what]
    if a['off']:
        raise Problem(
            'This account is suspended, so its mail is stopped anyway. It comes back when the account is unsuspended.'
        )
    if a[what] == on:
        raise Problem('This is already so. Nothing was changed.')
    try:
        core.api(turn_on if on else turn_off, 'user=' + u)
    except Problem:
        if account(u)[what] != on:
            raise
    if account(u)[what] != on:
        raise Problem('WHM took the change, but the account still has its earlier state.')
    t = {
        ('hold', True): 'Outgoing mail of %s is on hold',
        ('hold', False): 'Outgoing mail of %s is no longer on hold',
        ('stop', True): 'Outgoing mail of %s is stopped',
        ('stop', False): '%s can send mail again',
    }[what, on] % u
    if note:
        core.record('mails', t, 'flow', {'user': u, 'what': what, 'now': on})
    held.close()
    return t + '.'


def unflow(a):
    if account(a['user'])[a['what']] != a['now']:
        raise Problem('This was changed again since, so nothing was undone.')
    return flow(a['user'], a['what'], not a['now'], note=False)


def set_limit(u, v, note=True):
    v = str(v).strip()
    # an undo may bring back a value that WHM allows and the form does not
    allowed = r'^[1-9]\d{0,4}$' if note else r'^\d{1,9}$'
    if v not in ('default', 'unlimited') and not re.match(allowed, v):
        raise Problem('The limit has to be a whole number between 1 and 99999.')
    held = lock('mails')
    old = account(u)['limit']
    if old == v:
        raise Problem('This limit is already set.')
    try:
        core.api('modifyacct', 'user=' + u, 'MAX_EMAIL_PER_HOUR=' + v)
        if account(u)['limit'] != v:
            raise Problem('WHM took the limit, but the account does not have it.')
    except Problem:
        if account(u)['limit'] != old:
            core.api('modifyacct', 'user=' + u, 'MAX_EMAIL_PER_HOUR=' + old)
        raise
    words = limit_text(v)
    t = 'Sending limit of %s: %s' % (u, words[0].lower() + words[1:])
    if note:
        core.record('mails', t, 'limit', {'user': u, 'old': old, 'now': v})
    held.close()
    return t + '.'


def unlimit(a):
    if account(a['user'])['limit'] != a['now']:
        raise Problem('The limit was changed again since, so nothing was undone.')
    return set_limit(a['user'], a['old'], note=False)


NO_ANSWER = ('', [])


def dig(asks, at='', limit=6, rec=False):
    """{(name, type): (status, [answers])}. A question without any answer is left out."""
    cmd = ['dig']
    if at:
        cmd.append('@' + at)
        if not rec:
            cmd.append('+norec')
    cmd += ['+time=1', '+tries=2', '+noall', '+comments', '+question', '+answer']
    for name, kind in asks:
        cmd += [name, kind]
    try:
        out = subprocess.run(
            cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=limit
        ).stdout
    except subprocess.TimeoutExpired as e:
        out = e.output or b''
    except FileNotFoundError:
        raise Problem('The program dig is missing on this server. It comes with the package bind-utils.')
    return dig_answers(out.decode('utf-8', 'replace'))


def dig_answers(text):
    out = {}
    status = ''
    key = None
    question = False
    for l in text.splitlines():
        m = re.search(r'opcode: \w+, status: (\w+)', l)
        if m:
            status = m.group(1)
            key = None
        elif l.startswith(';; QUESTION'):
            question = True
        elif question and l.startswith(';'):
            f = l[1:].split()
            key = (f[0].lower().rstrip('.'), f[2])
            out[key] = (status, [])
            question = False
        elif key and l and l[0] != ';':
            f = l.split(None, 4)
            if len(f) == 5 and f[3] == key[1]:
                out[key][1].append(f[4])
    return out


def txt(data):
    """The text of a TXT record as dig prints it: quoted parts, with \\DDD for special bytes."""

    def unescape(m):
        c = m.group(1)
        return chr(int(c)) if len(c) == 3 and int(c) < 256 else c

    return re.sub(r'\\(\d{3}|.)', unescape, ''.join(re.findall(r'"((?:[^"\\]|\\.)*)"', data)))


PUBLIC = '1.1.1.1'


def asks_itself():
    """True when this server is its own resolver. It then answers from its own zone files, also for domains whose DNS
    is elsewhere."""
    own = own_ips()
    servers = re.findall(r'(?m)^\s*nameserver\s+([0-9a-fA-F.:]+)', core.text('/etc/resolv.conf'))
    # 127.0.0.53 is systemd-resolved, which passes questions on
    return any(s in own or s == '::1' or (s.startswith('127.') and s != '127.0.0.53') for s in servers)


def known(r):
    return r[0] in ('NOERROR', 'NXDOMAIN')


class Names:
    """Remembers answers, so that a record that a hundred domains share is asked for once."""

    def __init__(self, seconds):
        self.seen = {}
        self.end = time.time() + seconds
        self.way = {'at': PUBLIC, 'rec': True} if asks_itself() else {}

    def get(self, *asks):
        asks = [(n.lower().rstrip('.'), t) for n, t in asks]
        new = [a for a in asks if a not in self.seen and HOST.match(a[0])]
        left = self.end - time.time()
        if new and left > 0.2:
            self.seen.update(dig(new, limit=min(8, left), **self.way))
        return [self.seen.get(a, ('', [])) for a in asks]

    def ips(self, name):
        a, b = self.get((name, 'A'), (name, 'AAAA'))
        return a[1] + b[1]

    def told(self, name):
        """False when the addresses could not be asked, which is not the same as none."""
        return bool(self.ips(name)) or all(known(r) for r in self.get((name, 'A'), (name, 'AAAA')))


def rev(ip):
    p = ipaddress.ip_address(ip).reverse_pointer
    return p.rsplit('.', 2)[0]


def own_ips():
    ips = set(re.findall(r'inet6? ([0-9a-f.:]+)/', run('ip', '-o', 'addr', 'show', 'scope', 'global')))
    return ips | set(nat().values())


def nat():
    pairs = [l.split() for l in core.text('/var/cpanel/cpnat').splitlines()]
    return {p[0]: p[1] for p in pairs if len(p) == 2}


def table_of(path):
    out = {}
    for l in core.text(path).splitlines():
        if l.strip() and l[0] != '#':
            k, _s, v = l.partition(':')
            out[k.strip().lower()] = v.split(';')[0].strip()
    return out


def senders():
    """(address for a domain without its own, {domain: address}). Public addresses, IPv4 as far as this server decides
    it."""

    def valid(ip):
        return re.match(r'^[0-9a-f.:]+$', ip)

    public = nat()
    per = {d: public.get(ip, ip) for d, ip in table_of('/etc/mailips').items()}
    main = core.text('/var/cpanel/mainip').strip()
    main = next((ip for ip in (per.pop('*', ''), public.get(main, main)) if valid(ip)), '')
    return main, {d: ip for d, ip in per.items() if valid(ip)}


def smart():
    return bool(re.search(r'(?m)^smarthost_routelist=\S', core.text('/etc/exim.conf.localopts')))


def cached_answer(name, make, fresh, failed):
    """Kept for six hours, but only for ten minutes when nobody answered."""
    v = core.cached(name, 6 * 3600, make, fresh)
    if not fresh and failed(v) and v['at'] < time.time() - 600:
        return core.cached(name, 6 * 3600, make, True)
    return v


def identity(fresh=False, seconds=2.5):
    """Reverse name and HELO name of the main sending address, and whether they fit."""

    def make():
        names = Names(seconds)
        ip = senders()[0]
        helo = table_of('/etc/mailhelo').get('*') or exim()['name']
        out = {'ip': ip, 'helo': helo, 'ptr': [], 'state': 'unknown', 'at': time.time()}
        if not ip:
            return out
        answer = names.get((ipaddress.ip_address(ip).reverse_pointer, 'PTR'))[0]
        if not known(answer):
            return out
        ptr = out['ptr'] = [x.rstrip('.').lower() for x in answer[1]][:5]
        if not ptr:
            out['state'] = 'none'
        elif any(ip in names.ips(x) for x in ptr):
            out['state'] = 'good' if helo in ptr else 'other'
        elif all(names.told(x) for x in ptr):
            out['state'] = 'loose'
        return out

    return cached_answer('mails-address', make, fresh, lambda v: v['state'] == 'unknown')


FIT = {
    'none': (
        'bad',
        'No reverse name',
        (
            'This address has no reverse name (PTR record). Gmail, Outlook and others often refuse mail from such an'
            ' address. Only the company that gave you the address can set it: ask your hoster to set it to %s.'
        ),
    ),
    'loose': (
        'bad',
        'Does not point back',
        (
            'The reverse name does not lead back to this address, so other servers do not believe it. Add an A record'
            ' for it, or ask your hoster to set the reverse name to %s.'
        ),
    ),
    'other': (
        'warn',
        'Different name',
        (
            'The reverse name works, but this server introduces itself (HELO) with another one. Most servers accept'
            ' that. Best is the same name in both places: ask your hoster to set the reverse name to %s.'
        ),
    ),
    'good': ('good', 'Fits', ''),
    'unknown': ('grey', 'Could not be read', 'The DNS servers did not answer. Try again later.'),
}

LISTS = [
    ('spamhaus', 'Spamhaus', 'zen.spamhaus.org', 'https://check.spamhaus.org/', True, 'Used by most mail servers.'),
    (
        'spamcop',
        'SpamCop',
        'bl.spamcop.net',
        'https://www.spamcop.net/bl.shtml',
        True,
        'Ends by itself a day after the last report.',
    ),
    (
        'mailspike',
        'Mailspike',
        'bl.mailspike.net',
        'https://mailspike.org/iplookup.html',
        False,
        'Used by many smaller mail servers.',
    ),
    ('psbl', 'PSBL', 'psbl.surriel.com', 'https://psbl.org/', False, 'Anyone can ask for removal on its page.'),
    (
        'dronebl',
        'DroneBL',
        'dnsbl.dronebl.org',
        'https://dronebl.org/lookup',
        False,
        'Lists open proxies and hijacked machines. Few mail servers use it.',
    ),
    (
        'blocklistde',
        'blocklist.de',
        'bl.blocklist.de',
        'https://www.blocklist.de/en/delist.html',
        False,
        'Lists addresses that attacked other servers.',
    ),
]
SPAMHAUS = [
    ({'2'}, 'known for spam (SBL)'),
    ({'3'}, 'sends spam lately (CSS)'),
    ({'4', '5', '6', '7'}, 'hacked or infected (XBL)'),
    ({'9'}, 'taken over by criminals (DROP)'),
    ({'10', '11'}, 'marked as an address that should not send mail itself (PBL)'),
]


def real_codes(answer):
    """The answers that say something about an address. 127.255.255.x is an error code of the list."""
    return [x for x in answer[1] if re.match(r'^127\.(?!255\.255\.)', x)]


def ask_list(zone, asks, end):
    """(answers, True if the list works). A list that refuses a public resolver is asked at its own name servers.
    The first question is the test entry that every list has."""

    def left():
        return max(0.3, end - time.time())

    def works(found):
        return bool(real_codes(found.get(asks[0], NO_ANSWER)))

    found = dig(asks, limit=left())
    if works(found) or time.time() >= end:
        return found, works(found)
    for ns in dig([(zone, 'NS')], limit=left()).get((zone, 'NS'), NO_ANSWER)[1][:2]:
        ns = ns.rstrip('.')
        if HOST.match(ns.lower()) and time.time() <= end:
            found = dig(asks, at=ns, limit=left())
            if works(found):
                return found, True
    return found, False


def on_list(zone, ips, end):
    """{ip: [state, detail]}"""
    names = {ip: rev(ip) + '.' + zone for ip in ips}
    asks = [('2.0.0.127.' + zone, 'A')]
    for name in names.values():
        asks += [(name, 'A'), (name, 'TXT')]
    found, works = ask_list(zone, asks, end)
    out = {}
    for ip, name in names.items():
        answer = found.get((name, 'A'), NO_ANSWER)
        codes = real_codes(answer)
        if not works or not known(answer) or (answer[1] and not codes):
            out[ip] = ['unknown', '']
            continue
        if zone.startswith('zen.') and codes:
            last = {x.rsplit('.', 1)[1] for x in codes}
            detail = ', '.join(words for numbers, words in SPAMHAUS if last & numbers)
        else:
            detail = hide(' '.join(txt(x) for x in found.get((name, 'TXT'), NO_ANSWER)[1]))[:200]
        out[ip] = ['listed' if codes else 'clean', detail]
    return out


def lists(fresh=False, seconds=2.5):
    def make():
        main, per = senders()
        ips = sorted(set(per.values()))
        if main:
            ips = [main] + [ip for ip in ips if ip != main]
        use = ips[:8]
        end = time.time() + seconds
        found = {}
        if use:
            with ThreadPoolExecutor(6) as pool:
                answers = pool.map(lambda l: on_list(l[2], use, end), LISTS)
                found = {l[0]: answer for l, answer in zip(LISTS, answers)}
        return {'at': time.time(), 'ips': use, 'more': len(ips) - len(use), 'found': found}

    def silent(v):
        return all(state == 'unknown' for f in v['found'].values() for state, _detail in f.values())

    return cached_answer('mails-lists', make, fresh, silent)


def listed(v, important=False):
    """[(list, address, detail)]"""
    return [
        (l, ip, detail)
        for l in LISTS
        for ip, (state, detail) in v['found'].get(l[0], {}).items()
        if state == 'listed' and (l[4] or not important)
    ]


def in_network(ip, network):
    try:
        net = ipaddress.ip_network(network, strict=False)
    except ValueError:
        return False
    return net.version == ip.version and ip in net


def spf_hosts(hosts, size, ip, names):
    """True when the address is one of these hosts, or in their network of this size."""
    for host in hosts:
        for a in names.ips(host):
            if in_network(ip, a + '/' + size if size and ':' not in a else a):
                return True
    return False


def spf_term(kind, value, size, d, ip, names, depth):
    """(DNS lookups, True when the address fits, True when it cannot be judged here) for one part of a record"""
    if kind == 'all':
        return 0, True, False
    if kind in ('ip4', 'ip6'):
        return 0, in_network(ip, value), False
    if kind == 'a':
        fits = spf_hosts([value or d], size, ip, names)
        return 1, fits, not fits and not names.told(value or d)
    if kind == 'mx':
        answer = names.get((value or d, 'MX'))[0]
        hosts = [x.split()[-1] for x in answer[1][:10]]
        fits = spf_hosts(hosts, size, ip, names)
        read_all = known(answer) and (fits or all(names.told(x) for x in hosts if x != '.'))
        return 1, fits, not fits and not read_all
    if kind == 'include':
        lookups, hit, vague = spf_other(value, ip, names, depth)
        return 1 + lookups, hit == '+', vague
    if kind in ('ptr', 'exists'):
        return 1, False, True
    return 0, False, False


def spf_other(d, ip, names, depth):
    """spf_walk() for the record of another domain that a record refers to"""
    have = spf_of(names.get((d, 'TXT'))[0])
    if len(have) != 1 or depth >= 8:
        return 0, None, True
    return spf_walk(d, have[0], ip, names, depth + 1)


def spf_walk(d, text, ip, names, depth=0):
    """(DNS lookups that the record needs, qualifier that this address gets or None, True when a part cannot be judged
    here)"""
    lookups = 0
    hit = None
    vague = False
    onward = ''
    ip = ipaddress.ip_address(str(ip))
    for term in text.lower().split()[1:]:
        sign = '+'
        if term[0] in '+-~?':
            sign, term = term[0], term[1:]
        kind, value = re.match(r'^([a-z0-9_.-]*)[:=]?(.*)$', term).groups()
        size = ''
        if kind in ('a', 'mx'):
            value, _s, size = value.partition('/')
        if '%' in value:
            lookups += kind in ('include', 'a', 'mx', 'exists', 'redirect')
            vague = True
            continue
        if kind == 'redirect':
            onward = value
        n, fits, unclear = spf_term(kind, value, size.split('/')[0], d, ip, names, depth)
        lookups += n
        vague |= unclear
        if fits and hit is None:
            hit = sign
        if lookups > 60:
            break
    if onward and hit is None:
        n, hit, unclear = spf_other(onward, ip, names, depth)
        lookups += 1 + n
        vague |= unclear
    return lookups, hit, vague


def spf_of(answer):
    return [t for t in map(txt, answer[1]) if re.match(r'(?i)^v=spf1(\s|$)', t)]


def spf_want(have, ip):
    """The record that names this server and keeps the rest. '' when that cannot be done safely.
    Sorted, because name servers give several records in a changing order."""
    add = 'ip%d:%s' % (ipaddress.ip_address(ip).version, ip)
    if not have:
        return 'v=spf1 a mx %s ~all' % add
    parts = list(dict.fromkeys(p for t in sorted(have) for p in t.split()[1:]))
    ends = [p for p in parts if re.match(r'(?i)^[-+~?]?all$', p)]
    onward = [p for p in parts if p.lower().startswith('redirect=')]
    if onward and (len(have) > 1 or ends):
        return ''
    body = [p for p in parts if p not in ends + onward]
    if add not in [p.lstrip('+').lower() for p in body]:
        body.append(add)
    if onward:
        last = onward
    elif ends and all(e == '-all' for e in ends):
        last = ['-all']
    elif len(have) == 1 and ends == ['?all']:
        last = ['?all']
    else:
        last = ['~all']
    return ' '.join(['v=spf1'] + body + last)


def dkim_want(d):
    k = re.sub(r'-----[^-]+-----|\s', '', core.text(KEYS + 'public/' + d))
    return 'v=DKIM1; k=rsa; p=%s;' % k if re.match(r'^[A-Za-z0-9+/=]{100,}$', k) else ''


def dkim_key(t):
    return re.sub(r'\s', '', (re.search(r'(?:^|;)\s*p\s*=([^;]*)', t) or [0, ''])[1])


def tag(t, k):
    return (re.search(r'(?i)(?:^|;)\s*%s\s*=\s*([^;]*)' % k, t) or [0, ''])[1].strip()


def with_parents(d):
    """The domain and the domains above it, without the last part: a.b.com, b.com"""
    p = d.split('.')
    return ['.'.join(p[i:]) for i in range(len(p) - 1)]


def zone_of(d):
    return next((z for z in with_parents(d) if os.path.exists(NAMED + z + '.db')), '')


NOBODY, GONE = 'Nobody may send', 'Withdrawn'
HANDED = (
    ' This server hands its mail to another one (smarthost), and that one has to be named in the record. Its company'
    ' tells you how.'
)


def rec(kind, pill, words, have=(), want=''):
    return {'s': kind, 'p': pill, 'w': words, 'have': [h[:3000] for h in have], 'want': want}


LOST = rec('grey', 'Not read', 'The DNS servers did not answer.')


def place(seconds):
    return {
        'names': Names(seconds),
        'own': own_ips(),
        'ips': senders(),
        'local': set(core.text('/etc/localdomains').lower().split()),
        'smart': smart(),
    }


def served_here(z, ns, soa, x):
    """True when the internet asks this server (or its DNS cluster, which has the same serial) for the zone."""
    if not z:
        return False
    if any(ip in x['own'] for n in ns[:4] for ip in x['names'].ips(n)):
        return True
    ours = re.search(r'SOA\s+(\S+)\s+\S+\s*\(?\s*(\d+)', core.text(NAMED + z + '.db'))
    public = soa[0].split() if soa else []
    if not ours or len(public) < 3:
        return False
    name, serial = ours.groups()
    return public[0].rstrip('.').lower() == name.rstrip('.').lower() and public[2] == serial


def address_for(d, x):
    main, per = x['ips']
    return per.get(d) or main


def judge_spf(d, answer, x):
    ip = address_for(d, x)
    names = x['names']
    have = spf_of(answer)
    if not known(answer) or not ip:
        return LOST
    if not have:
        return rec(
            'bad',
            'Missing',
            'There is no SPF record, so nobody can tell that this server may send for the domain.'
            + (HANDED if x['smart'] else ''),
            [],
            '' if x['smart'] else spf_want([], ip),
        )
    want = spf_want(have, ip)
    lookups, hit, vague = spf_walk(d, have[0], ip, names)
    if want and (spf_walk(d, want, ip, names)[0] > 10 or len(want) > 1000):
        want = ''
    if len(have) > 1:
        return rec(
            'bad',
            '%d records' % len(have),
            'There are %d SPF records. Only one is allowed, so other servers ignore them all. Replace them with one.'
            % len(have),
            have,
            want,
        )
    if lookups > 10:
        return rec(
            'bad',
            'Too long',
            'The record needs %d DNS lookups and 10 is the limit, so other servers treat it as broken. Remove an'
            ' "include:" of a service that you no longer use.' % lookups,
            have,
        )
    terms = have[0].lower().split()
    if 'all' in terms or '+all' in terms:
        return rec(
            'warn', 'Allows all', 'The record allows every server in the world to send for this domain.', have, want
        )
    if terms == ['v=spf1', '-all']:
        return rec(
            'bad',
            NOBODY,
            'The record says that no server at all may send for this domain. That is right for a domain without'
            ' mail. Other servers refuse what is sent anyway.',
            have,
            want,
        )
    if hit == '+':
        return rec(
            'good',
            'Right',
            'This server may send for the domain. The record needs %d of 10 allowed DNS lookups.' % lookups,
            have,
        )
    if vague:
        return rec('grey', 'Unclear', 'A part of the record could not be judged from here.', have)
    if x['smart']:
        return rec('grey', 'Unclear', 'The record does not name this server.' + HANDED, have)
    return rec(
        'bad',
        'Not this server',
        'The record does not name this server (%s), so its mail looks forged.' % ip,
        have,
        want,
    )


def judge_dkim(d, answer):
    have = [t for t in map(txt, answer[1]) if re.search(r'(^|;)\s*p\s*=', t)]
    want = dkim_want(d)
    checked = KEYS + 'validity_cache'
    if not known(answer):
        return LOST
    if not have:
        return rec(
            'bad',
            'Missing',
            (
                'The DKIM record is missing, so mail leaves without a signature.'
                if want
                else 'This server has no DKIM key for the domain yet, so mail leaves without a signature.'
            ),
            [],
            want,
        )
    if len(have) > 1:
        return rec(
            'bad',
            '%d records' % len(have),
            'There are %d DKIM records with the same name. Only one is allowed.' % len(have),
            have,
            want,
        )
    if not want:
        return rec(
            'warn', 'No key here', 'There is a DKIM record, but this server has no key for it and cannot sign.', have
        )
    if not dkim_key(have[0]):
        return rec(
            'bad',
            GONE,
            'The record says that there is no valid key. That is right for a domain without mail. Signed mail of this'
            ' server is not accepted.',
            have,
            want,
        )
    if dkim_key(have[0]) != dkim_key(want):
        return rec(
            'bad',
            'Other key',
            'The record belongs to another key, so the signature of this server does not fit.',
            have,
            want,
        )
    if os.path.isdir(checked) and not os.path.exists(checked + '/' + d):
        return rec(
            'good',
            'Right',
            'The record is right. cPanel has not noticed it yet, signing starts after its next nightly check.',
            have,
        )
    return rec('good', 'Right', 'Mail is signed and the record fits.', have)


POLICY = {
    'none': ('Watch only', 'Forged mail is still delivered. You only watch.'),
    'quarantine': ('To spam', 'Forged mail goes to the spam folder.'),
    'reject': ('Refuse', 'Forged mail is refused.'),
}


def dmarc_of(answer):
    return [t for t in map(txt, answer[1]) if re.match(r'(?i)^v=dmarc1', t)]


def judge_dmarc(answer, above):
    """above: [(parent domain, answer)], the nearest first"""
    have = dmarc_of(answer)
    parent, inherited = next(((c, dmarc_of(a)) for c, a in above if dmarc_of(a)), ('', []))
    if not known(answer) or (not have and not inherited and not all(known(a) for _c, a in above)):
        return LOST
    if len(have) > 1:
        return rec(
            'bad',
            '%d records' % len(have),
            'There are %d DMARC records. Only one is allowed, so other servers ignore them all.' % len(have),
            have,
        )
    if have:
        policy = tag(have[0], 'p').lower()
    elif inherited:
        policy = (tag(inherited[0], 'sp') or tag(inherited[0], 'p')).lower()
    else:
        return rec(
            'warn',
            'Missing',
            'Nothing tells other servers what to do with forged mail of this domain. Gmail and Yahoo ask for this'
            ' record from everyone who sends a lot.',
        )
    if policy not in POLICY:
        return rec(
            'bad', 'Broken', 'The record has no valid policy (p=none, p=quarantine or p=reject).', have or inherited
        )
    pill, words = POLICY[policy]
    return rec('good', pill, words if have else 'Taken from %s. %s' % (parent, words), have or inherited)


def mx_hosts(records):
    """The mail servers, the preferred one first."""
    pairs = [r.split() for r in records]
    pairs = sorted((f for f in pairs if len(f) == 2 and f[0].isdigit()), key=lambda f: int(f[0]))
    return [host.rstrip('.').lower() for _priority, host in pairs]


def judge_mx(d, answer, x):
    records = answer[1]
    hosts = mx_hosts(records)
    if not known(answer):
        return LOST
    if hosts == ['']:
        return rec('grey', 'Takes no mail', 'The domain says that it takes no mail.', records)
    if not hosts:
        return rec(
            'grey', 'No MX record', 'No mail server is named. Other servers then try the address of the website.'
        )
    host = hosts[0]
    ips = x['names'].ips(host)
    if any(ip in x['own'] for ip in ips):
        return rec('good', 'This server', 'Incoming mail goes to %s, which is this server.' % host, records)
    if not x['names'].told(host):
        return LOST
    if not ips:
        return rec('bad', 'Leads nowhere', '%s has no address, so mail to this domain cannot arrive.' % host, records)
    if d in x['local']:
        return rec(
            'warn',
            'Elsewhere',
            'Incoming mail goes to %s, which is not an address of this server. Mail that is sent on this server to'
            ' the domain still stays here. If the mailboxes are at the other place, set Email Routing in cPanel to'
            ' "Remote Mail Exchanger".' % host,
            records,
        )
    return rec('good', 'Elsewhere', 'Incoming mail goes to %s, not to this server.' % host, records)


def judge(d, x):
    """All that is known about a domain: {'spf','dkim','dmarc','mx': rec(), 'here': bool, 'ns': [], 'zone'}"""
    names = x['names']
    zone = zone_of(d)
    domains = with_parents(d)
    top = zone
    if not zone:
        answers = names.get(*[(c, 'NS') for c in domains])
        top = next((c for c, a in zip(domains, answers) if a[1] or not known(a)), d)
    spf, dkim, dmarc, mx, ns, soa, *above = names.get(
        (d, 'TXT'),
        ('default._domainkey.' + d, 'TXT'),
        ('_dmarc.' + d, 'TXT'),
        (d, 'MX'),
        (top, 'NS'),
        (top, 'SOA'),
        *[('_dmarc.' + c, 'TXT') for c in domains[1:]],
    )
    return {
        'zone': zone,
        'ns': sorted(i.rstrip('.').lower() for i in ns[1])[:6],
        'here': served_here(zone, ns[1], soa[1], x),
        'spf': judge_spf(d, spf, x),
        'dkim': judge_dkim(d, dkim),
        'dmarc': judge_dmarc(dmarc, list(zip(domains[1:], above))),
        'mx': judge_mx(d, mx, x),
    }


def mail_domains(s):
    """{domain: {'user','n': messages it sent}}. Subdomains only when they send. The name of the server itself sends
    its own mail."""

    def sent(d):
        return max(s['domains'].get(d, {}).get('n', 0), s['envelope'].get(d, 0))

    out = {}
    for i in core.sites():
        d = i['domain'].lower()
        n = sent(d)
        if HOST.match(d) and (i['kind'] != 'sub' or n):
            out[d] = {'user': i['user'], 'n': n}
    name = exim()['name']
    if HOST.match(name):
        out.setdefault(name, {'user': 'root', 'n': sent(name)})
    return out


SHORT = ('spf', 'dkim', 'dmarc', 'mx')


def check(domains, seconds, full=False):
    """Checks the domains and keeps the short result. A domain that was not reached in time keeps its earlier one."""
    x = place(seconds)
    end = x['names'].end

    def one(d):
        if time.time() > end - 0.3:
            return None
        j = judge(d, x)
        if all(j[k]['p'] == 'Not read' for k in SHORT):
            return None
        row = {k: {'s': j[k]['s'], 'p': j[k]['p']} for k in SHORT}
        return dict(row, here=j['here'], at=int(time.time()))

    with ThreadPoolExecutor(6) as pool:
        got = {d: row for d, row in zip(domains, pool.map(one, domains)) if row}
    held = lock('mails-dns')
    c = read(DNS, {})
    rows = c.get('rows', {})
    for d, row in got.items():
        rows[d] = dict(row, fixed=rows.get(d, {}).get('fixed', {}))
    if full:
        rows = {d: row for d, row in rows.items() if d in domains}
    now = int(time.time())
    save(DNS, {'at': now, 'full': now if full else c.get('full', 0), 'rows': rows})
    held.close()
    return len(got)


def check_all():
    domains = sorted(mail_domains(stats()))
    n = check(domains, 900, full=True)
    silent = len(domains) - n
    return '%s checked%s.' % (many(n, 'domain'), ', %d did not answer' % silent if silent else '')


def fix_all():
    """Adds or corrects SPF and DKIM of every domain whose DNS is on this server. Records that say on purpose that a
    domain sends no mail stay."""
    x = place(900)
    done, left = [], []
    for d in sorted(mail_domains(stats())):
        j = judge(d, x)
        for kind in ('spf', 'dkim') if j['here'] else ():
            r = j[kind]
            if r['s'] != 'bad' or r['p'] in (NOBODY, GONE) or kind == 'spf' and not r['want']:
                continue
            try:
                fix(d, kind, r['want'])
                done.append(d)
            except Problem as e:
                left.append('%s of %s: %s' % (KIND[kind][0], d, e))
    said = '%s added or corrected.' % many(len(done), 'record')
    return said + (' Not done: ' + ' '.join(left[:3]) if left else '')


KIND = {
    'spf': ('SPF', '', r'(?i)^v=spf1(\s|$)'),
    'dkim': ('DKIM', 'default._domainkey.', r''),
    'dmarc': ('DMARC', '_dmarc.', r'(?i)^v=dmarc1'),
}


def full_name(n, z):
    if n.endswith('.'):
        return n[:-1]
    if n in ('@', ''):
        return z
    return n if n == z or n.endswith('.' + z) else n + '.' + z


def zone_read(z):
    """(serial, records). Values are quoted for whmapi1, which reads + and % as in a web address."""

    def decode(t):
        return base64.b64decode(t).decode('utf-8', 'replace')

    records = []
    serial = ''
    for l in core.api('parse_dns_zone', 'zone=' + quote(z)).get('payload') or []:
        if l.get('type') != 'record':
            continue
        data = [decode(i) for i in l['data_b64']]
        if l['record_type'] == 'SOA':
            serial = data[2]
        records.append({
            'line': l['line_index'],
            'name': full_name(decode(l['dname_b64']).lower(), z),
            'ttl': l['ttl'],
            'type': l['record_type'],
            'data': data,
        })
    if not serial:
        raise Problem('The DNS zone %s could not be read.' % z)
    return serial, records


def same(a, b):
    return a['name'] == b['name'] and a['type'] == b['type'] and ''.join(a['data']) == ''.join(b['data'])


def of_kind(records, d, kind):
    _t, pre, start = KIND[kind]
    mine = [r for r in records if r['name'] == pre + d]
    if any(r['type'] == 'CNAME' for r in mine):
        raise Problem('%s%s is a CNAME record here. Change it in WHM\'s Zone Editor.' % (pre, d))
    return [
        {k: r[k] for k in ('name', 'ttl', 'type', 'data')}
        for r in mine
        if r['type'] == 'TXT' and re.match(start, ''.join(r['data']))
    ]


def zone_edit(z, old, new):
    """Removes the old records and adds the new ones in one step."""
    serial, now = zone_read(z)
    lines = []
    for r in old:
        line = next((x['line'] for x in now if same(x, r) and x['line'] not in lines), None)
        if line is None:
            raise Problem('The record was changed meanwhile, so nothing was done.')
        lines.append(line)
    changes = []
    for r in new:
        record = {'dname': r['name'] + '.', 'ttl': r['ttl'], 'record_type': r['type'], 'data': r['data']}
        changes.append('add=' + quote(json.dumps(record)))
    changes += ['remove=%d' % line for line in lines]
    core.api('mass_edit_dns_zone', 'zone=' + quote(z), 'serial=' + quote(serial), *changes)
    try:
        now = zone_read(z)[1]
    except Problem:
        return
    if not all(any(same(x, r) for x in now) for r in new):
        raise Problem(
            'WHM took the change, but the zone does not show the new record. Look at %s in WHM\'s Zone Editor.' % z
        )


def alive(z, ns):
    """The first own name server that answers for the zone, or ''."""
    for n in ns:
        status, answers = dig([(z, 'SOA')], at=n, limit=4).get((z, 'SOA'), NO_ANSWER)
        if status == 'NOERROR' and answers:
            return n
    return ''


def still_answers(z, ns):
    for _ in range(4):
        if alive(z, [ns]):
            return True
        time.sleep(1)
    return False


def signing(d):
    """Lets cPanel look at the DKIM record now, so that Exim starts or stops signing. Without it that happens at
    night."""
    try:
        run(core.SCRIPTS + 'refresh-dkim-validity-cache', '--domain', d, limit=60)
    except Problem:
        pass


def dmarc_want(mail):
    mail = mail.strip()
    if mail and not re.match(r'^[A-Za-z0-9][A-Za-z0-9._+-]{0,63}@[A-Za-z0-9-]+(\.[A-Za-z0-9-]+)+$', mail):
        raise Problem('This is not an email address.')
    return 'v=DMARC1; p=none;' + (' rua=mailto:' + mail if mail else '')


def wanted(d, kind, have, x, offered, mail):
    """(the right record, a sentence about a new key). Only a record that the page has shown is used."""
    said = ''
    if kind == 'spf':
        want = spf_want(have, address_for(d, x))
    elif kind == 'dmarc':
        if have:
            raise Problem('There is already a DMARC record.')
        want = offered = dmarc_want(mail)
    else:
        want = dkim_want(d)
        if not want:
            core.api('ensure_dkim_keys_exist', 'domain=' + d)
            want = offered = dkim_want(d)
            said = ' A new DKIM key was made for it.'
    if not want:
        raise Problem('The right record could not be worked out, so nothing was changed.')
    if want != offered:
        raise Problem('The record in the zone is not the one that was shown. Look at it again.')
    if have == [want]:
        raise Problem('The zone already has this record. Other servers see it within some hours.')
    return want, said


def fix(d, kind, offered, mail=''):
    held = lock('mails')
    if d not in mail_domains(stats()):
        raise Problem('Unknown domain.')
    x = place(12)
    j = judge(d, x)
    z = j['zone']
    if not j['here']:
        raise Problem(
            'This server does not answer for the DNS of %s, so the record has to be added where its DNS is.' % d
        )
    old = of_kind(zone_read(z)[1], d, kind)
    ns = alive(z, j['ns'])
    want, said = wanted(d, kind, [''.join(r['data']) for r in old], x, offered, mail)
    label, prefix, _start = KIND[kind]
    new = {
        'name': prefix + d,
        'ttl': old[0]['ttl'] if old else 14400,
        'type': 'TXT',
        'data': [want[i : i + 255] for i in range(0, len(want), 255)],
    }
    done = '%s record of %s %s' % (label, d, 'replaced' if old else 'added')
    undo = {'zone': z, 'domain': d, 'kind': kind, 'old': old, 'new': [new]}
    zone_edit(z, old, [new])
    if ns and not still_answers(z, ns):
        try:
            zone_edit(z, [new], old)
        except Problem as e:
            core.record('mails', done, 'zone', undo)
            raise Problem(
                'The name server no longer answers for %s after the change, and the earlier record could not be put'
                ' back (%s). Look at the zone in WHM\'s Zone Editor.' % (z, e)
            )
        raise Problem('The name server no longer answered for %s after the change, so the earlier record is back.' % z)
    if kind == 'dkim':
        signing(d)
    core.record('mails', done, 'zone', undo)
    fixed(d, kind, int(time.time()))
    held.close()
    return '%s.%s Other mail servers see it within some hours.' % (done, said)


def fixed(d, kind, at):
    held = lock('mails-dns')
    c = read(DNS, {'at': 0, 'full': 0, 'rows': {}})
    if d in c['rows']:
        c['rows'][d].setdefault('fixed', {})[kind] = at
        save(DNS, c)
    held.close()


def unfix(a):
    held = lock('mails')
    d, kind = a['domain'], a['kind']
    label = KIND[kind][0]
    now = of_kind(zone_read(a['zone'])[1], d, kind)
    if len(now) != 1 or not same(now[0], a['new'][0]):
        raise Problem('The %s record of %s was changed again since, so nothing was undone.' % (label, d))
    zone_edit(a['zone'], a['new'], a['old'])
    if kind == 'dkim':
        signing(d)
    fixed(d, kind, 0)
    held.close()
    if a['old']:
        return 'The earlier %s record of %s is back.' % (label, d)
    return 'The %s record of %s was removed again.' % (label, d)


def go(tab, **q):
    return {'go': 'mails&tab=' + tab + ''.join('&%s=%s' % (k, quote(v)) for k, v in q.items() if v)}


def here(text, **q):
    return ui.page_link('mails', text, **q)


def gap(body):
    return '<div class="events">%s</div>' % body


def spaced(text, below):
    return ui.hint(text) + gap(below)


def plain(m):
    """What the other server said, without Exim's notes about route and encryption in front."""
    m = re.sub(r'(?:\\n|\s)+', ' ', m)
    if 'SMTP error' in m:
        m = m[m.index('SMTP error') :]
    else:
        m = re.sub(r'^\S+ (?:<\S*> )?(?:R=\S+ )?(?:T=\S+ )?defer(?: \(-?\d+\))?[^:]*: ?', '', m)
    return hide(re.sub(r'(?:"[^"@]*"|[^\s<>"\'(),:;\[\]]+)@[\w.-]+', lambda a: mask(a.group(0)), m))


def two_lines(body, small=''):
    return Html('<div>%s%s</div>' % (body, '<p class="hint">%s</p>' % esc(small) if small else ''))


def para(body):
    """ui.hint() for a body that is already HTML."""
    return Html('<p class="hint">%s</p>' % body)


def form(body, **hidden):
    return Html(ui.form('mails', body, **hidden))


def reverse_name(a):
    """(kind, pill, what to do) for the answer of identity()"""
    kind, pill, words = FIT[a['state']]
    return kind, pill, words.replace('%s', a['helo'])


def home():
    s = stats()
    body = server_numbers(s, waiting())
    if s['src'] == 'log':
        body += ui.hint(
            'The numbers come from the current Exim log, which begins on %s, because %s.'
            % (core.when(s['since']), no_db(s))
        )
    outside = ui.card('How others see this server', outside_view(identity(), lists()))
    found = signs(s, core.accounts())[:8]
    if found:
        spam = '<ul class="tun">%s</ul>' % ''.join('<li><div>%s</div></li>' % esc(t) for t in found)
    else:
        spam = ui.hint('Nothing unusual in the last 24 hours.')
    spam += para('%s &nbsp; %s' % (here('Who sends', tab='send'), here('Waiting mail', tab='queue')))
    protection = para(
        'The hourly limit for the whole server, encrypted sign-in and unknown addresses are on the %s.'
        % ui.page_link('security', 'Protection page')
    )
    return body + ui.two(outside, ui.card('Signs of spam', spam)) + ui.card('Protection against spam', protection)


def server_numbers(s, messages):
    on = core.is_active('exim')
    old = sum(born(i) < time.time() - DAY for i in messages)
    too_many = len(messages) >= usual_queue(s)
    if old:
        waits = '%d of them for more than a day' % old
    elif too_many:
        waits = 'More than usual'
    else:
        waits = 'Normal'
    return ui.three(
        ui.stat(
            'Mail server (Exim)',
            'Running' if on else 'Not running',
            'Sends and takes mail' if on else 'No mail is sent or taken',
            '' if on else 'bad',
        ),
        ui.stat('Waiting', many(len(messages), 'message'), waits, 'warn' if too_many else ''),
        ui.stat(
            'Delivered, 24 hours', s['ok'], '%d had to be tried again' % s['late'] if s['late'] else 'None was delayed'
        ),
        ui.stat('Not delivered, 24 hours', s['bad'], 'Went back to the sender'),
        ui.stat('Refused here, 24 hours', s['turned'], 'Incoming mail'),
    )


def outside_view(a, v):
    """Address, names and blocklists in short"""
    hit = listed(v)
    answered = sum(all(state != 'unknown' for state, _detail in f.values()) for f in v['found'].values())
    if hit:
        names = ', '.join(sorted({l[1] for l, _ip, _detail in hit}))
        verdict = ui.pill('bad' if listed(v, True) else 'warn', 'On ' + names)
    elif not answered:
        verdict = ui.pill('grey', 'Could not be asked')
    elif answered < len(LISTS):
        verdict = ui.pill('grey', 'On none of the %d that answered' % answered)
    else:
        verdict = ui.pill('good', 'On none')
    kind, pill, words = reverse_name(a)
    body = ui.facts([
        ('Address', a['ip'] or 'Unknown'),
        ('Reverse name', Html(ui.pill(kind, pill) + ' ' + esc(', '.join(a['ptr'])))),
        ('Says its name is', a['helo']),
        ('Blocklists', Html(verdict + ' ' + here('Details', tab='lists'))),
    ])
    if words:
        body += ui.hint(words)
    if smart():
        body += ui.hint(
            'This server hands its mail to another one (smarthost). Then the address of that one counts for the'
            ' recipients.'
        )
    return body


def usual_queue(s):
    """More waiting messages than this are unusual: a fifth of what is sent in a day, at least 200."""
    sent = sum(x['old'] + x['d'] for x in s['users'].values())
    days = max(1, (s['at'] - s['since']) / DAY)
    return max(200, int(sent / days / 5))


def queue(f):
    w = waiting()
    group = f.get('g', '')
    group = group if GROUP.match(group) else ''
    busy = core.is_active(UNIT)
    note = ''
    if busy:
        note = ui.note('ok', 'The server is sending waiting mail now. Reload the page to see what is left.')
    if not w:
        return note + ui.card('Waiting mail', ui.hint('No mail is waiting. Everything has been delivered or returned.'))
    seen = look(sorted(w, reverse=True)[:MOST], w)
    token = snapshot(seen)
    if group:
        return note + one_group(group, seen, token, busy)
    groups = {}
    for m in seen.values():
        for k in groups_of(m):
            x = groups.setdefault(k, {'n': 0, 't': m['t']})
            x['n'] += 1
            x['t'] = min(x['t'], m['t'])
    by_sender = {k: x for k, x in groups.items() if not k.startswith('w-')}
    by_reason = {k: x for k, x in groups.items() if k.startswith('w-')}
    return (
        note
        + queue_top(len(w), len(seen), busy)
        + ui.card('By sender', ui.table(['Sender', 'Messages', 'Oldest', ''], group_rows(by_sender, token, busy)))
        + ui.card('By reason', ui.table(['Why it waits', 'Messages', 'Oldest', ''], group_rows(by_reason, token, busy)))
    )


def queue_top(n, shown, busy):
    text = (
        '%s %s. Exim tries again by itself, at first every 15 minutes and later less often, and returns a message to'
        ' its sender after a few days.' % (many(n, 'message'), 'waits' if n == 1 else 'wait')
    )
    if shown < n and n > 500:
        text += ' The groups show the newest %d.' % shown
    elif shown < n:
        text += ' %d of them could not be read.' % (n - shown)
    button = ui.button(
        'tryall',
        'Try all again',
        main=True,
        off=busy,
        ask='Try to deliver all %s now, frozen ones too? With many messages this keeps the server busy for a while.'
        % many(n, 'waiting message'),
    )
    return ui.card('Waiting mail', ui.hint(text) + ui.acts(form(button, tab='queue')))


def group_rows(groups, token, busy):
    accts = core.accounts()
    rows = []
    for k, x in sorted(groups.items(), key=lambda y: -y[1]['n']):
        name = here(group_name(k), tab='queue', g=k)
        if k.startswith('a-') and k[2:] in accts:
            name += ' <span class="hint">%s</span>' % esc(accts[k[2:]])
        rows.append([Html(name), x['n'], ago(x['t']), group_buttons(k, x['n'], token, busy)])
    return rows


def group_buttons(k, n, token, busy, shown=''):
    """shown: the group whose page these buttons are on, to come back to it"""
    if k == 'w-unread':
        return ''
    name = group_name(k)
    ask = 'Delete %s for good (%s)? Nobody gets %s, and this cannot be undone.' % (
        many(n, 'waiting message'),
        name,
        'it' if n == 1 else 'them',
    )
    return form(
        ui.button('try', 'Try again now', off=busy, label='Try again now: ' + name)
        + ' '
        + ui.button('drop', 'Delete', ask=ask, label='Delete: ' + name),
        tab='queue',
        token=token,
        grp=k,
        g=shown,
    )


def one_group(k, seen, token, busy):
    back = para(here('All waiting mail', tab='queue'))
    mine = [(i, m) for i, m in seen.items() if k in groups_of(m)]
    if not mine:
        return ui.card(group_name(k), ui.hint('No message of this group is waiting any more.') + back)
    text = '%s, the oldest from %s.' % (many(len(mine), 'message'), ago(min(m['t'] for _i, m in mine)))
    if len(mine) > 100:
        text += ' The newest 100 are shown.'
    rows = [message_row(i, m, token, busy, k) for i, m in mine[:100]]
    return back + ui.card(
        group_name(k),
        ui.hint(text)
        + gap(group_buttons(k, len(mine), token, busy, k))
        + gap(ui.table(['From', 'To', 'Waiting since', 'Why', ''], rows)),
    )


def message_row(i, m, token, busy, shown):
    to = ', '.join(m['to'])
    if m['n'] > len(m['to']):
        to += ' and %d more' % (m['n'] - len(m['to']))
    ask = 'Delete this message to %s for good? Nobody gets it, and this cannot be undone.' % (
        to or 'an unknown address'
    )
    return [
        m['from'],
        to or 'Unknown',
        ago(m['t']),
        two_lines(esc(REASONS[m['why']]), plain(m['said'])[:260]),
        form(
            ui.button('try', 'Try now', off=busy) + ui.button('drop', 'Delete', ask=ask),
            tab='queue',
            token=token,
            one=i,
            g=shown,
        ),
    ]


def flags(a):
    return ' '.join([
        ui.pill('grey', 'Account suspended') if a['off'] else '',
        ui.pill('bad', 'Stopped') if a['stop'] and not a['off'] else '',
        ui.pill('warn', 'On hold') if a['hold'] else '',
    ])


def send(f):
    s = stats()
    accts = core.accounts()
    if f.get('user', '') in accts:
        return one_account(f['user'], s)
    return accounts_card(s, accts) + domains_card(s, accts) + scripts(s, None)


def account_name(u, accts):
    return two_lines(here(u, tab='send', user=u), accts[u])


def failed_share(x):
    return '%d%%' % round(100 * x['badw'] / x['w']) if x['w'] else '0%'


def account_rows(s, accts, quiet):
    rows = []
    mine = [(u, x) for u, x in s['users'].items() if u in accts]
    for u, x in sorted(mine, key=lambda y: (-y[1]['d'], -y[1]['w'])):
        per_day = usual(s, u)
        rows.append([
            account_name(u, accts),
            x['h'],
            x['d'],
            x['w'],
            'Not known yet' if per_day is None else average(per_day).capitalize(),
            failed_share(x),
            Html((ui.pill('bad', 'Far above usual') if rising(s, u) else '') + flags(account(u, accts))),
        ])
    other = [x for u, x in s['users'].items() if u not in accts]
    if other:
        total = {k: sum(x[k] for x in other) for k in ('h', 'd', 'w', 'badw')}
        rows.append([
            two_lines('This server itself', 'Notices of cPanel and the system, and accounts that no longer exist'),
            total['h'],
            total['d'],
            total['w'],
            '',
            failed_share(total),
            '',
        ])
    return rows + [[account_name(u, accts), 0, 0, 0, '', '', Html(flags(account(u, accts)))] for u in quiet]


def accounts_card(s, accts):
    silent = [u for u in accts if u not in s['users']]
    quiet = [u for u in silent if any(account(u, accts)[k] for k in ('hold', 'stop'))]
    rest = sorted(set(silent) - set(quiet))
    if s['src'] == 'db':
        source = 'From cPanel\'s own statistics, which begin on %s.' % core.when(s['since'])
    else:
        source = 'From the current Exim log, which begins on %s, because %s.' % (core.when(s['since']), no_db(s))
    rows = account_rows(s, accts, quiet)
    body = spaced(
        source + ' A message to several people counts once. Open an account to limit or stop its mail.',
        ui.table(
            ['Account', 'Last hour', '24 hours', '7 days', 'Usual', 'Failed in 7 days', 'State'],
            rows,
            find='Search account or domain' if len(rows) > 8 else '',
            empty='No account has sent mail in this time.',
        ),
    )
    if rest:
        options = ''.join('<option value="%s">' % esc(u) for u in rest)
        field = ui.field('user', 'Another account', list='wabusers', autocomplete='off')
        field += '<datalist id="wabusers">%s</datalist>' % options
        body += form(ui.acts(field, ui.button('open', 'Open')), tab='send')
    return ui.card('Accounts', body)


def domains_card(s, accts):
    busiest = sorted(s['domains'].items(), key=lambda y: (-y[1]['d'], -y[1]['w']))[:200]
    rows = []
    for d, x in busiest:
        sender = x['u'] if x['u'] in accts else 'This server itself'
        rows.append([hide(d) or 'Without address', sender, x['h'], x['d'], x['w']])
    return ui.card(
        'Sender domains',
        spaced(
            'The domain that a message was sent for. One that is not yours can be a forwarder or a hacked site.',
            ui.table(
                ['Domain', 'Sent by', 'Last hour', '24 hours', '7 days'],
                rows,
                find='Search domain' if len(rows) > 8 else '',
            ),
        ),
    )


def scripts(s, u):
    """The folders of one account, or of all when u is None."""
    mine = [(folder, x) for folder, x in s['scripts'].items() if u in (None, x['u'])][:50]
    heads = ['Folder', 'Account', '24 hours', 'In this log', 'Last']
    rows = [[hide(folder), x['u'], x['d'], x['n'], ago(x['last'])] for folder, x in mine]
    if u:
        for row in [heads] + rows:
            del row[1]
    return ui.card(
        'Folders with scripts that send',
        spaced(
            'Programs of a website that hand mail to this server, from the Exim log since %s. An unknown folder with'
            ' many messages is a typical sign of a hacked site. Scripts that sign in with a mailbox are not in this'
            ' list.'
            % core.when(s['logsince']),
            ui.table(heads, rows, empty='No script has sent mail this way.'),
        ),
    )


def one_account(u, s):
    a = account(u)
    sent = u in s['users']
    x = s['users'][u] if sent else {'h': 0, 'd': 0, 'w': 0, 'badw': 0}
    per_day = usual(s, u) if sent else None
    numbers = ui.three(
        ui.stat('Last hour', x['h']),
        ui.stat(
            '24 hours',
            x['d'],
            'Usual: %s' % average(per_day) if per_day is not None else '',
            'bad' if sent and rising(s, u) else '',
        ),
        ui.stat('7 days', x['w'], '%d could not be delivered' % x['badw']),
    )
    if a['off']:
        controls = ui.hint(
            'This account is suspended, so it cannot send mail. Its mail comes back when the account is unsuspended in'
            ' WHM.'
        )
    else:
        controls = ui.items([limit_item(u, a), hold_item(u, a), stop_item(u, a)])
    links = 'Main domain: %s. %s' % (
        esc(core.accounts()[u]),
        here('See its waiting mail', tab='queue', g='a-' + u),
    )
    return (
        para(here('All accounts', tab='send'))
        + numbers
        + ui.card(u, para(links) + gap(controls), flags(a))
        + (sent_details(u) if s['src'] == 'db' else '')
        + scripts(s, u)
    )


def limit_item(u, a):
    own = a['limit'] if a['limit'].isdigit() and a['limit'] != '0' else ''
    controls = form(
        ui.acts(
            ui.field('limit', 'An hour', own, 'number', min=1, max=99999),
            ui.button('limit', 'Set', ask='Set this limit for %s?' % u),
        ),
        tab='send',
        user=u,
    )
    if a['limit'] != 'default':
        ask = '%s then has the limit of the server again. Go on?' % u
        controls += form(ui.button('nolimit', 'Use the limit of the server', ask=ask), tab='send', user=u)
    text = 'Messages an hour for each domain of the account. More than that wait or are returned.'
    if a['own']:
        text += ' Some of its domains have a limit of their own, which stays.'
    return {'name': 'Limit', 'text': text, 'now': limit_text(a['limit']), 'controls': controls}


def hold_item(u, a):
    if a['hold']:
        button = ui.button(
            'release',
            'Release',
            ask=(
                'Release the mail of %s? What waits is then sent within some hours. "Try again now" under Waiting mail'
                ' sends it at once.'
            )
            % u,
        )
    else:
        button = ui.button(
            'hold',
            'Hold mail',
            ask='Hold all outgoing mail of %s? Order confirmations and password mails of its sites wait too.' % u,
        )
    return {
        'name': 'Hold',
        'badge': ui.pill('warn', 'On hold') if a['hold'] else '',
        'text': (
            'New mail of the account waits on this server until you release it. Nothing is lost if you release it'
            ' within a few days. Good for a look at what a site sends.'
        ),
        'controls': form(button, tab='send', user=u),
    }


def stop_item(u, a):
    if a['stop']:
        button = ui.button('allow', 'Allow again', ask='Allow %s to send mail again?' % u)
    else:
        button = ui.button(
            'stop',
            'Stop mail',
            ask='Stop all outgoing mail of %s? What its sites and mailboxes send from now on is refused and lost.' % u,
        )
    return {
        'name': 'Stop',
        'badge': ui.pill('bad', 'Stopped') if a['stop'] else '',
        'text': 'Outgoing mail is refused and lost until you allow it again. Websites and incoming mail go on.',
        'controls': form(button, tab='send', user=u),
    }


def sent_details(u):
    """Sender addresses and reasons of failures from the statistics of cPanel."""
    since = int(time.time() - 7 * DAY)

    def ask(q):
        addresses = q(
            "select email, auth, count(*), sum(sendunixtime>=?), max(sendunixtime) from sends where user=? and"
            " sendunixtime>=? group by 1, 2 order by 3 desc limit 20",
            since + 6 * DAY,
            u,
            since,
        )
        failures = q(
            'select f.message, count(*) from failures f join sends s on s.msgid=f.msgid where s.user=? and'
            ' s.sendunixtime>=? group by 1 order by 2 desc limit 300',
            u,
            since,
        )
        return addresses, failures

    try:
        addresses, failures = query(ask)
    except sqlite3.Error:
        return ui.card('Details', ui.hint('The statistics took too long to read. Try again later.'))
    rows = [[mask(email), signed_in(auth), day, n, ago(last)] for email, auth, n, day, last in addresses]
    body = ui.card(
        'Sender addresses, 7 days',
        ui.table(['Address', 'How', '24 hours', '7 days', 'Last'], rows, empty='It has sent nothing in this time.'),
    )
    reasons = {}
    for message, n in failures:
        x = reasons.setdefault(why(message), {'n': 0, 'example': plain(message)[:300]})
        x['n'] += n
    if reasons:
        rows = [[REASONS[k], x['n'], x['example']] for k, x in sorted(reasons.items(), key=lambda y: -y[1]['n'])]
        body += ui.card('Why mail failed, 7 days', ui.table(['Reason', 'Messages', 'Example'], rows))
    return body


def signed_in(auth):
    if auth == 'localuser':
        return 'A script on this server'
    elif auth.startswith('dovecot'):
        return 'Signed in with a password'
    else:
        return hide(auth)


def soft(r, sends, at=0):
    """A domain that sends nothing is marked, not shouted about."""
    if just_changed(r, at):
        return ui.pill('grey', 'Changed, spreading')
    if sends or r['s'] == 'good':
        return ui.pill(r['s'], r['p'])
    return ui.pill('good' if r['p'] in (NOBODY, GONE) else 'grey', r['p'])


def just_changed(r, at):
    return at > time.time() - DAY and r['s'] in ('bad', 'warn')


def records(f):
    ds = mail_domains(stats())
    d = f.get('domain', '').strip().lower()
    if d in ds:
        return one_domain(d, ds[d]['n'])
    c = read(DNS, {'rows': {}, 'full': 0})
    sending = [k for k, x in ds.items() if x['n']]
    if not c.get('full') and not all(k in c['rows'] for k in sending[:20]):
        check(sorted(sending, key=lambda k: -ds[k]['n'])[:20], 2)
        c = read(DNS, {'rows': {}, 'full': 0})
    rows = [record_row(k, ds[k]['n'], c['rows'].get(k)) for k in sorted(ds, key=urgency(ds, c['rows']))[:1500]]
    job = core.job('mails')
    busy = bool(job and job.get('running'))
    poor = [
        k
        for k in ds
        if c['rows'].get(k, {}).get('here')
        and any(c['rows'][k][t]['s'] == 'bad' and c['rows'][k][t]['p'] not in (NOBODY, GONE) for t in ('spf', 'dkim'))
    ]
    button = ui.button('checkall', 'Check all %d domains' % len(ds), main=not poor, off=busy)
    if poor:
        ask = (
            'Add or correct the SPF and DKIM records of %s in the DNS of this server? Each change can be undone in'
            ' Settings > History.'
            % many(len(poor), 'domain')
        )
        button = ui.button('fixall', 'Fix all (%d)' % len(poor), main=True, off=busy, ask=ask) + ' ' + button
    body = ui.card(
        'Domain records',
        ui.hint(
            'With these records other mail servers can tell your mail from forged mail. SPF names the servers that may'
            ' send, DKIM signs each message, DMARC says what happens to forged mail, and MX says where incoming mail'
            ' goes. Open a domain to see the exact record.'
        )
        + gap(ui.now(checked_words(c, sending)))
        + gap(form(button, tab='dns')),
    )
    if len(ds) > 1500:
        body += ui.hint('The first 1500 of %d domains are shown.' % len(ds))
    return body + ui.card(
        'Domains',
        ui.table(
            ['Domain', 'SPF', 'DKIM', 'DMARC', 'Incoming mail', 'State'],
            rows,
            find='Search domain' if len(rows) > 8 else '',
            empty='There is no domain on this server.',
        ),
    )


def urgency(ds, rows):
    """Sort key: domains that send mail first, then those with the most bad records, then those not checked."""

    def key(d):
        bad = sum(rows[d][k]['s'] == 'bad' for k in SHORT) if d in rows else -1
        return not ds[d]['n'], -bad, d

    return key


def record_row(d, sends, r):
    name = here(d, tab='dns', domain=d)
    quiet = '' if sends else Html(ui.pill('grey', 'No mail lately'))
    if not r:
        return [Html(name), 'Not checked', '', '', '', quiet]
    changed = r.get('fixed', {})
    return [Html(name)] + [Html(soft(r[k], sends, changed.get(k, 0))) for k in SHORT] + [quiet]


def checked_words(c, sending):
    if c.get('full'):
        text = 'All domains were checked %s.' % ago(c['full'])
    elif c['rows']:
        text = 'Only domains that send mail were checked so far.'
    else:
        text = 'Nothing was checked yet.'
    checked = [c['rows'][d] for d in sending if d in c['rows']]
    trouble = sum(any(r[k]['s'] == 'bad' for k in ('spf', 'dkim')) for r in checked)
    if trouble == 1:
        text += ' 1 domain that sends mail lacks SPF or DKIM.'
    elif trouble:
        text += ' %d domains that send mail lack SPF or DKIM.' % trouble
    return text


def one_domain(d, sends):
    """sends: number of messages it sent lately"""
    j = judge(d, place(3))
    changed = read(DNS, {}).get('rows', {}).get(d, {}).get('fixed', {})
    if sends:
        text = 'It sent %s lately. ' % many(sends, 'message')
    else:
        text = 'It has sent no mail from this server lately, so nothing here is urgent. '
    body = refused_note(d, j) if sends else ''
    body += para(here('All domains', tab='dns')) + ui.card(
        d, ui.hint(text + dns_words(j)), '' if sends else ui.pill('grey', 'No mail lately')
    )
    for kind in KIND:
        r = j[kind]
        at = changed.get(kind, 0)
        body += ui.card(KIND[kind][0], record_card(d, kind, r, j['here'], sends, at), soft(r, sends, at))
    mx = j['mx']
    body += ui.card('Incoming mail (MX)', ui.hint(mx['w']) + codes('The records now', mx['have']), soft(mx, True))
    if not sends:
        body += ui.hint(
            'A domain that never sends mail can say so. The SPF record is then v=spf1 -all, and nobody can use its'
            ' name.'
        )
    return body


def dns_words(j):
    if j['here']:
        return 'The DNS of this domain is on this server.'
    if not j['ns']:
        return 'The name servers of this domain could not be read.'
    if any(n.endswith('.ns.cloudflare.com') for n in j['ns']):
        text = 'The DNS of this domain is at Cloudflare. Add records there: open the domain, then DNS > Records.'
    else:
        text = 'The DNS of this domain is at %s. Add records there.' % ', '.join(j['ns'])
    if j['zone']:
        text += ' This server also has a zone for it, but nobody asks for that one.'
    return text


def refused_note(d, j):
    policy = j['dmarc']['p']
    if policy not in ('To spam', 'Refuse') or any(j[k]['s'] != 'bad' for k in ('spf', 'dkim')):
        return ''
    return ui.note(
        'bad',
        'DMARC asks other servers to %s mail that fails SPF and DKIM, and here both fail. So most servers do not accept'
        ' the mail that this server sends for %s.' % ('refuse' if policy == 'Refuse' else 'treat as spam', d),
    )


def codes(title, texts):
    return ui.more(title, ''.join(ui.code(t) for t in texts)) if texts else ''


def to_copy(name, value):
    return ui.facts([('Name', name), ('Type', 'TXT')]) + ui.code(value)


def record_card(d, kind, r, local, sends, at):
    """local: this server answers for the DNS of the domain. at: when the record was changed here"""
    recent = just_changed(r, at)
    body = ui.hint(r['w'])
    if recent:
        body += ui.now('This record was changed here %s. Other servers do not see the new one yet.' % ago(at))
    body += codes('The record now', r['have'])
    if kind == 'dmarc':
        if r['p'] == 'Missing':
            body += new_dmarc(d, local, recent)
        return body + ui.more('How to get stricter', DMARC_STEPS)
    if r['want'] and not recent and (sends or r['p'] not in (NOBODY, GONE)):
        return body + new_record(d, kind, r, local, sends)
    if kind == 'dkim' and r['p'] == 'Missing' and not recent:
        return body + new_key(d, local)
    if kind == 'spf' and r['s'] == 'bad' and r['have'] and not r['want'] and r['p'] != 'Too long':
        body += ui.hint('A safe replacement cannot be worked out here, because the records refer to others.')
    return body


def new_record(d, kind, r, local, sends):
    label, prefix, _start = KIND[kind]
    body = ui.now('Replace it by this record:' if r['have'] else 'Add this record:')
    body += to_copy(prefix + d, r['want'])
    if local:
        ask = '%s the %s record of %s in the DNS of this server?' % ('Replace' if r['have'] else 'Add', label, d)
        button = ui.button('fix' + kind, 'Fix it here', main=bool(sends), ask=ask)
        body += form(button, tab='dns', domain=d, want=r['want'])
    return body


def new_key(d, local):
    if not local:
        return para(
            'Make a key first, in WHM or in cPanel > Email Deliverability of the account. The record to copy then'
            ' appears here.'
        )
    ask = 'Make a DKIM key for %s and add its record to the DNS of this server?' % d
    return form(ui.button('fixdkim', 'Make a key and add the record', ask=ask), tab='dns', domain=d, want='')


def new_dmarc(d, local, recent):
    body = ui.hint(
        'Start with p=none. It changes nothing for your mail. With a report address you get a daily summary of who'
        ' sends in the name of the domain, so use a mailbox of this domain and not your private one.'
    )
    example = to_copy('_dmarc.' + d, 'v=DMARC1; p=none; rua=mailto:reports@' + d)
    if not local:
        return (
            body
            + ui.now('Add this record. Replace the address by one that exists, or leave out the part from "rua".')
            + example
        )
    if not recent:
        ask = 'Add a DMARC record with p=none to the DNS of %s?' % d
        body += form(
            ui.field('mail', 'Report address (your choice)', '', 'email', wide=True)
            + ui.button('fixdmarc', 'Fix it here', ask=ask),
            tab='dns',
            domain=d,
        )
    return body + ui.more(
        'The record',
        example + ui.hint('Replace the address by one that exists, or leave out the part from "rua".'),
    )


DMARC_STEPS = (
    '<ul class="does"><li><b>1. Watch</b>p=none for two to four weeks. The reports show every server that sends in your'
    ' name.</li><li><b>2. To the spam folder</b>When all your own mail passes SPF or DKIM: p=quarantine; pct=25, then'
    ' without pct.</li><li><b>3. Refuse</b>When nothing of yours was lost for some weeks: p=reject.</li></ul>'
)


def blocklists(_f):
    v = lists()
    a = identity()
    text = (
        'Other mail servers ask these lists before they accept a message. Checked %s, and again every few hours.'
        % ago(v['at'])
    )
    if v['more']:
        text += ' %s are not shown.' % many(v['more'], 'more address', 'more addresses')
    body = ui.card(
        'Blocklists',
        ui.hint(text)
        + ui.acts(form(ui.button('lists', 'Check now'), tab='lists'))
        + ui.more(
            'What to do when it is listed',
            ui.hint(
                'First find and stop what sends the spam, see "Who sends". Only then ask for removal on the page of the'
                ' list, otherwise the address is back on it within days.'
            ),
        )
        + ui.more(
            'What "could not be asked" means',
            ui.hint(
                'Some lists do not answer large public DNS servers, or were slow just now. It does not mean that the'
                ' address is listed. Their own page shows it.'
            ),
        ),
    )
    for ip in v['ips']:
        rows = [list_row(l, v['found'].get(l[0], {}).get(ip, ['unknown', ''])) for l in LISTS]
        body += ui.card(ip, ui.table(['List', 'State', ''], rows))
    if not v['ips']:
        body += ui.card('Blocklists', ui.hint('The sending address of this server could not be read.'))
    kind, pill, words = reverse_name(a)
    facts = ui.facts([
        ('Address', a['ip'] or 'Unknown'),
        ('Reverse name', ', '.join(a['ptr']) or 'None'),
        ('Says its name is', a['helo']),
    ])
    words = words or 'Both names are the same, and the name leads back to the address.'
    return body + ui.card('Reverse name', facts + ui.hint(words), ui.pill(kind, pill))


def list_row(l, answer):
    _key, name, _zone, url, important, about = l
    state, detail = answer
    pill = {
        'listed': ui.pill('bad' if important else 'warn', 'Listed'),
        'clean': ui.pill('good', 'Not listed'),
        'unknown': ui.pill('grey', 'Could not be asked'),
    }[state]
    detail = detail[:1].upper() + detail[1:] if state == 'listed' else ''
    return [
        two_lines(esc(name), ' '.join(x for x in (about, detail) if x)),
        Html(pill),
        Html(ui.link(url, 'Look up and removal')),
    ]


def act(do, f):
    def value(k):
        return str(f.get(k, ''))

    u = value('user')
    if do == 'open':
        return go('send', user=u if u in core.accounts() else '')
    if do in ('try', 'drop'):
        act_on_messages(do, value('token'), value('grp'), value('one'))
        return go('queue', g=value('g') if GROUP.match(value('g')) else '')
    if do == 'tryall':
        again('-qff')
        core.log('Mails: trying all waiting mail again')
        say('The server is trying all waiting mail now. Reload the page in a few minutes.')
        return go('queue')
    if do in ('limit', 'nolimit'):
        say(set_limit(u, value('limit') if do == 'limit' else 'default'))
        return go('send', user=u)
    if do in ('hold', 'release', 'stop', 'allow'):
        say(flow(u, 'hold' if do in ('hold', 'release') else 'stop', do in ('hold', 'stop')))
        return go('send', user=u)
    if do == 'checkall':
        core.start('mails', [{'name': 'Check the records of all domains', 'call': 'check', 'args': []}])
        return go('dns')
    if do == 'lists':
        identity(True, 5)
        lists(True, 6)
        return go('lists')
    if do == 'fixall':
        core.start(
            'mails',
            [
                {'name': 'Correct SPF and DKIM of all domains', 'call': 'fixall', 'args': []},
                {'name': 'Check the records of all domains', 'call': 'check', 'args': []},
            ],
        )
        return go('dns')
    if do in ('fixspf', 'fixdkim', 'fixdmarc'):
        say(fix(value('domain'), do[3:], value('want'), value('mail')))
        return go('dns', domain=value('domain'))
    raise Problem('Unknown command.')


def act_on_messages(do, token, group, one):
    held = lock('mails')
    ids = picked(token, group, one)
    held.close()
    if do == 'try':
        again('-M', *ids)
        core.log('Mails: trying %s again' % many(len(ids), 'waiting message'))
        say('The server is trying %s now. Reload the page in a minute to see what is left.' % many(len(ids), 'message'))
    elif len(ids) > 100:
        name = 'Delete %s: %s' % (many(len(ids), 'waiting message'), group_name(group))
        core.start('mails', [{'name': name, 'call': 'delete', 'args': [token, group]}])
    else:
        say(drop(token, group, one))


def page(req):
    f = req['form']
    if req['do']:
        return act(req['do'], f)
    tab = f.get('tab') if f.get('tab') in TABS else 'home'
    job = core.job('mails')
    if tab == 'home':
        body = home()
    else:
        body = {'queue': queue, 'send': send, 'dns': records, 'lists': blocklists}[tab](f)
    r = {'tab': tab, 'html': ui.progress(job) + body}
    t = said()
    if t:
        r['ok'] = t
    return r


def issues():
    s = stats()
    w = waiting()
    start = time.time()
    out = []
    if not core.is_active('exim') and not os.path.exists('/etc/eximdisable'):
        out.append(
            core.issue(
                'exim',
                'bad',
                'The mail server (Exim) is not running',
                'No mail is sent or taken. Look at its errors and restart it.',
                'debug',
            )
        )
    return out + queue_issues(s, w) + sender_issues(s) + address_issues() + record_issues(s, start)


def queue_issues(s, w):
    old = sum(born(i) < time.time() - DAY for i in w)
    if len(w) >= usual_queue(s):
        title = '%d messages wait to be sent' % len(w)
        text = 'That is far more than usual. One hacked site is the most common reason.'
    elif old >= 50:
        title = '%d messages wait for more than a day' % old
        text = 'Other servers do not take them. The page shows why.'
    else:
        return []
    return [core.issue('queue', 'warn', title, text, 'mails', tab='queue')]


def sender_issues(s):
    accts = core.accounts()
    risen = [u for u in s['users'] if u in accts and rising(s, u, 200)]
    return [
        core.issue(
            'sender-' + u,
            'bad',
            '%s sends far more mail than usual' % u,
            '%d messages in 24 hours, usual is %s. The site or a mailbox may be hacked.'
            % (s['users'][u]['d'], average(usual(s, u))),
            'mails',
            tab='send',
            user=u,
        )
        for u in sorted(risen, key=lambda u: -s['users'][u]['d'])[:5]
    ]


def address_issues():
    out = []
    hit = listed(lists(seconds=2), True)
    if hit:
        out.append(
            core.issue(
                'blocklist',
                'bad',
                'The mail address of this server is on a blocklist',
                '%s. Many mail servers refuse mail from here until that is solved.'
                % ', '.join(sorted({'%s (%s)' % (l[1], ip) for l, ip, _detail in hit})),
                'mails',
                tab='lists',
            )
        )
    a = identity(seconds=1.5)
    if a['state'] in ('none', 'loose') and not smart():
        out.append(
            core.issue(
                'ptr',
                'warn',
                'The address of this server has no working reverse name',
                'Gmail, Outlook and others often refuse mail from it. Ask your hoster to set the reverse name (PTR) of'
                ' %s to %s.' % (a['ip'], a['helo']),
                'mails',
                tab='lists',
            )
        )
    return out


def record_issues(s, start):
    """start: when the page began. The records are only asked again when there is still time for it."""
    ds = mail_domains(s)
    sending = sorted((d for d, x in ds.items() if x['n']), key=lambda d: -ds[d]['n'])
    c = read(DNS, {})
    now = time.time()
    if c.get('at', 0) < now - DAY / 2 and now - start < 2:
        check(sending[:20], 1.8)
        c = read(DNS, {})
    rows = c.get('rows', {})

    def lacks(r):
        changed = r.get('fixed', {})
        return any(r[k]['s'] == 'bad' and changed.get(k, 0) < now - DAY for k in ('spf', 'dkim'))

    bad = [d for d in sending if d in rows and lacks(rows[d])]
    if not bad:
        return []
    names = ', '.join(bad[:3])
    if len(bad) > 3:
        names += ' and %d more' % (len(bad) - 3)
    return [
        core.issue(
            'records',
            'warn',
            '%s mail lack%s SPF or DKIM'
            % (many(len(bad), 'domain that sends', 'domains that send'), 's' if len(bad) == 1 else ''),
            '%s. Without these records mail often lands in the spam folder.' % names,
            'mails',
            tab='dns',
        )
    ]


JOBS = {'check': check_all, 'fixall': fix_all, 'delete': drop}
UNDO = {'flow': unflow, 'limit': unlimit, 'zone': unfix}
if __name__ == '__main__':
    core.serve(page, issues=issues, jobs=JOBS, undo=UNDO)
