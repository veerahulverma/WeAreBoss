"""WeAreBoss: what the Dashboard, the alerts and the weekly report share.
collect() asks every page what needs attention and adds the security state and a few checks of the server itself.
A page that fails or is slow becomes a note, never an alarm."""

import os, re, json, time, glob, subprocess
from concurrent.futures import ThreadPoolExecutor
from functools import partial
import core, tasks
from core import Problem, run, read, save, lock

FILE = core.DIR + '/checks.json'
HIDDEN = core.DIR + '/hidden.json'
STARTED = core.DIR + '/checks-started.json'
GUARD = core.DIR + '/checks-guard.json'
UPDATE = core.DIR + '/update.json'
FRESH = 600
GUARD_FRESH = 6 * 3600  # reading the security state wakes the malware scanner, so not at every check
PAGES = ('speed', 'programs', 'sites', 'wordpress', 'malware', 'mails', 'debug', 'backups', 'settings')
AREAS = [
    ('server', 'The server itself'),
    ('security', 'Protection'),
    ('cloudflare', 'Cloudflare'),
    ('speed', 'Speed'),
    ('programs', 'Programs and PHP'),
    ('sites', 'Websites'),
    ('wordpress', 'WordPress'),
    ('malware', 'Malware'),
    ('mails', 'Mail'),
    ('debug', 'Problems and services'),
    ('backups', 'Backups'),
    ('about', 'WeAreBoss updates'),
    ('settings', 'Settings'),
]
NAMES = dict(
    AREAS,
    dashboard='Dashboard',
    openports='Open ports',
    ports='WHM and cPanel sign-in',
    https='HTTPS redirect',
    plugins='WHM plugins',
    monitor='Monitor',
)
REBOOT = 'scripts/graceful_reboot_landing'


def made(area, id, level, title, text, page, mark=None, **query):
    """mark says how big the problem is: a hidden one comes back when it grows."""
    return dict(core.issue(id, level, title, text, page, **query), id=area + ':' + id, area=area, mark=mark)


def from_page(page):
    d = core.ask(page, 'issues', limit=20)
    if not isinstance(d.get('issues'), list):
        raise Problem(d.get('bad') or 'No answer.')
    out = []
    for i in d['issues']:
        if not isinstance(i, dict) or i.get('level') not in ('bad', 'warn') or not i.get('id') or not i.get('title'):
            continue
        query = i.get('query') if isinstance(i.get('query'), dict) else {}
        out.append({
            'id': page + ':' + str(i['id']).split(':', 1)[-1][:120],
            'area': page,
            'level': i['level'],
            'title': str(i['title'])[:200],
            'text': str(i.get('text') or '')[:600],
            'page': i.get('page') if i.get('page') in NAMES else page,
            'query': {k: str(v)[:200] for k, v in query.items() if re.match(r'^[a-z]+$', str(k))},
            'mark': i['mark'] if isinstance(i.get('mark'), int) else None,
        })
    return out


def tool(file, limit):
    try:
        p = subprocess.run(
            [core.HOME + '/' + file, 'status'],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            timeout=limit,
        )
    except (OSError, subprocess.TimeoutExpired):
        raise Problem('No answer in time.')
    try:
        return json.loads(p.stdout.decode())
    except ValueError:
        raise Problem('No answer.')


def changed_since(t):
    files = [core.DIR + '/' + name for name in ('guard.json', 'job.json', 'ports.json')]
    return any(os.path.exists(p) and os.stat(p).st_mtime > t for p in files)


def summary(items):
    """The state of the Protection page in a few numbers and names."""
    needed = [i for i in items if i['group'] == 'Required programs']
    use = [i for i in items if i['group'] != 'Required programs' and i['state'] != 'na' and not i.get('left')]
    off = [i['name'] for i in use if i['state'] not in ('on', 'error')]
    off += [i['name'] for i in items if i['id'] == 'fwd' and i['state'] == 'off']
    groups = {}
    for i in use:
        n = groups.setdefault(i['group'], [0, 0])
        n[0] += i['state'] == 'on'
        n[1] += 1
    return {
        'groups': [[name] + n for name, n in groups.items()],
        'on': sum(i['state'] == 'on' for i in use),
        'of': len(use),
        'off': off,
        'unread': sum(i['state'] == 'error' for i in use),
        'missing': [i['name'] for i in needed if i['state'] in ('missing', 'off')],
    }


def guard_state(fresh):
    kept = read(GUARD, {})
    if (
        not fresh
        and 'groups' in kept.get('value', {})
        and kept.get('at', 0) > time.time() - GUARD_FRESH
        and not changed_since(kept['at'])
    ):
        return kept['value']
    at = time.time()
    value = summary(tool('guard.py', 60)['items'])
    try:
        save(GUARD, {'at': at, 'value': value})
    except OSError:
        pass
    return value


def security(g):
    out = []
    n = len(g['off'])
    if n:
        names = ', '.join(g['off'][:4])
        if n > 4:
            names += ' and %d more' % (n - 4)
        out.append(
            made(
                'security',
                'off',
                'warn',
                '%s not fully on' % core.many(n, 'protection is', 'protections are'),
                names + '. Each one explains itself on the Protection page.',
                'security',
                mark=sorted(g['off']),
            )
        )
    return out


def address_list():
    """The daily download of Cloudflare's addresses."""
    last = read(tasks.LAST, {})
    if last and not last.get('ok'):
        title = 'The Cloudflare address list was not updated'
        text = 'The earlier list is still in use. The next try is tomorrow at 04:20, or press Check now.'
    elif last.get('at', time.time()) < time.time() - 3 * 86400:
        title = 'The Cloudflare address list is old'
        text = 'The last update was %s, although it should run every day.' % core.ago(last['at'])
    else:
        return []
    return [made('cloudflare', 'list', 'warn', title, text, 'cloudflare')]


def tunnels():
    down = [t['name'] for t in tool('tasks.py', 40)['tunnel']['items'] if not t['up']]
    if not down:
        return []
    return [
        made(
            'cloudflare',
            'tunnel',
            'bad',
            '%s down' % core.many(len(down), 'Cloudflare Tunnel is', 'Cloudflare Tunnels are'),
            '%s. What is opened through it cannot be reached.' % ', '.join(down[:5]),
            'cloudflare',
            mark=sorted(down),
        )
    ]


def cloudflare():
    s = tasks.load()
    out = []
    if s['cfips']['on']:
        out += address_list()
    if s['tunnel']['on']:
        out += tunnels()
    return out


def memory():
    m = dict(re.findall(r'(?m)^(\w+):\s+(\d+)', core.text('/proc/meminfo')))
    total, free = int(m.get('MemTotal', 0)), int(m.get('MemAvailable', 0))
    return total * 1024, free * 1024


def reboot():
    if not core.needs_reboot():
        return []
    return [
        made(
            'server',
            'reboot',
            'warn',
            'A restart of the server is waiting',
            'Some installed updates only start to work after it. Choose a quiet time, because every site is offline'
            ' for a few minutes.',
            'dashboard',
        )
    ]


def number(version):
    return [int(x) for x in re.findall(r'\d+', str(version))]


def new_version():
    r = read(UPDATE, {}).get('result') or {}
    if not r.get('available') or number(r.get('version')) <= number(core.text(core.HOME + '/VERSION')):
        return []
    version = str(r['version'])[:20]
    return [
        made(
            'about',
            'update',
            'warn',
            'WeAreBoss %s is ready' % version,
            'See what is new, then press Update.',
            'about',
            mark=[version],
        )
    ]


def clock():
    # in a container the clock belongs to the machine around it
    if subprocess.run(['systemd-detect-virt', '-qc']).returncode == 0:
        return []
    if run('timedatectl', 'show', '-p', 'NTPSynchronized', '--value', limit=10).strip() != 'no':
        return []
    return [
        made(
            'server',
            'clock',
            'warn',
            'The server clock is not kept right',
            'It is not compared with the internet, so it can drift. A wrong clock breaks certificates, sign-in codes'
            ' and backups. The service for this is called chronyd.',
            'debug',
            tab='services',
        )
    ]


def queue():
    n = run('exim', '-bpc', limit=15).strip()
    if not n.isdigit():
        raise Problem('No number.')
    return int(n)


def run_all(jobs):
    """Runs the checks side by side. Returns ({name: answer}, [names that failed])."""
    got = {}
    failed = []
    with ThreadPoolExecutor(len(jobs)) as pool:
        waiting = [(name, pool.submit(job)) for name, job in jobs.items()]
        for name, answer in waiting:
            try:
                got[name] = answer.result()
            except Exception as e:
                failed.append(name)
                if not isinstance(e, Problem):
                    core.log('checks: %s %s' % (name, core.hide(repr(e))[:300]))
    return got, failed


def in_order(parts):
    """All issues, each id once, urgent ones first and then in the order of AREAS."""
    found = {}
    for part in parts:
        for i in part:
            found.setdefault(i['id'], i)
    areas = [area for area, _name in AREAS]
    return sorted(found.values(), key=lambda i: (i['level'] != 'bad', areas.index(i['area'])))


def collect(fresh=False):
    """Runs every check and keeps the result. Two at once share one answer."""
    began = time.time()
    held = lock('checks')
    r = read(FILE, {})
    if r.get('at', 0) >= began - 20 and not (fresh and r['at'] < began):
        return r
    jobs = {page: partial(from_page, page) for page in PAGES}
    jobs.update(
        guard=partial(guard_state, fresh),
        cloudflare=cloudflare,
        reboot=reboot,
        about=new_version,
        clock=clock,
        queue=queue,
    )
    got, failed = run_all(jobs)
    guard = got.pop('guard', None)
    waiting = got.pop('queue', None)
    parts = list(got.values())
    if guard:
        parts.append(security(guard))
    r = {
        'at': int(time.time()),
        'issues': in_order(parts),
        'failed': sorted(failed),
        'guard': guard,
        'queue': waiting,
    }
    try:
        save(FILE, r)
    except OSError as e:
        # the alert about a full disk still has to go out
        core.log('checks: the result could not be kept (%s)' % e.strerror)
    held.close()
    return r


AREA_OF = {'guard': 'security', 'reboot': 'server', 'clock': 'server', 'queue': 'mails'}


def unknown(r):
    """Areas that gave no full answer, so a missing problem there does not mean it is solved."""
    return {AREA_OF.get(k, k) for k in r.get('failed', [])}


def last():
    return read(FILE, None)


def running():
    """The check holds its lock while it works, so a check that was cut off never looks like a running one."""
    held = lock('checks', wait=False)
    if held:
        held.close()
        return False
    return True


def refresh(fresh=False):
    """Starts the check beside the page. It changes nothing on the server. False: it was not started, or the last one
    just came to nothing."""
    if running():
        return True
    if not fresh and read(STARTED, {}).get('at', 0) > time.time() - 90:
        return False
    try:
        save(STARTED, {'at': time.time()})
    except OSError:
        return False
    subprocess.Popen(
        [core.HOME + '/dashboard.py', 'collect'] + (['fresh'] if fresh else []),
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
        cwd='/',
    )
    return True


def grown(now, then):
    if now is None or then is None:
        return False
    if isinstance(now, list) and isinstance(then, list):
        return not set(map(str, now)) <= set(map(str, then))
    return isinstance(now, int) and isinstance(then, int) and now > then


def hidden():
    h = read(HIDDEN, {})
    return h if isinstance(h, dict) else {}


def shown(issues):
    h = hidden()
    return [i for i in issues if i['id'] not in h or grown(i.get('mark'), h[i['id']].get('mark'))]


def hide_issue(id, title, mark=None):
    held = lock('hidden')
    h = hidden()
    h[id] = {'at': int(time.time()), 'title': title, 'mark': mark}
    save(HIDDEN, dict(sorted(h.items(), key=lambda x: x[1]['at'])[-300:]))
    held.close()


def show_issue(id):
    held = lock('hidden')
    h = hidden()
    ok = h.pop(id, None)
    save(HIDDEN, h)
    held.close()
    return ok


def uptime():
    return int(float((core.text('/proc/uptime') or '0').split()[0]))


def disks():
    """[(mount, size, free, percent)] of the disks in this server, each once: cPanel shows one disk in many places."""
    seen = {}
    for line in core.text('/proc/mounts').splitlines():
        device, mount, kind = line.split()[:3]
        if kind in ('ext3', 'ext4', 'xfs', 'btrfs') and device.startswith('/dev/') and '/virtfs/' not in mount:
            seen.setdefault(device, mount.replace('\\040', ' '))
    out = []
    for mount in seen.values():
        try:
            s = os.statvfs(mount)
        except OSError:
            continue
        used = s.f_blocks - s.f_bfree
        usable = used + s.f_bavail
        if s.f_blocks and usable:
            percent = -(-100 * used // usable)
            out.append((mount, s.f_blocks * s.f_frsize, s.f_bavail * s.f_frsize, percent))
    return out


def home_disk(found):
    holds = [d for d in found if d[0] == '/' or '/home/'.startswith(d[0].rstrip('/') + '/')]
    return max(holds, key=lambda d: len(d[0]), default=None)


def backup_run():
    """When cPanel last started a backup. The log files are named after that moment."""
    names = [os.path.basename(p) for p in glob.glob('/usr/local/cpanel/logs/cpbackup/*.log')]
    return max((int(n[:-4]) for n in names if re.match(r'\d{9,11}\.log$', n)), default=None)


def backups_on():
    return bool(re.search(r"(?m)^BACKUPENABLE:\s*['\"]?yes", core.text('/var/cpanel/backups/config')))


def history():
    h = read(core.HISTORY, [])
    if not isinstance(h, list):
        return []
    return [e for e in h if isinstance(e, dict) and e.get('id') and e.get('page')]


def sar_rows(text):
    """The lines of sadf -d as dicts. A line with # names the columns."""
    head = []
    for line in text.splitlines():
        cells = line.split(';')
        if line.startswith('#'):
            head = [c.strip('# ') for c in cells]
        else:
            yield dict(zip(head, cells))


def main_card():
    """The network card that leads to the internet"""
    for line in core.text('/proc/net/route').splitlines()[1:]:
        cells = line.split()
        if len(cells) > 1 and cells[1] == '00000000':
            return cells[0]
    return ''


# What sadf is asked for, and the values of one line. Traffic is given in kilobytes and shown in megabits.
PAST = {
    'load': (['-q'], lambda row: [float(row['ldavg-5'])]),
    'memory': (['-r'], lambda row: [100 * (1 - float(row['kbavail']) * 1024 / memory()[0])]),
    'traffic': (['-n', 'DEV'], lambda row: [float(row['txkB/s']) * 8 / 1000, float(row['rxkB/s']) * 8 / 1000]),
    'cpu': (['-u'], lambda row: [100 - float(row['%idle']), float(row['%iowait'])]),
    'disk': (['-b'], lambda row: [float(row['bread/s']) / 2048, float(row['bwrtn/s']) / 2048]),
}


def past(what, days=1):
    """[[time, value, ...], ...] of the last days, or [] without a source: load, memory (percent in use), traffic
    (Mbit/s out and in), cpu (percent in use and waiting for the disk) or disk (MB/s read and written)."""
    now = time.time()
    changed = {p: os.stat(p).st_mtime for p in glob.glob('/var/log/sa/sa[0-9]*')}
    files = sorted((p for p in changed if changed[p] > now - (days + 1) * 86400), key=changed.get)[-days - 1 :]
    options, values = PAST[what]
    card = main_card() if what == 'traffic' else None
    out = {}
    for path in files:
        try:
            text = run('env', 'LC_ALL=C', 'sadf', '-d', '-U', path, '--', *options, limit=5)
        except Problem:
            continue
        for row in sar_rows(text):
            if card is not None and row.get('IFACE') != card:
                continue
            try:
                at = int(row['timestamp'])
                found = [round(max(0, v), 2) for v in values(row)]
            except (KeyError, ValueError, ZeroDivisionError):
                continue
            if now - 86400 * days <= at <= now + 60:
                out[at] = found
    return [[at] + out[at] for at in sorted(out)] if len(out) > 5 else []
