"""WeAreBoss: the calculation behind the Speed page. Pure functions: numbers in, numbers out, nothing is read or changed here.
All memory is in MB. A 'fact' dict f describes the server:
  ram, cpus, ssd            the hardware
  other, system             memory in use by programs outside the web stack, and by the system and cPanel
  threaded, web, limit      Apache: event or worker mode, measured memory for one connection, ServerLimit now
  pools, versions, php      sites with PHP-FPM, PHP versions they use that have the code cache, measured memory of one PHP process
  lowest                    the lowest process limit among sites that keep their own values
  db, data, tables, peak    is the database here, its data, its tables, the most connections ever used
  young, conn, files        started less than a day ago, max_connections and open_files_limit now
  keep                      other memory areas of the database that stay as they are
  pool                      the data cache now
  mysql                     True for MySQL, which rounds its cache up to whole GB"""

NAMES = {'fast': 'Fast', 'balanced': 'Balanced', 'busy': 'Busy', 'custom': 'Custom'}
# php_spare: planned memory above the measured use. web_per_php: Apache connections for each PHP process.
# tmp_part: this part of the memory for one temporary table. busy_sites: a fixed number and a share of all sites.
PLAN = {
    'fast': dict(
        php_mb=96,
        php_spare=1.5,
        php_per_cpu=8,
        php_least=2,
        web_per_cpu=33,
        web_per_php=2,
        web_per_php_most=2.5,
        db_share=0.45,
        busy_sites=(2, 0.01),
        idle=120,
        requests=1000,
        keep_open=5,
        start_share=0.10,
        code_mb=512,
        tmp_part=256,
        tmp_most=128,
    ),
    'balanced': dict(
        php_mb=64,
        php_spare=1.15,
        php_per_cpu=14,
        php_least=3,
        web_per_cpu=67,
        web_per_php=2.25,
        web_per_php_most=3,
        db_share=0.35,
        busy_sites=(4, 0.05),
        idle=20,
        requests=500,
        keep_open=3,
        start_share=0.05,
        code_mb=256,
        tmp_part=512,
        tmp_most=64,
    ),
    'busy': dict(
        php_mb=48,
        php_spare=1.0,
        php_per_cpu=25,
        php_least=4,
        web_per_cpu=125,
        web_per_php=2.5,
        web_per_php_most=1000,
        db_share=0.30,
        busy_sites=(8, 0.20),
        idle=10,
        requests=500,
        keep_open=2,
        start_share=0.10,
        code_mb=384,
        tmp_part=1024,
        tmp_most=32,
    ),
}
# id: (group, name, unit, lowest, highest, why)
SPEC = {
    'apache_max': (
        'Apache',
        'Visitors served at the same time',
        '',
        10,
        20000,
        'More visitors than this have to wait. Each one needs memory in Apache, in prefork mode a whole process.',
    ),
    'apache_limit': (
        'Apache',
        'Highest value Apache can switch to without a full restart',
        '',
        1,
        20000,
        'It has to be large enough for the number above. It stays as it is when it already fits.',
    ),
    'apache_start': ('Apache', 'Processes at the start', '', 1, 2000, 'Ready before the first visitor comes.'),
    'apache_min': ('Apache', 'Fewest idle processes', '', 1, 2000, 'Kept ready for a sudden rush.'),
    'apache_most': ('Apache', 'Most idle processes', '', 2, 4000, 'More than this are closed to free memory.'),
    'apache_keep': (
        'Apache',
        'Seconds a connection stays open',
        'seconds',
        1,
        60,
        'Longer makes the next click faster, shorter frees the place for another visitor.',
    ),
    'apache_reqs': (
        'Apache',
        'Connections before a process is renewed',
        '',
        500,
        1000000,
        'Renewing gives back memory that a process collected over time.',
    ),
    'fpm_children': (
        'PHP',
        'PHP processes for each site',
        '',
        1,
        5000,
        'One site can work on this many requests at once. The limit keeps one site from using up the whole server.',
    ),
    'fpm_ready': (
        'PHP',
        'PHP processes always ready for each site',
        '',
        0,
        20,
        (
            'The first visitor after a quiet time does not have to wait for PHP to start. 0 starts PHP when somebody'
            ' comes.'
        ),
    ),
    'fpm_idle': (
        'PHP',
        'Seconds an idle PHP process stays',
        'seconds',
        5,
        3600,
        'A process that is still there answers faster. One that has gone uses no memory.',
    ),
    'fpm_reqs': (
        'PHP',
        'Requests before a PHP process is renewed',
        '',
        20,
        100000,
        'Renewing gives back memory that plugins did not free.',
    ),
    'opc_mem': (
        'PHP code cache',
        'Memory',
        'MB',
        16,
        4096,
        'PHP keeps translated code here instead of reading the files again for each visitor.',
    ),
    'opc_text': (
        'PHP code cache',
        'Of that for repeated words',
        'MB',
        4,
        256,
        'Names that many files share are stored once.',
    ),
    'opc_files': ('PHP code cache', 'Files', '', 2000, 1000000, 'A WordPress site has a few thousand PHP files.'),
    'db_pool': (
        'Database',
        'Data cache (InnoDB)',
        'MB',
        32,
        4000000,
        'Data in memory is read much faster than from disk. More than the data itself brings nothing.',
    ),
    'db_conn': (
        'Database',
        'Connections at the same time',
        '',
        30,
        20000,
        'Never below what was really used, plus room to grow.',
    ),
    'db_tmp': ('Database', 'Temporary table kept in memory', 'MB', 8, 1024, 'Larger ones go to disk, which is slower.'),
    'db_tables': ('Database', 'Open tables', '', 400, 20000, 'Tables that stay open do not have to be opened again.'),
}


CODE_SIZES = (32, 48, 64, 96, 128, 192, 256, 384, 512)


CODE_FILES = ((96, 10000), (256, 20000), (384, 30000), (512, 50000))


def down(x, step):
    return int(x // step) * step


def power(x, low, high):
    """The nearest power of two between low and high."""
    n = low
    while n * 2 <= high and n * 1.42 < x:
        n *= 2
    return n


def reserve(f):
    """Kept free for the system and cPanel: 15%, at least 1 GB, on very small servers 35%. More if they already use
    more."""
    return max(f['ram'] * 0.15, min(1024, f['ram'] * 0.35), min(f['system'] * 1.15, f['ram'] * 0.5))


def tens_up(x):
    return int(-(-x // 10) * 10)


def small_part(f):
    """Below 4 GB everything is planned smaller."""
    return min(1, 0.5 + f['ram'] / 8192)


def one_php(f, key):
    plan = PLAN[key]
    return max(plan['php_mb'] * small_part(f), min(f['php'], 400) * plan['php_spare'])


def one_web(f):
    if f['threaded']:
        return max(1.0, min(f['web'], 8))
    if f['web']:
        return min(max(f['web'], 6.0), 60)
    return 10.0


def busy_sites(f, key):
    """How many sites are planned to be at their limit at the same time."""
    base, share = PLAN[key]['busy_sites']
    return max(1, min(f['pools'], int(base + f['pools'] * share)))


def safe_conn(f):
    return tens_up(f['peak'] * 1.25 + 20)


def code_cache(f, plan, room):
    """MB for each PHP version."""
    versions = len(f['versions']) if f['pools'] else 0
    if not versions:
        return 0
    least = 64 if f['ram'] > 1500 else 32
    most = max(least, min(plan['code_mb'], 64 + 16 * f['pools'] / versions, room * 0.06 / versions))
    return max(mb for mb in CODE_SIZES if mb <= most)


def data_cache(f, plan, room):
    share = plan['db_share'] + (0 if f['ssd'] else 0.1)
    return max(64, min(f['data'] * 1.2 + 128, room * share * small_part(f)))


def php_places(f, plan, php_mb, rest):
    # on a slow disk processes wait for it, more of them make it worse
    by_cpu = max(5, f['cpus'] * plan['php_per_cpu'] * (1 if f['ssd'] else 0.75))
    web_mb = plan['web_per_php'] * one_web(f) * (4 if f['threaded'] else 1)
    return max(plan['php_least'], int(min(by_cpu, rest / (php_mb + 1 + web_mb))))


def web_places(f, plan, php, php_mb, rest):
    by_cpu = max(f['cpus'] * plan['web_per_cpu'], 50)
    by_memory = (rest - php * (php_mb + 1)) / one_web(f)
    by_php = max(php * plan['web_per_php_most'], 150 if f['threaded'] else 50)
    places = int(min(by_cpu, by_memory, by_php, 20000))
    if f['threaded']:
        return max(100 if f['ram'] > 2500 else 50, down(places, 25))
    return max(10, down(places, 5) if places >= 50 else places)


def size(f, key):
    """(PHP processes, Apache places, code cache, temporary tables, data cache) that fit."""
    plan = PLAN[key]
    ram = f['ram']
    php_mb = one_php(f, key)
    room = max(ram * 0.1, ram - reserve(f) - f['other'])
    code = code_cache(f, plan, room)
    tmp = power(ram / plan['tmp_part'], 16, plan['tmp_most'])
    cache = fixed = 0
    if f['db']:
        cache = data_cache(f, plan, room)
        fixed = db_fixed(f, tmp)
    rest = room - cache - fixed - code * len(f['versions'])
    php = php_places(f, plan, php_mb, rest)
    return php, web_places(f, plan, php, php_mb, rest), code, tmp, cache


def apache_values(f, plan, places):
    v = {'apache_max': places}
    if f['threaded']:
        fits = f['limit'] * 25 >= places
        v['apache_limit'] = f['limit'] if fits else int(places / 25 * 1.25) + 1
        v['apache_start'] = max(2, min(8, places // 100))
        v['apache_reqs'] = 10000
        v['apache_keep'] = plan['keep_open'] + 2
        return v
    start = max(3, min(int(places * plan['start_share']), 100))
    v['apache_limit'] = max(f['limit'], places)
    v['apache_start'] = start
    v['apache_min'] = max(2, int(start * 0.8))
    v['apache_most'] = max(5, start * 2)
    v['apache_reqs'] = 4000
    # with few places a waiting browser must not hold one for long
    v['apache_keep'] = 2 if places < 60 else plan['keep_open']
    return v


def php_values(f, key, php, busy, code):
    plan = PLAN[key]
    children = max(2, min(php, 5), php // busy)
    v = {'fpm_children': children, 'fpm_idle': plan['idle'], 'fpm_reqs': plan['requests'], 'fpm_ready': 0}
    if key == 'fast' and f['pools'] * 2 <= php / 2:
        # PHP-FPM refuses to start when a site allows fewer than are kept ready
        v['fpm_ready'] = min(2, children, f['lowest'])
    if code:
        v['opc_mem'] = code
        v['opc_text'] = power(code / 8, 4, 32)
        v['opc_files'] = next(files for top, files in CODE_FILES if code <= top)
    return v


def db_values(f, php, cache, tmp):
    if cache >= 1024:
        pool = down(cache, 1024 if f['mysql'] else 256)
    else:
        pool = down(cache, 128) or down(cache, 32)
    conn = max(100 if f['ram'] > 2500 else 60, safe_conn(f), tens_up(php + 30))
    if f['young']:
        conn = max(conn, f['conn'])
    tables = down(max(400, min(max(2000, f['tables'] * 2, php * 10), f['ram'] / 2, 8000)), 100)
    if f['files']:
        tables = max(400, min(tables, (f['files'] - conn - 10) // 2))
    return {'db_pool': pool, 'db_conn': conn, 'db_tmp': tmp, 'db_tables': tables}


def fit_pool(f, v, need):
    """Shrinks the data cache on very small servers. need() is the memory for the values in v."""
    while need() > f['ram'] and 64 < v['db_pool'] <= 512:
        v['db_pool'] -= 32
    # nearly the same is not worth a restart of the database
    calculated = v['db_pool']
    if f['pool'] and 0.8 <= f['pool'] / calculated <= 1.25:
        v['db_pool'] = f['pool']
        if need() > f['ram']:
            v['db_pool'] = calculated


def profile(f, key):
    """(values, info) for one profile. info: php (processes in total), busy (sites at their limit at once), fits."""
    php, places, code, tmp, cache = size(f, key)
    keys = list(PLAN)
    for other in keys[keys.index(key) + 1 :]:  # a profile for more visitors never gets fewer places
        other_php, other_places = size(f, other)[:2]
        php = min(php, other_php)
        places = min(places, other_places)
    info = {'php': php, 'busy': min(busy_sites(f, key), max(1, php // 2))}
    v = apache_values(f, PLAN[key], places)
    if f['pools']:
        v.update(php_values(f, key, php, info['busy'], code))
        info['busy'] = min(info['busy'], max(1, php // v['fpm_children']))

    def need():
        return total(budget(f, v, php, one_php(f, key)))

    if f['db']:
        v.update(db_values(f, php, cache, tmp))
        fit_pool(f, v, need)
    info['fits'] = need() <= f['ram']
    return v, info


def db_fixed(f, tmp):
    return min(200, 25 + f['ram'] * 0.05) + f['keep'] + tmp


def total(parts):
    return sum(mb for _name, mb in parts)


def budget(f, v, n, php):
    """What the memory goes to when n PHP processes and all Apache places are in use: [(name, MB)]"""
    out = [('System and cPanel, kept free', reserve(f)), ('Other programs, as measured now', f['other'])]
    if f['db']:
        out.append(('Database', v['db_pool'] + db_fixed(f, v['db_tmp']) + n))
    if 'opc_mem' in v:
        out.append(('PHP code cache', v['opc_mem'] * len(f['versions'])))
    out.append(('PHP', n * php))
    out.append(('Apache', v['apache_max'] * one_web(f)))
    return out


def planned(f, v, key):
    """(PHP processes to plan for, memory of one). Own values: as many busy sites as in Balanced, each at its limit."""
    if key in PLAN:
        return profile(f, key)[1]['php'], one_php(f, key)
    if 'fpm_children' in v:
        return v['fpm_children'] * busy_sites(f, 'balanced'), one_php(f, 'balanced')
    return planned(f, v, 'balanced')


def refuse_range(v):
    for key, x in v.items():
        _group, name, _unit, low, high, _why = SPEC[key]
        if type(x) is not int or not low <= x <= high:
            raise ValueError('%s: choose a whole number from %d to %d.' % (name, low, high))


def refuse_apache(f, v):
    if v['apache_max'] > v['apache_limit'] * (25 if f['threaded'] else 1):
        raise ValueError(
            'Apache cannot serve %d visitors with a highest value of %d.' % (v['apache_max'], v['apache_limit'])
        )
    if 'apache_min' not in v:
        return
    if v['apache_min'] >= v['apache_most']:
        raise ValueError('The fewest idle Apache processes have to be below the most idle ones.')
    if max(v['apache_most'], v['apache_start']) > v['apache_max']:
        raise ValueError('Apache cannot keep more processes ready than it may run.')


def refuse_php(f, v):
    ready = v.get('fpm_ready')
    if ready and ready > v['fpm_children']:
        raise ValueError('More PHP processes would be kept ready than a site may have.')
    if ready and ready > f['lowest']:
        raise ValueError(
            'More PHP processes would be kept ready than the site with the lowest own limit (%d) may have.'
            % f['lowest']
        )
    if 'opc_mem' not in v:
        return
    if v['opc_text'] * 2 > v['opc_mem']:
        raise ValueError('The part for repeated words may be at most half of the PHP code cache.')
    if v['opc_mem'] * len(f['versions']) > f['ram'] * 0.25:
        raise ValueError('The PHP code cache would take more than a quarter of the memory.')


def refuse_db(f, v):
    if v['db_pool'] > f['ram'] * 0.7:
        raise ValueError('The database cache may use at most 70%% of the memory, here %d MB.' % (f['ram'] * 0.7))
    if v['db_conn'] < f['peak'] * 1.1 + 10:
        raise ValueError(
            '%d database connections were in use at the same time, so the limit has to be %d or more.'
            % (f['peak'], int(f['peak'] * 1.1 + 11))
        )


def db_warnings(f, v):
    warn = []
    if v['db_pool'] > max(256, f['data'] * 2 + 256):
        warn.append(
            'The database cache is much larger than the data in it (%s). The rest of it brings nothing.' % gb(f['data'])
        )
    if f['files'] and v['db_tables'] * 2 + v['db_conn'] + 10 > f['files']:
        warn.append(
            'The database may open %d files. With these values it lowers open tables or connections by itself.'
            % f['files']
        )
    if v['db_conn'] < v.get('fpm_children', 0):
        warn.append('One site can start more PHP processes than the database accepts connections.')
    return warn


def check(f, v, key='custom'):
    """Refuses dangerous values with ValueError and returns sentences of warning for doubtful ones."""
    refuse_range(v)
    refuse_apache(f, v)
    refuse_php(f, v)
    warn = []
    if f['db']:
        refuse_db(f, v)
        warn += db_warnings(f, v)
    if v['apache_max'] < v.get('fpm_children', 0):
        warn.append('One site may start more PHP processes than Apache can serve visitors.')
    ram = f['ram']
    need = total(budget(f, v, *planned(f, v, key)))
    if need > ram * 2:
        raise ValueError(
            'With these values the server would need %s when it is busy, and it has %s. Choose lower numbers.'
            % (gb(need), gb(ram))
        )
    if need > ram:
        warn.append(
            'When the server is busy it would need %s with these values, and it has %s. It can then become very slow or'
            ' stop programs.' % (gb(need), gb(ram))
        )
    return warn


def gb(mb):
    return '%.1f GB' % (mb / 1024) if mb >= 1024 else '%d MB' % mb
