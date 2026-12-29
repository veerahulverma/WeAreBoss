#!/usr/libexec/platform-python
"""WeAreBoss: the security settings of the Protection page.
Every state shown is read from the server itself, so settings made before WeAreBoss count too.
The first value found is kept in guard.json, so Turn off brings it back.
Commands: status | setup (JSON on stdin) | off ID | scan | testmail | ports (JSON on stdin) | ports-keep | ports-undo
Used by the server itself: job | uninstall"""

import sys

sys.dont_write_bytecode = True  # the updater compares this folder with GitHub
import os, json, re, time, glob, pwd, shutil, socket, tempfile, functools, subprocess
from concurrent.futures import ThreadPoolExecutor

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import tasks
import core
from tasks import Problem, run, read, save, put, lock, log, contact

os.environ['HOME'] = '/root'  # MySQL reads root's sign-in file from there
HOME = '/usr/local/cpanel/whostmgr/docroot/cgi/weareboss'
ME = HOME + '/guard.py'
STATE = tasks.DIR + '/guard.json'
JOB = tasks.DIR + '/job.json'
TRIAL = tasks.DIR + '/ports.json'
SCAN = HOME + '/scan.sh'
ALERT = HOME + '/alert.py'
CRON = '/etc/cron.d/weareboss-scan'
CPCONF = '/var/cpanel/cpanel.config'
UPCONF = '/etc/cpupdate.conf'
MYCNF = '/etc/my.cnf'
DOVECOT = '/var/cpanel/conf/dovecot/main'
EA4 = '/etc/cpanel/ea4/ea4.conf'
ALIASES = '/etc/valiases'
REALIP = '/etc/apache2/conf.d/weareboss-realip.conf'
SCRIPTS = '/usr/local/cpanel/scripts/'
AV = 'imunify-antivirus'
AVURL = 'https://repo.imunify360.cloudlinux.com/defence360/'
AVKEY = '9EE467641C635726A184D64B8C55A6628608CB71'
REFUSE = ':fail: No Such User Here'
MINUTES = 5
UNIT = 'weareboss-setup'
TIMER = 'weareboss-ports-undo'


def text(path):
    try:
        with open(path, newline='') as f:
            return f.read()
    except FileNotFoundError:
        return ''


def rewrite(path, new):
    """Same owner and mode as before."""
    st = os.stat(path)
    put(path + '.wab', new, st.st_mode & 0o777)
    os.chown(path + '.wab', st.st_uid, st.st_gid)
    os.rename(path + '.wab', path)


api = core.api


def state():
    s = read(STATE, {})
    s.setdefault('before', {})
    s.setdefault('to', '')
    s.setdefault('at', '02:00')
    return s


def remember(key, value):
    s = state()
    if key not in s['before']:
        s['before'][key] = value
        save(STATE, s)


def forget(key, default=None):
    s = state()
    v = s['before'].pop(key, default)
    save(STATE, s)
    return v


def setting(key, value):
    s = state()
    s[key] = value
    save(STATE, s)


def installed(package):
    return subprocess.run(['rpm', '-q', package], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode == 0


def dnf(*packages):
    run('dnf', '-y', 'install', *packages, limit=1200)


def many(n, one, more=None):
    return '%d %s' % (n, one if n == 1 else more or one + 's')


def day(t):
    return time.strftime('%d %b %Y, %H:%M', time.localtime(t)).lstrip('0')


def has_av():
    return os.path.exists('/usr/bin/' + AV)


def av(*args):
    said = run(AV, *args, '--json')
    return json.JSONDecoder().raw_decode(said, said.index('{'))[0]  # a warning can stand before the answer


def fetch(url, path):
    run('curl', '-fsSL', '--retry', '2', '-m', '60', '-o', path, url, limit=200)


def av_look():
    if installed('imunify360-firewall'):
        return 'na', 'Imunify360 is installed and has its own scanner.'
    return ('on', '') if has_av() else ('missing', '')


def av_on(_=None):
    """The vendor's installer runs only with a valid signature from the vendor's key."""
    if has_av():
        return
    if av_look()[0] == 'na':
        raise Problem(av_look()[1])
    w = tempfile.mkdtemp(prefix='wab')
    try:
        for n in ('imav-deploy.sh', 'imav-deploy.sh.sig', 'RPM-GPG-KEY-CloudLinux'):
            fetch(AVURL + n, w + '/' + n)
        os.mkdir(w + '/gpg', 0o700)
        gpg = ['gpg', '--homedir', w + '/gpg', '--batch']
        run(*(gpg + ['--quiet', '--import', w + '/RPM-GPG-KEY-CloudLinux']))
        said = run(*(gpg + ['--status-fd', '1', '--verify', w + '/imav-deploy.sh.sig', w + '/imav-deploy.sh']))
        if not re.search(r'^\[GNUPG:\] VALIDSIG %s ' % AVKEY, said, re.M):
            raise Problem('The ImunifyAV installer is not signed by CloudLinux, so it was not run.')
        run('bash', w + '/imav-deploy.sh', '-y', limit=2400)
    finally:
        shutil.rmtree(w, ignore_errors=True)


def crontab():
    p = subprocess.run(['crontab', '-l'], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    return p.stdout.decode('utf-8', 'replace') if p.returncode == 0 else ''


def old_scans():
    """Lines in root's crontab that start an ImunifyAV scan themselves or through a script."""
    out = []
    mark = re.compile(r'imunify-antivirus\s+malware\s+(user|on-demand)\s+(scan|start)')
    for l in crontab().splitlines():
        if l.strip().startswith('#') or not l.strip():
            continue
        files = [p for p in re.findall(r'(?<![\w>])/[\w./-]+', l) if os.path.isfile(p) and os.path.getsize(p) < 100000]
        if mark.search(l) or any(mark.search(open(p, errors='replace').read()) for p in files):
            out.append(l)
    return out


def scan_look():
    if not has_av():
        return (
            ('na', 'Imunify360 scans on its own.')
            if av_look()[0] == 'na'
            else ('off', 'Needs ImunifyAV. It is installed first.')
        )
    try:
        seen = av('malware', 'on-demand', 'list', '--limit', '200').get('items') or []
        last = [i['completed'] for i in seen if i.get('completed')]
        busy_now = any(i.get('scan_status') in ('running', 'queued') for i in seen)
        found = av('malware', 'malicious', 'list', '--limit', '1').get('max_count', 0)
        said = (
            'A scan is running now. ' if busy_now else 'Last scan: %s. ' % day(max(last)) if last else 'No scan yet. '
        ) + (many(found, 'file') + ' to check on the Malware page.' if found else 'Nothing harmful listed.')
    except (Problem, ValueError, KeyError):
        said = 'ImunifyAV does not answer right now.'
    old = old_scans()
    if os.path.exists(CRON):
        return (
            ('part', 'An older scan job also runs. Press Save to remove it.')
            if old
            else ('on', 'Every day at %s. %s' % (state()['at'], said))
        )
    if old:
        return 'old', 'An older job in the root crontab does this. Move it here to control it from this page. ' + said
    return 'off', said


def clock(v):
    if not re.match(r'^([01]\d|2[0-3]):[0-5]\d$', v or ''):
        raise Problem('Choose a time like 02:00.')
    return v


def scan_on(at=None):
    at = clock(at or state()['at'])
    av_on()
    put(
        CRON,
        '# Written by WeAreBoss. Change it in WHM > Plugins > WeAreBoss\n%d %d * * * root [ -f %s ] && bash %s'
        ' >/dev/null 2>&1\n' % (int(at[3:]), int(at[:2]), SCAN, SCAN),
        0o644,
    )
    setting('at', at)
    old = old_scans()
    if old:
        now = crontab()
        put(tasks.DIR + '/crontab.before', now, 0o600)
        new = ''.join(l for l in now.splitlines(True) if l.rstrip('\n') not in old)
        p = subprocess.run(['crontab', '-'], input=new.encode())
        if p.returncode:
            raise Problem('The older job could not be removed from the root crontab.')
        log('Daily scan: took over the older job: ' + ' | '.join(old))


def scan_off():
    if os.path.exists(CRON):
        os.unlink(CRON)
    if old_scans():
        raise Problem('An older job in the root crontab still starts a scan. Move it here first.')


def scan_now():
    if not has_av():
        raise Problem('ImunifyAV is not installed.')
    run(AV, 'malware', 'user', 'scan')
    log('Malware scan: started by hand')


EVENTS = ('USER_SCAN_MALWARE_FOUND', 'CUSTOM_SCAN_MALWARE_FOUND')


def hooks():
    r = av('notifications-config', 'show')['items']['rules']
    return {
        e: [s for s in r.get(e, {}).get('SCRIPT', {}).get('scripts', []) if r[e]['SCRIPT'].get('enabled')]
        for e in EVENTS
    }


def set_hooks(want):
    run(
        AV,
        'notifications-config',
        'update',
        json.dumps({'rules': {e: {'SCRIPT': {'enabled': bool(s), 'scripts': s}} for e, s in want.items()}}),
    )


def alert_to():
    return state()['to'] or contact()


def alert_look():
    if not has_av():
        return (
            ('na', 'Imunify360 has its own notifications.')
            if av_look()[0] == 'na'
            else ('off', 'Needs ImunifyAV. It is installed first.')
        )
    h = hooks()
    mine = [ALERT in s for s in h.values()]
    if all(mine):
        return ('on', 'Goes to ' + alert_to()) if alert_to() else ('part', 'No address is set, so nothing is sent.')
    return 'off', 'Would go to ' + (alert_to() or 'nobody. Fill in an address.')


def address(v):
    v = (v or '').strip()
    if v and not re.match(r'^[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(\.[A-Za-z0-9-]+)+$', v):
        raise Problem('This is not an email address.')
    return v


def alert_on(to=None):
    to = address(to)
    av_on()
    h = hooks()
    if to:
        setting('to', '' if to == contact() else to)
    if not alert_to():
        raise Problem('Fill in an email address, or set one in WHM > Basic WebHost Manager Setup.')
    set_hooks({e: [p for p in s if p != ALERT] + [ALERT] for e, s in h.items()})


def alert_off():
    set_hooks({e: [p for p in s if p != ALERT] for e, s in hooks().items()})


def tweaks():
    return dict((l.split('=', 1) + [''])[:2] for l in text(CPCONF).splitlines() if l and not l.startswith('#'))


def tweak(want, default, said):
    keys = sorted(want)

    def look():
        now = tweaks()
        n = sum(now.get(k) == want[k] for k in keys)
        return ('on' if n == len(keys) else 'part' if n else 'off'), said[n == len(keys)]

    def on(_=None):
        now = tweaks()
        remember('tweak:' + keys[0], {k: now.get(k, default[k]) for k in keys})
        for k in keys:
            api('set_tweaksetting', 'key=' + k, 'value=' + want[k])

    def off():
        old = forget('tweak:' + keys[0], default)
        if old == want:
            old = default
        for k in keys:
            api('set_tweaksetting', 'key=' + k, 'value=' + old[k])

    return look, on, off


def limit_now():
    v = tweaks().get('maxemailsperhour', '')
    return int(v) if v.isdigit() else 0


def limit_look():
    n = limit_now()
    return ('on', '%d emails an hour for each domain' % n) if n else ('off', 'No limit')


def limit_on(v=None):
    v = str(v or limit_now() or 100)
    if not re.match(r'^[1-9]\d{0,5}$', v):
        raise Problem('The email limit has to be a whole number above 0.')
    remember('limit', tweaks().get('maxemailsperhour', ''))
    api('set_tweaksetting', 'key=maxemailsperhour', 'value=' + v)


def limit_off():
    forget('limit')
    api('set_tweaksetting', 'key=maxemailsperhour', 'value=0')


def strength_look():
    d = api('getminimumpasswordstrengths')
    low = [k for k, v in d.items() if int(v or 0) < 65]
    return (
        ('on', 'Every password needs a strength of %d or more' % min(int(v) for v in d.values()))
        if not low
        else ('off', '%d of %d kinds of password may be weaker than 65' % (len(low), len(d)))
    )


def strength_on(_=None):
    d = api('getminimumpasswordstrengths')
    remember('strength', d)
    api('setminimumpasswordstrengths', *['%s=%d' % (k, max(65, int(v or 0))) for k, v in d.items()])


def strength_off():
    d = api('getminimumpasswordstrengths')
    old = forget('strength', {})
    if min([int(v or 0) for v in old.values()] or [65]) >= 65:
        old = {}
    api('setminimumpasswordstrengths', *['%s=%s' % (k, old.get(k, 50)) for k in d])


UP = {'UPDATES': 'daily', 'RPMUP': 'daily', 'SARULESUP': 'daily'}


def upconf():
    return dict(l.split('=', 1) for l in text(UPCONF).splitlines() if '=' in l and not l.startswith('#'))


def set_upconf(new):
    t = text(UPCONF)
    for k, v in new.items():
        t = (
            re.sub(r'(?m)^%s=.*$' % k, '%s=%s' % (k, v), t)
            if re.search(r'(?m)^%s=' % k, t)
            else t.rstrip('\n') + '\n%s=%s\n' % (k, v)
        )
    rewrite(UPCONF, t)


def up_look():
    now = upconf()
    n = sum(now.get(k) == v for k, v in UP.items())
    v = text('/usr/local/cpanel/version').strip()
    return 'on' if n == 3 else 'part' if n else 'off', 'cPanel %s. %s' % (
        v,
        'cPanel, the system and spam rules update every day.' if n == 3 else '%d of 3 updates are automatic.' % n,
    )


def up_on(_=None):
    if not os.path.exists(UPCONF):
        raise Problem('This server has no cPanel update settings file.')
    now = upconf()
    remember('updates', {k: now.get(k, 'manual') for k in UP})
    set_upconf(UP)


def up_off():
    old = forget('updates', {})
    set_upconf({k: 'manual' for k in UP} if not old or old == UP else old)


kernel = tweak(
    {'rpmup_allow_kernel': '1'},
    {'rpmup_allow_kernel': '0'},
    ('Kernel updates are left out.', 'New kernels are installed. The server never restarts on its own.'),
)


def kernel_look():
    st, said = kernel[0]()
    try:
        need = core.needs_reboot()
    except Problem:
        need = False
    return st, said + (
        ' A restart is waiting. Choose a quiet time for it in WHM > Graceful Server Reboot.'
        if need
        else ' No restart is waiting.'
    )


LOCAL = {'bind-address': '127.0.0.1', 'local_infile': '0'}


def sql(q):
    rows = run('mysql', '-N', '-B', '-e', q).splitlines()
    return [l.split('\t') for l in rows if not l.startswith(('mysql: ', 'WARNING: '))]


def remote_db():
    p = read('/var/cpanel/mysql/remote_profiles/profiles.json', {})
    a = [v for v in p.values() if isinstance(v, dict) and v.get('active')] if isinstance(p, dict) else []
    return any(v.get('mysql_host') not in (None, '', 'localhost', '127.0.0.1') for v in a)


def db_vars():
    bind, infile = sql('select @@bind_address, @@local_infile')[0]
    return [b.strip() for b in bind.split(',')], infile


def db_look():
    if remote_db():
        return 'na', 'WHM uses a database on another server.'
    bind, infile = db_vars()
    inside = all(b in ('127.0.0.1', '::1', 'localhost') for b in bind)
    if inside and infile == '0':
        return 'on', 'Answers on this server only. Client file loading is off.'
    return 'part' if inside or infile == '0' else 'off', '%s Client file loading is %s.' % (
        'Answers on this server only.' if inside else 'Answers other servers too.',
        'off' if infile == '0' else 'on',
    )


def cnf(t, new):
    """Sets or removes (None) lines in the [mysqld] section and leaves everything else as it is."""
    out = []
    part = ''
    spot = None
    names = {k.replace('_', '-') for k in new}
    for l in t.splitlines(True):
        m = re.match(r'\s*\[([^\]]+)\]', l)
        if m:
            part = m.group(1).strip()
        elif part == 'mysqld' and re.split(r'[\s=#;]', l.strip() or '#', 1)[0].replace('_', '-') in names:
            continue
        out.append(l if l.endswith('\n') else l + '\n')
        if m and part == 'mysqld' and spot is None:
            spot = len(out)
    add = ['%s=%s\n' % (k, v) for k, v in new.items() if v is not None]
    if add and spot is None:
        out.append('\n[mysqld]\n')
        spot = len(out)
    if add:
        out[spot:spot] = add
    return ''.join(out)


def cnf_now(t):
    now = dict.fromkeys(LOCAL)
    part = ''
    for l in t.splitlines():
        m = re.match(r'\s*\[([^\]]+)\]', l)
        if m:
            part = m.group(1).strip()
            continue
        m = re.match(r'\s*([\w-]+)\s*(?:=\s*(.*?))?\s*$', l)
        if m and part == 'mysqld':
            for k in now:
                if m.group(1).replace('_', '-') == k.replace('_', '-'):
                    now[k] = m.group(2)
    return now


def db_write(new):
    old = text(MYCNF)
    t = cnf(old, new)
    if t == old:
        return
    shutil.copy2(MYCNF, tasks.DIR + '/my.cnf.before')
    os.chmod(tasks.DIR + '/my.cnf.before', 0o600)

    def restart():
        run(SCRIPTS + 'restartsrv_mysql', limit=240)
        for i in range(30):
            try:
                return db_vars()
            except Problem:
                time.sleep(2)
        raise Problem('The database did not start.')

    rewrite(MYCNF, t)
    try:
        return restart()
    except Problem as e:
        rewrite(MYCNF, old)
        restart()
        raise Problem('The database did not accept this, so the earlier settings are back. %s' % e)


def db_on(_=None):
    if remote_db():
        raise Problem(db_look()[1])
    mine = {'localhost', '127.0.0.1', '::1', socket.gethostname().lower()} | set(run('hostname', '-I').split())
    far = sorted(
        {'%s from %s' % (u, h) for u, h in sql('select User, Host from mysql.user') if h.lower() not in mine and u}
    )
    live = sorted(
        {h.rsplit(':', 1)[0] for h, in sql("select Host from information_schema.processlist where Host<>''")}
        - mine
        - {'localhost'}
    )
    if live:
        raise Problem(
            'Other servers are connected to the database right now: %s. Nothing was changed.' % ', '.join(live[:5])
        )
    if far:
        raise Problem(
            'These database users may sign in from another server: %s%s. Remove that access first if nobody needs it.'
            ' Nothing was changed.' % (', '.join(far[:5]), ' and %d more' % (len(far) - 5) if len(far) > 5 else '')
        )
    if db_look()[0] == 'on':
        return
    remember('mysql', cnf_now(text(MYCNF)))
    db_write(LOCAL)


def db_off():
    old = forget('mysql', dict.fromkeys(LOCAL))
    db_write(old)


def tls_key(t):
    """cPanel renamed this setting. Returns the name used here and the value that means safe."""
    return (
        ('auth_allow_cleartext', 'no')
        if re.search(r'(?m)^auth_allow_cleartext:', t) or not re.search(r'(?m)^disable_plaintext_auth:', t)
        else ('disable_plaintext_auth', 'yes')
    )


def tls_now():
    t = text(DOVECOT)
    k, safe = tls_key(t)
    m = re.search(r"(?m)^%s:\s*'?(\w+)" % k, t)
    return m.group(1) if m else ''


def tls_look():
    if not os.path.exists(DOVECOT):
        return 'na', 'Dovecot settings were not found.'
    return (
        ('on', 'Mail apps have to use an encrypted connection.')
        if tls_now() == tls_key(text(DOVECOT))[1]
        else ('off', 'A mail app may send its password without encryption.')
    )


def tls_write(v):
    old = text(DOVECOT)
    k = tls_key(old)[0]
    line = "%s: '%s'" % (k, v)
    new = (
        re.sub(r'(?m)^%s:.*$' % k, line, old)
        if re.search(r'(?m)^%s:' % k, old)
        else old.rstrip('\n') + '\n' + line + '\n'
    )

    def use():
        run(SCRIPTS + 'builddovecotconf')
        run(SCRIPTS + 'restartsrv_dovecot', limit=120)

    rewrite(DOVECOT, new)
    try:
        use()
    except Problem:
        rewrite(DOVECOT, old)
        use()
        raise


def tls_on(_=None):
    remember('mailtls', tls_now())
    tls_write(tls_key(text(DOVECOT))[1])


def tls_off():
    forget('mailtls')
    tls_write({'no': 'yes', 'yes': 'no'}[tls_key(text(DOVECOT))[1]])


def catchalls():
    """Domains whose mail for unknown names goes to the account's own mailbox. Real forwards are left alone."""
    out = {}
    total = 0
    for p in sorted(glob.glob(ALIASES + '/*')):
        if not re.match(r'^[a-z0-9.-]+$', os.path.basename(p)) or os.path.islink(p):
            continue
        total += 1
        m = re.search(r'(?m)^\*:[ \t]*(\S+)[ \t]*$', text(p))
        if m and m.group(1) == pwd.getpwuid(os.stat(p).st_uid).pw_name:
            out[os.path.basename(p)] = m.group(1)
    return out, total


def unknown_look():
    left, total = catchalls()
    new = tweaks().get('defaultmailaction') == 'fail'
    if not left and new:
        return 'on', 'Mail to an address that does not exist is refused on all domains, new ones too.'
    said = (
        '%d of %d domains collect it: %s%s.'
        % (len(left), total, ', '.join(list(left)[:4]), ' and more' if len(left) > 4 else '')
        if left
        else 'All domains refuse it.'
    )
    return 'off' if left and len(left) == total else 'part', said + ('' if new else ' New domains collect it.')


def unknown_on(_=None):
    left, _t = catchalls()
    s = state()
    b = s['before'].setdefault('unknown', {'new': tweaks().get('defaultmailaction', 'localuser'), 'domains': {}})
    b['domains'].update(left)
    save(STATE, s)
    for d in left:
        rewrite('%s/%s' % (ALIASES, d), re.sub(r'(?m)^\*:.*$', '*: ' + REFUSE, text('%s/%s' % (ALIASES, d))))
    api('set_tweaksetting', 'key=defaultmailaction', 'value=fail')


def unknown_off():
    b = forget('unknown', {'new': 'localuser', 'domains': {}})
    for d, user in b['domains'].items():
        p = '%s/%s' % (ALIASES, d)
        t = text(p)
        if '*: ' + REFUSE in t:
            rewrite(p, t.replace('*: ' + REFUSE, '*: ' + user))
    api('set_tweaksetting', 'key=defaultmailaction', 'value=' + ('localuser' if b['new'] == 'fail' else b['new']))


def phps():
    return [p[: -len('/usr/bin/php')] for p in sorted(glob.glob('/opt/cpanel/ea-php*/root/usr/bin/php'))]


@functools.lru_cache(None)
def php_ini():
    ask = (
        'echo json_encode(array_map(function($k){$v=ini_get($k);return'
        ' $v!==false&&$v!==""&&$v!=="0"&&strtolower($v)!=="off";},%s));'
    )
    keys = ['session.cookie_httponly', 'zend.exception_ignore_args', 'expose_php']
    out = {}
    for r in phps():
        p = subprocess.run(
            [r + '/usr/bin/php', '-r', ask % json.dumps(keys)],
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            timeout=20,
        )
        try:
            out[r] = dict(zip(keys, json.loads(p.stdout.decode().strip().splitlines()[-1])))
        except (ValueError, IndexError):
            out[r] = {}
    return out


def php_reload():
    php_ini.cache_clear()
    run(SCRIPTS + 'restartsrv_apache_php_fpm', limit=120)
    tasks.reload_apache()


def php_item(key, want, name, note):
    fits = lambda r: key != 'zend.exception_ignore_args' or int(re.search(r'ea-php(\d+)', r).group(1)) >= 74
    path = lambda r: '%s/etc/php.d/%s' % (r, name)

    def look():
        have = {r: v for r, v in php_ini().items() if fits(r)}
        n = sum(v.get(key) == want for v in have.values())
        if not have:
            return 'na', 'No PHP version of cPanel was found.'
        return 'on' if n == len(have) else 'part' if n else 'off', '%d of %s' % (n, many(len(have), 'PHP version'))

    def on(_=None):
        for r in filter(fits, phps()):
            put(path(r), '; Written by WeAreBoss: %s\n%s = %s\n' % (note, key, 'On' if want else 'Off'), 0o644)
        php_reload()

    def off():
        for r in phps():
            if os.path.exists(path(r)):
                os.unlink(path(r))
        php_reload()

    return look, on, off


cookie = php_item('session.cookie_httponly', True, 'zz-session-cookie.ini', 'page scripts cannot read login cookies')
argsoff = php_item(
    'zend.exception_ignore_args',
    True,
    'zz-hide-args-in-errors.ini',
    'keeps passwords and other values out of error reports',
)
expose = php_item('expose_php', False, 'zz-hide-version.ini', 'hides the PHP version')
QUIET = {'servertokens': 'ProductOnly', 'serversignature': 'Off', 'traceenable': 'Off'}
LINKS = {'symlink_protect': 'On'}


def ea4():
    return read(EA4, {})


def ea4_write(new):
    old = text(EA4)
    d = json.loads(old)
    if all(d.get(k) == v for k, v in new.items()):
        return
    d.update(new)
    rewrite(EA4, json.dumps(d, indent=3, sort_keys=True, separators=(',', ' : ')) + '\n')

    def use():
        run(SCRIPTS + 'rebuildhttpdconf', limit=120)
        tasks.reload_apache()

    try:
        use()
    except Problem:
        rewrite(EA4, old)
        use()
        raise


def quiet_look():
    a = sum(ea4().get(k) == v for k, v in QUIET.items())
    p, said = expose[0]()
    if a == 3 and p in ('on', 'na'):
        st = 'on'
    elif not a and p == 'off':
        st = 'off'
    else:
        st = 'part'
    return st, (
        'Apache and PHP do not say which version they are.'
        if st == 'on'
        else 'Hidden: Apache %d of 3 settings, PHP %s.' % (a, said)
    )


def quiet_on(_=None):
    remember('quiet', {k: ea4().get(k) for k in QUIET})
    ea4_write(QUIET)
    if expose[0]()[0] not in ('on', 'na'):
        expose[1]()


def quiet_off():
    old = forget('quiet', {})
    plain = {'servertokens': 'Full', 'serversignature': 'On', 'traceenable': 'On'}
    ea4_write({k: old.get(k) if old.get(k) not in (None, QUIET[k]) else plain[k] for k in QUIET})
    expose[2]()


def links_look():
    return (
        ('on', 'Apache does not follow a shortcut file into another account.')
        if ea4().get('symlink_protect') == 'On'
        else ('off', 'One account can open files of another through a shortcut file.')
    )


def links_on(_=None):
    ea4_write(LINKS)


def links_off():
    ea4_write({'symlink_protect': 'Off'})


def active(unit):
    return subprocess.run(['systemctl', 'is-active', '--quiet', unit]).returncode == 0


def fwd_look():
    if active('firewalld'):
        return 'on', ''
    for u, n in (
        ('csf', 'CSF'),
        ('iptables', 'The iptables service'),
        ('nftables', 'The nftables service'),
        ('ufw', 'ufw'),
    ):
        if active(u):
            return (
                'na',
                n
                + ' already manages the firewall here. Two would block each other, so Access and Open ports cannot'
                ' be used.',
            )
    return ('off', 'Installed, but not running.') if installed('firewalld') else ('missing', '')


def fwd_on(_=None):
    """Every port that a program uses now is opened before the start, so turning it on closes nothing in use."""
    st, said = fwd_look()
    if st == 'on':
        return
    if st == 'na':
        raise Problem(said)
    if st == 'missing':
        dnf('firewalld')
    off = lambda *a: run('firewall-offline-cmd', *a)
    zone = '--zone=' + off('--get-default-zone').split()[-1]
    want = {'%s/%s' % (p, k) for p, kinds in listening().items() for k in kinds} | {p + '/tcp' for p in ssh_ports()}
    if '21/tcp' in want:
        want.add('49152-65534/tcp')
    for p in sorted(want):
        off(zone, '--add-port=' + p)
    have = set(off(zone, '--list-ports').split())
    if not {p + '/tcp' for p in ssh_ports()} <= have:
        raise Problem('The SSH port could not be opened first, so the firewall was not started.')
    run('systemctl', 'unmask', 'firewalld')
    run('systemctl', 'enable', '--now', 'firewalld', limit=120)


def realip_on_disk():
    return any(
        re.search(r'(?m)^\s*RemoteIPHeader\s', text(p))
        for p in glob.glob('/etc/apache2/conf.d/*.conf') + glob.glob('/etc/apache2/conf.d/includes/*.conf')
    )


def realip_look():
    if module_look()[0] == 'on' and realip_on_disk():
        return 'on', 'Logs and blocks use the address of the real visitor, not of Cloudflare.'
    return 'off', 'Every visitor through Cloudflare looks like Cloudflare.'


def module_look():
    return ('on', '') if glob.glob('/etc/apache2/modules/mod_remoteip.so') else ('missing', '')


def module_on(_=None):
    if module_look()[0] != 'on':
        dnf('ea-apache24-mod_remoteip')


def realip_on(_=None):
    module_on()
    if realip_on_disk():
        return
    nets = sorted(cf_list(4) | cf_list(6))
    put(
        REALIP,
        '# Written by WeAreBoss. The daily Cloudflare update keeps this list current\n<IfModule remoteip_module>\n   '
        ' RemoteIPHeader CF-Connecting-IP\n%s</IfModule>\n'
        % ''.join('    RemoteIPTrustedProxy %s\n' % n for n in nets),
        0o644,
    )
    try:
        tasks.reload_apache()
    except Problem:
        os.unlink(REALIP)
        raise


def realip_off():
    if not os.path.exists(REALIP):
        raise Problem('This was set up outside WeAreBoss, so it is not changed here.')
    if ports_now()['cf']:
        raise Problem('Ports 80 and 443 only accept Cloudflare, so this has to stay on.')
    os.unlink(REALIP)
    tasks.reload_apache()


def cfd_look():
    return ('on', '') if shutil.which('cloudflared') else ('missing', '')


def cfd_on(_=None):
    if shutil.which('cloudflared'):
        return
    repo = '/etc/yum.repos.d/cloudflared.repo'
    if not os.path.exists(repo):
        put(
            repo,
            '[cloudflared-stable]\nname=cloudflared-stable\nbaseurl=https://pkg.cloudflare.com/cloudflared/rpm\nenabled=1\ntype=rpm\ngpgcheck=1\ngpgkey=https://pkg.cloudflare.com/cloudflare-ascii-pubkey.gpg\n',
            0o644,
        )
    dnf('cloudflared')


WEB = ('80', '443')
NAMES = {
    '22': 'SSH',
    '25': 'incoming mail',
    '53': 'DNS',
    '80': 'websites',
    '443': 'websites',
    '110': 'mail apps',
    '143': 'mail apps',
    '465': 'mail apps',
    '587': 'mail apps',
    '993': 'mail apps',
    '995': 'mail apps',
    '4190': 'mail filters',
    '21': 'FTP',
    '2077': 'Web Disk',
    '2078': 'Web Disk',
    '2082': 'cPanel',
    '2083': 'cPanel',
    '2086': 'WHM',
    '2087': 'WHM',
    '2095': 'webmail',
    '2096': 'webmail',
    '3306': 'database',
}


def fw(*a):
    return run('firewall-cmd', *a).strip()


def ssh_ports():
    return re.findall(r'(?m)^port (\d+)', run('sshd', '-T')) or ['22']


def cf_rules():
    out = []
    for v in (4, 6):
        for p in WEB:
            out.append(
                'rule priority="-10" family="ipv%d" source ipset="cloudflare%d" port port="%s" protocol="tcp" accept'
                % (v, v, p)
            )
            out.append('rule priority="-5" family="ipv%d" port port="%s" protocol="tcp" drop' % (v, p))
    return out


def snap(*perm):
    return {
        'services': sorted(fw(*perm, '--list-services').split()),
        'ports': sorted(fw(*perm, '--list-ports').split()),
        'rich': sorted(l.strip() for l in fw(*perm, '--list-rich-rules').splitlines() if l.strip()),
    }


def listening():
    """Ports that programs offer to the outside. High UDP ports are answers to this server's own questions."""
    out = {}
    for l in run('ss', '-Hlntu').splitlines():
        f = l.split()
        host, port = f[4].rsplit(':', 1)
        if re.match(r'^(127\.|\[::1\]|::1|\[::ffff:127\.)', host) or f[0] == 'udp' and int(port) > 1023:
            continue
        out.setdefault(port, set()).add(f[0])
    return out


def ports_now():
    try:
        s = snap()
    except Problem:
        return {'ready': False, 'cf': False, 'left': 0}
    n = {
        'ready': fw('--get-default-zone') != 'trusted' and not re.search(r'target: ACCEPT', fw('--list-all')),
        'ssh': ssh_ports(),
        'services': [x for x in s['services'] if x != 'dhcpv6-client'],
    }
    n['open'] = sorted(
        (p[:-4] if p.endswith('/tcp') else p for p in s['ports']), key=lambda p: int(re.match(r'\d+', p).group())
    )
    accept = {
        (m.group(1))
        for m in (re.search(r'source ipset="cloudflare[46]" port port="(\d+)" .*accept$', r) for r in s['rich'])
        if m
    }
    n['cf'] = set(WEB) <= accept
    n['extra'] = [r for r in s['rich'] if r.endswith('accept') and r not in cf_rules()]
    n['locked'] = n['ready'] and not n['services']
    n['listening'] = [
        {'port': p, 'name': NAMES.get(p, 'SSH' if p in n['ssh'] else '')} for p in sorted(listening(), key=int)
    ]
    n['realip'] = realip_look()[0] == 'on'
    t = read(TRIAL, {})
    n['left'] = max(0, int(t.get('until', 0) - time.time()))
    n['undo'] = bool(t.get('kept')) and not n['left']
    return n


def move(old, new, *perm):
    """Opens first and closes last, so nothing that stays open is cut in between."""
    flag = {'services': 'service', 'ports': 'port', 'rich': 'rich-rule'}
    for verb, a, b in (('add', new, old), ('remove', old, new)):
        for k, f in flag.items():
            for x in a[k]:
                if x not in b[k]:
                    fw(*perm, '--%s-%s=%s' % (verb, f, x))


def cf_list(v):
    nets = {
        l.strip()
        for l in run('curl', '-fsSL', '--retry', '3', '-m', '20', '%s%d/' % (tasks.BASE, v), limit=100).splitlines()
        if l.strip()
    }
    few, wide = tasks.LIMITS[v]
    import ipaddress

    try:
        ok = len(nets) >= few and all(n.version == v and n.prefixlen >= wide for n in map(ipaddress.ip_network, nets))
    except ValueError:
        ok = False
    if not ok:
        raise Problem('The IPv%d list from Cloudflare looks wrong, so it was not used.' % v)
    return nets


def cf_sets():
    if tasks.ready():
        return
    lists = {v: cf_list(v) for v in (4, 6)}
    have = fw('--permanent', '--get-ipsets').split()
    for v, nets in lists.items():
        name = 'cloudflare%d' % v
        if name not in have:
            fw('--permanent', '--new-ipset=' + name, '--type=hash:net', '--family=inet' + ('6' if v == 6 else ''))
        for n in sorted(nets):
            fw('--permanent', '--ipset=' + name, '--add-entry=' + n)
    fw('--reload')


def ports_try(want):
    if read(TRIAL, {}).get('until', 0) > time.time():
        raise Problem('A port change is still waiting for your answer.')
    if not ports_now()['ready']:
        raise Problem('firewalld is not running, or its default zone accepts everything.')
    wish = [w for w in re.split(r'[\s,]+', str(want.get('open', ''))) if w]
    ports = set()
    for w in wish + ssh_ports():  # SSH can never be left out
        m = re.match(r'^(\d{1,5})(?:-(\d{1,5}))?(?:/(tcp|udp))?$', w)
        a, b = (int(m.group(1)), int(m.group(2) or m.group(1))) if m else (0, 0)
        if not 1 <= a <= b <= 65535:
            raise Problem('%s is not a port number.' % w[:20])
        base = w.split('/')[0]
        if m.group(3):
            kinds = [m.group(3)]
        elif base == '53':
            kinds = ['tcp', 'udp']
        else:
            kinds = ['tcp']
        ports |= {base + '/' + k for k in kinds}
    if want.get('cf'):
        if realip_look()[0] != 'on':
            raise Problem('Turn on "Real visitor addresses" first. Without it every visitor looks like Cloudflare.')
        ports -= {p + '/tcp' for p in WEB}
        cf_sets()
    else:
        ports |= {p + '/tcp' for p in WEB}
    old = snap()
    rich = [r for r in old['rich'] if r not in cf_rules()] + (cf_rules() if want.get('cf') else [])
    new = {
        'services': [x for x in old['services'] if x == 'dhcpv6-client'],
        'ports': sorted(ports),
        'rich': sorted(rich),
    }
    if new == old:
        raise Problem('The ports are already set like this.')
    trial(old, new)


def trial(old, new):
    """The change is only in the running firewall. Without an answer the timer takes it back, and so does a restart."""
    # An open connection survives a closed port, so a page that still loads is no proof. This check is
    if (
        os.environ.get('REMOTE_ADDR', '127.0.0.1') not in ('127.0.0.1', '::1')
        and '2087/tcp' not in new['ports']
        and '2087/tcp' in old['ports'] + ['2087/tcp'] * bool(old['services'])
    ):
        raise Problem(
            'You opened WHM through port 2087, and this list closes it. Add 2087, or open WHM through your Cloudflare'
            ' Tunnel first.'
        )
    save(TRIAL, {'old': old, 'new': new, 'until': time.time() + MINUTES * 60, 'was': read(TRIAL, {}).get('kept')})
    stop_timer()
    run(
        'systemd-run',
        '--quiet',
        '--unit=' + TIMER,
        '--on-active=%d' % (MINUTES * 60),
        '--timer-property=AccuracySec=1s',
        ME,
        'ports-undo',
    )
    try:
        move(old, new)
    except Problem:
        ports_undo()
        raise
    log('Ports: new list on trial for %d minutes' % MINUTES)


def stop_timer():
    subprocess.run(['systemctl', 'stop', TIMER + '.timer'], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def ports_keep():
    t = read(TRIAL, {})
    if t.get('until', 0) <= time.time():
        raise Problem('The time was up, so the earlier ports are back. Nothing was kept.')
    move(snap('--permanent'), t['new'], '--permanent')
    stop_timer()
    save(TRIAL, {'kept': t['old']})
    core.record('openports', 'New port list kept. Open to everyone: ' + ', '.join(t['new']['ports']))
    if any('cloudflare' in r for r in t['new']['rich']) and not tasks.load()['cfips']['on']:
        tasks.switch('cfips', 'on')


def ports_undo():
    t = read(TRIAL, {})
    if 'new' not in t:
        return
    move(snap(), t['old'])
    if t.get('was'):
        save(TRIAL, {'kept': t['was']})
    else:
        os.unlink(TRIAL)
    log('Ports: the earlier list is back')


def ports_back():
    t = read(TRIAL, {})
    if 'kept' not in t:
        raise Problem('There is no earlier port list.')
    trial(snap(), t['kept'])


PROGRAMS = 'Required programs'
reset = tweak(
    {'resetpass': '0', 'resetpass_sub': '0'},
    {'resetpass': '1', 'resetpass_sub': '1'},
    (
        'Anyone who can read the contact mailbox can take over an account.',
        'Nobody can get into cPanel through a reset email.',
    ),
)
rootin = tweak(
    {'account_login_access': 'user'},
    {'account_login_access': 'owner_root'},
    (
        'The root or reseller password also opens cPanel accounts.',
        'Each account opens with its own password only. WHM can still open it with its cPanel button.',
    ),
)
ITEMS = [
    (
        'fwd',
        PROGRAMS,
        'firewalld',
        'For the Firewall page. Every port in use now is opened first, so nothing closes.',
        fwd_look,
        fwd_on,
        None,
        '',
    ),
    (
        'av',
        PROGRAMS,
        'ImunifyAV',
        'Free malware scanner. For the daily scan and the malware email.',
        av_look,
        av_on,
        None,
        '',
    ),
    (
        'module',
        PROGRAMS,
        'Apache module mod_remoteip',
        'For the real visitor addresses behind Cloudflare.',
        module_look,
        module_on,
        None,
        '',
    ),
    (
        'cfd',
        PROGRAMS,
        'cloudflared',
        (
            'Opens WHM through a Cloudflare Tunnel when its port is closed. Connect it afterwards with the command from'
            ' your Cloudflare dashboard.'
        ),
        cfd_look,
        cfd_on,
        None,
        '',
    ),
    (
        'scan',
        'Malware',
        'Daily scan',
        'Updates the scanner and checks every account once a day.',
        scan_look,
        scan_on,
        scan_off,
        '',
    ),
    (
        'alert',
        'Malware',
        'Email when malware is found',
        'Sends the list of files. It never changes or deletes them.',
        alert_look,
        alert_on,
        alert_off,
        '',
    ),
    ('reset', 'Sign-in', 'No password reset by email', 'Turns off the reset link on the cPanel sign-in page.')
    + reset
    + ('',),
    (
        'rootin',
        'Sign-in',
        'Root password does not open cPanel',
        'A leaked root password does not open every account at once.',
    )
    + rootin
    + ('',),
    (
        'strength',
        'Sign-in',
        'Strong passwords only',
        'New cPanel, email, FTP and database passwords need a strength of 65.',
        strength_look,
        strength_on,
        strength_off,
        '',
    ),
    (
        'updates',
        'Updates',
        'cPanel and system updates',
        'Installs new versions every night.',
        up_look,
        up_on,
        up_off,
        '',
    ),
    ('kernel', 'Updates', 'Kernel updates', 'Includes the kernel in the nightly updates.', kernel_look)
    + kernel[1:]
    + ('',),
    (
        'realip',
        'Firewall',
        'Real visitor addresses',
        'Lets Apache see who is behind Cloudflare. Needed before ports 80 and 443 can be limited to Cloudflare.',
        realip_look,
        realip_on,
        realip_off,
        '',
    ),
    (
        'db',
        'Database',
        'Database for this server only',
        'Closes MySQL or MariaDB to other servers.',
        db_look,
        db_on,
        db_off,
        'The database restarts once, so sites can show an error for a few seconds.',
    ),
    (
        'limit',
        'Mail',
        'Hourly email limit',
        'Keeps a hacked site from sending spam in bulk.',
        limit_look,
        limit_on,
        limit_off,
        '',
    ),
    (
        'mailtls',
        'Mail',
        'Encrypted sign-in for mail apps',
        'An app set up without SSL stops working until that is changed in the app.',
        tls_look,
        tls_on,
        tls_off,
        'Mail apps that are set up without SSL can no longer sign in.',
    ),
    (
        'unknown',
        'Mail',
        'Refuse mail to unknown addresses',
        'Only changes domains that collect such mail in the main mailbox of the account.',
        unknown_look,
        unknown_on,
        unknown_off,
        'Mail to addresses that do not exist is refused and no longer collected.',
    ),
    ('cookie', 'PHP and Apache', 'Hidden login cookies', 'Page scripts cannot read PHP login cookies.')
    + cookie
    + ('',),
    (
        'args',
        'PHP and Apache',
        'No passwords in PHP errors',
        'Leaves out the values that a failed command was called with.',
    )
    + argsoff
    + ('',),
    (
        'quiet',
        'PHP and Apache',
        'Hidden version numbers',
        'Attackers cannot read the exact version.',
        quiet_look,
        quiet_on,
        quiet_off,
        '',
    ),
    (
        'links',
        'PHP and Apache',
        'Accounts kept apart',
        'Protects against shortcut files (symlinks) into other accounts.',
        links_look,
        links_on,
        links_off,
        '',
    ),
]
BY = {i[0]: i for i in ITEMS}


def field(k):
    if k == 'scan':
        return {'type': 'time', 'label': 'Time', 'value': state()['at']}
    if k == 'alert':
        return {'type': 'email', 'label': 'Send to', 'value': alert_to()}
    if k == 'limit':
        return {'type': 'number', 'label': 'Emails an hour', 'value': str(limit_now() or 100)}


def look(k):
    try:
        return BY[k][4]()
    except Exception as e:
        return 'error', 'Could not be read: %s' % (e if isinstance(e, Problem) else type(e).__name__)


def busy():
    return subprocess.run(['systemctl', 'is-active', '--quiet', UNIT]).returncode == 0


def leave(id, out):
    """A setting the owner does not want: Auto setup, the counts and the Dashboard pass it by."""
    if id not in BY or BY[id][1] == PROGRAMS:
        raise Problem('Unknown setting.')
    have = set(state().get('left') or [])
    have = have | {id} if out else have - {id}
    setting('left', sorted(have))
    log('%s: %s' % (BY[id][2], 'left out by choice' if out else 'back in the list'))


def status():
    php_ini()
    with ThreadPoolExecutor(6) as pool:
        seen = dict(zip(BY, pool.map(look, BY)))
    out = [
        {
            'id': i[0],
            'group': i[1],
            'name': i[2],
            'text': i[3],
            'state': seen[i[0]][0],
            'detail': seen[i[0]][1],
            'can_off': bool(i[6]),
            'ask': i[7],
            'field': field(i[0]),
        }
        for i in ITEMS
    ]
    skip = state().get('left') or []
    for i in out:
        i['left'] = i['id'] in skip and i['state'] not in ('on', 'na')
    j = read(JOB, {})
    if j.get('running') and not busy() and time.time() - j.get('at', 0) > 5:
        j.update(running=False, stopped=True)
    return {'items': out, 'ports': ports_now(), 'job': j, 'contact': contact()}


def checked(k, v):
    """Bad input is refused before the job starts, so nothing is half done."""
    if k == 'scan' and v:
        clock(v)
    if k == 'alert':
        address(v)
    if k == 'limit' and v and not re.match(r'^[1-9]\d{0,5}$', v):
        raise Problem('The email limit has to be a whole number above 0.')
    return v


def setup(want):
    ids = [i[0] for i in ITEMS if i[0] in set(want.get('ids') or [])]
    if not ids:
        raise Problem('Nothing was selected.')
    start([{'id': k, 'do': 'on', 'value': checked(k, str((want.get('values') or {}).get(k) or ''))} for k in ids])


def auto():
    """Installs the required programs that are missing. install.sh calls this once."""
    ids = [i['id'] for i in status()['items'] if i['group'] == PROGRAMS and i['state'] in ('missing', 'off')]
    if ids:
        setup({'ids': ids})
    return [BY[k][2] for k in ids]


def start(steps):
    if busy():
        raise Problem('An earlier change is still running. Wait until it has finished.')
    for s in steps:
        s.update(name=BY[s['id']][2], result='waiting')
    save(JOB, {'running': True, 'at': int(time.time()), 'steps': steps})
    run('systemd-run', '--quiet', '--collect', '--unit=' + UNIT, ME, 'job')


def change(id, do, value=''):
    """Turns one setting on or off and looks whether it worked"""
    i = BY[id]
    if do == 'on':
        i[5](value or None)
        st, said = look(id)
        if st != 'on':
            raise Problem('It ran, but the setting is not fully on. ' + said)
        if id in (state().get('left') or []):
            leave(id, False)
    else:
        i[6]()
    core.record('security', '%s: %s' % (i[2], 'installed' if i[1] == PROGRAMS else 'turned ' + do))


def job():
    j = read(JOB, {})
    held = lock('guard')
    for s in j.get('steps', []):
        s['result'] = 'running'
        save(JOB, j)
        try:
            change(s['id'], s['do'], s.get('value'))
            s['result'] = 'done'
        except Exception as e:
            s['result'] = 'failed'
            s['why'] = str(e)[:400] if isinstance(e, Problem) else 'Unexpected problem (%s).' % type(e).__name__
        if s['result'] == 'failed':
            log('%s: failed. %s' % (BY[s['id']][2], s['why']))
        save(JOB, j)
    j['running'] = False
    save(JOB, j)


def main():
    cmd = sys.argv[1] if len(sys.argv) > 1 else 'status'
    os.makedirs(tasks.DIR, 0o700, exist_ok=True)
    extra = {}
    try:
        if cmd == 'job':
            return job()
        if cmd == 'uninstall':  # settings stay; only what needs the plugin's own files goes
            if os.path.exists(CRON):
                os.unlink(CRON)
            if has_av() and any(ALERT in s for s in hooks().values()):
                set_hooks({e: [p for p in s if p != ALERT] for e, s in hooks().items()})
            return ports_undo()
        if cmd != 'status':
            held = lock('ports')
        if cmd == 'ports-undo':
            return ports_undo()
        if cmd == 'auto':
            names = auto()
            print(
                json.dumps({
                    'ok': (
                        'Installing in the background: %s.' % ', '.join(names)
                        if names
                        else 'Every required program is installed.'
                    )
                })
            )
            return
        if cmd == 'setup':
            setup(json.load(sys.stdin))
        elif cmd == 'off':
            if sys.argv[2] not in BY or not BY[sys.argv[2]][6]:
                raise Problem('Unknown choice.')
            start([{'id': sys.argv[2], 'do': 'off'}])
        elif cmd in ('leave', 'want'):
            if busy():
                raise Problem('An earlier change is still running. Wait until it has finished.')
            leave(sys.argv[2], cmd == 'leave')
        elif cmd == 'scan':
            scan_now()
        elif cmd == 'testmail':
            if not alert_to():
                raise Problem('No email address is set.')
            run(ALERT, '--test')
        elif cmd == 'ports':
            ports_try(json.load(sys.stdin))
        elif cmd == 'ports-keep':
            ports_keep()
        elif cmd == 'ports-now-undo':
            stop_timer()
            ports_undo()
        elif cmd == 'ports-back':
            ports_back()
        elif cmd != 'status':
            raise Problem('Unknown command.')
    except Problem as e:
        if cmd in ('job', 'uninstall', 'ports-undo'):
            raise SystemExit(str(e))
        extra = {'error': str(e)}
    print(json.dumps(dict(status(), **extra)))


if __name__ == '__main__':
    main()
