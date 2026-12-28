#!/usr/libexec/platform-python -B
"""WeAreBoss: settings of Apache, PHP and the database that fit this server. The calculation is in speedmath.py.
A change is written by keys, never as whole files, so undo leaves other changes alone. Until it is kept, speed-trial.json
holds the earlier values, and a timer runs "rescue", which puts them back when the job was cut off. Commands: rescue | off
"""

import os, re, json, time, glob, shutil, socket, struct, hashlib, tempfile, functools
import core, ui
import speedmath as sm
from core import Problem, run, read, save, put
from ui import Html, esc

EA4 = '/etc/cpanel/ea4/ea4.conf'
POOL = '/var/cpanel/ApachePHPFPM/system_pool_defaults.yaml'
UDATA = '/var/cpanel/userdata'
MYCNF = '/etc/my.cnf'
PHP = '/opt/cpanel'
HTTPD = '/etc/apache2/conf/httpd.conf'
ERRORS = '/etc/apache2/logs/error_log'
PROC = '/proc'
CPCONF = '/var/cpanel/cpanel.config'
UDOMAINS = '/etc/userdatadomains'
STATE = core.DIR + '/speed.json'
TRIAL = core.DIR + '/speed-trial.json'
ANSWER = core.DIR + '/speed-answer.json'
TIMES = core.DIR + '/speed-times.json'
COPY = core.DIR + '/speed-before'
CRON = '/etc/cron.d/weareboss-speed'
TIMER = 'weareboss-speed-rescue'
UNIT = 'weareboss-speed'
INI = 'zzz-weareboss-speed.ini'
MINUTES = 10
SITES = 10
pause = time.sleep
HELD = None
WHO = {
    'fast': 'A few people who use their sites a lot. Each site may use much of the server.',
    'balanced': 'A normal mix. Good speed for all sites, and one busy site does not slow down the others.',
    'busy': 'Very many visitors at the same time. Many small places, each given back quickly.',
}

EA_KEYS = {
    'apache_max': 'maxclients',
    'apache_limit': 'serverlimit',
    'apache_start': 'startservers',
    'apache_min': 'minspareservers',
    'apache_most': 'maxspareservers',
    'apache_keep': 'keepalivetimeout',
    'apache_reqs': 'maxrequestsperchild',
}
# what cPanel uses when nothing is set
EA_DEFAULTS = {
    'maxclients': 150,
    'serverlimit': 256,
    'startservers': 5,
    'minspareservers': 5,
    'maxspareservers': 10,
    'keepalivetimeout': 5,
    'maxrequestsperchild': 10000,
    'keepalive': 'On',
}
PM = {
    'pm': 'ondemand',
    'pm_max_children': 5,
    'pm_max_requests': 20,
    'pm_process_idle_timeout': 10,
    'pm_start_servers': 0,
    'pm_min_spare_servers': 1,
    'pm_max_spare_servers': 5,
}
OPC = {
    'opc_mem': 'opcache.memory_consumption',
    'opc_text': 'opcache.interned_strings_buffer',
    'opc_files': 'opcache.max_accelerated_files',
}
DB = {
    'db_pool': ('innodb_buffer_pool_size',),
    'db_conn': ('max_connections',),
    'db_tmp': ('tmp_table_size', 'max_heap_table_size'),
    'db_tables': ('table_open_cache',),
}


DAY = 86400


def whole(v, default=0):
    m = re.match(r'\s*["\']?(\d+)', str(v))
    return int(m.group(1)) if m else default


def ea4():
    try:
        d = json.loads(core.text(EA4) or '{}')
    except ValueError:
        d = None
    if not isinstance(d, dict):
        raise Problem('The settings file of Apache (%s) could not be read.' % EA4)
    return d


def block(key):
    return re.compile(r'^%s:(.*(?:\n[ \t]+.*)*)\n?' % key, re.M)


def yaml_get(t, key):
    m = block(key).search(t)
    return m.group(1).strip('\r') if m else None


def yaml_set(t, new):
    for k, v in new.items():
        line = '' if v is None else '%s:%s\n' % (k, v)
        m = block(k).search(t)
        if m:
            t = t[: m.start()] + line + t[m.end() :]
        elif line:
            t = (t.rstrip('\n') or '---') + '\n' + line
    return t


def yaml_value(raw, default):
    """The value of a line, or of the 'value:' line in a nested block."""
    raw = raw or ''
    m = re.search(r'^\s+value:(.*)$', raw, re.M) if '\n' in raw else None
    v = (m.group(1) if m else raw).strip().strip('"\'')
    if not v:
        return default
    return whole(v, default) if isinstance(default, int) else v


def cnf_lines(t, key):
    """Places of a key in the [mysqld] section: (line start, line end, value start, value end). The database uses the
    last one."""
    part = ''
    at = 0
    out = []
    for line in t.splitlines(True):
        section = re.match(r'\s*\[([^\]]+)\]', line)
        if section:
            part = section.group(1).strip()
        m = re.match(r'(\s*([\w-]+)\s*=\s*)("[^"\n]*"|[^\s#;]*)', line)
        if m and part == 'mysqld' and m.group(2).replace('-', '_') == key:
            out.append((at, at + len(line), at + m.end(1), at + m.end(3)))
        at += len(line)
    return out


def cnf_get(t, key):
    places = cnf_lines(t, key)
    if not places:
        return None
    _start, _end, a, b = places[-1]
    return t[a:b].strip('"')


def cnf_add(t, line):
    m = re.search(r'(?m)^\s*\[mysqld\][^\n]*\n?', t)
    if not m:
        return t.rstrip('\n') + '\n\n[mysqld]\n' + line
    gap = '' if m.group().endswith('\n') else '\n'
    return t[: m.end()] + gap + line + t[m.end() :]


def cnf_set(t, new):
    for key, v in new.items():
        places = cnf_lines(t, key)
        if v is None:
            for start, end, _a, _b in reversed(places):
                t = t[:start] + t[end:]
        elif places:
            _start, _end, a, b = places[-1]
            t = t[:a] + str(v) + t[b:]
        else:
            t = cnf_add(t, '%s=%s\n' % (key, v))
    return t


def amount(v):
    """512M as bytes"""
    m = re.match(r'^(\d+)\s*([KMGT]?)', str(v or ''), re.I)
    return int(m.group(1)) * 1024 ** ' KMGT'.index(m.group(2).upper() or ' ') if m else 0


def pm_lines(t):
    """The PHP-FPM limits that a file of cPanel sets."""
    found = {k: yaml_get(t, k) for k in PM}
    return {k: v for k, v in found.items() if v is not None}


def pools():
    """Sites with PHP-FPM. cPanel owns these files, the customer cannot write there."""
    conf = {os.path.basename(p)[:-5]: p for p in glob.glob(PHP + '/ea-php*/root/etc/php-fpm.d/*.conf')}
    out = []
    for path in sorted(glob.glob(UDATA + '/*/*.php-fpm.yaml')):
        domain = os.path.basename(path)[:-13]
        user = os.path.basename(os.path.dirname(path))
        if not re.match(r'^[a-z0-9_.-]+$', domain) or not re.match(r'^[a-z0-9_-]+$', user):
            continue
        out.append({
            'domain': domain,
            'user': user,
            'path': path,
            'own': pm_lines(core.text(path)),
            'conf': conf.get(domain, ''),
            'ver': conf[domain][len(PHP) + 1 :].split('/')[0] if domain in conf else '',
        })
    return out


def limits_of(own, base):
    return {k: yaml_value(own.get(k, base.get(k)), d) for k, d in PM.items()}


def base_pool():
    return pm_lines(core.text(POOL))


def ready_of(limits):
    if limits['pm'] == 'ondemand':
        return 0
    if limits['pm'] == 'static':
        return limits['pm_max_children']
    return max(1, limits['pm_start_servers'])


def sql(q):
    return [row.split('\t') for row in run('mysql', '-N', '-B', '-e', q, limit=20).splitlines()]


def db_now():
    """Values in use now, as text."""
    names = [n for v in DB.values() for n in v]
    names += ['version', 'version_comment', 'datadir', 'open_files_limit', 'key_buffer_size', 'query_cache_size']
    rows = sql("show global variables where variable_name in ('%s')" % "','".join(names))
    rows += sql("show global status where variable_name in ('Max_used_connections','Uptime','Threads_connected')")
    return dict((r + [''])[:2] for r in rows)


def db_files(folder):
    """MB of InnoDB data, MB of MyISAM keys, tables. Taken from the files, because asking the database about all
    tables is slow."""
    data = keys = n = 0
    try:
        names = [d for d in os.scandir(folder) if d.is_dir(follow_symlinks=False)]
    except OSError:
        return 0, 0, 0
    for d in names:
        try:
            for x in os.scandir(d.path):
                if x.name.endswith('.ibd'):
                    data += x.stat(follow_symlinks=False).st_size
                    n += 1
                elif x.name.endswith('.MYI'):
                    keys += x.stat(follow_symlinks=False).st_size
                    n += 1
        except OSError:
            pass
    try:
        data += max(0, os.path.getsize(os.path.join(folder, 'ibdata1')) - (200 << 20))
    except OSError:
        pass
    return data >> 20, keys >> 20, n


SYSTEM = re.compile(
    r'^(systemd|\(sd-pam|cp[a-z]*d\b|cpanel|cphulkd|tailwatchd|queueprocd|dnsadmin|whostmgr|exim|dovecot|lmtp|imap|pop3|managesieve|auth\b|anvil|log$|config$|stats$|spamd|named|pdns|sshd|crond|rsyslogd|dbus|NetworkManager|polkitd|tuned|auditd|chronyd|pure-ftpd|agetty|irqbalance|firewalld|udisksd|gssproxy|sssd|rpc|fail2ban|smartd|mcelog|postgrey|cagefs|lve)',
    re.I,
)


def kind_of(name, line):
    if line.startswith('php-fpm: pool cpanel'):
        return 'system'
    if line.startswith('php-fpm: pool') or name in ('lsphp', 'php-cgi'):
        return 'php'
    if name in ('httpd', 'apache2'):
        return 'web'
    if name in ('mysqld', 'mariadbd'):
        return 'db'
    if SYSTEM.match(name) or name == 'php-fpm' or '/cpanel/' in line:
        return 'system'
    return 'other'


def processes():
    """[(kind, pid, name, bytes)] of the programs that use more than 3 MB."""
    out = []
    page_size = os.sysconf('SC_PAGE_SIZE')
    me = os.getpid()
    for pid in filter(str.isdigit, os.listdir(PROC)):
        try:
            with open('%s/%s/statm' % (PROC, pid)) as f:
                rss = int(f.read().split()[1]) * page_size
            if rss < 3 << 20 or int(pid) == me:
                continue
            with open('%s/%s/comm' % (PROC, pid)) as f:
                name = f.read().strip()
            with open('%s/%s/cmdline' % (PROC, pid), 'rb') as f:
                line = f.read(200).decode('utf-8', 'replace')
        except (OSError, IndexError, ValueError):
            continue
        out.append((kind_of(name, line), pid, name.split()[0] if name.split() else pid, rss))
    return out


def own_memory(pid, rss):
    """(MB, MB in swap). Shared memory is counted once (Pss)."""
    try:
        with open('%s/%s/smaps_rollup' % (PROC, pid)) as f:
            kb = dict(re.findall(r'(?m)^(Pss|SwapPss):\s+(\d+)', f.read()))
    except OSError:
        return rss / 1048576, 0
    return int(kb.get('Pss', 0)) / 1024, int(kb.get('SwapPss', 0)) / 1024


def for_each(kind, sizes):
    """MB for one PHP or Apache process with what is in swap. Fewer than five say nothing."""
    each = sorted(ram + swapped for ram, swapped in sizes)
    if len(each) < 5:
        return 0
    if kind == 'php':  # many are idle and small, so not the average
        return round(each[int(len(each) * 0.75)], 1)
    return round(sum(each) / len(each), 1)


def memory():
    """MB in use by each part. PHP and Apache are sampled, small programs are left out."""
    kinds = {'php': [], 'web': [], 'db': [], 'system': [], 'other': []}
    for kind, pid, name, rss in processes():
        kinds[kind].append((pid, name, rss))
    out = {'count': {kind: len(found) for kind, found in kinds.items()}}
    programs = {}
    swapped = 0
    stop = time.time() + 2
    for kind, found in kinds.items():
        sampled = kind in ('php', 'web')
        sizes = []
        for pid, name, rss in found[:: max(1, -(-len(found) // 60))] if sampled else found:
            ram, swap_mb = own_memory(pid, rss) if time.time() < stop else (rss / 1048576, 0)
            sizes.append((ram, swap_mb))
            if kind == 'other':
                swapped += swap_mb
                programs[name] = programs.get(name, 0) + ram
        out[kind] = for_each(kind, sizes) if sampled else round(sum(ram for ram, _swap in sizes))
    out['swapped'] = round(swapped)
    out['top'] = sorted(([n, round(mb)] for n, mb in programs.items() if mb >= 100), key=lambda x: -x[1])[:4]
    return out


def apache_mode():
    try:
        m = re.search(r'Server MPM:\s+(\w+)', run('httpd', '-V'))
    except Problem:
        return ''
    return m.group(1).lower() if m else ''


def slow_facts():
    import guard

    s = {'mpm': apache_mode()}
    s.update(core.specs(), mem=memory(), remote=False)
    d = {}
    try:
        s['remote'] = guard.remote_db()
        if not s['remote']:
            d = db_now()
    except Problem:
        s['remote'] = False
    s['data'], s['keys'], s['tables'] = db_files(d.get('datadir') or '/var/lib/mysql') if d else (0, 0, 0)
    return s


def slow():
    """Facts that change little, kept for five minutes."""
    return core.cached('speed-facts', 300, slow_facts)


def php_cache(ver):
    """OPcache values of a PHP version or None without OPcache."""
    names = sorted(OPC.values())
    php = '%s/%s/root/usr/bin/php' % (PHP, ver)
    code = 'echo "\\n".json_encode(array_map("ini_get", %s));' % json.dumps(names)
    try:
        said = run(php, '-d', 'display_errors=0', '-r', code, limit=15)
        got = json.loads(said.strip().splitlines()[-1])
    except (Problem, ValueError, IndexError):
        return None
    if len(got) != 3 or False in got:
        return None
    found = dict(zip(names, got))
    return {k: whole(found[n]) for k, n in OPC.items()}


def apache_now(threaded):
    e = dict(EA_DEFAULTS, **{k: v for k, v in ea4().items() if v not in (None, '')})
    now = {k: whole(e[n], EA_DEFAULTS[n]) for k, n in EA_KEYS.items()}
    if threaded:
        del now['apache_min'], now['apache_most']
    return now


def php_now(base):
    limits = limits_of({}, base)
    return {
        'fpm_children': limits['pm_max_children'],
        'fpm_idle': limits['pm_process_idle_timeout'],
        'fpm_reqs': limits['pm_max_requests'],
        'fpm_ready': ready_of(limits),
    }


def db_set(d):
    """The size of the data cache comes from the file, because it only counts after a restart."""
    pool = cnf_get(core.text(MYCNF), 'innodb_buffer_pool_size') or d.get('innodb_buffer_pool_size')
    return {
        'db_pool': amount(pool) >> 20,
        'db_conn': whole(d.get('max_connections')),
        'db_tmp': min(amount(d.get('tmp_table_size')), amount(d.get('max_heap_table_size'))) >> 20,
        'db_tables': whole(d.get('table_open_cache')),
    }


def db_facts(s, d):
    kept = 0
    if d:
        keys = min(amount(d.get('key_buffer_size')) / 1048576, s['keys'] + 16)
        kept = round(keys + amount(d.get('query_cache_size')) / 1048576)
    name = (d.get('version', '') + d.get('version_comment', '')).lower()
    return {
        'db': bool(d),
        'data': s['data'],
        'tables': s['tables'],
        'peak': whole(d.get('Max_used_connections')),
        'young': whole(d.get('Uptime')) < DAY,
        'conn': whole(d.get('max_connections')),
        'files': whole(d.get('open_files_limit')),
        'keep': kept,
        'mysql': bool(d) and 'mariadb' not in name,
    }


def lowest_limit(ps, base):
    """Among the sites that set their own number of processes and nothing else about the mode."""
    own = [p['own'] for p in ps if 'pm_max_children' in p['own'] and 'pm' not in p['own']]
    return min([limits_of(o, base)['pm_max_children'] for o in own] or [5000])


@functools.lru_cache(None)
def look():
    """(f for speedmath, values now, everything the page shows)"""
    s = slow()
    ps = pools()
    base = base_pool()
    threaded = s['mpm'] in ('event', 'worker')
    now = apache_now(threaded)
    if ps:
        now.update(php_now(base))
    versions = []
    for ver in sorted({p['ver'] for p in ps if p['ver']}):
        cache = php_cache(ver)
        if cache:
            versions.append(ver)
            now.update({'%s:%s' % (k, ver): x for k, x in cache.items()})
    try:
        d = {} if s['remote'] else db_now()
    except Problem:
        d = {}
    if d:
        now.update(db_set(d))
    mem = s['mem']
    f = dict(
        ram=s['ram'],
        cpus=s['cpus'],
        ssd=s['ssd'],
        other=mem['other'],
        system=mem['system'],
        threaded=threaded,
        web=mem['web'] / 25 if threaded else mem['web'],
        limit=now['apache_limit'],
        pools=len(ps),
        versions=versions,
        php=mem['php'],
        lowest=lowest_limit(ps, base),
        pool=now.get('db_pool', 0),
        **db_facts(s, d),
    )
    return f, now, dict(s, pools=ps, base=base, db=d)


def spread(v, versions):
    """Values for each PHP version"""
    out = {k: x for k, x in v.items() if not k.startswith('opc_')}
    out.update({'%s:%s' % (k, n): v[k] for n in versions for k in OPC if k in v})
    return out


def seen(now):
    return hashlib.md5(json.dumps(now, sort_keys=True).encode()).hexdigest()[:12]


def in_use(f, now):
    """The profile that was applied, as long as its values are still set. Never calculated again, because the measured
    memory moves."""
    profile = read(STATE, {}).get('profile') or {}
    if profile.get('key') not in sm.NAMES or not profile.get('values'):
        return ''
    ours = [n for n in f['versions'] if os.path.exists(ini_file(n))]
    unchanged = all(now.get(k) == x for k, x in spread(profile['values'], ours).items())
    return profile['key'] if unchanged else ''


def ini_file(ver):
    return '%s/%s/root/etc/php.d/%s' % (PHP, ver, INI)


def ea4_wanted(v, now):
    out = {n: v[k] for k, n in EA_KEYS.items() if k in v and v[k] != now[k]}
    if str(ea4().get('keepalive') or 'On').lower() != 'on':
        out['keepalive'] = 'On'
    return out


def sites_wanted(ps):
    """Takes away the own limits of all sites that have no profile of their own."""
    chosen = read(STATE, {}).get('sites') or {}
    return {p['path']: {k: None for k in p['own']} for p in ps if p['own'] and p['domain'] not in chosen}


def ini_wanted(v, now, versions):
    text = '; Written by WeAreBoss. Change it in WHM > Plugins > WeAreBoss > Speed\n'
    text += ''.join('%s=%d\n' % (OPC[k], v[k]) for k in OPC if k in v)
    return {ini_file(n): text for n in versions if any(v[k] != now['%s:%s' % (k, n)] for k in OPC)}


def cnf_wanted(v, now):
    out = {}
    for k, names in DB.items():
        if k in v and v[k] != now[k]:
            text = '%dM' % v[k] if k in ('db_pool', 'db_tmp') else '%d' % v[k]
            out.update({n: text for n in names})
    return out


def wanted(v, include=False):
    """What has to be written for these values, by file. include: also for sites with own limits."""
    f, now, s = look()
    new = {'ea4': ea4_wanted(v, now)}
    if 'fpm_children' in v:
        limits = limits_of({}, s['base'])
        keys = pm_keys(v, 5000 if include else f['lowest'])
        new['pool'] = {k: ' %s' % x for k, x in keys.items() if limits[k] != x}
        if include:
            new['sites'] = sites_wanted(s['pools'])
    new['ini'] = ini_wanted(v, now, f['versions'])
    new['cnf'] = cnf_wanted(v, now)
    new['run'] = {n: amount(x) for n, x in new['cnf'].items()}
    return {part: values for part, values in new.items() if values}


def pm_keys(v, lowest=5000):
    ready = v.get('fpm_ready', 0)
    out = {
        'pm': 'dynamic' if ready else 'ondemand',
        'pm_max_children': v['fpm_children'],
        'pm_max_requests': v['fpm_reqs'],
        'pm_process_idle_timeout': v['fpm_idle'],
    }
    if ready:
        out.update(
            pm_start_servers=ready,
            pm_min_spare_servers=1,
            pm_max_spare_servers=max(ready, min(ready + 2, v['fpm_children'], lowest)),
        )
    return out


def current(new):
    """The same keys as they are now. Sites that were removed since are left out."""
    out = {}
    if 'ea4' in new:
        e = ea4()
        out['ea4'] = {k: e.get(k) for k in new['ea4']}
    if 'pool' in new:
        t = core.text(POOL)
        out['pool'] = {k: yaml_get(t, k) for k in new['pool']}
    if 'sites' in new:
        out['sites'] = {
            p: {k: yaml_get(core.text(p), k) for k in keys} for p, keys in new['sites'].items() if os.path.exists(p)
        }
    if 'ini' in new:
        out['ini'] = {p: core.text(p) or None for p in new['ini'] if os.path.isdir(os.path.dirname(p))}
    if 'cnf' in new:
        t = core.text(MYCNF)
        out['cnf'] = {k: cnf_get(t, k) for k in new['cnf']}
    return out


def same(a, b):
    """b is what is there now. Numbers may have become text."""
    for part, values in b.items():
        for k, x in values.items():
            if isinstance(x, dict):
                was = a[part].get(k, {})
                if {i: plain(y) for i, y in x.items()} != {i: plain(y) for i, y in was.items()}:
                    return False
            elif plain(a[part].get(k)) != plain(x):
                return False
    return True


def plain(x):
    return str(x).strip().strip('"\'')


def is_ours(was, wrote, now):
    """Each value is still the earlier one or the one that was written here."""
    return all(plain(now.get(k)) in (plain(x), plain(wrote.get(k))) for k, x in was.items())


def returning(t, keys):
    """The earlier values of these parts, and the names of parts that somebody else changed since. Those stay as they
    are."""
    new, old = t['new'], t['old']
    whole_files = {'ea4': 'Apache', 'pool': 'the PHP limits of all sites'}
    out = {}
    left = []
    for part in keys:
        if part not in old or part == 'run':
            continue
        was, wrote = old[part], new[part]
        now = current({part: wrote})[part]
        if part in whole_files:
            if is_ours(was, wrote, now):
                out[part] = was
            else:
                left.append(whole_files[part])
        elif part == 'sites':
            out[part] = {p: x for p, x in was.items() if p in now and is_ours(x, wrote[p], now[p])}
            left += [os.path.basename(p)[:-13] for p in now if p in was and p not in out[part]]
        else:
            out[part] = {k: x for k, x in was.items() if k in now and is_ours({k: x}, wrote, now)}
            left += [os.path.basename(k) for k in now if k in was and k not in out[part]]
    if 'run' in keys and 'run' in old:
        out['run'] = {k: v for k, v in old['run'].items() if k in out.get('cnf', {})}
    return {k: v for k, v in out.items() if v}, left


def mark(t):
    return hashlib.md5(t.encode('utf-8', 'surrogateescape')).hexdigest()


def put_or_drop(d, key, value):
    if value is None:
        d.pop(key, None)
    else:
        d[key] = value


def ea4_text(old, new):
    d = json.loads(old or '{}')
    if all(d.get(k) == v for k, v in new.items()):
        return old
    for k, v in new.items():
        put_or_drop(d, k, v)
    return json.dumps(d, indent=3, sort_keys=True, separators=(',', ' : ')) + '\n'


def replace_file(path, new, trial, back):
    """When going back, a file that is still as WeAreBoss wrote it becomes exactly the earlier file."""
    old = core.text(path)
    saved = '%s/%s' % (COPY, os.path.basename(path))
    if back and trial.get('wrote', {}).get(path) == mark(old):
        if not os.path.exists(saved):
            os.unlink(path)
            return
        new = core.text(saved)
    if new == old:
        return
    if old:
        core.rewrite(path, new)
    else:
        put(path, new, 0o644)
    if trial and not back and core.text(saved) == old:
        trial.setdefault('wrote', {})[path] = mark(new)
        save(TRIAL, trial)


def forget(path):
    """cPanel would read its earlier copy when both were written in the same second."""
    copy = path[:-5] + '.cache'
    if os.path.exists(copy):
        os.unlink(copy)


def write(new, trial=None, back=False):
    if 'ea4' in new:
        ea4()
        replace_file(EA4, ea4_text(core.text(EA4), new['ea4']), trial, back)
    if 'pool' in new:
        t = yaml_set(core.text(POOL), new['pool'])
        if re.search(r'(?m)^\w', t):
            replace_file(POOL, t, trial, back)
        elif os.path.exists(POOL):
            os.unlink(POOL)
        forget(POOL)
    for path, values in new.get('sites', {}).items():
        if os.path.exists(path):
            core.rewrite(path, yaml_set(core.text(path), values))
            forget(path)
    for path, t in new.get('ini', {}).items():
        if t is None:
            if os.path.exists(path):
                os.unlink(path)
        elif os.path.isdir(os.path.dirname(path)):
            put(path, t, 0o644)
    if 'cnf' in new:
        replace_file(MYCNF, cnf_set(core.text(MYCNF), new['cnf']), trial, back)


def fpm_test(ver, main=''):
    run('%s/%s/root/usr/sbin/php-fpm' % (PHP, ver), '-t', *(['-y', main] if main else []))


def versions():
    return sorted({p['ver'] for p in pools() if p['ver']})


def differs():
    """Sites whose PHP-FPM file does not have the limit it should have."""
    base = base_pool()
    out = []
    for p in pools():
        if not p['conf']:
            continue
        limits = limits_of(p['own'], base)
        got = dict(re.findall(r'(?m)^(pm|pm\.max_children) = (\S+)', core.text(p['conf'])))
        if got and (got.get('pm') != limits['pm'] or whole(got.get('pm.max_children')) != limits['pm_max_children']):
            out.append(p['domain'])
    return out


def listed(words, limit):
    more = len(words) - limit
    return ', '.join(words[:limit]) + (' and %d more' % more if more > 0 else '')


def touches_php(new):
    return bool({'pool', 'sites', 'ini'} & set(new))


def rebuild_pools(only):
    cmd = [core.SCRIPTS + 'php_fpm_config', '--rebuild']
    if only:
        cmd.append('--domain=' + only)
    for _i in range(2):  # cPanel only works on its waiting list when there is one, then a second run is needed
        run(*cmd, limit=900)
        odd = read(TRIAL, {}).get('odd', [])
        left = [d for d in differs() if d not in odd and only in ('', d)]
        if not left:
            return
    raise Problem('cPanel did not take over the PHP limits for %s.' % listed(left, 3))


def build(new, only=''):
    if 'ea4' in new:
        run(core.SCRIPTS + 'rebuildhttpdconf', limit=300)
        run('httpd', '-t')
    if 'pool' in new or 'sites' in new:
        rebuild_pools(only)
    if touches_php(new):
        for ver in versions():
            fpm_test(ver)


def db_values(names):
    return {k: amount(v) for k, v in db_now().items() if k in names}


def db_restart():
    run(core.SCRIPTS + 'restartsrv_mysql', limit=300)
    for _i in range(60):
        try:
            sql('select 1')
            return
        except Problem:
            pause(2)
    raise Problem('The database did not start again.')


def db_use(want, strict=True):
    """Uses database values. Only a new size of the data cache needs a restart."""
    if not want:
        return
    pool = 'innodb_buffer_pool_size'
    try:
        now = db_values(want)
    except Problem:
        now = {}  # it is down, also after a restart with values that it did not accept
    if not now or pool in want and abs(now.get(pool, 0) - want[pool]) > want[pool] * 0.02:
        db_restart()
        now = db_values(want)
    for k, v in want.items():
        if k != pool and now.get(k) != v:
            sql('set global %s = %d' % (k, v))
    if not strict:
        return
    now = db_values(want)
    for k, v in want.items():
        most = v * 1.1
        if k == pool:  # MySQL rounds it up to whole GB
            most = max(most, v + (1100 << 20))
        if not v * 0.9 <= now.get(k, 0) <= most:
            raise Problem('The database uses another value for %s than the one that was set.' % k)


def services():
    return ['httpd'] + [v + '-php-fpm' for v in versions()]


def label(unit):
    return 'Apache' if unit == 'httpd' else 'PHP-FPM for %s' % nice(unit[:-8])


def down(units):
    """Services that ran before the change and do not run now. Without httpd another web server is in use."""
    return [u for u in services() if u in units and not core.is_active(u)]


def db_answers():
    try:
        sql('select 1')
    except Problem:
        return False
    return True


def revive(t):
    for u in down(t.get('up', [])):
        script = 'restartsrv_httpd' if u == 'httpd' else 'restartsrv_apache_php_fpm'
        run(core.SCRIPTS + script, '--graceful', limit=300)
        if not core.is_active(u):
            raise Problem('%s is not running.' % label(u))
    if t.get('db') and not db_answers():
        db_restart()


def restart(new, strict=True):
    php = touches_php(new) and bool(versions())
    apache = 'ea4' in new
    if php:
        run(core.SCRIPTS + 'restartsrv_apache_php_fpm', '--graceful', limit=300)
    if apache:
        run('httpd', '-t')
        how = ['--restart', '--hard'] if 'serverlimit' in new['ea4'] else ['--graceful']
        run(core.SCRIPTS + 'restartsrv_httpd', *how, limit=300)
    for u in down(read(TRIAL, {}).get('up', [])):
        restarted = apache if u == 'httpd' else php
        if restarted:
            raise Problem('%s did not start.' % label(u))
    db_use(new.get('run'), strict)


def pool_text(p, new, base):
    """The PHP-FPM file of a site with the new limits."""
    own = dict(p['own'], **new.get('sites', {}).get(p['path'], {}))
    own = {k: v for k, v in own.items() if v is not None}
    t = re.sub(
        r'(?m)^pm(\.(max_children|max_requests|process_idle_timeout|start_servers|min_spare_servers|max_spare_servers))?'
        r' = .*\n',
        '',
        core.text(p['conf']),
    )
    limits = limits_of(own, base)
    return t.rstrip('\n') + '\n' + ''.join('%s = %s\n' % (k.replace('pm_', 'pm.', 1), v) for k, v in limits.items())


def rehearse_php(new, tmp):
    base = dict(base_pool(), **new.get('pool', {}))
    base = {k: v for k, v in base.items() if v is not None}
    by_version = {}
    for p in pools():
        if p['conf']:
            by_version.setdefault(p['ver'], []).append(p)
    for ver, ps in by_version.items():
        folder = '%s/%s' % (tmp, ver)
        os.mkdir(folder)
        for p in ps:
            put('%s/%s.conf' % (folder, p['domain']), pool_text(p, new, base), 0o600)
        paths = {'include': folder + '/*.conf', 'pid': tmp + '/pid', 'error_log': tmp + '/log'}
        main = re.sub(
            r'(?m)^(include|pid|error_log)\s*=.*$',
            lambda m: '%s = %s' % (m.group(1), paths[m.group(1)]),
            core.text('%s/%s/root/etc/php-fpm.conf' % (PHP, ver)),
        )
        put(tmp + '/main.conf', main, 0o600)
        try:
            fpm_test(ver, tmp + '/main.conf')
        except Problem as e:
            raise Problem('%s does not accept these limits. %s' % (nice(ver), e))


def rehearse_db(new, tmp):
    servers = ('/usr/sbin/mysqld', '/usr/libexec/mysqld', '/usr/sbin/mariadbd')
    server = next((p for p in servers if os.path.exists(p)), '')
    if not server:
        return
    copy = tmp + '/my.cnf'
    put(copy, cnf_set(core.text(MYCNF), new['cnf']), 0o600)
    try:
        said = run(server, '--defaults-file=' + copy, '--user=mysql', '--verbose', '--help', limit=30)
    except Problem:
        raise Problem('The database does not accept its settings file with these values.')
    for k, v in new['run'].items():
        m = re.search(r'(?m)^%s\s+(\d+)' % k.replace('_', '-'), said)
        if m and new['cnf'].get(k) is not None and not v * 0.9 <= int(m.group(1)) <= v * 1.1:
            raise Problem(
                'Another settings file of the database gives a different value for %s, so nothing was changed.' % k
            )


def rehearse(new):
    """Tests the new values on copies, before anything is written."""
    if 'ea4' in new:
        run('httpd', '-t')
    tmp = tempfile.mkdtemp(prefix='speed', dir=core.DIR)
    try:
        if 'pool' in new or 'sites' in new:
            rehearse_php(new, tmp)
        if 'cnf' in new:
            rehearse_db(new, tmp)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def addresses():
    """{domain: 'address port'} of every site, https where there is one"""
    out = {}
    for line in core.text(UDOMAINS).splitlines():
        domain, _sep, rest = line.partition(': ')
        if not re.match(r'^[a-z0-9.-]+$', domain):
            continue
        for at in rest.split('==')[6:4:-1]:
            if re.match(r'^\d+(\.\d+){3}:\d+$', at):
                out[domain] = at.replace(':', ' ')
                break
    return out


def sample():
    """Up to ten sites from different accounts: {domain: 'address port'}"""
    fpm = {p['domain'] for p in pools()}
    at = addresses()
    main = {}
    rest = {}
    for line in core.text(UDOMAINS).splitlines():
        domain, _sep, fields = line.partition(': ')
        if domain not in at or fpm and domain not in fpm:
            continue
        user, _owner, kind = fields.split('==')[:3]
        if kind == 'parked' or os.path.exists('/var/cpanel/suspended/' + user):
            continue
        if kind == 'main' and user not in main:
            main[user] = domain
        else:
            rest[user if kind == 'main' else domain] = domain
    found = [main[k] for k in sorted(main)] + [rest[k] for k in sorted(rest)]
    if len(main) > SITES:
        found = [found[i * len(main) // SITES] for i in range(SITES)]
    return {domain: at[domain] for domain in found[:SITES]}


def get(domain, at):
    """(status or 0, milliseconds until the first byte) of the front page, asked inside this server"""
    ip, port = at.split()
    tls = port not in ('80', '81', '8080')
    try:
        code, sent, answered = run(
            'curl',
            '-q',
            '-sk',
            '--noproxy',
            '*',
            '-o',
            '/dev/null',
            '--connect-timeout',
            '5',
            '-m',
            '20',
            '-A',
            'WeAreBoss speed check',
            '-w',
            '\n%{http_code} %{time_pretransfer} %{time_starttransfer}',
            '--resolve',
            '%s:%s:%s' % (domain, port, ip),
            '%s://%s:%s/' % ('https' if tls else 'http', domain, port),
            limit=30,
        ).split()[-3:]
    except (Problem, ValueError):
        return 0, 0
    return int(code), round(max(0, float(answered) - float(sent)) * 1000)


def middle(v):
    v = sorted(v)
    return v[len(v) // 2] if v else 0


def measure(why):
    """Three requests to each site, one after another. Returns {domain: [status, ms]} and keeps the result."""
    out = {}
    for domain, at in sample().items():
        got = [get(domain, at) for _i in range(3)]
        code = next((c for c, _ms in got if not fine(c)), got[-1][0])
        out[domain] = [code, middle([ms for c, ms in got if c])]
    t = read(TIMES, [])
    t.append({'at': int(time.time()), 'label': why, 'sites': out})
    save(TIMES, t[-20:])
    return out


def fine(code):
    return 0 < code < 500


def broken(t):
    """A service that does not work now, or an empty text"""
    for u in down(t.get('up', [])):
        return '%s is not running.' % label(u)
    if t.get('db') and not db_answers():
        return 'The database does not answer.'
    free, _used, _swap, ram = swap()
    low = ram * 0.03
    if free < low and t.get('free', 0) > low * 2:
        return 'The memory is almost used up (%s left).' % sm.gb(free)
    return ''


def silent(domain, at):
    code = get(domain, at)[0]
    if fine(code):
        return ''
    return '%s worked before and now %s.' % (domain, 'answers with error %d' % code if code else 'does not answer')


def lasting(check, tries):
    """A service needs a moment after a restart, and a site can be in maintenance mode, so only a problem that stays
    counts."""
    for i in range(tries):
        said = check()
        if not said:
            return ''
        if i < tries - 1:
            pause(10)
    return said


def settle(t, tries=4):
    said = lasting(lambda: broken(t), tries)
    at = addresses()
    for domain, before in t.get('sites', {}).items():
        if said:
            break
        if fine(before[0]) and domain in at:
            said = lasting(functools.partial(silent, domain, at[domain]), 5)
    return said


def swap():
    """MB: available memory, swap in use, swap, memory"""
    m = {k: int(v) // 1024 for k, v in re.findall(r'(?m)^(\w+):\s+(\d+)', core.text(PROC + '/meminfo'))}
    total = m.get('SwapTotal', 0)
    return m.get('MemAvailable', 0), total - m.get('SwapFree', 0), total, m.get('MemTotal', 1)


def arm():
    """Two ways to come back: cron also works after a restart of the server, the timer also without cron."""
    me = core.HOME + '/speed.py'
    put(
        CRON,
        '# Written by WeAreBoss. It exists only while new speed settings are on trial\n'
        '*/2 * * * * root [ -x %s ] && %s rescue >/dev/null 2>&1\n' % (me, me),
        0o644,
    )
    every = ['--on-active=120', '--on-unit-active=120']
    quiet('systemctl', 'stop', TIMER + '.timer')
    quiet('systemd-run', '--quiet', '--collect', '--unit=' + TIMER, *every, me, 'rescue')


def disarm():
    if os.path.exists(CRON):
        os.unlink(CRON)
    quiet('systemctl', 'stop', TIMER + '.timer')


def quiet(*cmd):
    try:
        run(*cmd)
    except Problem:
        pass


def hold():
    global HELD
    HELD = HELD or core.lock('speed', wait=False)
    if not HELD:
        raise Problem('Another change of these settings is running.')


def launch(steps):
    gate = core.lock('speed-start', wait=False)
    if not gate:
        raise Problem('Another change is just being started.')
    try:
        core.start('speed', steps)
    finally:
        gate.close()


def careful(step):
    """When a step fails everything goes back."""

    @functools.wraps(step)
    def go(*a):
        hold()
        try:
            return step(*a)
        except Exception as e:
            why = str(e) if isinstance(e, Problem) else 'Unexpected problem (%s).' % type(e).__name__
            if not isinstance(e, Problem):
                core.log('Speed: ' + core.hide(repr(e))[:300])
            if os.path.exists(TRIAL):
                raise Problem(why.rstrip('.') + '. ' + put_back(why))
            if a:
                offer_again(a[0])
            raise Problem(why.rstrip('.') + '. Nothing was changed.')

    return go


def offer_again(plan):
    """An undo that failed is offered in the history once more."""
    if plan.get('again'):
        core.record('speed', plan['again']['title'], 'change', plan['again'])


def go_back(t):
    """Puts back each part that is not back yet. Returns (what went wrong, what somebody else changed)."""
    bad = []
    left = []

    def attempt(f, *a):
        try:
            return f(*a)
        except Exception as e:
            bad.append(str(e) if isinstance(e, Problem) else type(e).__name__)

    tidy(t['new'])
    for part in (('ea4',), ('pool', 'sites', 'ini'), ('cnf', 'run')):
        if part[0] in t.get('back', []):
            continue
        before = len(bad)
        old, kept = attempt(returning, t, part) or ({}, [])
        left += kept
        if old:
            attempt(write, old, t, True)
            attempt(build, old, t.get('only', ''))
            attempt(restart, old, False)
        if len(bad) == before:
            t.setdefault('back', []).append(part[0])
            save(TRIAL, t)
    attempt(revive, t)
    return bad, left


def put_back(why):
    """Returns what to tell. The trial stays when something could not be put back, and rescue tries only that part
    again."""
    t = read(TRIAL, {})
    # counted first, so that a recovery that is cut off cannot go on for ever
    t['tries'] = t.get('tries', 0) + 1
    save(TRIAL, t)
    bad, left = ([], []) if t.get('phase') == 'saved' else go_back(t)
    if bad:
        t['stuck'] = t['tries'] >= 5
        save(TRIAL, t)
        said = 'Not everything could be put back: %s Copies of the earlier files are in %s.' % (
            ' '.join(bad)[:300],
            COPY,
        )
    else:
        os.unlink(TRIAL)
        said = 'The earlier settings are back.'
    if left:
        said += ' Changed by somebody else in the meantime and left as it is: %s.' % listed(left, 5)
    if not bad or t['stuck']:
        disarm()
    why = core.hide(why).rstrip('.')
    st = read(STATE, {})
    st['said'] = {
        'at': int(time.time()),
        'kind': 'bad' if bad else 'warn',
        'text': '%s: %s. %s' % (t.get('title', 'Speed'), why, said),
    }
    save(STATE, st)
    if not bad:
        offer_again(t)
    core.log('Speed: %s. %s' % (why, said))
    return said


def tidy(new):
    """Half-written copies of a job that was cut off"""
    rewritten = [EA4, POOL, MYCNF] + list(new.get('sites', {}))
    copies = [path + end for path in rewritten for end in ('.wab', '.wab.new')]
    copies += [path + '.new' for path in new.get('ini', {})]
    for p in copies:
        if os.path.exists(p):
            os.unlink(p)


def room():
    for p in {os.path.dirname(EA4), os.path.dirname(MYCNF), core.DIR, PHP}:
        if os.path.isdir(p) and shutil.disk_usage(p).free < 100 << 20:
            raise Problem('The disk that holds %s is almost full. Free some space first.' % p)


def keep_copies(paths):
    shutil.rmtree(COPY, ignore_errors=True)
    os.mkdir(COPY, 0o700)
    for p in paths:
        if os.path.exists(p):
            shutil.copy2(p, COPY)
            os.chmod(COPY + '/' + os.path.basename(p), 0o600)


def test_sites(plan):
    """{domain: [status, ms]} before the change"""
    if plan.get('measure'):
        sites = measure('Before: ' + plan['title'])
    else:
        sites = {domain: list(get(domain, at)) for domain, at in sample().items()}
    only = plan.get('only')
    if only and only not in sites:
        at = addresses().get(only)
        if at:
            sites[only] = list(get(only, at))
    return sites


@careful
def first(plan):
    """plan: title, new, what (kept in the state), watch, measure, only, record"""
    if read(TRIAL, None):
        raise Problem('An earlier change is not finished yet. Put it back first.')
    new = plan['new']
    room()
    files = [path for part, path in (('ea4', EA4), ('pool', POOL), ('cnf', MYCNF)) if part in new]
    for p in files:
        if '\ufffd' in core.text(p):
            raise Problem('%s has characters that cannot be read safely, so it is not changed here.' % p)
    rehearse(new)
    old = current(new)
    if new.get('run'):
        now = db_now()
        old['run'] = {k: amount(now.get(k)) for k in new['run']}
    if 'ini' in new:
        new['ini'] = {p: t for p, t in new['ini'].items() if p in old['ini']}
    keep_copies(files)
    if os.path.exists(ANSWER):
        os.unlink(ANSWER)
    sites = test_sites(plan)
    free = swap()[0]
    arm()
    trial = dict(
        plan,
        new=new,
        old=old,
        sites=sites,
        up=[u for u in services() if core.is_active(u)],
        db=bool(new.get('run')) or look()[0]['db'],
        free=free,
        odd=differs(),
        phase='saved',
        at=int(time.time()),
    )
    save(TRIAL, trial)
    st = read(STATE, {})
    st.pop('said', None)
    save(STATE, st)
    if not sites:
        return 'The new values passed the test. There is no site to compare.'
    works = sum(fine(code) for code, _ms in sites.values())
    return 'The new values passed the test. %s of %d tested sites work.' % (works, len(sites))


def on_trial():
    t = read(TRIAL, None)
    if not t:
        raise Problem('The change is no longer waiting')
    return t


def phase(t, name):
    t['phase'] = name
    save(TRIAL, t)
    return t


@careful
def second():
    t = on_trial()
    if not same(t['old'], current(t['new'])):
        raise Problem('Somebody changed these settings while the sites were tested.')
    phase(t, 'writing')
    write(t['new'], t)
    build(t['new'], t.get('only', ''))
    return 'Written, and the settings files are correct.'


@careful
def third():
    t = phase(on_trial(), 'restarting')
    restart(t['new'])


def before_and_after(t):
    before = {d: ms for d, (_code, ms) in t['sites'].items() if ms}
    after = {d: ms for d, (_code, ms) in measure('After: ' + t['title']).items() if ms}
    both = [d for d in before if d in after]
    if not both:
        return ''
    return ' First answer of a site: %d ms before, %d ms now (the middle of %s).' % (
        middle([before[d] for d in both]),
        middle([after[d] for d in both]),
        core.many(len(both), 'site'),
    )


@careful
def fourth():
    t = on_trial()
    problem = settle(t)
    if problem:
        raise Problem(problem)
    times_said = before_and_after(t) if t.get('measure') else ''
    if t.get('watch'):
        t['until'] = int(time.time()) + t['watch']
        phase(t, 'watching')
    else:
        keep(t)
    return 'The services run, and every tested site that worked before still answers.' + times_said


@careful
def fifth():
    t = on_trial()
    check = time.time() + 60
    while True:
        gate = core.lock('speed-answer')
        over = time.time() >= t['until']
        answer = read(ANSWER, {}).get('say')
        try:
            if answer == 'keep' or over and not answer:
                keep(t)
                return 'Kept. The earlier values are in the history on the Settings page.'
        finally:
            gate.close()
        if answer:
            return put_back('You chose to go back')
        if time.time() >= check:
            problem = settle(t, 2)
            check = time.time() + 60
            if problem:
                raise Problem(problem)
        pause(3)


def keep(t):
    """Ends the trial: the values count from now on, and the history can take them back."""
    st = read(STATE, {})
    was = {}
    for k, v in t['what'].items():
        if k == 'sites':
            chosen = st.setdefault(k, {})
            was[k] = {domain: chosen.get(domain) for domain in v}
            for domain, key in v.items():
                put_or_drop(chosen, domain, key)
        else:
            was[k] = st.get(k)
            put_or_drop(st, k, v)
    old = dict(t['old'])
    if 'run' in old:
        # after the restart of an undo the file counts, not what ran before
        old['run'] = {k: amount(old['cnf'].get(k)) or v for k, v in old['run'].items()}
    if t.get('record', True):
        args = {'old': old, 'new': t['new'], 'title': t['title'], 'what': was, 'only': t.get('only', '')}
        core.record('speed', t['title'], 'change', args)
    save(STATE, st)
    os.unlink(TRIAL)
    disarm()


def begin(plan):
    if read(TRIAL, None):
        raise Problem('An earlier change is not finished yet.')
    r = restarts(plan['new'])
    steps = [
        ('Test the new values and save the earlier ones', 'first', [plan]),
        ('Write the new values', 'second', []),
        ('Restart ' + r if r else 'Use the new values', 'third', []),
        ('Check the server and some sites', 'fourth', []),
    ]
    if plan.get('watch'):
        steps.append(('Watch the server for %d minutes' % (plan['watch'] // 60), 'fifth', []))
    launch([{'name': name, 'call': call, 'args': args, 'stop': True} for name, call, args in steps])


def restarts(new):
    """'Apache, PHP and the database', or an empty text"""
    out = []
    if 'ea4' in new:
        out.append('Apache')
    if touches_php(new):
        out.append('PHP')
    if 'innodb_buffer_pool_size' in new.get('cnf', {}):
        out.append('the database')
    if len(out) < 2:
        return ''.join(out)
    return ', '.join(out[:-1]) + ' and ' + out[-1]


def rescue():
    if core.is_active(UNIT):
        return
    t = read(TRIAL, None)
    if not t:
        disarm()
        return
    up = re.match(r'\d+', core.text(PROC + '/uptime'))
    if t.get('stuck') or up and int(up.group()) < 300:
        return  # after a start of the server the database may still be repairing itself
    try:
        hold()
    except Problem:
        return
    if os.path.exists(TRIAL):
        put_back('The change was cut off before it finished')


def off():
    global HELD
    quiet('systemctl', 'stop', UNIT)
    HELD = HELD or core.lock('speed')
    if read(TRIAL, None):
        put_back('WeAreBoss was removed')
    disarm()


def undo(a):
    new, old = a['new'], a['old']
    if not same(new, current(new)):
        raise Problem('These settings were changed again since then, so they were left as they are.')
    begin({
        'title': 'Undo: ' + a['title'],
        'new': old,
        'what': a.get('what') or {},
        'only': a.get('only', ''),
        'record': False,
        'again': a,
    })
    return 'The earlier settings are being put back. The Speed page shows when it is done.'


def happened(text, form):
    """The time of a line in a log, 0 when it cannot be read."""
    try:
        return time.mktime(time.strptime(text, form))
    except (ValueError, OverflowError):
        return 0


def count_limits():
    since = time.time() - DAY
    apache = 0
    sites = {}
    domain_of = {p['domain'].replace('.', '_'): p['domain'] for p in pools()}
    line = r'(?m)^\[\w+ (\w+ +\d+ [\d:]+)(?:\.\d+)? (\d{4})\].*server reached MaxRequestWorkers'
    for m in re.finditer(line, core.peek(ERRORS, 8 << 20)):
        apache += happened('%s %s' % m.groups(), '%b %d %H:%M:%S %Y') > since
    line = (
        r'(?m)^\[([\w-]+ [\d:]+)\] WARNING: \[pool ([\w.-]+)\] server reached (?:pm\.)?max_children setting \((\d+)\)'
    )
    for path in glob.glob(PHP + '/ea-php*/root/usr/var/log/php-fpm/error.log'):
        for m in re.finditer(line, core.peek(path, 2 << 20)):
            at, pool, limit = m.groups()
            if happened(at, '%d-%b-%Y %H:%M:%S') > since:
                site = sites.setdefault(domain_of.get(pool, pool), [0, 0])
                site[0] += 1
                site[1] = int(limit)
    return {'apache': apache, 'sites': sites}


def hits():
    """Today's and yesterday's messages of the last 24 hours, from the end of each log: {'apache': n, 'sites':
    {domain: [n, limit]}}"""
    return core.cached('speed-limits', 600, count_limits)


def memory_issues():
    free, used, total, ram = swap()
    if free < ram * 0.04:
        level, title = 'bad', 'The memory is almost full'
        text = 'Only %s of %s is available. Programs can be stopped at any moment.' % (sm.gb(free), sm.gb(ram))
    elif free < ram * 0.1 and total and used > total * 0.5:
        level, title = 'warn', 'Memory is short'
        text = '%s of %s is available and %s was moved to the slow disk (swap).' % (
            sm.gb(free),
            sm.gb(ram),
            sm.gb(used),
        )
    else:
        return []
    return [core.issue('memory', level, title, text, 'speed')]


def limit_issues():
    out = []
    h = hits()
    if h['apache']:
        text = 'Visitors had to wait %s in the last 24 hours, because all places were in use.' % core.many(
            h['apache'], 'time'
        )
        out.append(core.issue('apache', 'warn', 'Apache reached its limit', text, 'speed'))
    if h['sites']:
        sites = sorted(h['sites'].items(), key=lambda x: -x[1][0])
        text = (
            'In the last 24 hours: %s. Visitors had to wait. Give such a site more PHP processes, or find out what is'
            ' slow in it.'
            % listed(['%s (limit %d)' % (domain, limit) for domain, (_n, limit) in sites], 3)
        )
        title = 'PHP limit reached by %s' % core.many(len(sites), 'site')
        out.append(core.issue('php', 'warn', title, text, 'speed', tab='site'))
    return out


def issues():
    out = []
    if read(TRIAL, None) and not core.is_active(UNIT):
        title = 'A change of the speed settings did not finish'
        text = 'Open the Speed page and put the earlier settings back.'
        out.append(core.issue('cut', 'bad', title, text, 'speed'))
    return out + memory_issues() + limit_issues()


def nice(ver):
    m = re.match(r'ea-php(\d)(\d+)$', ver)
    return 'PHP %s.%s' % m.groups() if m else ver


def show(key, x):
    """A value as people read it. key can end with a PHP version, as in 'opc_mem:ea-php82'."""
    key = key.partition(':')[0]
    if x is None:
        return 'Not set'
    if key in ('db_pool', 'opc_mem', 'opc_text', 'db_tmp'):
        return sm.gb(x)
    return '{:,}'.format(x) + (' s' if sm.SPEC[key][2] == 'seconds' else '')


def busy_now():
    """Apache's own status page: (busy, idle) or None"""
    try:
        with open(HTTPD, errors='replace') as f:
            path = re.search(r'<Location (/[\w-]+)>\s*SetHandler server-status', f.read(400000)).group(1)
        port = re.search(r'(?m)^apache_port=\S*?:(\d+)\s*$', core.text(CPCONF))
        url = 'http://127.0.0.1:%s%s?auto' % (port.group(1) if port else '80', path)
        said = run('curl', '-q', '-s', '--noproxy', '*', '-m', '4', url, limit=8)
        busy = re.search(r'BusyWorkers: (\d+)', said).group(1)
        idle = re.search(r'IdleWorkers: (\d+)', said).group(1)
    except (OSError, Problem, AttributeError):
        return None
    return int(busy), int(idle)


def running():
    """PHP-FPM processes now: {pool name: number}"""
    out = {}
    for pid in filter(str.isdigit, os.listdir(PROC)):
        try:
            with open('%s/%s/cmdline' % (PROC, pid), 'rb') as f:
                m = re.match(r'php-fpm: pool ([\w.-]+)', f.read(300).decode('latin-1'))
        except OSError:
            continue
        if m:
            out[m.group(1)] = out.get(m.group(1), 0) + 1
    return out


def pool_status(path):
    """PHP-FPM's own status page of one site, asked through its socket (FastCGI)"""

    def record(kind, body):
        return struct.pack('!BBHHBB', 1, kind, 1, len(body), 0, 0) + body

    begin_request, params, stdin = 1, 4, 5
    values = (
        (b'SCRIPT_NAME', b'/status'),
        (b'SCRIPT_FILENAME', b'/status'),
        (b'REQUEST_METHOD', b'GET'),
        (b'QUERY_STRING', b''),
    )
    query = b''.join(bytes([len(k), len(v)]) + k + v for k, v in values)
    with socket.socket(socket.AF_UNIX) as c:
        c.settimeout(0.5)
        c.connect(path)
        c.sendall(
            record(begin_request, struct.pack('!HB5x', 1, 0))
            + record(params, query)
            + record(params, b'')
            + record(stdin, b'')
        )
        out = b''
        while len(out) < 20000:
            part = c.recv(8192)
            if not part:
                break
            out += part
    return out.decode('latin-1')


def most(ps):
    """{domain: most PHP processes at work at the same time since PHP-FPM last started}. A site without a process is
    not asked, because that would start one."""
    now = running()
    out = {}
    stop = time.time() + 2
    for p in ps:
        n = now.get(p['domain'].replace('.', '_'), 0)
        if not n or not p['conf'] or time.time() > stop:
            continue
        m = re.search(r'(?m)^listen\s*=\s*"?(/[^"\s]+)', core.text(p['conf']))
        if not m or not m.group(1).startswith(PHP + '/'):
            continue
        try:
            found = re.search(r'(?m)^max active processes:\s+(\d+)', pool_status(m.group(1)))
            out[p['domain']] = int(found.group(1)) if found else 0
        except OSError:
            out[p['domain']] = n  # no answer means that all of them are at work
    for domain, (_times, limit) in hits()['sites'].items():
        out[domain] = max(out.get(domain, 0), limit)
    return {p['domain']: out[p['domain']] for p in ps if out.get(p['domain'])}


def highest(used):
    """'site (12), other (9) and 3 more'"""
    ordered = sorted(used.items(), key=lambda i: (-i[1], i[0]))
    return listed(['%s (%d)' % i for i in ordered], 5)


def small_first(t):
    return t[0].lower() + t[1:]


def much_lower(v, now):
    """[(key, new value)] of the important values that fall below half."""
    versions = [k[8:] for k in now if k.startswith('opc_mem:')]
    watched = ('apache_max', 'fpm_children', 'db_pool', 'opc_mem')
    return [
        (k, x) for k, x in spread(v, versions).items() if k.partition(':')[0] in watched and x * 2 < (now.get(k) or 0)
    ]


def much_lower_text(less, now):
    changes = []
    for k, x in less:
        base, _sep, ver = k.partition(':')
        name = sm.SPEC[base][1]
        if ver:
            name = nice(ver) + ' code cache'
        elif not name.startswith('PHP'):
            name = small_first(name)
        changes.append('%s from %s to %s' % (name, show(k, now[k]), show(k, x)))
    text = 'Much lower than now: %s. In a rush visitors could then have to wait.' % ', '.join(changes)
    if 'apache_max' not in dict(less):
        return text
    busy = busy_now()
    if busy:
        text += ' Apache serves %s now.' % core.many(busy[0], 'visitor')
    n = hits()['apache']
    if n:
        return text + ' It reached its present limit %s in the last 24 hours.' % core.many(n, 'time')
    return text + ' It keeps no record of the highest number.'


def lower(v, now, s, used):
    """What to know before values go down. used: the most PHP processes at the same time, by site"""
    less = much_lower(v, now)
    out = [much_lower_text(less, now)] if less else []
    children = v.get('fpm_children')
    if not children or children >= now.get('fpm_children', 0):
        return out
    if 'fpm_children' in dict(less):
        text = 'Sites without a visitor at this moment could not be asked.'
        if used:
            top = max(used.items(), key=lambda i: i[1])
            text = (
                'The most PHP processes that one site used at the same time since PHP last started: %s. '
                % highest(dict([top]))
                + text
            )
        out.append(text)
    shared = [p['domain'] for p in s['pools'] if not p['own']]
    over = {domain: used[domain] for domain in shared if used.get(domain, 0) > children}
    if over:
        out.append(
            'Already used more than %d PHP processes at the same time: %s. Visitors of these sites would have to'
            ' wait. Give them an own limit under One site, or choose higher numbers.' % (children, highest(over))
        )
    return out


def other_programs(mem):
    text = ', '.join('%s %s' % (name, sm.gb(mb)) for name, mb in mem['top'])
    if mem['swapped'] > 200:
        text += '. Another %s of theirs is in swap' % sm.gb(mem['swapped'])
    return text


def sum_table(f, v, key):
    n, one = sm.planned(f, v, key)
    parts = sm.budget(f, v, n, one)
    total = sm.total(parts)
    kept_free = '15% of the memory and at least 1 GB' if f['ram'] >= 3000 else 'About a third of a small server'
    versions = core.many(len(f['versions']), 'PHP version')
    one_web = ('%.1f' if f['threaded'] else '%d') % sm.one_web(f)
    how = {
        'System and cPanel, kept free': kept_free,
        'Other programs, as measured now': other_programs(look()[2]['mem']),
        'PHP': '{:,} processes with {:d} MB each'.format(n, int(one)),
        'Apache': '{:,} visitors with {} MB each'.format(v['apache_max'], one_web),
        'Database': 'Data cache %s, the rest for connections and other areas' % show('db_pool', v.get('db_pool', 0)),
        'PHP code cache': '%s for each of %s' % (sm.gb(v.get('opc_mem', 0)), versions),
    }
    if total > f['ram']:
        verdict = 'Too little by %s' % sm.gb(total - f['ram'])
    else:
        verdict = '%s stay free and speed up reading files' % sm.gb(f['ram'] - total)
    rows = [[name, how[name], sm.gb(mb)] for name, mb in parts]
    rows.append([Html('<b>Together</b>'), 'When all of it is in use at once', Html('<b>%s</b>' % sm.gb(total))])
    rows.append(['This server has', verdict, sm.gb(f['ram'])])
    return ui.table(['Part', 'How it is counted', 'Memory'], rows)


def trial_card(t):
    if read(ANSWER, {}).get('say'):
        body = ui.hint('Your answer is being used.')
    else:
        left = max(0, t['until'] - int(time.time()))
        said = (
            'The new settings are working. The server is watched for another %s. If something stops working, the'
            ' earlier settings come back by themselves. Without an answer the new ones are kept.'
            % core.many(max(1, -(-left // 60)), 'minute')
        )
        question = 'Put the earlier settings back? This restarts %s once more.' % (restarts(t['new']) or 'the services')
        keep_button = ui.button('keep', 'Keep now', main=True)
        back_button = ui.button('back', 'Put back now', ask=question)
        body = ui.form('speed', ui.hint(said) + ui.acts(keep_button, back_button))
    return ui.card(t['title'], body, ui.pill('warn', 'On trial'))


def cut_card(t):
    said = 'The earlier settings come back by themselves within a few minutes.'
    if t.get('stuck'):
        said = 'Not everything could be put back by itself.'
    body = ui.hint('This change did not finish. ' + said) + ui.acts(ui.button('back', 'Put back now', main=True))
    return ui.card(t['title'], ui.form('speed', body), ui.pill('bad', 'Not finished'))


def told_by_job():
    """The card of the last job already says what went wrong."""
    j = core.job('speed')
    if not j or time.time() - j['at'] >= 1800 or j.get('stopped'):
        return False
    return any(step.get('why') or step['call'] == 'back' for step in j['steps'])


def waiting():
    """The card while a change waits for an answer, or was cut off."""
    t = read(TRIAL, None)
    works = core.is_active(UNIT) if t else False
    if t and works and t.get('phase') == 'watching':
        return trial_card(t)
    if t and not works:
        return cut_card(t)
    said = read(STATE, {}).get('said')
    if said and time.time() - said['at'] < DAY and not told_by_job():
        return ui.note(said['kind'], '%s: %s' % (core.when(said['at']), said['text']))
    return ''


def memory_stat():
    free, used, _total, ram = swap()
    kind = ''
    if free < ram * 0.04:
        kind = 'bad'
    elif free < ram * 0.1:
        kind = 'warn'
    said = 'of %s, %s in swap' % (sm.gb(ram), sm.gb(used) if used else 'nothing')
    return ui.stat('Memory available', sm.gb(free), said, kind, free * 100 // ram)


def visitors_stat(places):
    busy = busy_now()
    if not busy:
        return ui.stat('Visitors served now', 'Unknown', 'Apache did not say. At most {:,}'.format(places))
    percent = busy[0] * 100 // max(1, places)
    return ui.stat('Visitors served now', busy[0], 'of at most {:,}'.format(places), percent=percent)


def php_stat(ps):
    said = core.many(len(ps), 'site') + ' with PHP-FPM' if ps else 'No site uses PHP-FPM'
    return ui.stat('PHP processes now', sum(running().values()), said)


def db_stat(f, s):
    if f['db']:
        since = core.ago(time.time() - whole(s['db'].get('Uptime')))
        said = 'of at most {:,}, since the start {}'.format(f['conn'], since)
    elif s['remote']:
        said = 'On another server'
    else:
        said = 'The database did not answer'
    return ui.stat('Most database connections', f['peak'] if f['db'] else 'Unknown', said)


def head(key):
    """The state of the server. key: the profile in use or an empty text"""
    f, now, s = look()
    stats = ui.three(memory_stat(), visitors_stat(now['apache_max']), php_stat(s['pools']), db_stat(f, s))
    modes = {
        'prefork': 'prefork: one process for each visitor',
        'event': 'event: many visitors in one process',
        'worker': 'worker: many visitors in one process',
    }
    disk = 'SSD' if s['ssd'] else 'hard disk'
    data = 'Not managed here'
    if f['db']:
        data = '%s of data in %s' % (sm.gb(f['data']), core.many(f['tables'], 'table'))
    facts = ui.facts([
        ('Hardware', '%s memory, %s, %s' % (sm.gb(s['ram']), core.many(s['cpus'], 'CPU thread'), disk)),
        ('Sites', '%d, of which %d use PHP-FPM' % (len(core.sites()), len(s['pools']))),
        ('Database', data),
        ('Apache mode', modes.get(s['mpm'], s['mpm'] or 'Unknown')),
        ('In use', sm.NAMES[key] if key else 'Own settings, not from a profile'),
    ])
    return stats + ui.card('This server', facts)


def profile_rows(v, info=None):
    """info: only for a profile that is not in use"""
    children = 'Not used'
    if 'fpm_children' in v:
        children = core.many(v['fpm_children'], 'process', 'processes')
    rows = [('Visitors at once', show('apache_max', v['apache_max'])), ('PHP for each site', children)]
    if info:
        rows.append(('PHP in total', 'planned for %d' % info['php']))
    rows.append(('PHP code cache', show('opc_mem', v['opc_mem']) if 'opc_mem' in v else 'Not used'))
    rows.append(('Database cache', show('db_pool', v['db_pool']) if 'db_pool' in v else 'Not changed'))
    return ui.facts(rows)


def has_moved(used, v, now, versions):
    """The calculation gives clearly other numbers than the ones in use, or a PHP version was added."""
    for k in ('apache_max', 'fpm_children', 'db_pool'):
        if abs(v.get(k, 0) - used.get(k, 0)) > used.get(k, 0) * 0.25:
            return True
    return any(now.get(k) != x for k, x in spread(used, versions).items())


def compare_form(key, info, main):
    if not info['fits']:
        return ui.hint('This server has too little free memory for this profile.')
    button = ui.button('plan', 'Compare', main=main, label='Compare %s with now' % sm.NAMES[key])
    return ui.form('speed', ui.acts(button), profile=key)


def used_card(key):
    f, now, _s = look()
    used = read(STATE, {})['profile']['values']
    v, info = sm.profile(f, key)
    if has_moved(used, v, now, f['versions']):
        said = ui.hint(
            'In use now. The server has changed since, so the calculation gives other numbers today.'
        ) + compare_form(key, info, False)
    else:
        said = ui.hint('In use now.')
    return ui.card(sm.NAMES[key], ui.hint(WHO[key]) + profile_rows(used) + said, ui.pill('good', 'In use'))


def cards(in_use_key):
    out = []
    for key in sm.PLAN:
        if key == in_use_key:
            out.append(used_card(key))
        else:
            v, info = sm.profile(look()[0], key)
            body = ui.hint(WHO[key]) + profile_rows(v, info) + compare_form(key, info, True)
            out.append(ui.card(sm.NAMES[key], body))
    return ui.three(*out)


def profiles():
    f, now, _s = look()
    key = in_use(f, now)
    note = (
        'The numbers are calculated for this server from its memory, processor, disk, sites, database size and the'
        ' memory that its programs use now. '
    )
    if key:
        note += 'Compare shows every value next to the one now. Nothing changes before you apply it.'
    else:
        note += (
            'Your present settings do not come from a profile and can be better for your sites than a formula. Compare'
            ' shows both side by side, nothing changes before you apply it.'
        )
    memory_use = ''.join(ui.more(sm.NAMES[k], sum_table(f, sm.profile(f, k)[0], k)) for k in sm.PLAN)
    if not f['threaded']:
        memory_use += ui.hint(
            'For very many visitors Apache\'s event mode helps, because it does not need a process for each one. It is'
            ' not changed here: PHP that runs inside Apache and setups with ITK only work with prefork. You can change'
            ' it in WHM > EasyApache 4.'
        )
    choices = ui.hint(note) + cards(key) + ui.card('How the memory is divided', memory_use)
    return head(key) + ui.group('Choose a profile', choices)


def reason(base, x, f, key):
    """Why a value is what it is."""
    if base == 'db_conn':
        return 'The most ever used since the last start is %d. The limit stays above that.' % f['peak']
    if base == 'fpm_ready' and key == 'fast' and not x:
        if f['lowest'] <= 1:
            return 'A site with an own limit of 1 does not allow it.'
        return (
            'Keeping PHP ready for each of %d sites would take too much memory, so it starts when a visitor comes'
            ' and stays a while.'
            % f['pools']
        )
    return sm.SPEC[base][5]


def value_cards(f, now, v, key):
    """(HTML, whether there is anything to change)"""
    rows = {}
    unchanged = []
    for k, x in spread(v, f['versions']).items():
        base, _sep, ver = k.partition(':')
        group, name = sm.SPEC[base][:2]
        if ver:
            name = nice(ver) + ': ' + small_first(name)
        if now.get(k) == x:
            unchanged.append('%s: %s' % (name, show(k, x)))
        else:
            new = Html('<b>%s</b>' % esc(show(k, x)))
            rows.setdefault(group, []).append([name, show(k, now.get(k)), new, reason(base, x, f, key)])
    if not rows:
        return ui.card('Nothing to change', ui.hint('All values are already like this.')), False
    out = ''
    for group in ('Apache', 'PHP', 'PHP code cache', 'Database'):
        if group in rows:
            out += ui.card(group, ui.table(['Setting', 'Now', 'New', 'Why'], rows[group]))
    if unchanged:
        out += ui.card('Stays the same', ui.hint(', '.join(unchanged) + '.'))
    return out, True


def memory_card(f, v, key):
    body = sum_table(f, v, key)
    if 'fpm_children' in v:
        children = v['fpm_children']
        busy = sm.profile(f, key)[1]['busy'] if key in sm.PLAN else sm.busy_sites(f, 'balanced')
        everything = children * f['pools']
        body += ui.hint(
            'This limits each site, not all sites together. %d is chosen so that about %s can be at the limit at the'
            ' same moment. If all %d sites were, they would start %s processes and need %s.'
            % (
                children,
                core.many(busy, 'site'),
                f['pools'],
                '{:,}'.format(everything),
                sm.gb(everything * sm.planned(f, v, key)[1]),
            )
        )
    return ui.card('Memory when it is busy', body)


def include_box(v, own, used, base, pool_count):
    """The question about sites with their own limits. used: the most PHP processes at the same time, by site"""
    if not own or 'fpm_children' not in v:
        return ''
    children = v['fpm_children']
    text = (
        'They have limits of up to {:,} processes. Without this tick they keep them, and the new PHP limit only counts'
        ' for the other {}.'.format(
            max(limits_of(p['own'], base)['pm_max_children'] for p in own), core.many(pool_count - len(own), 'site')
        )
    )
    over = {p['domain']: used[p['domain']] for p in own if used.get(p['domain'], 0) > children}
    if over:
        text += ' Already used more than %d at the same time: %s. With this tick their visitors would have to wait.' % (
            children,
            highest(over),
        )
    return ui.check('include', 'Also use this for the %s with an own PHP limit' % core.many(len(own), 'site'), text)


def question(new, less, box):
    """What the button asks before anything is changed."""
    out = ['Use these settings now?']
    if less:
        out.append('Some values become much lower, read the warning at the top first.')
    if 'serverlimit' in new.get('ea4', {}):
        out.append('Apache restarts completely, visitors can wait a few seconds.')
    elif 'ea4' in new:
        out.append('Apache restarts gently, open pages are finished first.')
    if touches_php(new) or box:
        out.append('PHP restarts gently.')
    if 'innodb_buffer_pool_size' in new.get('cnf', {}):
        out.append('The database restarts, so sites show an error for a short time.')
    out.append(
        'The server is then watched for %d minutes. If something stops working, the earlier settings come back.'
        % MINUTES
    )
    return ' '.join(out)


def apply_card(key, v, now, box, ask):
    said = (
        'The earlier values are saved first. The new ones are tested before they are used, up to %d sites are opened'
        ' before and after, and the server is watched for %d minutes.' % (SITES, MINUTES)
    )
    body = ui.hint(said) + ('<p>&nbsp;</p>' + box if box else '')
    body += ui.acts(ui.button('apply', 'Use these settings', main=True, ask=ask))
    values = json.dumps(v, sort_keys=True)
    return ui.card('Use these settings', ui.form('speed', body, profile=key, values=values, seen=seen(now)))


def compare(key, v):
    """The page with every value now and new"""
    f, now, s = look()
    warnings = refuse(f, v, key)
    chosen = read(STATE, {}).get('sites') or {}
    own = [p for p in s['pools'] if p['own'] and p['domain'] not in chosen]
    new = wanted(v)
    limits = [now.get('fpm_children', 0)] + [limits_of(p['own'], s['base'])['pm_max_children'] for p in own]
    used = most(s['pools']) if v.get('fpm_children', 0) < max(limits) else {}
    less = lower(v, now, s, used)
    values, differ = value_cards(f, now, v, key)
    box = include_box(v, own, used, s['base'], f['pools'])
    name = 'Your own numbers' if key == 'custom' else sm.NAMES[key]
    out = ui.hint('%s compared with the settings now. Nothing has been changed yet.' % name)
    out += ''.join(ui.note('warn', w) for w in warnings + less)
    out += values + memory_card(f, v, key)
    if differ or box:
        out += apply_card(key, v, now, box, question(new, less, box))
    if key == 'custom':
        link = ui.page_link('speed', 'Back to the numbers', tab='custom')
    else:
        link = ui.page_link('speed', 'Back to the profiles')
    return out + '<p>%s</p>' % link


def refuse(f, v, key):
    try:
        return sm.check(f, v, key)
    except ValueError as e:
        raise Problem(str(e))


def custom_values(form):
    """The typed numbers. What the page does not ask is added here."""
    f, now, _s = look()
    v = {}
    for k in fields(f, now):
        typed = str(form.get(k, '')).strip()
        _group, name, _unit, low, high, _why = sm.SPEC[k]
        if not re.match(r'^\d{1,9}$', typed):
            raise Problem('%s: choose a whole number from %d to %d.' % (name, low, high))
        v[k] = int(typed)
    places = v['apache_max']
    v['apache_limit'] = max(now['apache_limit'], -(-places // 25) if f['threaded'] else places)
    refuse(f, v, 'custom')
    return v


def fields(f, now):
    return [k for k in sm.SPEC if k != 'apache_limit' and (k in now or k in OPC and f['versions'])]


def custom(form):
    f, now, _s = look()
    saved = read(STATE, {}).get('custom') or {}
    groups = {}
    for k in fields(f, now):
        group, name, unit, low, high, why = sm.SPEC[k]
        if k == 'db_pool':
            high = int(f['ram'] * 0.7)
        n = now[k] if k in now else max(now['%s:%s' % (k, ver)] for ver in f['versions'])
        value = form.get(k, saved.get(k, n))
        groups.setdefault(group, []).append([
            Html('<b>%s</b><p class="hint">%s</p>' % (esc(name), esc(why))),
            Html(ui.field(k, '', value, 'number', min=low, max=high, required=True, aria_label=name)),
            '{:,} {}'.format(n, unit),
            '{:,} to {:,} {}'.format(low, high, unit),
        ])
    tables = ''.join(
        ui.card(group, ui.table(['Setting', 'Value', 'Now', 'Allowed'], rows)) for group, rows in groups.items()
    )
    said = (
        'Every value by hand. You see a comparison and a warning when the memory is not enough, before anything'
        ' changes.'
    )
    return ui.hint(said) + ui.form('speed', tables + ui.acts(ui.button('preview', 'Compare', main=True)))


def site_values(key):
    v = sm.profile(look()[0], key)[0]
    out = {k: v[k] for k in ('fpm_children', 'fpm_idle', 'fpm_reqs')}
    out['fpm_ready'] = min(2, v['fpm_children']) if key == 'fast' else 0
    return out


def site_change(form):
    """(pool, profile, keys to write, warning)"""
    s = look()[2]
    p = next((p for p in s['pools'] if p['domain'] == form.get('domain')), None)
    key = form.get('profile')
    if not p or key not in list(sm.PLAN) + ['same']:
        raise Problem('Choose a site and a profile.')
    want = {} if key == 'same' else pm_keys(site_values(key))
    keys = {k: None for k in p['own']}
    keys.update({k: ' %s' % x for k, x in want.items()})
    keys = {k: x for k, x in keys.items() if p['own'].get(k) != x}
    was = limits_of(p['own'], s['base'])['pm_max_children']
    new = want.get('pm_max_children') or limits_of({}, s['base'])['pm_max_children']
    return p, key, keys, site_warning(p, was, new)


def site_warning(p, was, new):
    if new >= was:
        return ''
    used = most([p]).get(p['domain'], 0)
    if used > new:
        risk = 'It already used %d at the same time, so visitors would have to wait.' % used
    elif new * 2 < was:
        risk = 'In a rush visitors could have to wait.'
    else:
        return ''
    return '%s may use %d PHP processes now and only %d then. %s' % (p['domain'], was, new, risk)


def sure(p, key):
    return 'sure_%s_%s' % (key, p['domain'])


def own_limit_row(p, base, chosen, hit):
    """hit: [times, limit] when the site reached its limit"""
    limits = limits_of(p['own'], base)
    ready = ready_of(limits)
    if p['own'] and chosen in sm.PLAN:
        set_to = Html(ui.pill('good', sm.NAMES[chosen]))
    else:
        set_to = 'Own numbers' if p['own'] else 'Same as the server'
    return [
        p['domain'],
        set_to,
        '{:,}'.format(limits['pm_max_children']),
        '%d' % ready if ready else 'None',
        '%d s' % limits['pm_process_idle_timeout'],
        'Yes, %s' % core.many(hit[0], 'time') if hit else 'No',
    ]


def own_limits_card(s):
    chosen = read(STATE, {}).get('sites') or {}
    hit = hits()['sites']
    rows = [
        own_limit_row(p, s['base'], chosen.get(p['domain']), hit.get(p['domain']))
        for p in s['pools']
        if p['own'] or p['domain'] in hit
    ]
    table = ui.table(
        ['Site', 'Set to', 'PHP processes', 'Always ready', 'Stay when idle', 'Limit reached in 24 hours'],
        rows,
        find='Search a site',
        empty='All sites use the values of the server.',
    )
    if len(rows) > 15:
        table = ui.more('Show %s' % core.many(len(rows), 'site'), table)
    return ui.card('Sites with an own limit', table)


def kinds_table(now):
    """What each profile means for one site."""
    kinds = [(sm.NAMES[k], site_values(k)) for k in sm.PLAN] + [('Same as the server', now)]
    rows = [
        [name, '{:,}'.format(v['fpm_children']), str(v['fpm_ready'] or 'None'), '%d s' % v['fpm_idle']]
        for name, v in kinds
    ]
    return ui.table(['Profile', 'PHP processes', 'Always ready', 'Stay when idle'], rows)


def sure_box(form):
    """After a refused change: the tick that allows a lower limit."""
    if form.get('do') != 'site':
        return ''
    try:
        p, key, _keys, warn = site_change(form)
    except Problem:
        return ''
    return ui.check(sure(p, key), 'Use the lower limit for %s' % p['domain'], warn) if warn else ''


def one_site(form):
    _f, now, s = look()
    if not s['pools']:
        said = (
            'No site uses PHP-FPM, so there is no limit for a single site. You can turn it on in WHM > MultiPHP'
            ' Manager.'
        )
        link = ui.whm('scripts7/multiphp-manager', 'Open MultiPHP Manager')
        return ui.card('One site', ui.hint(said) + '<p>%s</p>' % link)
    said = (
        'This only changes how many PHP processes the site may have and how long they stay. Apache, the PHP code'
        ' cache and the database are shared by all sites.'
    )
    sites = [(p['domain'], p['domain']) for p in s['pools']]
    kinds = [(k, sm.NAMES[k]) for k in sm.PLAN] + [('same', 'Same as the server')]
    ask = 'Change the PHP limit of this site? PHP restarts gently, running requests get a few seconds to finish.'
    pick = ui.form(
        'speed',
        ui.hint(said)
        + ui.acts(
            ui.choose('domain', 'Site', sites, form.get('domain', '')),
            ui.choose('profile', 'Profile', kinds, form.get('profile', 'fast')),
        )
        + sure_box(form)
        + ui.acts(ui.button('site', 'Use for this site', main=True, ask=ask)),
    )
    return ui.card('A different profile for one site', pick + kinds_table(now)) + own_limits_card(s)


def spoken(code, ms):
    if fine(code):
        return '%d ms' % ms
    return 'Error %d' % code if code else 'No answer'


def one_result(b):
    return ui.table(
        ['Site', result_label(b)],
        [[domain, spoken(code, ms)] for domain, (code, ms) in b['sites'].items()],
        empty='No site could be tested.',
    )


def result_label(x):
    return '%s (%s)' % (x['label'], core.when(x['at']))


def two_results(a, b):
    """The last result next to the one before."""
    old, new = a['sites'], b['sites']
    both = [d for d in new if d in old and fine(old[d][0]) and fine(new[d][0])]
    rows = []
    if both:
        was = middle([old[d][1] for d in both])
        now = middle([new[d][1] for d in both])
        rows.append([
            Html('<b>Middle of all</b>'),
            '%d ms' % was,
            Html('<b>%d ms</b>' % now),
            '%+d ms' % (now - was),
        ])
    for domain, (code, ms) in new.items():
        rows.append([
            domain,
            spoken(*old[domain]) if domain in old else 'Not tested',
            spoken(code, ms),
            '%+d ms' % (ms - old[domain][1]) if domain in both else '',
        ])
    heads = ['Site', result_label(a), result_label(b), 'Difference']
    return ui.table(heads, rows, empty='No site could be tested.')


def earlier_results(t):
    rows = []
    for x in reversed(t):
        answers = [ms for code, ms in x['sites'].values() if fine(code)]
        rows.append([core.when(x['at']), x['label'], len(x['sites']), '%d ms' % middle(answers)])
    return ui.card('Earlier results', ui.table(['When', 'Why', 'Sites', 'Middle'], rows))


def times():
    t = read(TIMES, [])
    said = (
        'Opens the front page of up to %d sites inside this server, three times each and one after another, and'
        ' measures how long the first answer takes. The way through the internet is not included. Small differences'
        ' are normal.' % SITES
    )
    form = ui.form('speed', ui.hint(said) + ui.acts(ui.button('measure', 'Measure now', main=True)))
    if len(t) > 1:
        result = two_results(t[-2], t[-1])
    elif t:
        result = one_result(t[-1])
    else:
        result = ui.hint('Nothing has been measured yet.')
    return ui.card('Speed test', form + result) + (earlier_results(t) if len(t) > 2 else '')


def answer(say):
    """Keep or put back, while a change is on trial or after it was cut off."""
    gate = core.lock('speed-answer')
    t = read(TRIAL, None)
    if not t:
        raise Problem('This change is already finished.')
    if core.is_active(UNIT):
        if t.get('phase') != 'watching':
            raise Problem('Wait until the first checks are done.')
        if os.path.exists(ANSWER):
            raise Problem('Your earlier answer is being used.')
        save(ANSWER, {'say': say})
    elif say == 'keep':
        raise Problem('The change was cut off, so it cannot be kept.')
    else:
        launch([{'name': 'Put the earlier settings back', 'call': 'back', 'args': []}])
    gate.close()


def apply(form):
    f, now, _s = look()
    key = form.get('profile')
    try:
        v = json.loads(form.get('values') or '')
    except ValueError:
        v = None
    if key not in sm.NAMES or not isinstance(v, dict) or set(v) != set(sm.profile(f, 'balanced')[0]):
        raise Problem('The settings on the page are out of date. Open the comparison again.')
    if form.get('seen') != seen(now):
        raise Problem('The settings of the server were changed since the comparison was opened. Look at it again.')
    refuse(f, v, key)
    if key in sm.PLAN and not sm.profile(f, key)[1]['fits']:
        raise Problem('This server has too little free memory for this profile.')
    new = wanted(v, form.get('include') == '1')
    if not new:
        raise Problem('Nothing to change, all values are already like this.')
    begin({
        'title': 'Speed settings: ' + ('own numbers' if key == 'custom' else sm.NAMES[key]),
        'new': new,
        'what': {'profile': {'key': key, 'values': v}},
        'watch': MINUTES * 60,
        'measure': True,
    })


def apply_to_site(form):
    p, key, keys, warn = site_change(form)
    if not keys:
        raise Problem('%s already has these values.' % p['domain'])
    if warn and form.get(sure(p, key)) != '1':
        raise Problem(warn + ' Tick the box below if you want this.')
    begin({
        'title': '%s: %s' % (p['domain'], 'same as the server' if key == 'same' else sm.NAMES[key]),
        'new': {'sites': {p['path']: keys}},
        'what': {'sites': {p['domain']: None if key == 'same' else key}},
        'only': p['domain'],
    })


def change(do, form):
    """Does what a button says and returns the page to show."""
    if do in ('keep', 'back'):
        answer(do)
        return 'speed'
    if do == 'plan' and form.get('profile') in sm.PLAN:
        return 'speed&view=' + form['profile']
    if do == 'measure':
        launch([{'name': 'Measure up to %d sites' % SITES, 'call': 'measure', 'args': []}])
        return 'speed&tab=times'
    if do == 'preview':
        v = custom_values(form)
        st = read(STATE, {})
        st['custom'] = v
        save(STATE, st)
        return 'speed&view=custom'
    if do == 'apply':
        apply(form)
        return 'speed'
    if do == 'site':
        apply_to_site(form)
        return 'speed&tab=site'
    raise Problem('Unknown choice.')


def tab_body(tab, form):
    if tab == 'custom':
        return custom(form)
    if tab == 'site':
        return one_site(form)
    if tab == 'times':
        return times()
    return profiles()


def page(req):
    if req['do']:
        return {'go': change(req['do'], req['form'])}
    form = req['form']
    view = form.get('view', '')
    # after a refused button the page opens where it was pressed
    pressed = {'preview': 'custom', 'site': 'site', 'measure': 'times'}.get(form.get('do'))
    tab = form.get('tab') or pressed
    if tab not in ('custom', 'site', 'times'):
        tab = 'profiles'
    f = look()[0]
    top = waiting() + ui.progress(core.job('speed'))
    if view in sm.PLAN:
        return {'tab': 'profiles', 'html': top + compare(view, sm.profile(f, view)[0])}
    own = read(STATE, {}).get('custom') if view == 'custom' else None
    if own:
        try:
            return {'tab': 'custom', 'html': top + compare('custom', own)}
        except Problem as e:
            return {'tab': 'custom', 'html': custom({}), 'bad': str(e)}
    return {'tab': tab, 'html': top + tab_body(tab, form)}


def back():
    hold()
    t = read(TRIAL, None)
    if not t:
        return 'Already done.'
    t.pop('stuck', 0)
    t['tries'] = 0
    arm()
    save(TRIAL, t)
    said = put_back('You chose to go back')
    if os.path.exists(TRIAL):
        raise Problem(said)
    return said


def by_hand():
    hold()
    return 'Done for %s.' % core.many(len(measure('By hand')), 'site')


JOBS = {
    'first': first,
    'second': second,
    'third': third,
    'fourth': fourth,
    'fifth': fifth,
    'back': back,
    'measure': by_hand,
}
UNDO = {'change': undo}
MORE = {'rescue': rescue, 'off': off}
if __name__ == '__main__':
    core.serve(page, issues=issues, jobs=JOBS, undo=UNDO, more=MORE)
