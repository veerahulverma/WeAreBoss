#!/usr/libexec/platform-python -B
"""WeAreBoss: cPanel's own backups. The page shows and tests them and gets single files out of them.
It never changes or deletes a backup that cPanel made. Archives are read as a stream, and what is in them is not trusted.
"""

import os, re, json, stat, time, glob, pwd, select, shutil, signal, calendar, tarfile, resource, subprocess
from contextlib import contextmanager
from concurrent.futures import ThreadPoolExecutor
import core, ui
from core import Problem, run, many, size, ago, when, DIR
from ui import Html, esc, pill

STATE = DIR + '/backups.json'
LOGS = '/usr/local/cpanel/logs/cpbackup'
PIDS = ('/var/cpanel/new_backuprunning', '/var/cpanel/backuprunning')
CRONS = ('/var/spool/cron/root', '/etc/crontab', '/etc/cron.d/*')
DBINDEX = '/var/cpanel/databases/dbindex.db.json'
MYSQL = '/var/lib/mysql'
PKGACCT = core.SCRIPTS + 'pkgacct'
PYTHON = '/usr/libexec/platform-python'
OWN = 'weareboss'
GB = 1 << 30
DAY = 86400
LONG = 12 * 3600
WEEK = ('Sunday', 'Monday', 'Tuesday', 'Wednesday', 'Thursday', 'Friday', 'Saturday')
TYPES = {
    'GoogleDrive': 'Google Drive',
    'AmazonS3': 'Amazon S3',
    'S3Compatible': 'S3 storage',
    'Backblaze': 'Backblaze B2',
    'Local': 'another folder of this server',
    'Rsync': 'rsync',
    'Custom': 'own script',
}
NAME = re.compile(r'^([a-z][a-z0-9_-]*)(?:\.(tar\.gz|tar))?$')
DATE = re.compile(r'^\d{4}-\d\d-\d\d$')
PAGES = {
    'conf': ('scripts/backup_configuration', 'Backup Configuration'),
    'who': ('scripts/backup_user_selection', 'Backup User Selection'),
    'all': ('scripts5/restoremenu', 'Backup Restoration'),
    'one': ('scripts5/file_and_directory_restoration', 'File and Directory Restoration'),
}


def whm(k):
    return ui.whm(*PAGES[k])


def conf():
    c = core.api('backup_config_get').get('backup_config') or {}
    return {k: '' if v is None else str(v) for k, v in c.items()}


def on(c, k):
    return c.get(k) in ('1', 'yes')


def places():
    """Other destinations, by name, because WHM gives them in a changing order. Only these fields are kept, the rest of
    the answer can hold sign-in data."""
    out = [
        {
            'id': str(d.get('id')),
            'name': str(d.get('name')),
            'type': str(d.get('type')),
            'on': str(d.get('disabled') or 0) != '1',
            'logs': str(d.get('only_used_for_logs') or 0) == '1',
            'why': str(d.get('disable_reason') or '')[:200],
        }
        for d in core.api('backup_destination_list').get('destination_list') or []
    ]
    return sorted(out, key=lambda d: (d['name'], d['id']))


def number(t):
    """Bytes of a size like 12.5M"""
    m = re.match(r'^(\d+(?:\.\d+)?)([KMGT]?)', str(t or ''))
    if not m:
        return 0
    power = ' KMGT'.index(m.group(2) or ' ')
    return int(float(m.group(1)) * 1024**power)


def users():
    return {
        a['user']: {
            'disk': number(a.get('diskused')),
            'sized': str(a.get('diskused') or 'none') != 'none',
            'made': int(a.get('unix_startdate') or 0),
            'off': str(a.get('suspended') or 0) == '1',
            'on': str(a.get('backup') or 0) == '1',
        }
        for a in core.api('listaccts', 'want=user,diskused,unix_startdate,suspended,backup').get('acct') or []
    }


def others():
    """Other backup programs that are installed."""
    seen = {
        'JetBackup': ('/usr/local/jetapps/usr/bin/jetbackup*', '/usr/bin/jetbackup*'),
        'R1Soft': ('/usr/sbin/r1soft/bin/cdp*', '/etc/init.d/cdp-agent', '/usr/lib/systemd/system/cdp-agent.service'),
        'Acronis': ('/usr/lib/Acronis', '/etc/init.d/acronis_mms', '/usr/lib/systemd/system/acronis_mms.service'),
        'Veeam': ('/usr/bin/veeamconfig',),
    }
    out = [n for n, ps in seen.items() if any(glob.glob(p) for p in ps)]
    if os.path.exists('/opt/CometBackup/backup-tool') and not os.path.exists('/var/cpanel/comet/comet_backup_disabled'):
        out.append('Comet Backup')
    return out


def running():
    for p in PIDS:
        n = core.text(p).strip()
        try:
            if n.isdigit() and os.stat('/proc/' + n).st_uid == 0 and 'backup' in core.text('/proc/%s/cmdline' % n):
                return True
        except OSError:
            pass
    return False


def starts():
    """The hour at which cron starts the backup, 'yes' if it is a more special time, '' if nothing starts it."""
    for path in [p for c in CRONS for p in sorted(glob.glob(c))]:
        for l in core.text(path).splitlines():
            if re.search(r'/usr/local/cpanel/(bin/backup|scripts/cpbackup)\b', l) and not l.lstrip().startswith('#'):
                f = l.split()
                return '%02d:%02d' % (int(f[1]), int(f[0])) if f[0].isdigit() and f[1].isdigit() else 'yes'
    return ''


def gap(c):
    """Longest time in days between two planned backups, 0 without a plan."""
    out = []
    d = sorted({int(x) for x in re.findall(r'[0-6]', c.get('backupdays', ''))})
    if on(c, 'backup_daily_enable') and d:
        out.append(max((b - a - 1) % 7 + 1 for a, b in zip(d, d[1:] + d[:1])))
    if on(c, 'backup_weekly_enable'):
        out.append(7)
    if on(c, 'backup_monthly_enable'):
        out.append(31)
    return min(out) if out else 0


STAMP = re.compile(r'(?m)^\[(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d [+-]\d{4})\]')
ENDS = {'Success': 'good', 'PartialFailure': 'part', 'Failure': 'bad'}


def stamp_time(stamp):
    """Seconds of a time like 2026-01-31 02:00:00 +0530"""
    sign = 1 if stamp[20] == '+' else -1
    offset = int(stamp[21:23]) * 3600 + int(stamp[23:25]) * 60
    return int(calendar.timegm(time.strptime(stamp[:19], '%Y-%m-%d %H:%M:%S'))) - sign * offset


def runs(last=8):
    """The last runs of cPanel's backup from the ends of its logs, newest first."""
    try:
        names = sorted((int(n[:-4]) for n in os.listdir(LOGS) if re.match(r'^\d{9,11}\.log$', n)), reverse=True)[:last]
    except OSError:
        return []
    out = []
    busy = running()
    for n in names:
        t = core.peek('%s/%d.log' % (LOGS, n), 30000)
        stamps = STAMP.findall(t)
        final = re.findall(r'Final state is Backup::(\w+)', t)
        if final:
            result = ENDS.get(final[-1], 'bad')
        elif busy and n == names[0]:
            result = 'busy'
        else:
            result = 'cut'
        out.append({'at': n, 'end': stamp_time(stamps[-1]) if stamps else n, 'state': result})
    return out


def is_busy(newest_first):
    return bool(newest_first) and newest_first[0]['state'] == 'busy'


GONE = 'Files were deleted while the backup ran. Everything else was saved.'
# The first group are the lines on which cPanel itself calls a backup failed
SIGNS = [
    (r'^\[[^]]*\] /.*: Unable to open directory: No such file or directory', GONE),
    (r'No space left|Disk quota exceeded', 'The disk was full.'),
    (
        r'not enough (?:free )?(?:disk )?space|minimum free space|too low\. Backups will not run',
        'It stopped because the backup disk has too little free space.',
    ),
    (
        (
            r'mysqldump: (?:Got error|Error|Couldn\'t)|mysqldump failed|\u201cMysql\u201d failed with an error|Failure'
            r' dumping'
        ),
        'A database could not be saved.',
    ),
    (
        r'rsync: connection unexpectedly closed|rsync:.*Broken pipe|Unable to add .* to queue|Could not queue',
        'The copy to another place failed.',
    ),
    (r'Hook denied execution', 'Another program on this server stopped it.'),
    (r'Failed to generate backup metadata', 'The list of files for WHM\'s own file restore could not be made.'),
    (
        (
            r'Bailing out|Exiting with error code|Unable to (?:get user id|load cPanel user data|find domain'
            r' name|fork|waitpid|open|read)|pkgacct failed|Could not (?:open|chmod|rename|create directory)|failed to'
            r' create the working dir'
        ),
        'cPanel could not read or write something it needs.',
    ),
]


def troubles(at):
    """[(account or '', plain words, line of the log)] of one run"""
    out = []
    who = ''
    for l in core.peek('%s/%d.log' % (LOGS, at), 8000000).splitlines():
        m = re.search(r'checking backup for ([a-z][a-z0-9_-]*)', l)
        if m:
            who = m.group(1)
            continue
        if '] Running dir & file backup' in l or 'Pruning backup directory' in l:
            who = ''
        words = next((words for sign, words in SIGNS if re.search(sign, l, re.I)), '')
        if words and (who, words) not in [o[:2] for o in out]:
            out.append((who, words, core.hide(STAMP.sub('', l).strip())[:300]))
        if len(out) >= 60:
            break
    return out


def only_deleted(at):
    """cPanel calls a run faulty too when somebody deletes a folder while it is copied. Nothing is wrong then."""
    if {words for _who, words, _line in troubles(at)} != {GONE}:
        return False
    log = core.peek('%s/%d.log' % (LOGS, at), 8000000)
    warned = re.findall(r'(?m)^\[[^]]*\] (?:warn|error|die) \[backup\] (.*)$', log)
    return all(l.startswith('Pruning of backup files skipped') for l in warned)


def disks(path):
    """(names of the disks below a folder, True if it is on another machine)"""
    try:
        source, kind = run('findmnt', '-no', 'SOURCE,FSTYPE', '-T', path).split()[:2]
        if re.match(r'nfs|cifs|smb|fuse\.(sshfs|s3fs|rclone|glusterfs)|ceph', kind):
            return set(), True
        below = run('lsblk', '-rsno', 'NAME,TYPE', source.split('[')[0]).splitlines()
        return {l.split()[0] for l in below if l.endswith(' disk')}, False
    except (Problem, ValueError):
        return set(), False


def space(path):
    v = os.statvfs(path)
    return v.f_bavail * v.f_frsize, v.f_blocks * v.f_frsize


def sent(base):
    """{destination id: {account: time}} of the finished copies to other places, or None. cPanel keeps the times in
    UTC."""
    p = base + '/transports.db'
    out = {}
    if not os.path.isfile(p):
        return None
    try:
        import sqlite3

        # without one the file is read as it lies there, so no helper file is made
        wal = os.path.isfile(p + '-wal') and os.path.getsize(p + '-wal')
        db = sqlite3.connect('file:%s?mode=ro%s' % (ui.quote(p), '' if wal else '&immutable=1'), uri=True, timeout=2)
        for t, u, e in db.execute(
            'select transport, user, max(end_timestamp) from happenings where end_timestamp is not null group by'
            ' transport, user'
        ):
            out.setdefault(str(t), {})[str(u)] = calendar.timegm(time.strptime(str(e)[:19], '%Y-%m-%d %H:%M:%S'))
        db.close()
        return out
    except Exception:
        return None


def state():
    s = core.read(STATE, {})
    s.setdefault('made', [])
    s.setdefault('tests', {})
    return s


def key(user, c):
    return '%s|%s|%s|%d' % (user, c['id'], c['size'], c['at'])


def filled(path):
    try:
        with os.scandir(path + '/homedir') as d:
            return any(True for _ in d)
    except OSError:
        return False


def listing(path):
    try:
        with os.scandir(path) as d:
            return list(d)
    except OSError:
        return []


def day_copies(base, sub, day, kind, busy):
    """{account: copy} of one dated folder"""
    out = {}
    for e in listing('%s/%s%s/accounts' % (base, sub, day)):
        m = NAME.match(e.name)
        if not m:
            continue
        user, form = m.groups()
        st = e.stat(follow_symlinks=False)
        folder = stat.S_ISDIR(st.st_mode)
        if folder != (form is None) or not (folder or stat.S_ISREG(st.st_mode)):
            continue
        if folder and user in out:
            out[user]['part'] = True
            continue  # cPanel's work folder is still next to the archive
        if folder:
            part = not filled(e.path)
        else:
            part = st.st_size == 0 or (busy and st.st_mtime > time.time() - 60)
        out[user] = {
            'id': sub + day,
            'day': day,
            'kinds': [kind],
            'path': e.path,
            'form': form or 'folder',
            'size': None if folder else st.st_size,
            'ino': [st.st_dev, st.st_ino] if not folder and st.st_nlink > 1 else None,
            'at': int(time.mktime(time.strptime(day, '%Y-%m-%d'))) if folder else int(st.st_mtime),
            'part': part or user in out,
        }
    return out


def copy_made_here(m):
    return {
        'id': 'here/' + os.path.basename(m['dir']),
        'day': time.strftime('%Y-%m-%d', time.localtime(m['at'])),
        'kinds': ['Made here'],
        'path': m['path'],
        'form': 'tar.gz' if m['path'].endswith('.gz') else 'tar',
        'size': m['size'],
        'ino': None,
        'at': m['at'],
        'part': False,
    }


def scan(base, busy=False):
    """{account: [copy, newest first]}. cPanel links one archive into several folders, that is one copy."""
    out = {}
    linked = {}
    for sub, kind in (('', 'Daily'), ('weekly/', 'Weekly'), ('monthly/', 'Monthly')):
        for day in sorted(e.name for e in listing(base + '/' + sub) if DATE.match(e.name)):
            for user, c in day_copies(base, sub, day, kind, busy).items():
                file = (user, tuple(c['ino'])) if c['ino'] else None
                if file in linked:
                    linked[file]['kinds'].append(kind)
                    continue
                if file:
                    linked[file] = c
                out.setdefault(user, []).append(c)
    for m in state()['made']:
        if m.get('done') and os.path.isfile(m['path']):
            out.setdefault(m['user'], []).append(copy_made_here(m))
    for copies in out.values():
        copies.sort(key=lambda c: -c['at'])
    return out


def bases(user):
    """The account's databases from cPanel's own list."""
    index = core.read(DBINDEX, {})
    if not isinstance(index, dict):
        return []
    return sorted(name for name, owner in (index.get('MYSQL') or {}).items() if owner == user)


def judge(w, u):
    """(rank, pill, words, last good copy) for one account. Rank: 0 no backup, 1 bad, 2 maybe, 3 fine, 4 new, 5 left
    out."""
    a = w['users'][u]
    c = w['conf']
    tests = w['state']['tests']
    copies = [x for x in w['copies'].get(u, []) if not x['part']]
    last = next((x for x in copies if tests.get(key(u, x), {}).get('ok', True)), None)
    # a copy in another place counts only when none is meant to stay here
    far = 0 if on(c, 'keeplocal') else max([t.get(u, 0) for t in (w['sent'] or {}).values()] or [0])
    if not a['on']:
        return 5, pill('grey', 'Left out'), 'Not chosen in WHM.', last
    if a['off'] and not on(c, 'backupsuspendedaccts'):
        return 5, pill('grey', 'Left out'), 'Suspended accounts are left out.', last
    if not last and not far:
        return judge_without_copy(w, u, copies)
    at = max(last['at'] if last else 0, far)
    if w['gap'] and at < time.time() - (w['gap'] + 1) * DAY:
        return 1, pill('bad', 'Too old'), 'The last good copy is from %s.' % when(at), last
    if not last:
        return 3, pill('good', 'Fine'), 'Kept in the other place only.', None
    if copies[0] is not last:
        return (
            1,
            pill('bad', 'Newest is damaged'),
            'The newest copy failed its test. The one before it is used here.',
            last,
        )
    words = doubts(w, u, copies)
    if words:
        return 2, pill('warn', 'May be incomplete'), words, last
    return 3, pill('good', 'Fine'), '', last


def judge_without_copy(w, u, failed):
    if failed:
        return 0, pill('bad', 'Damaged'), 'Every copy failed its test.', None
    if w['copies'].get(u) and is_busy(w['runs']):
        return 4, pill('grey', 'Being made'), 'cPanel is writing its first copy.', None
    if w['users'][u]['made'] > time.time() - max(w['gap'], 1) * DAY:
        return 4, pill('grey', 'New account'), 'The next backup includes it.', None
    return 0, pill('bad', 'No backup'), 'There is no finished copy of this account.', None


def doubts(w, u, copies):
    """What speaks against the newest copy although it can be read, or ''."""
    last = copies[0]
    words = lacks(w['state']['tests'].get(key(u, last)) or {})
    if words:
        return words
    said = [words for who, words, _line in w['troubles'] if who == u and words != GONE]
    if said:
        return 'In the last run: ' + ' '.join(said)
    if not last['size']:
        return ''
    earlier = sorted(x['size'] for x in copies[1:6] if x['size'])
    usual = earlier[len(earlier) // 2] if earlier else 0
    if usual > 2 * last['size'] and usual - last['size'] > 50 << 20:
        return 'It is much smaller than earlier copies (%s). Test it, or check if something was deleted.' % size(usual)
    disk = w['users'][u]['disk']
    if disk > GB and last['size'] < disk * 0.02:
        return 'It is very small for an account that uses %s. Test it.' % size(disk)
    return ''


def lacks(t):
    out = []
    if t.get('empty'):
        out.append('Empty database files: %s.' % some(t['empty']))
    if t.get('cut'):
        out.append('Database files that end too early: %s.' % some(t['cut']))
    if t.get('missing'):
        out.append(
            'Not in this copy: %s %s. That is normal only if they are newer.'
            % ('database' if len(t['missing']) == 1 else 'databases', some(t['missing']))
        )
    return ' '.join(out)


def some(l, n=5):
    return ', '.join(l[:n]) + (' and %d more' % (len(l) - n) if len(l) > n else '')


def world():
    """Everything the page and issues() need."""

    def quiet(f):
        try:
            return f()
        except Problem:
            return None

    with ThreadPoolExecutor(4) as pool:
        asked = {
            'conf': pool.submit(conf),
            'users': pool.submit(users),
            'places': pool.submit(quiet, places),
            'others': pool.submit(others),
        }
        home = pool.submit(disks, '/home')
        w = {k: answer.result() for k, answer in asked.items()}
        home_disks = home.result()[0]
    c = w['conf']
    base = os.path.normpath(c.get('backupdir') or '/backup')
    w.update(
        base=base,
        on=on(c, 'backupenable') and on(c, 'backupaccts'),
        gap=gap(c),
        runs=runs(),
        state=state(),
        starts=starts(),
        there=os.path.isdir(base) and (not on(c, 'backupmount') or os.path.ismount(base)),
        free=0,
        total=0,
        sent=None,
        copies={},
        same=False,
        away=False,
        troubles=[],
    )
    if w['there']:
        w['free'], w['total'] = space(base)
        base_disks, w['away'] = disks(base)
        w['same'] = bool(base_disks & home_disks) or os.stat(base).st_dev == os.stat('/home').st_dev
        w['copies'] = scan(base, is_busy(w['runs']))
        w['sent'] = sent(base)
    else:
        w['state']['tests'] = {}
    if w['runs'] and w['runs'][0]['state'] in ('bad', 'part', 'cut'):
        w['troubles'] = troubles(w['runs'][0]['at'])
    for r in w['runs']:
        if r['state'] == 'part' and only_deleted(r['at']):
            r['state'] = 'good'
    w['judged'] = {u: judge(w, u) for u in w['users']}
    w['next'], w['guess'] = needed(w)
    # without disk quotas WHM knows no sizes
    sizes_known = any(a['sized'] for a in w['users'].values())
    w['blind'] = w['guess'] and not sizes_known and any(j[0] != 5 for j in w['judged'].values())
    w['far'] = [d for d in w['places'] or [] if d['on'] and not d['logs'] and d['type'] != 'Local']
    return w


def needed(w):
    """(bytes the next backup takes, True if that is only the size of the accounts before packing)"""
    included = [u for u, j in w['judged'].items() if j[0] != 5]
    last = [w['judged'][u][3] for u in included]
    sizes = [c['size'] for c in last if c and c['size']]
    if included and len(sizes) >= 0.8 * len(included):
        return sum(sizes), False
    return sum(w['users'][u]['disk'] for u in included), True


def keep_free(w):
    """Bytes on the backup disk that cPanel leaves free."""
    c = w['conf']
    if not on(c, 'check_min_free_space'):
        return 0
    least = number(c.get('min_free_space'))
    if c.get('min_free_space_unit') == 'percent':
        return int(w['total'] * min(100, least) / 100)
    return least << 20


def findings(w):
    """[(id, level, title, text)] for the page, the Dashboard and the alerts"""
    if not w['on']:
        if w['others']:
            return []
        text = (
            'cPanel makes no backups of the accounts, and no other backup program was found. A deleted or hacked site'
            ' could not be brought back.'
        )
        return [('off', 'bad', 'Backups are off', text)]
    late = is_late(w)
    out = plan_findings(w) + run_findings(w, late)
    if w['there']:
        out += account_findings(w, late) + space_findings(w)
    return out + place_findings(w) + sent_findings(w, late)


def last_run(w):
    return next((r for r in w['runs'] if r['state'] != 'busy'), None)


def is_late(w):
    r = last_run(w)
    started = r['at'] if r else 0
    return bool(w['gap']) and started < time.time() - (w['gap'] + 1) * DAY and not is_busy(w['runs'])


def plan_findings(w):
    out = []
    if not w['gap']:
        out.append((
            'plan',
            'bad',
            'Backups have no schedule',
            'Backups are on, but no daily, weekly or monthly backup is chosen.',
        ))
    elif not w['starts']:
        out.append((
            'cron',
            'bad',
            'Nothing starts the backups',
            (
                'The line that starts the backup every night is missing in the scheduled tasks of root. Save the page'
                ' Backup Configuration in WHM once to bring it back.'
            ),
        ))
    if not w['there'] and not on(w['conf'], 'backupmount'):
        out.append(('folder', 'bad', 'The backup folder is missing', '%s does not exist.' % w['base']))
    return out


def run_findings(w, late):
    r = last_run(w)
    if late and r:
        return [('late', 'bad', 'No backup ran in time', 'The last run was on %s.' % when(r['at']))]
    if late:
        text = 'No run was found yet. If backups were turned on today, this goes away after the first night.'
        return [('late', 'warn', 'No backup ran in time', text)]
    if not r or r['state'] == 'good':
        return []
    if r['state'] == 'part':
        level, title, text = 'warn', 'The last backup finished with errors', 'cPanel reports errors.'
    elif r['state'] == 'cut':
        level, title, text = 'bad', 'The last backup failed', 'It stopped before the end.'
    else:
        level, title, text = 'bad', 'The last backup failed', 'cPanel reports a failure.'
    said = ' '.join(sorted({words for _who, words, _line in w['troubles']}))
    return [('run', level, title, '%s It started on %s.' % (said or text, when(r['at'])))]


def account_findings(w, late):
    out = []
    none = sorted(u for u, j in w['judged'].items() if j[0] in (0, 1))
    part = sorted(u for u, j in w['judged'].items() if j[0] == 2)
    if none and not late:
        title = '%s without a fresh good backup' % many(len(none), 'account')
        out.append(('accounts', 'bad', title, some(none) + '.'))
    if part:
        title = 'The last backup of %s may be incomplete' % many(len(part), 'account')
        out.append(('small', 'warn', title, some(part) + '.'))
    return out


def space_findings(w):
    c = w['conf']
    left = w['free'] - keep_free(w)
    stays = on(c, 'keeplocal') and c.get('backuptype') != 'incremental'
    if stays and w['next'] and not w['guess'] and left < w['next']:
        text = 'It needs about %s, but only %s can be used on the backup disk.' % (size(w['next']), size(max(0, left)))
        return [('full', 'bad', 'No room for the next backup', text)]
    if w['total'] and (left <= 0 or w['free'] < w['total'] * 0.08):
        text = '%s of %s are free. Keep fewer copies or use a bigger disk.' % (size(w['free']), size(w['total']))
        return [('full', 'warn', 'The backup disk is nearly full', text)]
    return []


def place_findings(w):
    elsewhere = w['others'] or w['far'] or w['away']
    if elsewhere or w['places'] is None or not w['there']:
        return []
    if w['same']:
        title = 'All backups are on the same disk as the sites'
        text = 'If this disk breaks, the sites and all backups are gone together.'
    else:
        title = 'All backups are on the same server as the sites'
        text = 'If this server is lost, the sites and all backups are gone together.'
    text += ' Add another destination in WHM, for example S3 storage or another server.'
    return [('place', 'warn', title, text)]


def sent_findings(w, late):
    ended = [r for r in w['runs'] if r['state'] != 'busy']
    if w['sent'] is None or not w['gap'] or late or len(ended) < 2:
        return []
    planned = time.time() - (w['gap'] + 1) * DAY
    dead = [d['name'] for d in w['far'] if max(list(w['sent'].get(d['id'], {}).values()) or [0]) < planned]
    if not dead:
        return []
    text = 'The destination is on, but no finished copy was recorded there since the last planned backup.'
    return [('sent', 'warn', 'No new copy reached %s' % some(dead), text)]


def issues():
    return [core.issue(i, l, t, s, 'backups') for i, l, t, s in findings(world())]


def calm():
    """This job and everything it starts give way to the sites. A damaged archive cannot take all memory."""
    os.nice(10)
    subprocess.run(['ionice', '-c2', '-n7', '-p', str(os.getpid())], stderr=subprocess.DEVNULL)


def is_file(fd):
    if not stat.S_ISREG(os.fstat(fd).st_mode):
        os.close(fd)
        raise Problem('This is not a normal file.')
    return fd


class Flow:
    """Counts the bytes that tarfile takes from the unpacking program."""

    def __init__(self, f):
        self.f = f
        self.n = 0

    def read(self, n):
        b = self.f.read(n)
        self.n += len(b)
        return b


class Damaged(Problem):
    pass


HURT = 'The archive cannot be read to its end. It is damaged or was not finished.'


@contextmanager
def unpacked(path, form):
    """Gives (members, finish). finish() reads the rest and raises Damaged if the archive is not whole."""
    limit = resource.getrlimit(resource.RLIMIT_AS)
    p = None
    if limit[0] == resource.RLIM_INFINITY or limit[0] > 2 * GB:
        resource.setrlimit(resource.RLIMIT_AS, (2 * GB, limit[1]))
    try:
        with os.fdopen(is_file(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)), 'rb') as f:
            if form == 'tar.gz':
                p = subprocess.Popen(
                    ['gzip', '-dc'], stdin=f, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, bufsize=0
                )
            flow = Flow(p.stdout if p else f)
            t = tarfile.open(mode='r|', fileobj=flow, bufsize=1 << 20, encoding='utf-8', errors='surrogateescape')

            def members():
                while True:
                    m = t.next()
                    t.members = []  # tarfile would keep every name in memory
                    if m is None:
                        return
                    yield m

            def finish():
                while flow.read(1 << 20):
                    pass
                rest = flow.n - t.offset  # tarfile stops quietly at a broken header, so the end is checked here
                if 0 < rest < 512 or rest > 1 << 20 or (p and p.wait() not in (0, 2)):
                    raise Damaged(HURT)

            yield t, members(), finish
    except (tarfile.TarError, EOFError, ValueError, UnicodeError, MemoryError):
        raise Damaged(HURT)
    except OSError as e:
        raise Problem('The copy could not be read (%s).' % (e.strerror or 'read error'))
    finally:
        if p:
            p.kill()
            p.stdout.close()
            p.wait()
        resource.setrlimit(resource.RLIMIT_AS, limit)


def inside(name, user):
    """'homedir/a/b' for a member of this account's archive, '' for anything that does not belong there."""
    parts = [x for x in name.split('/') if x not in ('', '.')]
    if name.startswith('/') or '..' in parts or not parts or parts[0] not in (user, 'cpmove-' + user):
        return ''
    return '/'.join(parts[1:])


def dump(n):
    """The database of a member like mysql/name.sql, or ''. Webmail's own ones do not count."""
    m = re.match(r'^mysql/([^/]+)\.sql$', n)
    name = m.group(1) if m else ''
    return name if name.isprintable() and name not in ('roundcube', 'horde') else ''


DUMP_END = 'Dump completed'


def look_in_folder(copy):
    """(has a home folder, number of files, [(database, empty, whole)])"""
    top = copy['path']
    home = os.path.isdir(top + '/homedir') and not os.path.islink(top + '/homedir')
    files = sum(len(names) for _dir, _dirs, names in os.walk(top + '/homedir')) if home else 0
    dumps = []
    for e in listing(top + '/mysql'):
        name = dump('mysql/' + e.name)
        if name and e.is_file(follow_symlinks=False):
            empty = not e.stat(follow_symlinks=False).st_size
            dumps.append((name, empty, DUMP_END in core.peek(e.path, 400)))
    return home, files, dumps


def look_in_archive(copy, user):
    """Like look_in_folder(). whole is None where it cannot be told."""
    home = False
    files = 0
    dumps = []
    with unpacked(copy['path'], copy['form']) as (t, members, finish):
        for m in members:
            n = inside(m.name, user)
            name = dump(n)
            if n in ('homedir', 'homedir.tar') or n.startswith('homedir/'):
                home = True
                files += not m.isdir()
            elif name and m.isreg():
                whole = None
                if m.size and m.sparse is None:
                    t.fileobj.seek(m.offset_data + max(0, m.size - 400))
                    whole = DUMP_END.encode() in t.fileobj.read(min(m.size, 400))
                dumps.append((name, not m.size, whole))
        finish()
    return home, files, dumps


def look(copy, user):
    """Reads a whole copy and counts what is in it."""
    home, files, dumps = look_in_folder(copy) if copy['form'] == 'folder' else look_in_archive(copy, user)
    if not home:
        raise Damaged('The home folder of the account is missing in this copy.')
    names = sorted(name for name, _empty, _whole in dumps)
    empty = [name for name, empty, _whole in dumps if empty]
    whole = {name: whole for name, _empty, whole in dumps if whole is not None}
    cut = []
    if any(whole.values()):  # otherwise the dumps of this server have no such last line
        cut = sorted(name for name, ok in whole.items() if not ok and name not in empty)
    return {
        'files': files,
        'bases': names,
        'empty': empty,
        'home': home,
        'cut': cut,
        'missing': [b for b in bases(user) if b not in names],
    }


def told(r):
    text = '%s and %s.' % (many(r['files'], 'file'), many(len(r['bases']), 'database'))
    return '%s %s' % (text, lacks(r)) if lacks(r) else text


def pick(user, id, w=None):
    """The copy a form named, only if it is one of this account's copies."""
    if w:
        copies = w['copies']
    else:
        copies = scan(os.path.normpath(conf().get('backupdir') or '/backup'), running())
    c = next((x for x in copies.get(user, []) if x['id'] == id), None)
    if not c:
        raise Problem('This copy does not exist any more.')
    if c['part']:
        raise Problem('This copy is not finished.')
    return c


def remember(change):
    held = core.lock('backups-state')
    s = state()
    r = change(s)
    core.save(STATE, s)
    held.close()
    return r


def test(user, id):
    calm()
    c = pick(user, id)

    def keep(v):
        def change(s):
            s['tests'][key(user, c)] = dict(v, at=int(time.time()))
            s['tests'] = dict(sorted(s['tests'].items(), key=lambda x: x[1]['at'])[-2000:])

        remember(change)

    try:
        r = look(c, user)
    except Damaged as e:
        keep({'ok': False, 'why': str(e)})
        raise
    if conf().get('mysqlbackup') == 'dir':
        r['missing'] = []
    r['bases'] = r['bases'][:500]
    keep(dict(r, ok=True))
    return 'The copy can be read completely. ' + told(r)


WRITER = r'''
import os, sys, json
home, base, name, want = sys.argv[1], sys.argv[2], sys.argv[3], int(sys.argv[4])
tmp = '.unfinished'; os.umask(0o077); h = os.open(home, os.O_RDONLY | os.O_DIRECTORY); d = out = None; n = 0
def end(**k):
    if k.get('bad') and d:
        if out is not None: os.unlink(tmp, dir_fd=f)
        os.rmdir(d, dir_fd=h)
    print(json.dumps(k)); sys.exit(0)
try:
    for i in range(1, 200):
        try: x = base + ('-%d' % i if i > 1 else ''); os.mkdir(x, 0o700, dir_fd=h); d = x; break
        except FileExistsError: pass
    if not d: end(bad='There are too many folders named %s.' % base)
    f = os.open(d, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=h)
    out = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=f)
    while True:
        b = sys.stdin.buffer.read(1 << 20)
        if not b: break
        n += len(b)
        while b: b = b[os.write(out, b):]
    os.fsync(out)
    if n != want: end(bad='The file did not arrive completely, so it was removed again.')
    os.rename(tmp, name, src_dir_fd=f, dst_dir_fd=f); end(folder=d)
except OSError as e: end(bad='The account could not write the file (%s).' % (e.strerror or 'write error'))
'''


def raw(name):
    # without a language setting Python 3.6 cannot pass other letters on by itself
    return name.encode('utf-8', 'surrogateescape')


def as_account(user, *args):
    return ['runuser', '-u', user, '--', PYTHON, '-I', '-c', WRITER] + list(args)


PATIENT = 600
STUCK = 'The program that writes the file for the account stopped, so the file was not restored.'


def pour(src, fd):
    """The writer runs as the account, which could freeze it, so no write may block."""
    os.set_blocking(fd, False)
    while True:
        b = memoryview(src.read(1 << 20))
        if not b:
            return
        while b:
            if not select.select([], [fd], [], PATIENT)[1]:
                raise Problem(STUCK)
            try:
                b = b[os.write(fd, b) :]
            except BlockingIOError:
                pass


def place(user, day, name, length, src):
    """Writes with the rights of the account, so a planted link leads nowhere the account could not write itself."""
    if user not in core.accounts() or user == 'root':
        raise Problem('Unknown account.')
    home = pwd.getpwnam(user).pw_dir
    free, total = space(home)
    if length + max(GB, total // 20) > free:
        raise Problem('The file has %s, and the disk of the account has too little free space for it.' % size(length))
    p = subprocess.Popen(
        as_account(user, home, 'restored-' + day, raw(name), str(length)),
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        cwd='/',
        start_new_session=True,
    )
    try:
        try:
            pour(src, p.stdin.fileno())
        except BrokenPipeError:
            pass
        finally:
            p.stdin.close()  # an early end makes the writer remove its file
        if not select.select([p.stdout], [], [], PATIENT)[0]:
            raise Problem(STUCK)
        said = os.read(p.stdout.fileno(), 10000).decode('utf-8', 'replace')
    finally:
        try:
            p.wait(PATIENT)
        except subprocess.TimeoutExpired:
            os.killpg(p.pid, signal.SIGKILL)
            p.wait()
        p.stdout.close()
    try:
        r = json.loads(said)
    except ValueError:
        raise Problem('The account could not write the file.')
    if r.get('bad') or not re.match(r'^restored-[\d-]+$', str(r.get('folder'))):
        raise Problem(r.get('bad') or 'The account could not write the file.')
    return '%s/%s/%s' % (home, r['folder'], name)


FOLDER = 'This is a folder. Name one single file, or use WHM\'s own page for folders.'
LINK = 'This is a link and not a file. Name the real file.'
NOT_THERE = 'It is not in this copy. Check the name. Capital letters count, and a path through a link does not work.'


def fetch(user, copy, want):
    """Finds one member ('homedir/a.php' or 'mysql/db.sql') and places it."""
    if copy['form'] == 'folder':
        return fetch_from_folder(user, copy, want)
    return fetch_from_archive(user, copy, want)


def step_into(fd, name, flags=0):
    """Opens one name below an open folder, follows no link, and closes the folder."""
    try:
        return os.open(raw(name), os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | flags, dir_fd=fd)
    finally:
        os.close(fd)


def fetch_from_folder(user, copy, want):
    *folders, name = want.split('/')
    try:
        fd = os.open(copy['path'], os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    except OSError:
        raise Problem('This copy cannot be opened.')
    try:
        for folder in folders:
            fd = step_into(fd, folder, os.O_DIRECTORY)
        fd = step_into(fd, name)
    except OSError:
        raise Problem(NOT_THERE)
    st = os.fstat(fd)
    refused = ''
    if stat.S_ISDIR(st.st_mode):
        refused = FOLDER
    elif not stat.S_ISREG(st.st_mode):
        refused = LINK
    elif want.startswith('homedir/') and st.st_uid != pwd.getpwnam(user).pw_uid:
        refused = 'This file does not belong to the account. Use WHM\'s own page for it.'
    if refused:
        os.close(fd)
        raise Problem(refused)
    with os.fdopen(fd, 'rb') as f:
        return place(user, copy['day'], name, st.st_size, f)


def fetch_from_archive(user, copy, want):
    name = want.rsplit('/', 1)[-1]
    near = []
    with unpacked(copy['path'], copy['form']) as (t, members, finish):
        for m in members:
            n = inside(m.name, user)
            if n == want:
                if m.isdir():
                    raise Problem(FOLDER)
                if not m.isreg():
                    raise Problem(LINK)
                return place(user, copy['day'], name, m.size, t.extractfile(m))
            if n == 'homedir.tar':
                raise Problem('This archive holds the home folder in an older form. Use WHM\'s own page for it.')
            if len(near) < 3 and m.isreg() and n.startswith('homedir/') and n.endswith('/' + name):
                near.append(raw(n[len('homedir/') :]).decode('utf-8', 'replace'))
        finish()
    raise Problem(NOT_THERE + (' Files with this name: %s.' % ', '.join(near) if near else ''))


def clean(path, home):
    """The path of one file inside the home folder, as a person would write it."""
    p = (path or '').strip()
    home = home.rstrip('/')
    if p.startswith(home + '/'):
        p = p[len(home) :]
    parts = [x for x in p.split('/') if x not in ('', '.')]
    if not parts or p.endswith('/') or len(p) > 3000:
        raise Problem('Write the path of one file, like public_html/index.php.')
    if '..' in parts or re.search(r'[\x00-\x1f\x7f\ud800-\udfff]', p):
        raise Problem('This path cannot be used.')
    return '/'.join(parts)


def file_back(user, id, path):
    calm()
    to = fetch(user, pick(user, id), 'homedir/' + path)
    core.record('backups', 'One file of %s from a backup was placed in %s' % (user, os.path.dirname(to)))
    return 'It is now in %s. Look at it there, then move it where it belongs.' % to


def base_back(user, id, base):
    calm()
    to = fetch(user, pick(user, id), 'mysql/%s.sql' % base)
    core.record('backups', 'One database file of %s from a backup was placed in %s' % (user, os.path.dirname(to)))
    return 'It is now in %s. The live database was not touched. Import it with phpMyAdmin if you want it back.' % to


def own_folder(base):
    """Our folder inside the backup folder. Like cPanel's own folders nobody but root can list it."""
    base = os.path.realpath(base)
    accounts = [pwd.getpwnam(u) for u in core.accounts() if known(u)]
    uids = {a.pw_uid for a in accounts}
    gids = {a.pw_gid for a in accounts}

    def open_to_accounts(st):
        by_group = st.st_mode & stat.S_IWGRP and st.st_gid in gids
        by_all = st.st_mode & stat.S_IWOTH and not st.st_mode & stat.S_ISVTX
        return st.st_uid in uids or by_group or by_all

    path = ''
    for name in base.strip('/').split('/'):
        path += '/' + name
        st = os.lstat(path) if os.path.lexists(path) else None
        if not st or not stat.S_ISDIR(st.st_mode):
            raise Problem('The backup folder %s does not exist.' % base)
        if open_to_accounts(st):
            raise Problem('The backup folder is in a place that accounts can change, so nothing is saved there.')
    own = base + '/' + OWN
    if not os.path.lexists(own):
        os.mkdir(own, 0o711)
    st = os.lstat(own)
    if not stat.S_ISDIR(st.st_mode) or st.st_uid in uids:
        raise Problem('%s is not a folder of this page.' % own)
    os.chmod(own, 0o711)
    return own


def known(u):
    try:
        pwd.getpwnam(u)
        return True
    except KeyError:
        return False


def room(user, disk, base):
    """(needed, free, enough). Counted before packing, and databases twice, because they are first saved and then
    packed."""
    data = 0
    for b in bases(user):
        folder = re.sub(r'[^A-Za-z0-9_]', lambda m: '@%04x' % ord(m.group()), b)  # as MySQL names it
        data += sum(e.stat(follow_symlinks=False).st_size for e in listing('%s/%s' % (MYSQL, folder)))
    free, total = space(base)
    need = disk + 2 * data
    return need, free, need + max(2 * GB, total // 20) <= free


def weigh(user):
    """The size of the home folder, for servers without disk quotas."""
    t = core.as_user(
        user, 'sh', '-c', 'du -sk "$1" 2>/dev/null | cut -f1', 'sh', pwd.getpwnam(user).pw_dir, limit=3600
    ).strip()
    if not t.isdigit():
        raise Problem('The size of the account could not be measured, so nothing was saved.')
    return int(t) * 1024


def drop(entry):
    """Deletes one folder that this page made, and nothing else."""
    d = entry['dir']
    if (
        not re.match(r'^[a-z][a-z0-9_-]*\.\d{8}-\d{6}$', os.path.basename(d))
        or os.path.basename(os.path.dirname(d)) != OWN
        or os.path.islink(d)
    ):
        raise Problem('This is not a copy made by this page.')
    if os.path.isdir(d):
        shutil.rmtree(d)
    remember(lambda s: s.update(made=[m for m in s['made'] if m['dir'] != d]))


def pack(user, folder):
    """Lets cPanel write one archive and checks it: (path, what is in it)"""
    os.mkdir(folder, 0o711)
    run(PKGACCT, user, folder, limit=LONG)
    files = [
        e.path for e in listing(folder) if e.is_file(follow_symlinks=False) and re.search(r'\.tar(\.gz)?$', e.name)
    ]
    if len(files) != 1:
        raise Problem('cPanel made no archive.')
    path = files[0]
    return path, look({'path': path, 'form': 'tar.gz' if path.endswith('.gz') else 'tar'}, user)


def make(user):
    a = users().get(user)
    c = conf()
    base = os.path.normpath(c.get('backupdir') or '/backup')
    if not a or user not in core.accounts():
        raise Problem('Unknown account.')
    if running():
        raise Problem('cPanel\'s own backup is running. Try again when it has finished.')
    if on(c, 'backupmount') and not os.path.ismount(base):
        raise Problem('The backup disk is not connected right now. cPanel connects it only while its own backup runs.')
    calm()
    folder = own_folder(base)
    for m in state()['made']:
        if not m.get('done'):
            drop(m)
    need, free, enough = room(user, a['disk'] if a['sized'] else weigh(user), base)
    if not enough:
        raise Problem(
            'Not enough free space. It can need up to %s, and %s are free. Nothing was saved.'
            % (size(need), size(free))
        )
    d = '%s/%s.%s' % (folder, user, time.strftime('%Y%m%d-%H%M%S'))
    entry = {'user': user, 'dir': d, 'at': int(time.time()), 'done': False}
    remember(lambda s: s['made'].append(entry))
    try:
        path, r = pack(user, d)
    except Exception:
        drop(entry)
        raise
    os.chmod(path, 0o600)
    os.chmod(d, 0o700)
    length = os.stat(path).st_size
    r['bases'] = r['bases'][:500]
    done = dict(entry, done=True, path=path, size=length)

    def change(s):
        s['made'] = [done if m['dir'] == d else m for m in s['made']]
        s['tests'][key(user, copy_made_here(done))] = dict(r, ok=True, at=int(time.time()))

    remember(change)
    core.record('backups', 'Backup of %s made (%s)' % (user, size(length)))
    return '%s, checked. %s' % (size(length), told(r))


def remove(name):
    m = next((m for m in state()['made'] if os.path.basename(m['dir']) == name), None)
    j = core.job('backups')
    if not m:
        raise Problem('This copy does not exist any more.')
    if j and j.get('running'):
        raise Problem('Wait until the running work has finished.')
    drop(m)
    core.record('backups', 'Copy of %s from %s deleted' % (m['user'], when(m['at'])))


WORDS = {
    'backupenable': 'Backups',
    'backupaccts': 'Back up accounts',
    'backup_daily_enable': 'Daily backup',
    'backupdays': 'Days',
    'backup_daily_retention': 'Daily copies kept',
    'backup_weekly_enable': 'Weekly backup',
    'backup_weekly_day': 'Weekly on',
    'backup_weekly_retention': 'Weekly copies kept',
    'check_min_free_space': 'Stop when the disk is almost full',
    'mysqlbackup': 'Databases',
}


def spoken(k, v):
    """The value of a setting as people say it."""
    if k == 'backupdays':
        days = sorted({int(x) for x in re.findall(r'[0-6]', v)})
        return 'Every day' if len(days) == 7 else ', '.join(WEEK[x] for x in days) or 'None'
    if k == 'backup_weekly_day':
        return WEEK[int(v)] if v in list('0123456') else v
    if k == 'mysqlbackup':
        return {
            'accounts': 'With each account',
            'dir': 'Only as one whole folder',
            'both': 'With each account and as one folder',
        }.get(v, v)
    if k.endswith('retention'):
        return v
    return 'On' if v in ('1', 'yes') else 'Off'


def around(p):
    """Space at a folder that may not exist yet"""
    while not os.path.isdir(p):
        p = os.path.dirname(p) or '/'
    return space(p)


def kept(c, plan):
    """How many copies of a daily, weekly or monthly backup cPanel keeps."""
    return number(c.get('backup_%s_retention' % plan)) if on(c, 'backup_%s_enable' % plan) else 0


def weak_points(c):
    if not on(c, 'backupenable'):
        return ['Backups are off.']
    out = []
    if not on(c, 'backupaccts'):
        out.append('Accounts are not part of the backup.')
    if not on(c, 'backup_daily_enable') and not on(c, 'backup_weekly_enable'):
        out.append('There is no daily and no weekly backup.')
    elif kept(c, 'daily') + kept(c, 'weekly') < 2:
        out.append('Only one copy is kept, so a mistake that is seen a day later cannot be undone.')
    if c.get('mysqlbackup') == 'dir':
        out.append('Databases are not saved with their account, so one account cannot be brought back alone.')
    if not on(c, 'check_min_free_space'):
        out.append('Backups may fill the disk to the end.')
    return out


def best_plan(w):
    """(daily copies, weekly copies) that fit on the backup disk, or None. Never fewer than there are now, because
    cPanel deletes all copies above the number at the next run, here and in the other places."""
    c = w['conf']
    copies = [x for l in w['copies'].values() for x in l]

    def least(plan, kind):
        there = len({x['day'] for x in copies if kind in x['kinds']})
        return max(there, kept(c, plan) if w['far'] else 0)

    free, total = around(w['base'])
    held = sum(x['size'] for x in copies if x['size'] and 'Made here' not in x['kinds'])
    usable = free + held - max(2 * GB, total // 10)
    # one less, because the new copy is written before the oldest is removed
    fit = int(usable // max(w['next'], 1 << 20)) - 1 - kept(c, 'monthly')
    least_daily, least_weekly = least('daily', 'Daily'), least('weekly', 'Weekly')
    for daily, weekly in ((7, 4), (7, 2), (5, 2), (4, 2), (3, 2), (3, 1), (2, 1), (1, 1)):
        plan = max(daily, least_daily), max(weekly, least_weekly)
        if sum(plan) <= fit:
            return plan
    return None


def advice(w):
    """(reasons, {setting: new value}, why nothing can be set)"""
    c = w['conf']
    why = weak_points(c)
    if not why:
        return [], {}, ''
    if on(c, 'backupmount') and not w['there']:
        return why, {}, 'The backup disk is not connected right now, so its size is not known.'
    want = {
        'backupenable': '1',
        'backupaccts': '1',
        'check_min_free_space': '1',
        'mysqlbackup': 'both' if c.get('mysqlbackup') == 'dir' else c.get('mysqlbackup') or 'accounts',
    }
    if not w['on'] or kept(c, 'daily') + kept(c, 'weekly') < 2:
        if w['blind']:
            return (
                why,
                {},
                (
                    'WHM does not know how big the accounts are, because disk quotas are off. So it cannot be said how'
                    ' many copies fit. Choose the schedule in WHM.'
                ),
            )
        plan = best_plan(w)
        if not plan:
            return (
                why,
                {},
                'One backup of all accounts needs up to %s, and %s are free in %s. That is too little for daily and'
                ' weekly copies. Choose a bigger place in WHM.'
                % (size(w['next']), size(around(w['base'])[0]), w['base']),
            )
        weekday = c.get('backup_weekly_day')
        want.update({
            'backup_daily_enable': '1',
            'backupdays': '0,1,2,3,4,5,6',
            'backup_daily_retention': str(plan[0]),
            'backup_weekly_enable': '1',
            'backup_weekly_retention': str(plan[1]),
            'backup_weekly_day': weekday if weekday in list('0123456') else '0',
        })
    return why, {k: v for k, v in want.items() if c.get(k, '') != v}, ''


def write(new):
    """Sets backup settings and reads them back. If cPanel took only a part, the earlier ones come back."""
    old = {k: conf().get(k, '') for k in new}

    def use(v):
        core.api('backup_config_set', *['%s=%s' % (k, x) for k, x in sorted(v.items())])

    try:
        use(new)
        now = conf()
        if any(now.get(k) != v for k, v in new.items()):
            raise Problem('cPanel did not keep the new settings.')
    except Problem as e:
        try:
            use({k: v for k, v in old.items() if v != ''})
            back = 'The earlier settings are in place.'
        except Problem:
            back = 'The earlier settings could not be put back. Look at Backup Configuration in WHM.'
        raise Problem('%s %s' % (e, back))
    return old


def settings(shown):
    held = core.lock('backups')
    _why, new, no = advice(world())
    if no or not new:
        raise Problem(no or 'The settings are already good.')
    if json.dumps(new, sort_keys=True) != shown:
        raise Problem('The server changed in the meantime. Look at the new values and press the button again.')
    old = write(new)
    held.close()
    core.record('backups', 'Recommended backup settings applied', 'settings', {'old': old, 'new': new})


def unset(a):
    held = core.lock('backups')
    now = conf()
    if any(now.get(k) != v for k, v in a['new'].items()):
        raise Problem('The backup settings were changed again since then, so nothing was put back.')
    write({k: v for k, v in a['old'].items() if k in WORDS and v != ''})
    held.close()
    return 'The earlier backup settings are back.'


STATES = {
    'good': ('good', 'Finished'),
    'part': ('warn', 'Finished with errors'),
    'bad': ('bad', 'Failed'),
    'cut': ('bad', 'Stopped before the end'),
    'busy': ('grey', 'Running now'),
}


def took(r):
    s = max(0, r['end'] - r['at'])
    if s < 60:
        return 'under a minute'
    elif s < 5400:
        return many(s // 60, 'minute')
    else:
        return '%.1f hours' % (s / 3600)


def date_of(c):
    """A copy that is a folder has no time of its own, only a day."""
    return c['day'] if c['form'] == 'folder' else when(c['at'])


def link_line(link):
    return '<p>%s</p>' % link


def account_link(u, text=None):
    return Html(ui.page_link('backups', text or u, tab='account', user=u))


def overview(w):
    out = ''
    if w['others']:
        out += ui.note(
            'ok',
            '%s %s found on this server. This page shows only the backups that cPanel makes itself.'
            % (' and '.join(w['others']), 'was' if len(w['others']) == 1 else 'were'),
        )
    found = findings(w)
    if found:
        out += ui.card(
            'Needs attention',
            ui.items([
                {'name': title, 'badge': pill(level, 'Act now' if level == 'bad' else 'Check'), 'text': text}
                for _id, level, title, text in found
            ]),
        )
    if w['on']:
        out += numbers(w) + ui.two(schedule_card(w), places_card(w)) + runs_cards(w)
    elif w['others']:
        return out + ui.card(
            'cPanel backups',
            ui.hint(
                'cPanel\'s own backups are off. That is fine if the other program saves your accounts. Check that'
                ' there.'
            )
            + link_line(whm('conf')),
        )
    return out + advice_card(w)


def numbers(w):
    """The three big numbers"""
    date, words, kind = 'None yet', 'No run was found.', ''
    if w['runs']:
        r = w['runs'][0]
        kind, result = STATES[r['state']]
        date = when(r['at'])
        words = 'Running now.' if r['state'] == 'busy' else '%s after %s.' % (result, took(r))
    included = [j for j in w['judged'].values() if j[0] != 5]
    left_out = len(w['judged']) - len(included)
    if w['blind']:
        need = 'How much the next backup needs is not known.'
    elif w['there']:
        need = 'The next backup needs %s %s.' % ('up to' if w['guess'] else 'about', size(w['next']))
    else:
        need = 'The backup disk is not connected right now.'
    return ui.three(
        ui.stat('Last backup', date, words, kind if kind in ('warn', 'bad') else ''),
        ui.stat(
            'Accounts with a good backup',
            '%d of %d' % (sum(j[0] in (2, 3) for j in included), len(included)),
            '%s left out in WHM.' % many(left_out, 'account') if left_out else 'All accounts are included.',
            'bad' if any(j[0] in (0, 1) for j in included) else '',
        ),
        ui.stat(
            'Free on the backup disk',
            size(w['free']) if w['there'] else 'Not known',
            need,
            '',
            100 - 100 * w['free'] // w['total'] if w['total'] else None,
        ),
    )


def run_button(w):
    busy = running()
    ask = 'Back up all accounts now, with the settings of the schedule? It can take hours and keeps the disk busy.'
    button = ui.button('all', 'Running now' if busy else 'Back up all accounts now', main=True, off=busy, ask=ask)
    return ui.acts(ui.form('backups', button))


def schedule_card(w):
    c = w['conf']
    days = 'No daily backup'
    if on(c, 'backup_daily_enable'):
        days = spoken('backupdays', c.get('backupdays', ''))
    if ':' in w['starts']:
        days += ' at %s' % w['starts']
    plans = [
        '%d %s' % (kept(c, plan), plan) for plan in ('daily', 'weekly', 'monthly') if on(c, 'backup_%s_enable' % plan)
    ]
    forms = {
        'compressed': 'Packed archives',
        'uncompressed': 'Archives without packing',
        'incremental': 'Folders, only changes are copied',
    }
    form = c.get('backuptype', '')
    facts = ui.facts([
        ('Runs', days),
        ('Copies kept', ', '.join(plans) or 'None'),
        ('Form', forms.get(form, form)),
        ('Databases', spoken('mysqlbackup', c.get('mysqlbackup', ''))),
        ('Suspended accounts', 'Included' if on(c, 'backupsuspendedaccts') else 'Left out'),
    ])
    return ui.card('Schedule', facts + run_button(w) + link_line(whm('conf')))


def places_card(w):
    if not on(w['conf'], 'keeplocal'):
        local = 'Not kept on this server after sending'
    elif w['away']:
        local = '%s, a folder on another machine' % w['base']
    elif w['same']:
        local = '%s on this server, the same disk as the sites' % w['base']
    else:
        local = '%s on this server, a different disk than the sites' % w['base']
    rows = [('This server', local)]
    if w['places'] is None:
        rows.append(('Other places', 'Could not be read right now'))
    elif not w['places']:
        rows.append(('Other places', 'None set up'))
    else:
        rows += [(d['name'], where(w, d)) for d in w['places']]
    return ui.card('Where the copies are', ui.facts(rows))


def runs_cards(w):
    out = ''
    if w['troubles']:
        rows = [[who or 'All', words, line] for who, words, line in w['troubles']]
        title = 'Errors of the last run' if last_run(w)['state'] != 'good' else 'Notes about the last run'
        out += ui.card(title, ui.table(['Account', 'What happened', 'Line in the log'], rows))
    if len(w['runs']) > 1:
        rows = [[when(r['at']), Html(pill(*STATES[r['state']])), took(r)] for r in w['runs']]
        out += ui.card('Runs', ui.table(['Started', 'State', 'Took'], rows))
    return out


def advice_card(w):
    why, new, no = advice(w)
    if not why:
        return ''
    body = ui.hint(' '.join(why))
    if no:
        body += ui.now(no) + link_line(whm('conf'))
    elif new:
        text = 'The copies go to %s. Nothing else is changed, and you can undo it under Settings.' % w['base']
        if not w['blind']:
            text = 'One backup of all accounts takes %s %s, and %s are free. %s' % (
                'up to' if w['guess'] else 'about',
                size(w['next']),
                size(around(w['base'])[0]),
                text,
            )
        rows = [[WORDS[k], spoken(k, w['conf'].get(k, '')), spoken(k, new[k])] for k in WORDS if k in new]
        button = ui.button(
            'settings',
            'Apply these settings',
            main=True,
            ask='Apply these backup settings? The first backup runs at the next planned time.',
        )
        body += ui.table(['Setting', 'Now', 'New'], rows) + ui.hint(text)
        body += ui.form('backups', ui.acts(button), shown=json.dumps(new, sort_keys=True))
    return ui.card('Recommended settings', body)


def where(w, d):
    """What is known about another destination"""
    name = TYPES.get(d['type'], d['type'])
    if not d['on']:
        return '%s, turned off%s' % (name, '. ' + core.hide(d['why']) if d['why'] else '')
    if d['logs']:
        return name + ', only for logs'
    if w['sent'] is None:
        return name + ', on. When a copy arrived is not known'
    times = [t for u, t in w['sent'].get(d['id'], {}).items() if u in w['users']]
    if not times:
        return name + ', on. No finished copy is recorded'
    text = '%s, on. Last copy sent %s' % (name, when(max(times)))
    r = last_run(w)
    n = sum(t >= r['at'] for t in times) if r else 0
    return text + (', %s since the last run began' % many(n, 'account') if n else '')


def tested(w, u, c):
    t = w['state']['tests'].get(key(u, c))
    if not t:
        return 'Not tested'
    if not t['ok']:
        return pill('bad', 'Damaged') + ' ' + esc(t.get('why', ''))
    if lacks(t):
        return pill('warn', 'Check') + ' ' + esc(lacks(t))
    text = '%s, %s' % (many(t['files'], 'file'), many(len(t['bases']), 'database'))
    return pill('good', 'Tested') + ' ' + esc(text)


def listed(w):
    if not w['there']:
        return ui.card(
            'Accounts',
            ui.hint(
                'The backup disk is not connected right now. cPanel connects it only while a backup runs, so the copies'
                ' cannot be shown.'
            ),
        )
    names = sorted(w['users'], key=lambda u: (w['judged'][u][0], u))
    out = ui.card(
        'Accounts',
        ui.table(
            ['Account', 'State', 'Last good backup', 'Age', 'Size', 'Copies'],
            [account_row(w, u) for u in names],
            find='Search account',
            empty='There are no accounts on this server.',
        )
        + link_line(whm('who')),
    )
    gone = sorted(u for u in w['copies'] if u not in w['users'])
    if gone:
        text = 'Copies are still here for %s. WHM can bring such an account back.' % some(gone, 20)
        out += ui.card('Accounts that no longer exist', ui.hint(text) + link_line(whm('all')))
    return out


def state_cell(w, u):
    return Html(w['judged'][u][1])


def size_cell(c):
    return 'Folder' if c['size'] is None else size(c['size'])


def account_row(w, u):
    last = w['judged'][u][3]
    n = sum(not c['part'] for c in w['copies'].get(u, []))
    facts = [date_of(last), ago(last['at']), size_cell(last)] if last else ['None', '', '']
    words = w['judged'][u][2]
    return [Html(account_link(u) + ui.now(words)), state_cell(w, u)] + facts + [str(n)]


def account(w, u):
    if u not in w['users']:
        raise Problem('Unknown account.')
    copies = w['copies'].get(u, [])
    whole = [c for c in copies if not c['part']]
    busy = (core.job('backups') or {}).get('running')
    out = '<p class="hint">%s</p>' % ui.page_link('backups', 'All accounts', tab='accounts')
    out += account_card(w, u, busy)
    if whole:
        out += ui.two(file_card(u, whole, busy), base_card(w, u, copies, whole, busy))
    out += copies_card(w, u, copies, busy)
    if whole:
        out += ui.card(
            'Bring the whole account back',
            ui.hint(
                'That replaces files, databases and mail of the account, so it is done on WHM\'s own page. For several'
                ' files or a folder use the second link.'
            )
            + '<div class="acts">%s %s</div>' % (whm('all'), whm('one')),
        )
    return out


def account_card(w, u, busy):
    a = w['users'][u]
    last = w['judged'][u][3]
    need, free, enough = room(u, a['disk'], w['base']) if w['there'] else (0, 0, False)
    if a['sized']:
        ask = 'It needs up to %s, and %s are free.' % (size(need), size(free))
    else:
        ask = 'Its size is measured first, because WHM does not know it. %s are free.' % size(free)
    ask = 'Back up %s now? It can take a long time for a big account. %s' % (u, ask)
    if not w['there']:
        text = 'The backup folder is not available right now.'
    elif enough:
        text = 'The copy goes to %s/%s and is checked afterwards. cPanel\'s own copies stay as they are.' % (
            w['base'],
            OWN,
        )
    else:
        text = 'There is not enough free space for a copy. It can need up to %s, and %s are free.' % (
            size(need),
            size(free),
        )
    facts = ui.facts([
        ('State', state_cell(w, u)),
        ('Last good backup', '%s, %s' % (date_of(last), ago(last['at'])) if last else 'None'),
        ('Disk space used', size(a['disk']) if a['sized'] else 'Not known'),
        ('Databases', some(bases(u), 12) or 'None'),
    ])
    button = ui.button('copy', 'Back up this account now', main=True, ask=ask, off=busy or not enough)
    return ui.card(u, facts + ui.form('backups', ui.acts(button), user=u) + ui.hint(text))


def copies_card(w, u, copies, busy):
    heads = ['Date', 'Kind', 'Size', 'Test', '']
    rows = [copy_row(w, u, c, busy) for c in copies]
    body = ui.table(heads, rows[:7], empty='There is no copy of this account on this server.')
    if len(rows) > 7:
        body += ui.more('%s more' % (len(rows) - 7), ui.table(heads, rows[7:]))
    return ui.card('Copies', body)


def copy_row(w, u, c, busy):
    facts = [date_of(c), ', '.join(c['kinds']), size_cell(c)]
    if c['part']:
        return facts + [Html(pill('grey', 'Not finished')), '']
    big = (c['size'] or 0) > GB
    button = ui.button(
        'test',
        'Test',
        off=busy,
        ask='Test this copy now? It is only read%s.'
        % (', which can take a while (%s)' % size(c['size']) if big else ''),
        label='Test the copy from ' + c['day'],
    )
    return facts + [Html(tested(w, u, c)), Html(ui.form('backups', button, user=u, id=c['id']))]


def choose_copy(whole):
    return ui.choose('id', 'Copy', [(c['id'], '%s, %s' % (date_of(c), ', '.join(c['kinds']).lower())) for c in whole])


GET_BACK = 'Nothing that is live is replaced. It goes into a new folder in the home folder of %s. Start?'


def file_card(u, whole, busy):
    form = ui.form(
        'backups',
        choose_copy(whole)
        + ui.field('path', 'File', '', wide=True, placeholder='public_html/index.php', maxlength='3000', required=True)
        + ui.acts(ui.button('file', 'Get this file', off=busy, ask=GET_BACK % u)),
        user=u,
    )
    return ui.card('Get one file back', form + ui.hint('The path starts in the home folder of the account.'))


def bases_of(w, u, copies):
    """The databases of an account now, and those that a test found in these copies."""
    found = set(bases(u))
    for c in copies:
        found.update(w['state']['tests'].get(key(u, c), {}).get('bases', []))
    return sorted(found)


def base_card(w, u, copies, whole, busy):
    found = bases_of(w, u, copies)
    if not found:
        body = ui.hint('This account has no database.')
    elif w['conf'].get('mysqlbackup') == 'dir':
        body = ui.hint(
            'The databases are saved as one whole folder and not per account, so a single one cannot be taken out here.'
        )
    else:
        body = ui.form(
            'backups',
            choose_copy(whole)
            + '<div class="fld wide">%s</div>' % ui.choose('base', 'Database', [(b, b) for b in found])
            + ui.acts(ui.button('base', 'Get this database', off=busy, ask=GET_BACK % u)),
            user=u,
        ) + ui.hint('You get a file. It is not imported, so the live database stays as it is.')
    return ui.card('Get one database back', body)


def ours(w):
    busy = (core.job('backups') or {}).get('running')
    rows = [made_row(w, m) for m in reversed(w['state']['made']) if m.get('done') or not busy]
    body = ui.table(
        ['Account', 'Date', 'Size', 'File', ''],
        rows,
        empty='None yet. Open an account and press Back up this account now.',
    )
    if rows:
        body += ui.hint(
            'The files are in %s/%s. They are not removed by cPanel. Delete them when you no longer need them. They'
            ' have cPanel\'s own format, so each cPanel server can restore them.' % (w['base'], OWN)
        )
    return ui.card('Copies made here', body)


def made_row(w, m):
    user = m['user']
    folder = os.path.basename(m['dir'])
    button = ui.button(
        'delete',
        'Delete',
        ask='Delete this copy of %s from %s for good? It cannot be brought back.' % (user, when(m['at'])),
        label='Delete the copy of ' + user,
    )
    done = m.get('done')
    return [
        account_link(user) if user in w['users'] else user,
        when(m['at']),
        size(m['size']) if done else Html(pill('warn', 'Not finished')),
        '%s/%s' % (folder, os.path.basename(m['path'])) if done else folder,
        Html(ui.form('backups', button, name=folder)),
    ]


def back_up_all():
    """Starts cPanel's own backup of every account. It works on in the background."""
    if not on(conf(), 'backupenable'):
        raise Problem('cPanel\'s own backups are off.')
    if running():
        raise Problem('A backup is already running.')
    core.run(
        'systemd-run',
        '--quiet',
        '--collect',
        '--unit=weareboss-backup',
        '-p',
        'Type=forking',
        '-p',
        'Nice=10',
        '/usr/local/cpanel/bin/backup',
        '--force',
        limit=60,
    )
    core.log('Backups: started the backup of all accounts')


def press(do, f):
    """Does what a button asks for and returns the page to load."""
    u = str(f.get('user') or '')
    if do == 'settings':
        settings(str(f.get('shown') or ''))
        return 'backups'
    if do == 'all':
        back_up_all()
        return 'backups'
    if do == 'delete':
        remove(str(f.get('name') or ''))
        return 'backups&tab=made'
    w = world()
    if u not in w['users']:
        raise Problem('Unknown account.')
    if do == 'copy':
        step = {'name': 'Back up ' + u, 'call': 'copy', 'args': [u]}
    else:
        step = copy_step(do, f, w, u)
    core.start('backups', [step])
    return 'backups&tab=account&user=' + ui.quote(u)


def copy_step(do, f, w, u):
    """The work for one of the buttons that need a copy."""
    c = pick(u, str(f.get('id') or ''), w)
    name = '%s, copy from %s' % (u, c['day'])
    if do == 'test':
        return {'name': 'Test ' + name, 'call': 'test', 'args': [u, c['id']]}
    if do == 'file':
        path = clean(str(f.get('path') or ''), pwd.getpwnam(u).pw_dir)
        return {'name': 'Get %s of %s' % (path, name), 'call': 'file', 'args': [u, c['id'], path]}
    if do == 'base':
        base = str(f.get('base') or '')
        if base not in bases_of(w, u, [c]) or not re.match(r'^[^/\x00-\x1f]{1,64}$', base):
            raise Problem('This database is not part of the copy.')
        return {'name': 'Get database %s of %s' % (base, name), 'call': 'base', 'args': [u, c['id'], base]}
    raise Problem('Unknown button.')


def page(req):
    f = req['form']
    if req['do']:
        return {'go': press(req['do'], f)}
    tab = f.get('tab') if f.get('tab') in ('accounts', 'made', 'account') else 'overview'
    w = world()
    if tab == 'overview':
        body = overview(w)
    elif tab == 'accounts':
        body = listed(w)
    elif tab == 'made':
        body = ours(w)
    else:
        body = account(w, str(f.get('user') or ''))
    return {'tab': 'accounts' if tab == 'account' else tab, 'html': ui.progress(core.job('backups')) + body}


JOBS = {'copy': make, 'test': test, 'file': file_back, 'base': base_back}
UNDO = {'settings': unset}
if __name__ == '__main__':
    core.serve(page, issues=issues, jobs=JOBS, undo=UNDO)
