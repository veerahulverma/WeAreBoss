#!/usr/libexec/platform-python -B
"""WeAreBoss: programs that most servers need, installed with one click and set up safely.
What the package lists offer is read at run time, so new versions appear by themselves. The tabs: programs, PHP versions, cache per account.
"""

import os, re, glob, json, pwd, time, shutil, tempfile, subprocess
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
import core, ui, tasks, guard
from core import Problem, run

ME = 'programs'
ROOT = '/opt/cpanel/ea-php'
ARCH = os.uname().machine
MEMCACHED = '/etc/sysconfig/memcached'
PHPCONF = '/etc/cpanel/ea4/php.conf'
USERDATA = '/etc/userdatadomains'
RPMVERSIONS = '/usr/local/cpanel/etc/rpm.versions'
CRONS = '/var/spool/cron'
PODS = '/opt/cpanel/ea-podman/registered-containers.json'
PODAPI = '/usr/local/cpanel/Cpanel/API/EAPodman.pm'
COMPOSER = '/opt/cpanel/composer/bin/composer'
WPT = 'https://wp-toolkit.plesk.com/cPanel/installer.sh'
PORTS = {'store': 6379, 'memcached': 11211}
SAFE = '''# Written by WeAreBoss. A cache for programs on this server only: closed to the outside, limited in size, nothing kept on disk
bind 127.0.0.1 -::1
port 6379
protected-mode yes
maxmemory %dmb
maxmemory-policy allkeys-lru
save ""
appendonly no
# Every account can reach this port, so commands that change the server or its files are refused
user default on nopass ~* &* +@all -@admin -@dangerous +flushdb +flushall +info +keys +sort
'''

CHECKED = '2026-12-29'
PHP_END = {
    '5.4': '2015-09-03',
    '5.5': '2016-07-21',
    '5.6': '2018-12-31',
    '7.0': '2019-01-10',
    '7.1': '2019-12-01',
    '7.2': '2020-11-30',
    '7.3': '2021-12-06',
    '7.4': '2022-11-28',
    '8.0': '2023-11-26',
    '8.1': '2025-12-31',
    '8.2': '2026-12-31',
    '8.3': '2027-12-31',
    '8.4': '2028-12-31',
    '8.5': '2029-12-31',
    '8.6': '2030-12-31',
}
NEEDED = (
    '',
    'runtime',
    'php-cli',
    'php-common',
    'php-fpm',
    'php-pdo',
    'php-mysqlnd',
    'php-xml',
    'php-mbstring',
    'php-curl',
)
STANDARD = NEEDED + (
    'pear',
    'php-bcmath',
    'php-calendar',
    'php-exif',
    'php-fileinfo',
    'php-ftp',
    'php-gd',
    'php-gettext',
    'php-iconv',
    'php-imap',
    'php-intl',
    'php-litespeed',
    'php-opcache',
    'php-posix',
    'php-soap',
    'php-sockets',
    'php-sodium',
    'php-zip',
)
NOT_COPIED = (
    'build',
    'scldevel',
    'php',
    'php-devel',
    'php-dbg',
)
HIDDEN = NOT_COPIED + ('', 'runtime', 'pear', 'php-common', 'php-cli', 'php-fpm')
ABOUT = {
    'bcmath': 'Exact calculations, for example in shops',
    'bz2': 'Opens .bz2 archives',
    'calendar': 'Converts between calendars',
    'curl': 'Fetches data from other sites',
    'dba': 'Small file databases',
    'enchant': 'Spell checking',
    'exif': 'Reads details stored in photos',
    'fileinfo': 'Finds out what kind a file is',
    'ftp': 'Sends and fetches files over FTP',
    'gd': 'Changes the size of pictures',
    'gettext': 'Translations',
    'gmp': 'Calculations with very large numbers',
    'iconv': 'Converts between text encodings',
    'imap': 'Reads mailboxes',
    'intl': 'Dates, numbers and names in many languages',
    'ioncube': 'Runs apps that are locked with ionCube',
    'ldap': 'Sign-in with a company directory',
    'litespeed': 'Connects PHP to LiteSpeed',
    'mbstring': 'Text in all languages',
    'memcached': 'Connects to Memcached',
    'mysqlnd': 'Connects to MySQL and MariaDB',
    'odbc': 'Connects to databases over ODBC',
    'opcache': 'Keeps ready code in memory, a large gain in speed',
    'pdo': 'Common way to reach databases',
    'pgsql': 'Connects to PostgreSQL',
    'posix': 'System functions for scripts',
    'process': 'Shared memory and signals for scripts',
    'redis': 'Connects to Redis and Valkey',
    'snmp': 'Reads values from network devices',
    'soap': 'Talks to older web services',
    'sockets': 'Direct network connections',
    'sodium': 'Modern encryption',
    'sourceguardian': 'Runs apps that are locked with SourceGuardian',
    'tidy': 'Cleans up HTML',
    'xml': 'Reads and writes XML',
    'zip': 'Opens and makes .zip files',
}


def dotted(v):
    return v[0] + '.' + v[1:]


def date(iso):
    return time.strftime('%d %b %Y', time.strptime(iso, '%Y-%m-%d')).lstrip('0')


def support(v):
    """(kind of pill, words) for '84'"""
    left = days_left(v)
    if left is None:
        return 'grey', 'Not in our list yet'
    end = date(PHP_END[dotted(v)])
    if left < 0:
        return 'bad', 'Ended ' + end
    if left < 90:
        return 'warn', 'Ends ' + end
    return 'good', 'Until ' + end


def days_left(v):
    end = PHP_END.get(dotted(v))
    if not end:
        return None
    return (time.mktime(time.strptime(end, '%Y-%m-%d')) + 86400 - time.time()) / 86400


def fixed(v):
    return support(v)[0] in ('good', 'warn')


def settled(v):
    return fixed(v) and 90 < days_left(v) < 1320


def out(*cmd, limit=60):
    """(exit code, output) for commands whose failure is an answer too."""
    try:
        p = subprocess.run(
            cmd,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            timeout=limit,
            env=dict(os.environ, LC_ALL='C.UTF-8'),
        )
    except FileNotFoundError:
        return 127, ''
    except subprocess.TimeoutExpired:
        return 124, ''
    return p.returncode, p.stdout.decode('utf-8', 'replace')


def rpms(names):
    """{name: version} of those that are installed"""
    names = sorted(set(names))
    if not names:
        return {}
    said = out('rpm', '-q', '--qf', '%{NAME}|%{VERSION}\n', *names)[1]
    return dict(l.split('|', 1) for l in said.splitlines() if re.match(r'^[\w.+-]+\|\S+$', l))


def ver(text):
    return tuple(int(x) for x in re.findall(r'\d+', text)[:4])


def dnf(*packages):
    run('dnf', '-y', 'install', *packages, limit=3600)


def drop(packages):
    run('dnf', '-y', '--noautoremove', 'remove', *packages, limit=3600)


def preview(packages):
    """What dnf would remove. Nothing is changed. Needs no network."""
    said = out('dnf', '-C', '--noautoremove', '--assumeno', 'remove', *packages, limit=90)[1]
    part = re.search(r'(?ms)^Removing:$(.*?)^Transaction Summary$', said)
    if not part:
        raise Problem('The system did not answer what else would be removed, so nothing can be removed now.')
    return set(re.findall(r'(?m)^ (\S+)', part.group(1)))


def holder(port):
    """Names of the programs that listen on the port"""
    found = set()
    for l in out('ss', '-Hltnp')[1].splitlines():
        parts = l.split()
        if len(parts) > 3 and parts[3].endswith(':%d' % port):
            found.update(re.findall(r'\(\("([^"]+)"', l))
    return sorted(found)


def outside(port):
    """Addresses other than this server itself on which the port answers."""
    found = set()
    for l in out('ss', '-Hlntu')[1].splitlines():
        parts = l.split()
        if len(parts) > 4 and parts[4].endswith(':%d' % port):
            found.add(parts[4])
    return sorted(a for a in found if not re.match(r'^(127\.|\[::1\]|\[::ffff:127\.)', a))


def owner(pid):
    try:
        return pwd.getpwuid(os.stat('/proc/%s' % pid).st_uid).pw_name
    except (OSError, KeyError):
        return ''


def first_eight(names):
    return ', '.join(names[:8]) + (' and %d more' % (len(names) - 8) if len(names) > 8 else '')


def counted(names):
    """'alice (3), bob (1)'"""
    n = Counter(names)
    return first_eight(['%s (%d)' % (x, n[x]) for x in sorted(n, key=lambda x: (-n[x], x))])


def running(package):
    """Accounts that run a program of this package right now."""
    files = set(out('rpm', '-ql', package)[1].splitlines())
    found = []
    for p in glob.glob('/proc/[0-9]*/exe'):
        try:
            exe = os.readlink(p).replace(' (deleted)', '')
        except OSError:
            continue
        if exe in files:
            found.append(owner(p.split('/')[2]))
    return [x for x in found if x]


LISTS = [
    'ea-php[0-9]*',
    'ea-valkey*',
    'ea-redis*',
    'ea-nodejs*',
    'ea-nginx',
    'ea-podman',
    'ea-podman-repo',
    'ea-apache24-mod_http2',
    'ea-apache24-mod_brotli',
    'ea-apache24-mod_remoteip',
    'valkey',
    'redis',
    'memcached',
    'ImageMagick',
    'firewalld',
    'cloudflared',
    'wp-toolkit-cpanel',
    'git',
    'htop',
    'ncdu',
    'iotop',
    'iotop-c',
    'tmux',
    'mtr',
    'jq',
    'iftop',
]


def read_lists(online):
    how = ['--refresh'] if online else ['-C']
    said = out(
        'dnf',
        '-q',
        *how,
        '--setopt=*.skip_if_unavailable=1',
        'repoquery',
        '--arch',
        ARCH + ',noarch',
        '--latest-limit=1',
        '--qf',
        '%{name}|%{version}|%{repoid}|%{summary}',
        *LISTS,
        limit=600 if online else 25,
    )[1]
    a = {}
    for m in re.finditer(r'(?m)^([\w.+-]+)\|([\w.+~^-]+)\|([^|\n]+)\|(.*)$', said):
        n, v, repo, about = m.groups()
        if not re.search(r'-debug(info|source)$', n):
            a[n] = [v, repo, about[:200]]
    if not a:
        raise Problem('The program lists of this server could not be read.')
    repos = [l.split()[0] for l in out('dnf', '-q', '-C', 'repolist', limit=25)[1].splitlines()[1:] if l.strip()]
    return {'at': int(time.time()), 'offer': a, 'repos': repos}


def lists():
    """The kept list. It is read again from the server's own copy twice a day, without the network."""
    try:
        return core.cached(ME, 43200, lambda: read_lists(False))
    except Problem:
        return core.read(core.DIR + '/cache-%s.json' % ME, {}).get('value') or {'at': 0, 'offer': {}, 'repos': []}


def refresh():
    core.cached(ME, 0, lambda: read_lists(True), True)
    return 'The list is up to date.'


OTHERS = ('cpanel-clamav', 'imunify-antivirus', 'imunify360-firewall', 'kernelcare', 'jetbackup5-cpanel')
MPMS = ('event', 'worker', 'prefork', 'itk')


def installed_php():
    return [re.search(r'ea-php(\d+)', p).group(1) for p in sorted(glob.glob(ROOT + '[0-9]*/root/usr/bin/php'))]


def php_package(v, end):
    return 'ea-php%s%s' % (v, '-' + end if end else '')


def of_php(v, names):
    """Those of the package names that belong to one PHP version"""
    return sorted(n for n in names if re.match(r'^ea-php%s(-|$)' % v, n))


UNITS = ('memcached', 'valkey', 'redis', 'clamd', 'nginx', 'imunify-antivirus')


def units():
    """{unit: {'on', 'asleep', 'auto': starts with the server, 'mem': bytes}}. A program is asleep when it ended because
    nobody needs it, and a socket wakes it at the next question. That counts as on."""
    found = {}
    said = out('systemctl', 'show', '-p', 'Id,ActiveState,UnitFileState,MemoryCurrent,TriggeredBy', *UNITS)[1]
    for block in said.split('\n\n'):
        d = dict(l.split('=', 1) for l in block.splitlines() if '=' in l)
        mem = d.get('MemoryCurrent', '')
        if d.get('Id'):
            state, wakers = d.get('ActiveState'), d.get('TriggeredBy', '').split()
            asleep = state in ('inactive', 'deactivating') and any(map(core.is_active, wakers))
            found[d['Id'].replace('.service', '')] = {
                'on': state in ('active', 'activating', 'reloading') or asleep,
                'asleep': asleep,
                'auto': d.get('UnitFileState') == 'enabled',
                'mem': int(mem) if mem.isdigit() and len(mem) < 15 else 0,
            }
    return found


def wordpress():
    return sum(
        os.path.lexists(s['root'] + '/wp-config.php')
        for s in core.sites()
        if s['root'].startswith('/') and s['kind'] != 'parked'
    )


def possible_packages(offer, phps):
    """Every package name this page has to know about"""
    names = set(offer) | {n for n in LISTS if '*' not in n and '[' not in n} | set(OTHERS)
    names |= {'ea-apache24-mod_mpm_' + m for m in MPMS}
    for kind in ('nodejs', 'valkey', 'redis'):
        names |= {os.path.basename(p) for p in glob.glob('/opt/cpanel/ea-%s*' % kind)}
    ends = {re.sub(r'^ea-php\d+-?', '', n) for n in offer if n.startswith('ea-php')} | set(STANDARD)
    return names | {php_package(v, t) for v in phps for t in ends}


def facts():
    """What the server has and what its package lists offer. Everything on the page is decided from this."""
    l = lists()
    phps = installed_php()
    mem = dict(re.findall(r'(?m)^(\w+):\s+(\d+)', core.text('/proc/meminfo')))
    have = rpms(possible_packages(l['offer'], phps))
    return {
        'at': l['at'],
        'offer': l['offer'],
        'repos': l['repos'],
        'have': have,
        'units': units(),
        'ram': int(mem.get('MemTotal', 0)) // 1024,
        'free': int(mem.get('MemAvailable', 0)) // 1024,
        'accounts': len(core.accounts()),
        'wp': core.cached('programs-wp', 3600, wordpress),
        'php': phps,
        'lsws': os.path.exists('/usr/local/lsws/bin/lshttpd'),
        'cloudlinux': 'cloudlinux' in core.text('/etc/os-release').lower(),
        'mpm': next((m for m in MPMS if 'ea-apache24-mod_mpm_' + m in have), ''),
    }


def php_sites():
    """{'84': number of sites}"""
    found = (s['php'].replace('ea-php', '') for s in core.sites())
    return dict(Counter(v for v in found if v.isdigit()))


def php_default():
    return (re.search(r'(?m)^default:\s*ea-php(\d+)', core.text(PHPCONF)) or [0, ''])[1]


def some_sites(limit=6):
    """A few sites, first one for each PHP version. [(domain, address)]"""
    seen = set()
    first = []
    rest = []
    for l in core.text(USERDATA).splitlines():
        d, _s, r = l.partition(': ')
        f = r.split('==')
        if len(f) < 7 or f[2] not in ('main', 'sub'):
            continue
        ip = f[5].rsplit(':', 1)[0]
        if not re.match(r'^[a-z0-9][a-z0-9.-]+$', d) or not re.match(r'^[\d.]+$', ip):
            continue
        php = f[9] if len(f) > 9 else ''
        if php in seen:
            rest.append((d, ip))
        else:
            first.append((d, ip))
        seen.add(php)
        if len(rest) > 20 and len(first) >= 3:
            break
    return (first + rest)[:limit]


def ask_site(site, scheme):
    port = {'http': 80, 'https': 443}[scheme]
    code = out(
        'curl',
        '-sk',
        '-o',
        '/dev/null',
        '-m',
        '10',
        '-w',
        '%{http_code}',
        '--resolve',
        '%s:%d:%s' % (site[0], port, site[1]),
        '%s://%s/' % (scheme, site[0]),
        limit=15,
    )[1].strip()[-3:]
    return int(code) if code.isdigit() else 0


def answers():
    want = [(s, k) for s in some_sites() for k in ('http', 'https')]
    with ThreadPoolExecutor(6) as pool:
        return dict(zip(['%s://%s' % (k, s[0]) for s, k in want], pool.map(lambda w: ask_site(*w), want)))


def worse(a, b):
    """True if a site answered before (a) and fails now (b), or redirects in place of its page."""
    if 0 < a < 500 and not 0 < b < 500:
        return True
    return 200 <= a < 300 <= b < 400


def compare(before, tries=8, wait=5):
    """The web server needs a moment after a restart, so it asks again before it calls something broken."""
    good = [k for k, c in before.items() if 0 < c < 500]
    if not good:
        return 'No site answered before the change, so none could be compared.'
    for i in range(tries):
        now = answers()
        bad = [k for k in good if worse(before[k], now.get(k, 0))]
        if not bad:
            return '%s checked before and after.' % core.many(len({k.split('/')[2] for k in good}), 'site')
        time.sleep(wait)
    raise Problem('%s no longer answered as before.' % ', '.join(k.split('/')[2] for k in bad[:3]))


def web_ready():
    code, said = out('httpd', '-t')
    if code:
        raise Problem('Apache already reports an error in its settings, so nothing was changed: ' + said.strip()[-200:])


def web_ok(module=''):
    run('httpd', '-t')
    if module and module not in out('httpd', '-M')[1]:
        raise Problem('Apache did not load the module.')
    core.reload_apache()
    if not core.is_active('httpd'):
        raise Problem('Apache is not running.')


def waiting_updates(fresh=False):
    """[[package, new version], ...] that the system lists offer"""

    def make():
        code, said = out('dnf', '-q', *([] if fresh else ['-C']), 'check-update', limit=300 if fresh else 25)
        if code not in (0, 100):
            raise Problem('The system did not say which updates wait.')
        said = said.split('Obsoleting Packages')[0]
        return re.findall(r'(?m)^([\w.+-]+)\.(?:x86_64|aarch64|noarch|i686) +(\S+) +\S+$', said)

    return core.cached('programs-updates', 6 * 3600, make, fresh)


def update_all():
    """All waiting updates. The sites are asked before and after."""
    n = len(waiting_updates(True))
    if not n:
        return 'Nothing was waiting.'
    web_ready()
    before = answers()
    run('dnf', '-y', 'upgrade', limit=5400)
    waiting_updates(True)
    core.record(ME, 'Installed %s of the system' % core.many(n, 'update'))
    return '%s installed. %s' % (core.many(n, 'update'), compare(before))


def with_web(packages, check, module=''):
    """Installs packages that Apache uses. If Apache or a site does not work with them, they are taken out again."""
    web_ready()
    before = answers()
    had = rpms(packages)
    new = [p for p in packages if p not in had]
    try:
        if new:
            dnf(*new)
        said = check() or ''
        web_ok(module)
        return (said + ' ' + compare(before)).strip()
    except Problem as e:
        back = [p for p in new if p in rpms(new)]
        if back:
            drop(back)
            web_ok()
            try:
                compare(before, 4)
            except Problem as x:
                raise Problem('It was taken out again because: %s Look at the sites now: %s' % (e, x))
        raise Problem('%s because: %s' % ('It was taken out again' if back else 'Nothing was installed', e))


def php_warnings(v):
    """What PHP complains about when it starts, for example an extension that does not load."""
    return {
        l.strip()[:200]
        for l in out('%s%s/root/usr/bin/php' % (ROOT, v), '-v')[1].splitlines()
        if re.search(r'Warning|Unable to load|Failed loading|undefined symbol', l)
    }


def php_works(versions, before):
    guard.php_reload()
    for v in versions:
        code, said = out('%s%s/root/usr/bin/php' % (ROOT, v), '-v')
        if code:
            raise Problem('PHP %s does not start.' % dotted(v))
        new = php_warnings(v) - before.get(v, set())
        if new:
            raise Problem('PHP %s reports a problem: %s' % (dotted(v), sorted(new)[0]))


def cache_ext(kind, opt, f):
    """The PHP extension for a cache, where cPanel has a package for it. Its failure does not undo the cache."""
    if opt == 'none':
        return ''
    if opt == 'all':
        versions = f['php']
    elif opt == 'used':
        used = php_sites()
        versions = [v for v in f['php'] if v in used]
    else:
        versions = [v for v in f['php'] if v == opt]
    want = [php_package(v, 'php-' + kind) for v in versions]
    new = [p for p in want if p in f['offer'] and p not in f['have']]
    if not new:
        return ''
    try:
        return ext_add(new)
    except Problem as e:
        return 'Its PHP extension was not added. %s' % e


def port_closed(unit, port):
    """Stops the service at once if anyone outside this server could reach it."""
    for i in range(10):
        if core.is_active(unit) and holder(port):
            break
        time.sleep(1)
    else:
        raise Problem('It was installed but did not start.')
    if outside(port):
        run('systemctl', 'disable', '--now', unit)
        raise Problem('It answered on an address that is open to others, so it was stopped.')


def with_option(text, key, value):
    line = '%s="%s"' % (key, value)
    if re.search(r'(?m)^%s=' % key, text):
        return re.sub(r'(?m)^%s=.*$' % key, lambda m: line, text)
    return text.rstrip('\n') + '\n' + line + '\n'


def on_memcached(i, s, opt, f):
    dnf('memcached')
    size = max(64, min(512, f['ram'] // 64))
    old = core.text(MEMCACHED)
    local = '-l 127.0.0.1' + (',::1' if core.text('/proc/net/if_inet6').strip() else '') + ' -U 0 '
    own = re.search(r'(?m)^OPTIONS="?([^"\n]*)', old)
    kept = re.sub(r'(^|\s)(-l|-U)\s*\S+', ' ', own.group(1)) if own else ''
    new = with_option(old, 'OPTIONS', (local + kept.strip()).strip())
    core.rewrite(MEMCACHED, with_option(new, 'CACHESIZE', size))
    try:
        run('systemctl', 'enable', '--now', 'memcached')
        port_closed('memcached', 11211)
    except Problem:
        core.rewrite(MEMCACHED, old)
        out('systemctl', 'disable', '--now', 'memcached')
        drop(['memcached'])
        raise
    said = 'Only programs on this server can reach it. It may use up to %d MB. ' % size
    return (said + cache_ext('memcached', opt or 'used', f)).strip()


def store_conf(package):
    for p in ('/etc/%s/%s.conf' % (package, package), '/etc/%s.conf' % package):
        if os.path.exists(p):
            return p
    return ''


def commands_closed(unit):
    """True if Valkey or Redis refuses the commands that change the server."""
    return 'NOPERM' in out(unit + '-cli', 'config', 'get', 'dir')[1]


def on_store(i, s, opt, f):
    p = s['new']
    dnf(p)
    size = max(64, min(1024, f['ram'] // 32))
    main = store_conf(p)
    try:
        if not main:
            raise Problem('Its settings file was not found.')
        own = os.path.dirname(main) + '/weareboss-cache.conf'
        st = os.stat(main)
        core.put(own, SAFE % size, st.st_mode & 0o777)
        os.chown(own, st.st_uid, st.st_gid)
        old = core.text(main).rstrip('\n')
        if 'include ' + own not in old:
            last = '# The last value wins, so these replace the ones above\ninclude %s\n' % own
            core.rewrite(main, old + '\n' + last)
        run('systemctl', 'enable', '--now', p)
        port_closed(p, 6379)
        if 'PONG' not in out(p + '-cli', 'ping')[1]:
            raise Problem('It started but does not answer.')
        if not commands_closed(p):
            raise Problem('Its protected commands stayed open to every account.')
    except Problem as e:
        out('systemctl', 'disable', '--now', p)
        drop([p])
        raise Problem('It was taken out again because: %s' % e)
    said = 'Only programs on this server can reach it, at 127.0.0.1 port 6379. It may use up to %d MB. ' % size
    return (said + cache_ext('redis', opt or 'used', f)).strip()


def on_own(i, s, opt, f):
    if 'ea-podman-repo' in f['offer'] and 'ea-podman-repo' not in f['have']:
        dnf('ea-podman-repo')
    dnf(s['new'])
    return 'Now choose the accounts on the tab "Cache per account".'


def on_module(name):
    def on(i, s, opt, f):
        return with_web([s['new']], lambda: '', name)

    return on


def on_nginx(i, s, opt, f):
    web_ready()
    before = answers()
    try:
        dnf('ea-nginx')
        for n in range(20):
            if core.is_active('nginx') and holder(80) == ['nginx'] == holder(443):
                break
            time.sleep(2)
        else:
            raise Problem('NGINX did not take over ports 80 and 443.')
        return 'NGINX now answers visitors and asks Apache. ' + compare(before)
    except Problem as e:
        if 'ea-nginx' in rpms(['ea-nginx']):
            drop(['ea-nginx'])
        raise Problem('NGINX was taken out again because: %s %s' % (e, apache_back(before)))


def apache_back(before):
    """After NGINX is gone Apache has to hold ports 80 and 443 again. Its package does that by itself, this checks
    it."""
    for n in range(3):
        if holder(80) == ['httpd'] == holder(443):
            break
        out(core.SCRIPTS + 'rebuildhttpdconf', limit=120)
        out(core.SCRIPTS + 'restartsrv_httpd', limit=120)
        time.sleep(3)
    else:
        raise Problem(
            'Apache is not back on ports 80 and 443. Run /usr/local/cpanel/scripts/restartsrv_httpd and check your'
            ' sites now.'
        )
    try:
        return 'Apache answers visitors again. ' + compare(before)
    except Problem as e:
        raise Problem('Apache is back on ports 80 and 443, but check your sites now: %s' % e)


def cpanel_part(name, value):
    """cPanel's own way to add or remove a part of it, the same commands as WHM > Manage Plugins."""
    key = 'target_settings.' + name

    def want(v):
        run(core.SCRIPTS + 'update_local_rpm_versions', *(['--edit', key, v] if v else ['--del', key]))

    want(value)
    try:
        run(core.SCRIPTS + 'check_cpanel_pkgs', '--fix', '--targets=' + name, limit=3600)
    except Problem:
        want('' if value else 'installed')
        raise  # otherwise the nightly cPanel update would try it again
    for c in ('refresh_plugin_cache', 'build_global_cache'):
        out('/usr/local/cpanel/bin/' + c, limit=120)


def on_clamav(i, s, opt, f):
    cpanel_part('clamav', 'installed')
    for n in range(45):
        if core.is_active('clamd'):
            return 'It is running.'
        time.sleep(2)
    raise Problem('ClamAV is installed, but it did not start yet. Look here again in a few minutes.')


def on_wpt(i, s, opt, f):
    d = tempfile.mkdtemp(prefix='wab')
    file = d + '/installer.sh'
    https = ['--proto', '=https', '--proto-redir', '=https']
    try:
        run('curl', '-fsSL', *https, '--retry', '2', '-m', '60', '-o', file, WPT, limit=200)
        run('sh', file, limit=3600)
    finally:
        shutil.rmtree(d, ignore_errors=True)


def on_guard(turn_on):
    def on(i, s, opt, f):
        turn_on()

    return on


def on_remoteip(i, s, opt, f):
    return with_web(['ea-apache24-mod_remoteip'], guard.module_on, 'remoteip_module')


def on_plain(i, s, opt, f):
    dnf(s['new'])


def on_php(i, s, opt, f):
    return php_add(newest_php(f), 'standard')


def no_apache(f):
    if f['lsws']:
        return 'LiteSpeed serves the sites on this server and does this itself.'
    return '' if f['mpm'] else 'cPanel\'s Apache was not found.'


def no_http2(f):
    if f['mpm'] not in ('prefork', 'itk') or no_apache(f):
        return no_apache(f)
    return (
        'Apache runs in its "%s" mode here. HTTP/2 only works in the event or worker mode, which you can choose in'
        ' EasyApache 4.'
        % f['mpm']
    )


def no_nginx(f):
    if f['lsws']:
        return 'LiteSpeed already does this job here.'
    if os.path.isdir('/etc/engintron') or os.path.isdir('/usr/local/engintron'):
        return 'Engintron already runs NGINX here.'
    now = holder(80)
    if now and now != ['httpd']:
        return 'Another program already answers visitors on port 80: %s.' % ', '.join(now)
    return ''


def no_store(f):
    if holder(6379) and not {'valkey', 'redis'} & set(f['have']):
        return 'Another program already uses port 6379: %s.' % ', '.join(holder(6379))
    if 'valkey' not in f['offer'] and 'redis' in f['offer'] and ver(f['offer']['redis'][0]) < (6, 2):
        return (
            'The package list only has Redis %s, which is too old to be safe for several accounts. Valkey is in'
            ' EPEL, an extra package list that is not set up on this server.'
            % f['offer']['redis'][0]
        )
    return ''


def no_memcached(f):
    if 'memcached' not in f['have'] and holder(11211):
        return 'Another program already uses port 11211: %s.' % ', '.join(holder(11211))
    return ''


def no_own(f):
    if f['cloudlinux']:
        return 'cPanel offers its containers only on AlmaLinux and Rocky Linux, not on CloudLinux.'
    return ''


def no_clamav(f):
    if f['ram'] < 3000:
        return 'It keeps over 1 GB in memory and this server has only %s.' % core.size(f['ram'] * 2**20)
    return ''


def wp(f):
    return core.many(f['wp'], 'site') + (' uses' if f['wp'] == 1 else ' use') + ' WordPress'


def wish_own(f):
    each = 'Each account gets its own, so none can read another.'
    if f['ram'] < 4000:
        return '', 'Best left out, because this server has little memory.'
    if f['wp'] and f['accounts'] > 1 and f['free'] >= 1500:
        return 'yes', '%s, and a cache spares the database. %s' % (wp(f), each)
    return '', 'Helps WordPress and other apps with a database. ' + each


def wish_store(f):
    if f['accounts'] > 1:
        return '', (
            'Not advised here: every one of the %d accounts could read and empty it. Use "Valkey per account" instead.'
            % f['accounts']
        )
    if f['wp'] and f['ram'] >= 2000 and f['free'] >= 700:
        return 'yes', wp(f) + ', and a cache spares the database.'
    return '', 'Useful once a site or app asks for Redis or Valkey.'


def wish_memcached(f):
    said = 'Only if an app asks for Memcached. One cache is enough.'
    if f['accounts'] > 1:
        said += ' Every account on this server could read and empty it.'
    return '', said


def wish_front(f):
    if 'ea-nginx' in f['have']:
        return '', 'NGINX answers visitors here, so it brings little.'
    return 'yes', 'Pages arrive faster, and nothing in the sites has to change.'


def wish_nginx(f):
    return (
        '',
        (
            'For many visitors at once or many images. It takes over ports 80 and 443 and keeps copies of pages, so'
            ' check shops and logins afterwards.'
        ),
    )


def wish_clamav(f):
    said = 'Only if incoming mail should be checked for viruses.'
    if f['free'] < 2000:
        said += ' This server has little free memory for it now.'
    return '', said


def wish_remoteip(f):
    if shutil.which('cloudflared') or tasks.load()['cfips']['on']:
        return 'yes', 'Cloudflare is used here. Without it every visitor looks like Cloudflare.'
    return '', 'Only needed if your domains go through Cloudflare or another proxy.'


def wish_wpt(f):
    if f['wp']:
        return 'yes', wp(f) + '.'
    return '', 'No WordPress was found in the main folder of a site.'


def newest_php(f):
    """The newest version that is neither very new nor about to end, or else the newest with security fixes"""
    offer = php_offer(f)[::-1]
    best = [v for v in offer if settled(v)] or [v for v in offer if fixed(v)]
    return best[0] if best else ''


def wish_php(f):
    if any(map(fixed, f['php'])):
        return '', ''
    return 'yes', 'No installed version gets security fixes any more.'


def look_php(f):
    if any(map(fixed, f['php'])):
        return {'state': 'on', 'version': ', '.join(map(dotted, f['php'])), 'pkg': '', 'new': ''}
    n = newest_php(f)
    if n:
        return {'state': 'no', 'version': dotted(n), 'pkg': '', 'new': 'ea-php' + n, 'old': bool(f['php'])}
    if not f['offer']:
        return {'state': 'na', 'why': UNREAD}
    return {'state': 'na', 'why': 'cPanel\'s package list has no PHP version that still gets fixes.'}


def look_composer(f):
    if os.path.exists(COMPOSER) or shutil.which('composer'):
        return {'state': 'on', 'version': '', 'pkg': '', 'new': ''}
    return {
        'state': 'na',
        'why': (
            'cPanel does not bring it on this server and its package lists do not have it. An account can use its'
            ' own copy from getcomposer.org.'
        ),
    }


def look_wpt(f):
    p = 'wp-toolkit-cpanel'
    if p in f['have']:
        return {'state': 'on', 'version': f['have'][p], 'pkg': p, 'new': ''}
    return {'state': 'no', 'version': f['offer'].get(p, [''])[0], 'pkg': '', 'new': p}


def look_clamav(f):
    p = 'cpanel-clamav'
    if p in f['have']:
        on = f['units'].get('clamd', {}).get('on')
        return {'state': 'on' if on else 'down', 'version': f['have'][p], 'pkg': p, 'new': ''}
    m = re.search(r'(?m)^\s*cpanel-clamav:\s*(\d[\d.]*)', core.text(RPMVERSIONS))
    if m:
        return {'state': 'no', 'version': m.group(1), 'pkg': '', 'new': p}
    return {'state': 'na', 'why': 'This cPanel version does not offer it.'}


def look_guard(ask, package):
    """The state of a program that the Protection page looks after"""

    def found(f):
        st, why = ask()
        if st == 'on' and package == 'imunify-antivirus' and not f['units'].get(package, {}).get('on'):
            st = 'off'
        return {
            'state': {'on': 'on', 'off': 'down', 'missing': 'no'}.get(st, 'na'),
            'version': f['have'].get(package) or f['offer'].get(package, [''])[0],
            'why': why,
            'pkg': package if st in ('on', 'off') else '',
            'new': package if st == 'missing' else '',
        }

    return found


def item(key, cat, name, text, pkgs, on=on_plain, **more):
    """pkgs: package names, or a pattern for programs with a package for each version. on installs, no says why it
    cannot be installed, wish is (yes or nothing, reason), look replaces the search in the packages. unit is the
    service, + if it is named like the package. stay says why it is not removed here."""
    i = dict(key=key, cat=cat, name=name, text=text, pkgs=pkgs, on=on, no=None, wish=None, look=None, pick=True)
    i.update(unit='', mem='', ask='', ext='', stay='')
    i.update(more)
    return i


WEBASK = ' Apache restarts once, so a page can take a second longer.'


def advised(text):
    return lambda f: ('yes', text)


def only_if(text):
    return lambda f: ('', text)


ITEMS = [
    item(
        'own',
        'Speed',
        'Valkey per account',
        'A fast memory for database answers, also known as Redis. cPanel runs one in a closed container for each'
        ' account you choose.',
        r'^ea-valkey\d+$|^ea-redis\d+$',
        on_own,
        no=no_own,
        wish=wish_own,
        mem='A few MB for each account, and more as its cache fills.',
    ),
    item(
        'store',
        'Speed',
        'Valkey for the whole server',
        'The same kind of memory once for all sites. Right for a server with one owner.',
        ('valkey', 'redis'),
        on_store,
        no=no_store,
        wish=wish_store,
        unit='+',
        ext='redis',
        mem='Uses only what is stored, up to a limit that fits this server.',
    ),
    item(
        'memcached',
        'Speed',
        'Memcached',
        'A simpler memory for database answers that some older apps ask for.',
        ('memcached',),
        on_memcached,
        no=no_memcached,
        wish=wish_memcached,
        unit='memcached',
        ext='memcached',
        mem='Uses only what is stored, up to a limit that fits this server.',
    ),
    item(
        'http2',
        'Speed',
        'HTTP/2',
        'Loads many small files of a page over one connection.',
        ('ea-apache24-mod_http2',),
        on_module('http2_module'),
        no=no_http2,
        wish=wish_front,
        ask=WEBASK,
    ),
    item(
        'brotli',
        'Speed',
        'Brotli',
        'Packs text, styles and scripts smaller than gzip before they are sent.',
        ('ea-apache24-mod_brotli',),
        on_module('brotli_module'),
        no=no_apache,
        wish=wish_front,
        ask=WEBASK,
    ),
    item(
        'nginx',
        'Speed',
        'NGINX',
        'Answers visitors in front of Apache and sends images and saved pages itself. This is cPanel\'s own package.',
        ('ea-nginx',),
        on_nginx,
        no=no_nginx,
        wish=wish_nginx,
        unit='nginx',
        pick=False,
        ask=(
            ' It takes over ports 80 and 443 of all sites, and Apache moves behind it. Sites can be unreachable for up'
            ' to a minute. If a site then fails, it is taken out again by itself. You can go back later with Uninstall'
            ' on this page.'
        ),
    ),
    item(
        'av',
        'Security',
        'ImunifyAV',
        'Free scanner for harmful files in the accounts.',
        ('imunify-antivirus',),
        on_guard(guard.av_on),
        look=look_guard(guard.av_look, 'imunify-antivirus'),
        wish=advised('Finds hacked files before visitors or Google do.'),
        unit='imunify-antivirus',
        stay='Its maker removes it with its own script: imav-deploy.sh --uninstall.',
    ),
    item(
        'clamav',
        'Security',
        'ClamAV',
        'Virus scanner for mail, and for the "Virus Scanner" page of each account.',
        ('cpanel-clamav',),
        on_clamav,
        look=look_clamav,
        no=no_clamav,
        wish=wish_clamav,
        unit='clamd',
        mem='Needs over 1 GB of memory all the time.',
    ),
    item(
        'fwd',
        'Security',
        'firewalld',
        'The firewall behind Access and Open ports. Every port in use now stays open.',
        ('firewalld',),
        on_guard(guard.fwd_on),
        look=look_guard(guard.fwd_look, 'firewalld'),
        wish=advised('Without a firewall every port is open to everyone.'),
        stay='Without it every port is open. Change its ports on the page Open ports.',
    ),
    item(
        'module',
        'Security',
        'mod_remoteip',
        'Lets Apache see the address of the real visitor behind a proxy such as Cloudflare.',
        ('ea-apache24-mod_remoteip',),
        on_remoteip,
        no=no_apache,
        wish=wish_remoteip,
        ask=WEBASK,
        stay=(
            'The Protection page and NGINX build on it. Turn off "Real visitor addresses" there. The module alone does'
            ' nothing.'
        ),
    ),
    item(
        'wpt',
        'Websites',
        'WP Toolkit',
        'Updates, copies and protects all WordPress sites from one page. It comes with cPanel.',
        ('wp-toolkit-cpanel',),
        on_wpt,
        look=look_wpt,
        wish=wish_wpt,
        stay=(
            'cPanel installs it as a part of itself, and its site lists and settings would be lost. Ask cPanel support'
            ' if you want to be without it.'
        ),
    ),
    item(
        'php',
        'Websites',
        'PHP',
        'Runs the sites. Versions and extensions have their own tab.',
        (),
        on_php,
        look=look_php,
        wish=wish_php,
        stay='Remove single versions on the tab PHP versions.',
    ),
    item(
        'node',
        'Websites',
        'Node.js',
        'For apps that are written in JavaScript.',
        r'^ea-nodejs\d+$',
        wish=only_if('Install it when an app needs it.'),
        mem='Only an app that runs uses memory.',
    ),
    item('composer', 'Websites', 'Composer', 'Fetches the parts a PHP project is built from.', (), look=look_composer),
    item(
        'magick',
        'Websites',
        'ImageMagick',
        'Changes the size and format of pictures for apps that ask for it. PHP has its own simpler tool for this (gd).',
        ('ImageMagick',),
        wish=only_if('Install it when an app needs it. The PHP extension imagick is not in cPanel\'s package list.'),
    ),
    item(
        'git',
        'Tools',
        'git',
        'Keeps versions of code and fetches projects.',
        ('git',),
        wish=advised('cPanel uses it too.'),
        stay='cPanel needs it for its Git page.',
    ),
    item(
        'htop',
        'Tools',
        'htop',
        'Shows what uses the processor and memory, live in the terminal.',
        ('htop',),
        wish=advised('Small, and helps when the server is slow.'),
    ),
    item(
        'ncdu',
        'Tools',
        'ncdu',
        'Shows which folders fill the disk.',
        ('ncdu',),
        wish=advised('Small, and helps when the disk fills up.'),
    ),
    item(
        'iotop',
        'Tools',
        'iotop',
        'Shows which program reads and writes the disk most.',
        ('iotop', 'iotop-c'),
        wish=advised('Small, and helps when the disk is busy.'),
    ),
    item('tmux', 'Tools', 'tmux', 'Keeps a terminal alive when your connection drops.', ('tmux',)),
    item('mtr', 'Tools', 'mtr', 'Shows where a slow connection loses time.', ('mtr',)),
    item('iftop', 'Tools', 'iftop', 'Shows who uses the network line right now.', ('iftop',)),
    item('jq', 'Tools', 'jq', 'Reads JSON answers in the terminal.', ('jq',)),
    item(
        'cfd',
        'Cloudflare',
        'cloudflared',
        'Opens WHM or an app through a Cloudflare Tunnel, without an open port. Connect it afterwards with the command'
        ' from your Cloudflare dashboard.',
        ('cloudflared',),
        on_guard(guard.cfd_on),
        look=look_guard(guard.cfd_look, 'cloudflared'),
        wish=only_if('Only if you want to use a Cloudflare Tunnel.'),
        stay=(
            'A tunnel can be your only way into WHM. Stop it in your Cloudflare dashboard first, then run dnf remove'
            ' cloudflared.'
        ),
    ),
]
BY = {i['key']: i for i in ITEMS}
EPEL = ('valkey', 'htop', 'ncdu', 'iftop', 'ImageMagick', 'iotop-c')


def by_version(i):
    return not isinstance(i['pkgs'], tuple)


def fits(i, names):
    """The packages of a program among the names, the best one first"""
    if not by_version(i):
        return [n for n in i['pkgs'] if n in names]

    def order(n):
        return 'valkey' in n, len(re.search(r'\d+$', n).group()), n

    return sorted((n for n in names if re.match(i['pkgs'], n)), key=order, reverse=True)


def unit_of(i, package):
    return package if i['unit'] == '+' else i['unit']


def newer(have, offer, f):
    """The offered package if it is a newer version of the installed one with a name of its own, or nothing"""
    if not offer or offer[0] in have:
        return ''
    family = [n.rstrip('0123456789') for n in (offer[0], have[0])]
    is_newer = ver(f['offer'][offer[0]][0]) > ver(f['have'][have[0]])
    return offer[0] if family[0] == family[1] and is_newer else ''


def look_packages(i, f):
    have = fits(i, f['have'])
    offer = [n for n in fits(i, f['offer']) if not f['offer'][n][2].startswith('EOL ')]
    if have:
        p = have[0]
        stopped = i['unit'] and not f['units'].get(unit_of(i, p), {}).get('on')
        return {
            'state': 'down' if stopped else 'on',
            'pkg': p,
            'version': f['have'][p],
            'new': newer(have, offer, f) if by_version(i) else '',
            'all': have,
        }
    if offer:
        return {'state': 'no', 'new': offer[0], 'version': f['offer'][offer[0]][0]}
    return {'state': 'na', 'why': missing(i, f)}


def look(i, f):
    """state: on, down (installed, not running), no (can be installed), na (why says it). pkg: installed, new: what
    would be installed."""
    s = {'version': '', 'why': '', 'pkg': '', 'new': '', 'all': [], 'auto': True}
    if i['look']:
        s.update(i['look'](f))
        s['all'] = [s['pkg']] if s['pkg'] else []
    else:
        s.update(look_packages(i, f))
    if i['no'] and (s['state'] in ('no', 'na') or s['new']):
        why = i['no'](f)
        if why and s['state'] == 'no':
            s['state'] = 'na'
        if why:
            s['new'] = ''
        if s['state'] == 'na':
            s['why'] = why or s['why']
    if s['state'] == 'down' and i['unit']:
        s['auto'] = f['units'].get(unit_of(i, s['pkg']), {}).get('auto', False)
    s['level'], s['because'] = i['wish'](f) if i['wish'] else ('', '')
    s['wanted'] = s['state'] == 'no' and s['level'] == 'yes'
    return s


UNREAD = 'The program lists have not been read yet.'


def missing(i, f):
    if not f['offer']:
        return UNREAD
    n = 'ea-' if by_version(i) else i['pkgs'][0]
    if n in EPEL and not any(r.lower().startswith('epel') for r in f['repos']):
        return 'It is in EPEL, an extra package list that is not set up on this server.'
    if n.startswith('ea-') and not any('ea4' in r.lower() for r in f['repos']):
        return 'cPanel\'s package list (EasyApache 4) is not set up on this server.'
    return 'The package lists of this server do not have it.'


def label(i, package=''):
    """The name of a program with the version that its package name holds"""
    if re.match(r'^ea-valkey\d|^ea-redis\d\d', package):
        return i['name'] + ' ' + re.sub(r'(\d)(\d)$', r'\1.\2', package[9:])
    if package.startswith('ea-nodejs'):
        return i['name'] + ' ' + package[9:]
    return i['name']


def install(key, opt=None):
    i = BY[key]
    f = facts()
    s = look(i, f)
    if s['state'] == 'na':
        raise Problem(s['why'])
    if s['state'] == 'down':
        raise Problem('It is installed but not running. Use Start.')
    if not s['new']:
        return 'It was already installed.'
    new = s['new']
    said = i['on'](i, s, opt, f) or ''
    s = look(i, facts())
    if s['state'] != 'on':
        raise Problem('It ran, but %s is not ready. %s' % (i['name'], s['why']))
    if key != 'php':
        undo = () if i['stay'] else ('remove', [key, new])
        core.record(ME, 'Installed ' + label(i, new), *undo)
    return said


def begin(key):
    """Starts a program that is installed but not running, and never opens it to the outside."""
    i = BY[key]
    s = look(i, facts())
    if s['state'] != 'down':
        raise Problem('%s is not waiting to be started.' % i['name'])
    unit = unit_of(i, s['pkg'])
    try:
        said = begin_unit(key, unit)
    except Problem:
        if key not in ('fwd', 'clamav') and not s['auto']:
            out('systemctl', 'disable', '--now', unit)
        raise
    undo = ('stop', [key, unit]) if key in PORTS else ()
    core.record(ME, 'Started ' + i['name'], *undo)
    return said


def begin_unit(key, unit):
    if key == 'fwd':
        guard.fwd_on()
    elif key == 'clamav':
        core.api('configureservice', 'service=clamd', 'enabled=1', 'monitored=1')
        run(core.SCRIPTS + 'restartsrv_clamd', limit=180)
    elif key == 'nginx':
        before = answers()
        run('systemctl', 'enable', '--now', 'nginx', limit=120)
        compare(before)
    else:
        run('systemctl', 'enable', '--now', unit, limit=120)
        if key in PORTS:
            port_closed(unit, PORTS[key])
            if key == 'store' and len(core.accounts()) > 1 and not commands_closed(unit):
                run('systemctl', 'disable', '--now', unit)
                raise Problem(
                    'Every account could change its settings, so it was stopped again. Uninstall it and install it'
                    ' here, then it is set up safely.'
                )
            return 'Only programs on this server can reach it.'


def halt(key, unit):
    if (key, unit) not in (('store', 'valkey'), ('store', 'redis'), ('memcached', 'memcached')):
        raise Problem('Unknown program.')
    if not core.is_active(unit):
        raise Problem('%s is already stopped.' % BY[key]['name'])
    run('systemctl', 'disable', '--now', unit)
    return BY[key]['name'] + ' is stopped again.'


def containers():
    """[(account, name, package)] of cPanel's caches in containers"""
    c = core.read(PODS, {})
    if not isinstance(c, dict):
        return []
    return sorted(
        (str(v.get('user')), n, v['pkg'])
        for n, v in c.items()
        if isinstance(v, dict) and re.match(r'^ea-(valkey|redis|memcached)\d+$', str(v.get('pkg')))
    )


def clients(port):
    """Accounts that are connected to the port now"""
    said = out('ss', '-Htnp', 'state', 'established', '( dport = :%d )' % port)[1]
    return [x for x in map(owner, re.findall(r'pid=(\d+)', said)) if x]


def who(key, package):
    """[(label, text)] about who uses it, only what can really be seen"""
    if key == 'own':
        users = [u for u, n, p in containers() if p == package]
        return [('Accounts with their own cache', counted(users) or 'None')]
    if key in PORTS:
        now = counted(clients(PORTS[key])) or 'Nobody'
        return [('Connected right now', now + '. A site that uses it only for a moment cannot be seen here.')]
    if key == 'nginx':
        return [('Used by', 'All sites. Apache answers visitors again afterwards, on ports 80 and 443.')]
    if key in ('http2', 'brotli'):
        return [('Used by', 'All sites. They keep working without it, only a little slower.')]
    if key == 'clamav':
        said = (
            'The Virus Scanner page in cPanel, and mail if its check for harmful files is on in the Exim'
            ' Configuration Manager.'
        )
        return [('Used by', said)]
    rows = [('Running right now', counted(running(package)) or 'Nobody')]
    if key == 'node':
        rows.append(('Cannot be seen', 'Apps that are stopped now, or that start again later.'))
    if key == 'magick':
        rows.append(('Cannot be seen', 'Sites that call it only when a picture is uploaded.'))
    return rows


def blocked(key, packages):
    """Why it is not removed, or an empty text."""
    if key == 'own' and any(p == packages[0] for u, n, p in containers()):
        return 'Accounts still have a cache from it. Remove those first on the tab "Cache per account".'
    if key == 'magick' and glob.glob(ROOT + '[0-9]*/root/usr/lib64/php/modules/imagick.so'):
        return 'The PHP extension imagick is installed and needs it.'
    more = sorted(preview(packages) - set(packages))
    return 'Other programs need it and would be removed with it: %s.' % ', '.join(more[:8]) if more else ''


def removable(key, package):
    i = BY.get(key)
    if not i or i['stay']:
        raise Problem('This program is not removed here.')
    if not isinstance(package, str) or package not in fits(i, [package]):
        raise Problem('Unknown program.')
    if package not in rpms([package]):
        raise Problem('%s is not installed any more.' % i['name'])
    return i


def remove_module(package):
    """Takes a part out of Apache, and puts it back if a site does not work without it."""
    web_ready()
    before = answers()
    drop([package])
    try:
        web_ok()
        return compare(before)
    except Problem as e:
        dnf(package)
        web_ok()
        raise Problem('It was put back because: %s' % e)


def remove(key, package):
    i = removable(key, package)
    why = blocked(key, [package])
    if why:
        raise Problem(why)
    said = ''
    if key == 'nginx':
        web_ready()
        before = answers()
        drop([package])
        said = apache_back(before)
    elif key in ('http2', 'brotli'):
        said = remove_module(package)
    elif key == 'clamav':
        cpanel_part('clamav', '')
    else:
        drop([package])
    if key == 'store':
        for p in glob.glob('/etc/%s/weareboss-cache.conf' % package) + glob.glob('/etc/weareboss-cache.conf'):
            os.unlink(p)
    if package in rpms([package]):
        raise Problem('It ran, but %s is still installed.' % i['name'])
    core.record(ME, 'Removed ' + label(i, package), 'install', [key])
    return said


def php_offer(f):
    return sorted({n[6:] for n in f['offer'] if re.match(r'^ea-php\d+$', n)}, key=lambda v: ver(dotted(v)))


def tails(names, v):
    """What stands behind 'ea-php84-' in the package names of a version, '' for ea-php84 itself"""
    return {n[len('ea-php' + v) :].lstrip('-') for n in of_php(v, names)}


def php_set(v, like, f):
    """(packages, what the wanted set has but this version does not)"""
    if like == 'standard':
        want = set(STANDARD)
    else:
        want = (tails(f['have'], like) - set(NOT_COPIED)) | set(NEEDED)
    have = tails(f['offer'], v)
    if any(t.startswith('php-ioncube') for t in want):
        # Each PHP version has its own ionCube package, php-ioncube14 for one and php-ioncube15 for another
        new = sorted((t for t in have if re.match(r'^php-ioncube\d+$', t)), key=ver)
        want = {t for t in want if not t.startswith('php-ioncube')} | {new[-1] if new else 'php-ioncube'}
    built_in = {'php-opcache'} if ver(dotted(v)) >= (8, 5) else set()
    short = sorted(t.replace('php-', '') for t in want - have - built_in)
    return sorted(php_package(v, t) for t in want & have), short


def settings_back(v, since):
    """A removal keeps changed settings beside the old place as .rpmsave. Those that were set aside after `since` are
    used again."""
    for d in ('', '/php.d', '/php-fpm.d'):
        for p in glob.glob('%s%s/root/etc%s/*.rpmsave' % (ROOT, v, d)):
            if os.stat(p).st_ctime >= since and os.path.exists(p[:-8]):
                os.rename(p, p[:-8])


def php_add(v, like, packages=None, since=0):
    f = facts()
    if v not in php_offer(f):
        raise Problem('This PHP version is not in the package list.')
    if v in f['php']:
        raise Problem('PHP %s is already installed.' % dotted(v))
    if like != 'standard' and like not in f['php']:
        raise Problem('Choose an installed version to copy the extensions from.')
    if packages:
        names = of_php(v, [p for p in packages if p in f['offer']])
        short = []
    else:
        names, short = php_set(v, like, f)

    def check():
        if since:
            settings_back(v, since)
        php_works([v], {})
        if 'ea-php' + v not in core.api('php_get_installed_versions').get('versions', []):
            raise Problem('cPanel does not list the new version.')

    said = with_web(names, check)
    core.record(ME, 'Installed PHP ' + dotted(v), 'phpdel', [v])
    if short:
        said += ' Not available for this version: %s.' % ', '.join(short)
    own = glob.glob(ROOT + '[0-9]*/root/etc/php.d/zz-*.ini')
    if any('Written by WeAreBoss' in core.text(p) for p in own):
        said += ' The Protection page also has PHP settings. Apply them again so they cover this version.'
    return said


def php_blocked(v):
    """Why a version is not removed, or an empty text"""
    n = php_sites().get(v, 0)
    if n:
        return '%s still use%s it. Move them to another version first.' % (core.many(n, 'site'), 's' if n == 1 else '')
    if v == php_default():
        return 'It is the standard version of this server. Choose another standard first in WHM > MultiPHP Manager.'
    return ''


def php_gone_with(v, f):
    """All packages that leave with a PHP version. Raises Problem if it has to stay."""
    names = of_php(v, f['have'])
    if v not in f['php'] or not names:
        raise Problem('PHP %s is not installed.' % v[:3])
    why = php_blocked(v)
    if why:
        raise Problem(why)
    gone = preview(names)
    own = of_php(v, gone)
    more = sorted(gone - set(own))
    if more:
        raise Problem('Other programs need it: %s.' % ', '.join(more[:8]))
    return sorted(set(own) | set(names))


def php_del(v):
    f = facts()
    known = f['offer']
    names = php_gone_with(v, f)
    since = int(time.time())
    web_ready()
    before = answers()
    drop(names)
    guard.php_reload()
    try:
        said = compare(before)
    except Problem as e:
        if known and 'ea-php' + v not in known:
            raise Problem(
                'PHP %s is removed and the package list no longer has it, so it cannot be put back. Look at your'
                ' sites: %s' % (dotted(v), e)
            )
        dnf(*[n for n in names if n in known or not known])
        settings_back(v, since)
        guard.php_reload()
        raise Problem('PHP %s was put back because: %s' % (dotted(v), e))
    undo = ('phpadd', [v, names, since]) if 'ea-php' + v in known else ()
    core.record(ME, 'Removed PHP ' + dotted(v), *undo)
    return said


def php_who(v):
    jobs = [os.path.basename(p) for p in glob.glob(CRONS + '/*') if 'ea-php%s/' % v in core.peek(p)]
    now = running('ea-php%s-php-cli' % v) + running('ea-php%s-php-fpm' % v)
    return [
        ('Sites', core.many(php_sites().get(v, 0), 'site')),
        ('Scheduled jobs (cron) that call it', first_eight(jobs) or 'None'),
        ('Running right now', counted(now) or 'Nobody'),
        ('Cannot be seen', 'Folders that choose this version by themselves in a .htaccess file.'),
    ]


def ext(package):
    """('84', 'php-gd') for 'ea-php84-php-gd'. Refuses everything that is not an extension of an installed PHP."""
    m = re.match(r'^ea-php(\d+)-(php-[a-z0-9_]+)$', package if isinstance(package, str) else '')
    if not m or m.group(1) not in installed_php() or m.group(2) in HIDDEN:
        raise Problem('Unknown extension.')
    return m.groups()


def ext_add(packages, since=0):
    f = facts()
    exts = [ext(p) for p in packages]
    versions = sorted({v for v, _t in exts})
    if any(p not in f['offer'] for p in packages):
        raise Problem('This extension is not in the package list.')
    was = {v: php_warnings(v) for v in versions}

    def check():
        if since:
            settings_back(versions[0], since)
        php_works(versions, was)

    said = with_web(packages, check)
    names = ', '.join('%s for PHP %s' % (t[4:], dotted(v)) for v, t in exts)
    undo = ('extdel', packages) if len(packages) == 1 else ()
    core.record(ME, 'Added ' + names, *undo)
    return 'Added %s. %s' % (names, said)


def ext_blocked(package):
    v, t = ext(package)
    if t in NEEDED:
        return 'Nearly every web app needs it.'
    more = sorted(preview([package]) - {package})
    return 'Other packages need it: %s.' % ', '.join(more[:6]) if more else ''


def ext_del(package):
    v, t = ext(package)
    if package not in rpms([package]):
        raise Problem('This extension is not installed.')
    why = ext_blocked(package)
    if why:
        raise Problem(why)
    web_ready()
    was = {v: php_warnings(v)}
    before = answers()
    since = int(time.time())
    drop([package])
    try:
        php_works([v], was)
        said = compare(before)
    except Problem as e:
        dnf(package)
        settings_back(v, since)
        guard.php_reload()
        raise Problem('%s was put back because: %s' % (t[4:], e))
    core.record(ME, 'Removed %s from PHP %s' % (t[4:], dotted(v)), 'extadd', [package, since])
    return said


def uapi(user, call, *args):
    if user not in core.accounts():
        raise Problem('Unknown account.')
    said = out('/usr/local/cpanel/bin/uapi', '--output=json', '--user=' + user, 'EAPodman', call, *args, limit=1200)[1]
    try:
        r = json.loads(said[said.index('{') :]).get('result') or {}
    except ValueError:
        raise Problem('cPanel gave no answer.')
    if not r.get('status'):
        why = ' '.join(map(str, r.get('errors') or [])) or 'no reason given'
        raise Problem('cPanel did not do it: %s' % why[-400:])
    return r.get('data') or {}


def socket_of(user, name, package):
    try:
        home = pwd.getpwnam(user).pw_dir
    except KeyError:
        home = '/home/' + user
    return '%s/ea-podman.d/%s/%s.sock' % (home, name, re.sub(r'^ea-|\d+$', '', package))


def give(user):
    i = BY['own']
    s = look(i, facts())
    if not s['pkg']:
        raise Problem('Install "%s" first.' % i['name'])
    if any(u == user for u, n, p in containers()):
        raise Problem('%s already has a cache.' % user)
    name = str(uapi(user, 'install', 'name=' + s['pkg']).get('container_name') or '')
    if not re.match(r'^[\w.-]+$', name):
        raise Problem('cPanel did not say which container it made.')
    for n in range(20):
        if os.path.lexists(socket_of(user, name, s['pkg'])):
            break
        time.sleep(1)
    else:
        try:
            uapi(user, 'uninstall', 'container_name=' + name)
        except Problem as e:
            raise Problem('The cache did not start, and it could not be removed again. %s' % e)
        raise Problem('The cache did not start, so it was removed again.')
    core.record(ME, 'Cache for ' + user, 'take', [user, name])
    return 'Connect the site with the address shown for %s.' % user


def take(user, name):
    if not any(u == user and n == name for u, n, p in containers()):
        raise Problem('This cache does not exist any more.')
    uapi(user, 'uninstall', 'container_name=' + name)
    if any(n == name for u, n, p in containers()):
        raise Problem('It ran, but cPanel still lists the cache.')
    core.record(ME, 'Removed the cache of ' + user, 'give', [user])


JOBS = {
    'install': install,
    'begin': begin,
    'remove': remove,
    'refresh': refresh,
    'update': update_all,
    'phpadd': php_add,
    'phpdel': php_del,
    'extadd': lambda p, since=0: ext_add([p], since),
    'extdel': ext_del,
    'give': give,
    'take': take,
}


def step(name, call, *args):
    return {'name': name, 'call': call, 'args': list(args)}


def go(steps):
    if not steps:
        raise Problem('Nothing was selected.')
    held = core.lock(ME)
    core.start(ME, steps)
    held.close()


def later(make, said):
    """An undo here can take minutes, so it runs as a job of this page."""

    def undo(args):
        go([make(*args)])
        return said + ' The Programs page shows how it goes.'

    return undo


def undo_remove(key, package):
    i = removable(key, package)
    return step('Remove ' + label(i, package), 'remove', key, package)


def undo_install(key):
    if look(BY[key], facts())['state'] != 'no':
        raise Problem('%s cannot be installed now, or it is already there.' % BY[key]['name'])
    return step('Install ' + BY[key]['name'], 'install', key)


def undo_phpdel(v):
    if php_blocked(v):
        raise Problem(php_blocked(v))
    return step('Remove PHP ' + dotted(v), 'phpdel', v)


UNDO = {
    'remove': later(undo_remove, 'It is being removed.'),
    'install': later(undo_install, 'It is being installed again.'),
    'stop': lambda a: halt(*a),
    'phpdel': later(undo_phpdel, 'It is being removed.'),
    'phpadd': later(
        lambda v, names, since=0: step('Install PHP ' + dotted(v), 'phpadd', v, 'standard', names, since),
        'It is being installed again.',
    ),
    'extdel': later(lambda p: step('Remove ' + ext(p)[1][4:], 'extdel', p), 'It is being removed.'),
    'extadd': later(lambda p, since=0: step('Add ' + ext(p)[1][4:], 'extadd', p, since), 'It is being added again.'),
    'take': later(lambda u, n: step('Remove the cache of ' + u, 'take', u, n), 'It is being removed.'),
    'give': later(lambda u: step('Cache for ' + u, 'give', u), 'It is being set up again, empty.'),
}


def ext_option(i, form, f):
    """The PHP versions chosen for the extension of a cache, or None"""
    choice = form.get('ext_' + i['key'])
    return choice if i['ext'] and choice in ['used', 'all', 'none'] + f['php'] else None


def install_steps(do, arg, form):
    f = facts()
    if do == 'one':
        chosen = [i for i in ITEMS if i['key'] == arg]
    else:
        if do == 'all':
            keys = form.get('keys', '').split(',')
        else:
            keys = [k for k in BY if form.get('pick_' + k)]
        chosen = [i for i in ITEMS if i['key'] in keys and i['pick'] and not shared(i, f)]
    steps = []
    for i in chosen:
        new = look(i, f)['new']
        if new:
            steps.append(step('Install ' + label(i, new), 'install', i['key'], ext_option(i, form, f)))
    return steps


def setup():
    """Installs what is recommended for this server. install.sh calls this once."""
    try:
        refresh()
        f = facts()
        keys = [i['key'] for i in ITEMS if i['pick'] and i['key'] not in ('nginx', 'php') and look(i, f)['wanted']]
        steps = install_steps('all', '', {'keys': ','.join(keys)})
        said = 'Every recommended program is installed.'
        if steps:
            go(steps)
            names = ', '.join(s['name'].replace('Install ', '') for s in steps)
            said = 'Installing in the background: %s.' % names
    except Problem as e:
        said = 'The recommended programs were not installed: %s Do it on the Programs page.' % e
    print(json.dumps({'said': said}))


def php_step(do, form):
    v = form.get('v', '')
    f = facts()
    like = form.get('like') or 'standard'
    known = php_offer(f) if do == 'phpadd' else f['php']
    if v not in known or like not in ['standard'] + f['php']:
        raise Problem('Unknown PHP version.')
    if do == 'phpadd':
        return step('Install PHP ' + dotted(v), 'phpadd', v, like)
    return step('Remove PHP ' + dotted(v), 'phpdel', v)


def change(do, form):
    """Checks a button press and starts the work. Returns the page to show."""
    do, _s, arg = do.partition(':')
    if do == 'refresh':
        go([step('Read the package lists again', 'refresh')])
        return ME
    if do == 'update':
        go([step('Install all updates of the system', 'update')])
        return ME
    if do in ('all', 'picked', 'one'):
        go(install_steps(do, arg, form))
        return ME
    if do == 'start' and arg in BY:
        go([step('Start ' + BY[arg]['name'], 'begin', arg)])
        return ME
    if do == 'remove':
        i = removable(form.get('key'), form.get('pkg'))
        go([step('Remove ' + label(i, form['pkg']), 'remove', i['key'], form['pkg'])])
        return ME
    if do in ('phpadd', 'phpdel'):
        go([php_step(do, form)])
        return ME + '&tab=php'
    if do in ('extadd', 'extdel'):
        v, t = ext(arg)
        title = 'Add %s to PHP %s' if do == 'extadd' else 'Remove %s from PHP %s'
        go([step(title % (t[4:], dotted(v)), do, arg)])
        return ME + '&tab=php&v=' + v
    if do == 'give':
        if form.get('user') not in core.accounts():
            raise Problem('Choose an account.')
        go([step('Cache for ' + form['user'], 'give', form['user'])])
        return ME + '&tab=cache'
    if do == 'take':
        user = next((u for u, n, p in containers() if n == arg), '')
        if not user:
            raise Problem('This cache does not exist any more.')
        go([step('Remove the cache of ' + user, 'take', user, arg)])
        return ME + '&tab=cache'
    raise Problem('Unknown button.')


def hint_to(text, path, name):
    """A hint that ends with a link to a page of WHM"""
    return '<p class="hint">%s %s.</p>' % (ui.esc(text), ui.whm(path, name))


def pills(i, s):
    if s['state'] == 'on':
        first = ui.pill('good', ('Installed ' + s['version']).strip())
    elif s['state'] == 'down':
        first = ui.pill('bad', 'Not running') if s['auto'] else ui.pill('grey', 'Switched off')
    elif s['state'] == 'no':
        first = ui.pill('bad', 'Only old versions') if s.get('old') else ui.pill('grey', 'Not installed')
    else:
        first = ui.pill('grey', 'Not known yet' if s['why'] == UNREAD else 'Not available here')
    return first + (' ' + ui.pill('warn', 'Recommended') if s['wanted'] else '')


def ext_choice(i, f):
    if not i['ext']:
        return ''
    can = []
    for v in f['php']:
        p = php_package(v, 'php-' + i['ext'])
        if p in f['offer'] and p not in f['have']:
            can.append((v, 'PHP ' + dotted(v)))
    if not can:
        return ''
    options = [('used', 'versions in use'), ('all', 'all versions')] + can + [('none', 'none')]
    return ui.choose('ext_' + i['key'], 'PHP extension for', options, 'used')


def shared(i, f):
    """A cache that several accounts could read is only installed after its own question."""
    return bool(i['ext']) and f['accounts'] > 1


def row_note(i, s, f):
    """The line below the name of a program"""
    said = []
    if s['state'] == 'on':
        u = f['units'].get(unit_of(i, s['pkg']), {})
        mem = u.get('mem', 0)
        if u.get('asleep'):
            said.append('It sleeps now and wakes up by itself when it is needed.')
        elif mem > 2**20:
            said.append('Uses %s of memory now.' % core.size(mem))
    elif s['state'] == 'down':
        said.append('It is installed, but it does not run.')
        if not s['auto']:
            said.append('It is set not to start by itself.')
    elif s['state'] == 'na':
        said.append(s['why'])
    else:
        said += [s['because'], i['mem']]
        if i['ext'] == 'redis' and not any(n.endswith('-php-redis') for n in f['offer']):
            said.append(
                'cPanel has no PHP extension package for it. The WordPress plugin Redis Object Cache works without one.'
            )
    if s['new'] and s['state'] != 'no':
        said.append('Version %s is available next to it.' % f['offer'][s['new']][0])
    return ' '.join(x for x in said if x)


def install_button(i, s, f):
    name = label(i, s['new'])
    if s['state'] == 'no' and s['version'] and name == i['name']:
        name += ' ' + s['version']
    more = i['ask']
    if not more and shared(i, f):
        more = ' ' + s['because']
    word = 'Install'
    if s['state'] != 'no' and i['key'] == 'node':
        word += ' ' + s['new'].replace('ea-nodejs', '')
    ask = 'Install %s?%s' % (name, more)
    return ui.button('one:' + i['key'], word, off=f['busy'], ask=ask, label='Install ' + i['name'])


def row(i, s, f):
    b = ''
    if s['new']:
        b += ext_choice(i, f) + install_button(i, s, f)
    if s['state'] == 'down':
        b += ui.button(
            'start:' + i['key'],
            'Start',
            off=f['busy'],
            ask='Start %s now, and again after each restart of the server?' % i['name'],
            label='Start ' + i['name'],
        )
    if s['pkg'] and not i['stay']:
        for p in s['all']:
            version = label(i, p)[len(i['name']) :] if len(s['all']) > 1 else ''
            b += ui.page_link(ME, 'Uninstall' + version, remove=i['key'], pkg=p)
    if i['key'] == 'php':
        b += ui.page_link(ME, 'PHP versions', tab='php')
    if i['key'] == 'own' and s['pkg']:
        b += ui.page_link(ME, 'Choose accounts', tab='cache')
    if i['key'] == 'http2' and s['state'] == 'na' and not f['lsws']:
        b += ui.whm('scripts7/EasyApache4', 'EasyApache 4')
    return {
        'name': i['name'],
        'badge': pills(i, s),
        'text': i['text'],
        'now': row_note(i, s, f),
        'controls': b,
        'pick': 'pick_' + i['key'] if s['state'] == 'no' and i['pick'] and not shared(i, f) else None,
    }


PAID = [
    (
        'LiteSpeed',
        'A faster web server that takes the place of Apache.',
        'https://www.litespeedtech.com',
        lambda f: f['lsws'],
    ),
    (
        'JetBackup',
        'Backups to other places, and restore of single files and databases.',
        'https://www.jetbackup.com',
        lambda f: 'jetbackup5-cpanel' in f['have'] or os.path.isdir('/usr/local/jetapps'),
    ),
    (
        'Imunify360',
        'Firewall, malware cleaning and attack protection in one program.',
        'https://www.imunify360.com',
        lambda f: 'imunify360-firewall' in f['have'],
    ),
    (
        'KernelCare',
        'Repairs the running system core without a restart.',
        'https://tuxcare.com/enterprise-live-patching-services/kernelcare-enterprise/',
        lambda f: 'kernelcare' in f['have'],
    ),
    (
        'Softaculous',
        'Installs hundreds of web apps from cPanel with one click.',
        'https://www.softaculous.com',
        lambda f: os.path.isdir('/usr/local/cpanel/whostmgr/docroot/cgi/softaculous'),
    ),
]


def list_age(f):
    if f['at']:
        return 'Package lists read %s.' % core.ago(f['at'])
    return 'The package lists have not been read yet. Press "Refresh list".'


def advice_card(seen, f):
    todo = [(i, s) for i, s in seen if s['wanted'] and i['pick']]
    names = []
    for i, s in todo:
        show = s['version'] and i['key'] not in ('php', 'node', 'own')
        names.append(label(i, s['new']) + (' ' + s['version'] if show else ''))
    badge = ''
    buttons = ''
    if todo:
        said = 'Missing: %s.' % ', '.join(names)
        badge = ui.pill('warn', '%d missing' % len(todo))
        buttons = ui.button(
            'all',
            'Install all recommended (%d)' % len(todo),
            main=True,
            off=f['busy'],
            ask=(
                'Install these programs?\n\n%s\n\nThey are installed one after the other. If one fails, the'
                ' others go on.%s'
            )
            % ('\n'.join(names), WEBASK if any(i['ask'] for i, s in todo) else ''),
        )
    elif f['offer']:
        said = 'Every program that is recommended for this server is installed.'
        badge = ui.pill('good', 'Complete')
    else:
        said = 'What can be installed is not known yet.'
    buttons += ui.button('refresh', 'Refresh list', plain=bool(todo), off=f['busy'])
    return ui.card(
        'Recommended for this server',
        ui.form(ME, ui.hint(said) + ui.acts(buttons), keys=','.join(i['key'] for i, s in todo))
        + ui.hint(
            '%s A recommendation depends on this server: its memory, its sites and what already runs. All programs are'
            ' free, except the last group.'
            % list_age(f)
        ),
        badge,
    )


def updates_card(f):
    try:
        found = waiting_updates()
    except Problem:
        return ''
    if not found:
        said = 'The system and its programs are up to date.'
        return ui.card('Updates of the system', ui.hint(said), ui.pill('good', 'Up to date'))
    ask = (
        'Install %s now?\n\nServices such as Apache or the database can restart for a moment. The sites are checked'
        ' before and after. A new kernel works after the next restart of the server.'
        % core.many(len(found), 'update')
    )
    button = ui.button('update', 'Install all updates (%d)' % len(found), main=True, off=f['busy'], ask=ask)
    return ui.card(
        'Updates of the system',
        ui.hint('New versions of installed programs. They often close security holes.')
        + ui.more('Which ones', ui.table(['Program', 'New version'], found))
        + ui.acts(ui.form(ME, button)),
        ui.pill('warn', '%d waiting' % len(found)),
    )


def several_group(f):
    ask = (
        'Install the programs you ticked, one after the other? If a part of Apache is among them, Apache restarts once.'
    )
    return ui.group(
        'Install several at once',
        ui.hint('Tick the programs above, then press the button.')
        + ui.acts(ui.button('picked', 'Install selected', off=f['busy'], ask=ask)),
    )


def paid_group(f):
    rows = []
    for name, text, url, there in PAID:
        badge = ui.pill('good', 'Installed') if there(f) else ui.pill('grey', 'Not installed')
        rows.append({'name': name, 'badge': badge, 'text': text, 'controls': ui.link(url, 'Website')})
    return ui.group('Paid programs', ui.items(rows))


def page_programs(f):
    seen = [(i, look(i, f)) for i in ITEMS]
    groups = ''
    for cat in ('Speed', 'Security', 'Websites', 'Tools', 'Cloudflare'):
        groups += ui.group(cat, ui.items([row(i, s, f) for i, s in seen if i['cat'] == cat]))
    if any(s['state'] == 'no' and i['pick'] for i, s in seen):
        groups += several_group(f)
    html = advice_card(seen, f) + updates_card(f) + ui.form(ME, groups) + paid_group(f)
    stay = [(i['name'], i['stay']) for i, s in seen if i['stay'] and s['state'] in ('on', 'down')]
    if stay:
        html += ui.more('Programs that are not removed on this page', ui.facts(stay))
    return html


def page_remove(key, package):
    i = removable(key, package)
    try:
        why = blocked(key, [package])
    except Problem as e:
        why = str(e)
    users = who(key, package)
    body = ui.facts(users + [('Why not', why) if why else ('Removed with it', 'Nothing else')])
    if key == 'nginx':
        body += ui.hint('Apache moves back to ports 80 and 443. Sites can be unreachable for up to a minute.')
    if key in PORTS:
        body += ui.hint(
            'What it holds is lost. A cache fills again by itself, but a site that is set to use it may show an error'
            ' until you turn that off in the site.'
        )
    ask = 'Uninstall %s now?\n\n%s: %s' % ((label(i, package),) + users[0])
    buttons = ui.acts(
        ui.button('remove', 'Uninstall', main=True, off=bool(why), ask=ask),
        ui.page_link(ME, 'Back'),
    )
    return ui.card('Uninstall ' + label(i, package), body + ui.form(ME, buttons, key=key, pkg=package))


def version_row(v, f, used, std):
    here = v in f['php']
    name = '<b>PHP %s</b>' % ui.esc(dotted(v))
    links = ''
    if here:
        links = ui.page_link(ME, 'Extensions', tab='php', v=v) + ' '
        if not php_blocked(v):
            links += ui.page_link(ME, 'Uninstall', tab='php', drop=v)
    tell = 'Installed ' + f['have'].get('ea-php%s-php-cli' % v, '') if here else 'Not installed'
    return [
        ui.Html(name),
        ui.Html((ui.pill('grey', 'Standard') + ' ' if v == std else '') + ui.pill('good' if here else 'grey', tell)),
        ui.Html(ui.pill(*support(v))),
        str(used.get(v, 0)),
        ui.Html(links),
    ]


def versions_card(f, used, std):
    every = set(php_offer(f)) | set(f['php']) | set(used)
    main = [v for v in every if v in f['php'] or v in used or support(v)[0] != 'bad']
    main.sort(key=lambda v: ver(dotted(v)), reverse=True)
    return ui.card(
        'PHP versions',
        ui.table(
            ['Version', 'State', 'Security fixes', 'Sites', ''],
            [version_row(v, f, used, std) for v in main],
            empty='No PHP version of cPanel was found.',
        )
        + hint_to(
            'Dates from php.net, checked on %s. A version without security fixes should only stay as long as a site'
            ' needs it. Choose the version of a site in'
            % date(CHECKED),
            'scripts7/multiphp-manager',
            'MultiPHP Manager',
        ),
    )


def add_php_card(can, f, std):
    versions = []
    for v in can:
        ended = support(v)[0] == 'bad'
        more = ' (no security fixes since %s)' % date(PHP_END[dotted(v)]) if ended else ''
        versions.append((v, 'PHP ' + dotted(v) + more))
    like = [(v, 'same as PHP ' + dotted(v)) for v in reversed(f['php'])] + [('standard', 'the usual set')]
    ask = (
        'Install this PHP version? No site changes its version. Apache and PHP restart once, so a page can take a'
        ' second longer.'
    )
    return ui.card(
        'Install a version',
        ui.form(
            ME,
            ui.acts(
                ui.choose('v', 'Version', versions, can[0]),
                ui.choose('like', 'Extensions', like, std if std in f['php'] else 'standard'),
                ui.button('phpadd', 'Install', off=f['busy'], ask=ask),
            ),
        )
        + ui.hint(
            'Your sites keep the version they have now. If a site does not answer afterwards, the new version is'
            ' taken out again.'
        ),
    )


def page_php(f, form):
    used = php_sites()
    std = php_default()
    html = versions_card(f, used, std)
    can = [v for v in reversed(php_offer(f)) if v not in f['php']]
    can.sort(key=lambda v: v not in used and support(v)[0] == 'bad')
    if can:
        html += add_php_card(can, f, std)
    if form.get('v') in f['php']:
        v = form['v']
    elif std in f['php']:
        v = std
    else:
        v = f['php'][-1] if f['php'] else ''
    return html + (ext_table(v, f, used) if v else '')


def ext_button(v, t, on, f, used):
    p = php_package(v, t)
    name = t[4:]
    if on:
        n = used.get(v, 0)
        ask = (
            'Remove %s from PHP %s? %s %s on this version. A site that needs it stops working. PHP and Apache'
            ' restart once.' % (name, dotted(v), core.many(n, 'site'), 'is' if n == 1 else 'are')
        )
        return ui.toggle('extdel:' + p, name, True, ask, f['busy'])
    ask = 'Add %s to PHP %s? PHP and Apache restart once.' % (name, dotted(v))
    return ui.toggle('extadd:' + p, name, False, ask, f['busy'])


def ext_table(v, f, used):
    have = tails(f['have'], v)
    offer = tails(f['offer'], v)
    rows = []
    for t in sorted((have | offer) - set(HIDDEN)):
        name = t[4:]
        on = t in have
        summary = f['offer'].get(php_package(v, t), ['', '', ''])[2]
        about = ABOUT.get(re.sub(r'\d+$', '', name)) or ABOUT.get(name) or summary
        fixed_ = on and t in NEEDED
        rows.append([
            name,
            about,
            'Always needed' if fixed_ else ui.Html(ext_button(v, t, on, f, used)),
        ])
    pick = ''
    if len(f['php']) > 1:
        links = []
        for x in reversed(f['php']):
            title = 'PHP ' + dotted(x)
            links.append('<b>%s</b>' % ui.esc(title) if x == v else ui.page_link(ME, title, tab='php', v=x))
        pick = ui.acts(*links)
    return ui.card(
        'Extensions of PHP ' + dotted(v),
        pick
        + ui.form(ME, ui.table(['Extension', 'What it is for', 'On'], rows, find='Find an extension'))
        + hint_to(
            'Only extensions from cPanel\'s package list are shown. Others, such as redis or imagick, can be built in',
            'scripts2/module_installers_index',
            'Module Installers',
        ),
    )


def page_phpdrop(v):
    why = php_blocked(v)
    return ui.card(
        'Uninstall PHP ' + dotted(v),
        ui.facts(php_who(v))
        + (ui.hint(why) if why else '')
        + ui.form(
            ME,
            ui.acts(
                ui.button(
                    'phpdel',
                    'Uninstall',
                    main=True,
                    off=bool(why),
                    ask='Uninstall PHP %s with all its extensions? Apache restarts once.' % dotted(v),
                ),
                ui.page_link(ME, 'Back', tab='php'),
            ),
            v=v,
        ),
    )


def caches_card(have, acc):
    rows = []
    for user, name, package in have:
        ask = (
            'Remove the cache of %s? A site that is set to use it may show an error until you turn that off in the'
            ' site.' % user
        )
        rows.append([
            user,
            acc.get(user, ''),
            re.sub(r'^ea-', '', package).rstrip('0123456789').capitalize(),
            socket_of(user, name, package),
            ui.Html(ui.button('take:' + name, 'Remove', ask=ask, label='Remove the cache of ' + user)),
        ])
    table = ui.table(
        ['Account', 'Main domain', 'Program', 'Address for the site', ''],
        rows,
        find='Find an account' if len(rows) > 8 else '',
        empty='No account has a cache yet.',
    )
    return ui.card('Accounts with their own cache', ui.form(ME, table))


def give_card(package, left, busy):
    if os.path.exists(PODAPI):
        how = ui.form(
            ME,
            ui.acts(
                ui.choose('user', 'Account', left),
                ui.button('give', 'Set up', off=busy, ask='Set up a cache for this account?'),
            ),
        )
    else:
        how = ui.hint(
            'This version of cPanel\'s container package only does it from a terminal. Sign in as the account and run:'
        ) + ui.code('/usr/local/cpanel/scripts/ea-podman install ' + package)
    return ui.card(
        'Give an account a cache',
        how
        + ui.hint(
            'It runs under the account itself, and only this account can open it. The account needs the feature'
            ' "EA4 - Containers (ea-podman)" in its feature list. It does nothing until the site is told to use it.'
        ),
    )


def page_cache(f):
    i = BY['own']
    s = look(i, f)
    have = containers()
    acc = core.accounts()
    if not s['pkg'] and not have:
        why = s['why'] or 'Install "%s" first. Then choose here which accounts get their own cache.' % i['name']
        return ui.card('Cache per account', ui.hint(why) + ui.acts(ui.page_link(ME, 'Go to the programs')))
    html = caches_card(have, acc)
    served = {u for u, n, p in have}
    left = [(u, '%s (%s)' % (u, d)) for u, d in sorted(acc.items()) if u not in served]
    if s['pkg'] and left:
        html += give_card(s['pkg'], left, f['busy'])
    return html + ui.card(
        'Connect a WordPress site',
        ui.hint(
            'Install the plugin Redis Object Cache in WordPress, add these two lines to wp-config.php with the address'
            ' from the table, then turn the cache on in the plugin.'
        )
        + ui.code(
            "define('WP_REDIS_SCHEME', 'unix');\ndefine('WP_REDIS_PATH', '/home/account/ea-podman.d/name/valkey.sock');"
        ),
    )


def page(req):
    form = req['form']
    if req['do']:
        return {'go': change(req['do'], form)}
    j = core.job(ME)
    tab = form.get('tab') if form.get('tab') in ('php', 'cache') else 'list'
    head = ui.progress(j)
    if tab == 'list' and form.get('remove') and not req['post']:
        return {'tab': tab, 'html': head + page_remove(form['remove'], form.get('pkg'))}
    f = facts()
    f['busy'] = bool(j and j.get('running'))
    if tab == 'cache':
        return {'tab': tab, 'html': head + page_cache(f)}
    if tab == 'list':
        return {'tab': tab, 'html': head + page_programs(f)}
    if form.get('drop') in f['php'] and not req['post']:
        return {'tab': tab, 'html': head + page_phpdrop(form['drop'])}
    return {'tab': tab, 'html': head + page_php(f, form)}


def issues():
    found = []
    now = units()
    names = {
        'valkey': 'Valkey',
        'redis': 'Redis',
        'memcached': 'Memcached',
        'clamd': 'ClamAV',
        'nginx': 'NGINX',
        'imunify-antivirus': 'ImunifyAV',
    }
    for unit, name in names.items():
        u = now.get(unit, {})
        if not u.get('auto') or u['on'] or unit == 'clamd' and os.path.exists('/etc/clamddisable'):
            continue
        said = 'It is installed and should start by itself. Start it on the Programs page.'
        level = 'bad' if unit == 'nginx' else 'warn'
        found.append(core.issue('down-' + unit, level, name + ' is not running', said, ME))
    old = {v: n for v, n in php_sites().items() if support(v)[0] == 'bad'}
    if old:
        which = ', '.join('PHP %s (%s)' % (dotted(v), core.many(n, 'site')) for v, n in sorted(old.items()))
        said = 'No more security fixes from php.net: %s. Move these sites to a newer version.' % which
        found.append(core.issue('php-old', 'warn', 'Old PHP version in use', said, ME, tab='php'))
    return found


if __name__ == '__main__':
    core.serve(page, issues=issues, jobs=JOBS, undo=UNDO, more={'setup': setup})
