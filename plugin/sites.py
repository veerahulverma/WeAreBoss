#!/usr/libexec/platform-python -B
"""WeAreBoss: the state of every site, certificates, PHP version and limits, and private files that are open to visitors.
Sites are asked on the server's own address with their own name, so DNS and Cloudflare play no part in the answer.
Commands besides page, issues, job and undo: cron (the scheduled look) | off (removes the schedule)"""

import core, ui, tasks, renewal
from core import Problem, run, read, save, put, lock, log, text, peek, many, ago
import os, re, ssl, json, time, random, socket, threading, http.client
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import urlsplit, urljoin, quote

ME = core.HOME + '/sites.py'
CRON = '/etc/cron.d/weareboss-sites'
RULES = '/etc/apache2/conf.d/weareboss-files.conf'
CHECK = core.DIR + '/sites-check.json'
FILES = core.DIR + '/sites-files.json'
PEND = core.DIR + '/sites-pending.json'
SUSPENDED = '/var/cpanel/suspended/'
EA = '/opt/cpanel/'
PORTS = {True: 443, False: 80}
PY = '/usr/libexec/platform-python'
UAPI = '/usr/local/cpanel/bin/uapi'
ROWS = 100
PACK = 40
INI_KEPT = 310  # PHP reads .user.ini again after 300 seconds
SOON = 14 * 86400
RECENT = 26 * 3600
pause = time.sleep
SERVICE = (
    'mail.',
    'webmail.',
    'cpanel.',
    'whm.',
    'autodiscover.',
    'autoconfig.',
    'webdisk.',
    'cpcalendars.',
    'cpcontacts.',
    'ftp.',
)
# The day each PHP version stops getting security fixes, from php.net
ENDS = {
    '54': '2015-09-03',
    '55': '2016-07-21',
    '56': '2018-12-31',
    '70': '2019-01-10',
    '71': '2019-12-01',
    '72': '2020-11-30',
    '73': '2021-12-06',
    '74': '2022-11-28',
    '80': '2023-11-26',
    '81': '2025-12-31',
    '82': '2026-12-31',
    '83': '2027-12-31',
    '84': '2028-12-31',
    '85': '2029-12-31',
}
LIMITS = {
    'memory_limit': ('Memory', 'MB', 64, 4096),
    'upload_max_filesize': ('Largest upload', 'MB', 1, 4096),
    'post_max_size': ('Largest form', 'MB', 1, 4096),
    'max_execution_time': ('Run time', 'seconds', 10, 3600),
    'max_input_vars': ('Form fields', '', 1000, 100000),
}


def answer(*cmd, limit=120):
    """The JSON line of a cPanel command. Warnings of cPanel can stand before it."""
    for l in reversed(run(*cmd, limit=limit).splitlines()):
        if l.startswith('{'):
            try:
                return json.loads(l)
            except ValueError:
                break
    raise Problem('cPanel gave no clear answer.')


def api(call, *args):
    d = answer('/usr/local/cpanel/bin/whmapi1', '--output=json', call, *args)
    m = d.get('metadata') or {}
    if not m.get('result'):
        raise Problem(m.get('reason') or call)
    return d.get('data') or {}


def names(list_, n=3):
    a = list(list_)
    return ', '.join(a[:n]) + (' and %d more' % (len(a) - n) if len(a) > n else '')


def soft(fn, empty):
    """The page still opens when one fact cannot be read."""
    try:
        return fn()
    except (Problem, ValueError, KeyError, TypeError):
        return empty


def alone(name='sites'):
    f = lock(name, False)
    if not f:
        raise Problem('Another change or check is still running. Try again in a moment.')
    return f


def php_name(v):
    m = re.match(r'^ea-php(\d)(\d+)$', v or '')
    return 'PHP %s.%s' % m.groups() if m else v or 'No PHP'


def ended(v):
    d = ENDS.get((v or '')[6:])
    return bool(d) and d < time.strftime('%Y-%m-%d')


def month(d):
    return time.strftime('%B %Y', time.strptime(d, '%Y-%m-%d'))


def known():
    """Every site, without the hidden subdomain that cPanel makes for each addon domain."""
    where = {}
    for l in text('/etc/userdatadomains').splitlines():
        d, _s, rest = l.partition(': ')
        f = rest.split('==')
        where[d.strip()] = f[5].rsplit(':', 1)[0] if len(f) > 5 else ''
    all_ = core.sites()
    helper = {s['main'] for s in all_ if s['kind'] == 'addon'}
    off = {}
    out = []
    for s in all_:
        if s['kind'] == 'sub' and s['domain'] in helper:
            continue
        u = s['user']
        if u not in off:
            off[u] = os.path.exists(SUSPENDED + u)
        out.append(dict(s, ip=where.get(s['domain']) or '127.0.0.1', off=off[u]))
    return sorted(out, key=lambda s: s['domain'])


def number(v):
    return float(re.sub(r'[^\d.]', '', str(v or '')) or 0)


def disks():
    """{user: [used MB, limit MB or 0]} from the quota data"""

    def make():
        rows = api('listaccts', 'want=user,diskused,disklimit').get('acct') or []
        return {a['user']: [number(a.get('diskused')), number(a.get('disklimit'))] for a in rows}

    return core.cached('sites-disk', 600, make)


def covers(have, name):
    return name in have or any(h.startswith('*.') and name.partition('.')[2] == h[2:] for h in have)


def certs(fresh=False):
    """{name: [end time, issuer, self-made, made for this name]} for every name of every site with a certificate"""

    def make():
        out = {}
        for v in api('fetch_ssl_vhosts').get('vhosts') or []:
            c = v.get('crt') or {}
            have = [str(n).lower() for n in c.get('domains') or []]
            for n in v.get('domains') or [v.get('servername')]:
                if n and c:
                    out[n] = [
                        int(c.get('not_after') or 0),
                        c.get('issuer.organizationName') or c.get('issuer.commonName') or 'Unknown',
                        int(c.get('is_self_signed') or 0),
                        covers(have, n),
                    ]
        return out

    return core.cached('sites-certs', 600, make, fresh)


def cert(name, all_):
    """(state, days left, label, pill colour)"""
    if not all_:
        return 'none', None, 'Not readable', 'grey'
    c = all_.get(name)
    if not c:
        return 'none', None, 'No certificate', 'warn'
    end, _issuer, self_made, fits_name = c
    left = end - time.time()
    days = int(left // 86400)
    if left < 0:
        return 'ended', days, 'Expired', 'bad'
    if self_made:
        return 'self', days, 'Self-made', 'warn'
    if not fits_name:
        return 'other', days, 'For another name', 'bad'
    if left < SOON:
        return 'soon', days, 'Ends in ' + many(days, 'day'), 'warn'
    return 'ok', days, many(days, 'day') + ' left', 'good'


def www_fine(d, have):
    """True if the certificate covers the www name, or if there is no www name."""
    c = have.get('www.' + d)
    return not c or c[3]


HEADERS = {
    'User-Agent': 'Mozilla/5.0 (WeAreBoss check)',
    'Accept': '*/*',
    'Accept-Encoding': 'identity',
    'Connection': 'close',
}


def secure(sock, host):
    c = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    c.check_hostname = False
    c.verify_mode = ssl.CERT_NONE
    return c.wrap_socket(sock, server_hostname=host, do_handshake_on_connect=False)


def visit(ip, host, tls, path, method, limit, start):
    """One request. Returns the answer and where it redirects to. Raises Problem if there is no answer."""
    sock = None
    late = threading.Event()

    def cut():
        late.set()
        try:
            sock.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass

    # A page that sends one byte now and then would never reach the timeout of the socket
    bell = threading.Timer(limit, cut)
    bell.daemon = True
    headers = dict({'Host': host}, **HEADERS)
    if tls:
        headers['X-Forwarded-Proto'] = 'https'
    try:
        sock = socket.create_connection((ip, PORTS[tls]), timeout=5)
        sock.settimeout(limit)
        bell.start()
        if tls:
            sock = secure(sock, host)
            sock.do_handshake()
        h = http.client.HTTPConnection(host)
        h.sock = sock
        h.request(method, path, headers=headers)
        a = h.getresponse()
        if late.is_set():
            raise socket.timeout()
        size = a.getheader('Content-Length') or ''
        r = {
            'code': a.status,
            'ms': int((time.time() - start) * 1000),
            'path': path,
            'type': (a.getheader('Content-Type') or '').split(';')[0].strip().lower()[:60],
            'length': int(size) if size.isdigit() else None,
        }
        try:
            a.read(32768)  # closing at once would show up as a broken visit in some programs
        except (OSError, ValueError, http.client.HTTPException):
            pass
        return r, a.getheader('Location') or ''
    except ConnectionRefusedError:
        raise Problem('The web server does not accept connections.')
    except (OSError, UnicodeError, ValueError, http.client.HTTPException) as e:
        if isinstance(e, socket.timeout) or late.is_set():
            raise Problem('No answer within %d seconds.' % limit)
        if isinstance(e, ssl.SSLError):
            raise Problem('The secure connection failed.')
        if time.time() - start < limit:
            raise Problem('The web server closed the connection without an answer.')
        raise Problem('No answer within %d seconds.' % limit)
    finally:
        bell.cancel()
        if sock:
            sock.close()


def target(to, tls, host, path):
    """(scheme, host, port, path) that a redirect leads to, or None if the address makes no sense"""
    safe = "/%:@!$&'()*+,;=~-._"
    try:
        u = urlsplit(urljoin('%s://%s%s' % ('https' if tls else 'http', host, path), to))
        new = (u.hostname or host).lower()
        port = u.port
    except ValueError:
        return None
    address = quote(u.path or '/', safe=safe)
    if u.query:
        address += '?' + quote(u.query, safe=safe + '?')
    return u.scheme, new, port, address[:2000]


def bare(host):
    return host[4:] if host.startswith('www.') else host


def fetch(ip, name, tls, path='/', method='GET', limit=15):
    """Asks this server for a page as a visitor of name would. Follows a redirect only to the same site.
    Returns {'code', 'ms', 'path'} and maybe 'to' (another site), 'why' (no answer), 'type', 'length', 'loop'."""
    start = time.time()
    host = name
    seen = set()
    r = {'code': 0, 'path': path}
    for _i in range(4):
        seen.add((tls, host, path))
        try:
            r, to = visit(ip, host, tls, path, method, limit, start)
        except Problem as e:
            return dict(r, code=0, why=str(e))
        if not (300 <= r['code'] < 400 and to):
            return r
        there = target(to, tls, host, path)
        if not there:
            return r
        scheme, new, port, address = there
        if scheme not in ('http', 'https') or bare(new) != bare(name) or port not in (None, 80, 443):
            return dict(r, to=new[:120])
        tls = scheme == 'https'
        host = new
        path = address
        if (tls, host, path) in seen:
            return dict(r, loop=1)
    return r


def kind(r):
    c = r['code']
    if not c:
        return 'none'
    if c >= 500:
        return 'error'
    if r.get('to'):
        return 'away'
    if r.get('loop'):
        return 'loop'
    if c in (401, 403):
        return 'closed'
    if c in (404, 410):
        return 'empty'
    return 'other' if c >= 400 else 'open'


BROKEN = ('none', 'error')


def in_dns(name):
    try:
        socket.getaddrinfo(name, 80)
        return 'yes'
    except socket.gaierror as e:
        return 'no' if e.errno in (socket.EAI_NONAME, getattr(socket, 'EAI_NODATA', -5)) else '?'
    except (OSError, UnicodeError):
        return '?'


def visits(sites_, dns=False, workers=6, limit=15, brief=False):
    """{domain: answer} for a list of known() entries. brief waits less for each site once many of them hang."""
    have = soft(certs, {})
    order = list(sites_)
    random.shuffle(order)
    hung = Counter()

    def one(s):
        short = brief and (hung[s['user']] >= 5 or sum(list(hung.values())) >= 60)
        r = fetch(s['ip'], s['domain'], s['domain'] in have, limit=min(limit, 6) if short else limit)
        hung[s['user']] += r.get('why', '').startswith('No answer')
        r.update(k=kind(r), at=int(time.time()))
        if dns:
            r['dns'] = in_dns(s['domain'])
        return s['domain'], {k: v for k, v in r.items() if k in ('k', 'code', 'ms', 'to', 'why', 'at', 'dns')}

    with ThreadPoolExecutor(workers) as pool:
        return dict(pool.map(one, order))


def keep(found):
    """Puts single answers into the last full check."""
    with lock('sites-check'):
        c = read(CHECK, {})
        s = c.setdefault('sites', {})
        for d, r in found.items():
            s[d] = dict({'dns': s.get(d, {}).get('dns', '?')}, **r)
        save(CHECK, c)


def autossl_reasons(all_):
    """{account: autossl_said()} for the accounts with a certificate that is not fine"""
    have = soft(certs, {})
    users = sorted({s['user'] for s in all_ if cert(s['domain'], have)[0] != 'ok' or not www_fine(s['domain'], have)})
    with ThreadPoolExecutor(4) as pool:
        return dict(zip(users, pool.map(lambda u: soft(lambda: autossl_said(u), None), users)))


def look(only=None):
    """The check of all sites, or of the ones named. One visit each, a second one only if the first failed."""
    all_ = [s for s in known() if not s['off']]
    todo = [s for s in all_ if not only or s['domain'] in only]
    if not todo:
        raise Problem('This site was not found, or its account is suspended.')
    with alone('sites-look'):
        soft(lambda: certs(True), {})
        got = visits(todo, dns=True, brief=True)
        again = [s for s in todo if got[s['domain']]['k'] in BROKEN]
        if again:
            pause(3)
            for d, r in visits(again, workers=2 if len(again) < 20 else 6, brief=True).items():
                got[d].update(r)
                if r['code']:
                    got[d].pop('why', None)
        if only:
            keep(got)
        else:
            old = read(CHECK, {}).get('ssl', {})
            said = autossl_reasons(all_)
            with lock('sites-check'):
                reasons = {u: v or old.get(u) for u, v in said.items()}
                save(CHECK, {'at': int(time.time()), 'sites': got, 'ssl': reasons})
    n = sum(r['k'] in BROKEN for r in got.values())
    result = '%s with an error or without an answer.' % many(n, 'site') if n else 'All of them answer.'
    return '%s checked. %s' % (many(len(got), 'site'), result)


WHY = (
    (
        r'does not resolve to any',
        (
            'This name has no DNS entry, so visitors cannot reach it either. Add the entry, or leave the name out of'
            ' AutoSSL.'
        ),
    ),
    (
        r'does not exist on this server',
        (
            'DNS leads this name to another server or to a proxy such as Cloudflare, and the test file was not found'
            ' there.'
        ),
    ),
    (r'is unmanaged', 'The registration or the name servers of this domain could not be found. It may have expired.'),
    (r'CAA', 'A CAA entry in DNS does not allow this certificate provider.'),
    (
        r'(?i)rate.?limit|too many',
        'The certificate provider allows no more certificates right now. AutoSSL tries again later.',
    ),
    (r'did not match the expected value', 'The site answers with its own page in place of the test file.'),
    (r'(?i)redirect', 'The site sends the certificate check to another address.'),
    (r'failed to fetch|following error|failed to send', 'The test file on this site could not be opened from outside.'),
    (r'No local authority', 'DNS is managed somewhere else, so this server cannot add the test entry.'),
)


def plain(problem):
    for rx, said in WHY:
        if re.search(rx, problem):
            return said
    return core.hide(problem)[:220]


def autossl_said(user):
    """{'p': {name: [when, problem]}, 'out': [names left out]}"""
    problems = api('get_autossl_problems_for_user', 'username=' + user).get('problems_by_domain') or []
    p = {str(i.get('domain')): [str(i.get('time') or '')[:10], str(i.get('problem') or '')[:1200]] for i in problems}
    out = soft(lambda: api('get_autossl_user_excluded_domains', 'username=' + user).get('payload') or [], [])
    return {'p': p, 'out': [str(i.get('excluded_domain') if isinstance(i, dict) else i) for i in out]}


def autossl(user=''):
    """Runs AutoSSL for one account, or for all of them"""
    users = [user] if user else sorted({s['user'] for s in known() if not s['off']})
    if user and user not in core.accounts():
        raise Problem('Unknown account.')
    before = certs(True)
    if user:
        pid = int(api('start_autossl_check_for_one_user', 'username=' + user).get('pid') or 0)
    else:
        pid = int(api('start_autossl_check_for_all_users').get('pid') or 0)
    end = time.time() + (900 if user else 5400)
    while pid and os.path.exists('/proc/%d' % pid):
        if time.time() > end:
            raise Problem('AutoSSL still works on it. The result shows up here after the next check.')
        pause(3)
    now = certs(True)
    said = {u: soft(lambda: autossl_said(u), None) for u in users}
    with lock('sites-check'):
        c = read(CHECK, {})
        c.setdefault('ssl', {}).update({u: found for u, found in said.items() if found})
        save(CHECK, c)
    core.record('sites', 'Ran AutoSSL for ' + ('the account ' + user if user else 'all accounts'))
    mine = [s['domain'] for s in known() if s['user'] in users and not s['off']]
    fresh = [d for d in mine if now.get(d) and now.get(d) != before.get(d)]
    bad = [d for d in mine if cert(d, now)[0] != 'ok']
    if fresh:
        first = 'New certificates: %s.' % names(fresh)
    else:
        first = 'No certificate had to change yet. A new one can take a few minutes.'
    if bad:
        return '%s Still without a valid one: %s.' % (first, names(bad))
    return first + ' Every site %s has a valid certificate.' % ('of this account' if user else 'on this server')


def set_auto(key, on):
    old = renewal.state()['values']
    said = renewal.switch(key, on)
    core.record('sites', said, 'auto', {k: str(old.get(k, '0')) for k in renewal.SETTINGS[key][0]})


def undo_auto(old):
    for key, value in old.items():
        api('set_autossl_metadata_key', 'key=' + key, 'value=' + value)
    return 'The earlier AutoSSL setting is back.'


def phps(fresh=False):
    """{site: {'user', 'v', 'own': version set for this site itself, 'fpm', 'kids', 'root', 'off'}}"""

    def make():
        out = {}
        for v in api('php_get_vhost_versions').get('versions') or []:
            d = v['vhost']
            out[d] = {
                'user': v.get('account') or '',
                'v': v.get('version') or '',
                'own': (v.get('phpversion_source') or {}).get('domain') == d,
                'fpm': int(v.get('php_fpm') or 0),
                'kids': int((v.get('php_fpm_pool_parms') or {}).get('pm_max_children') or 0),
                'root': v.get('documentroot') or '',
                'off': int(v.get('is_suspended') or 0),
            }
        return out

    return core.cached('sites-php', 300, make, fresh)


def php_of(s, all_):
    """An alias has no PHP setting of its own, it uses the one of the site it points to."""
    return all_.get(s['domain']) or all_.get(s['main'])


def base(v):
    """{limit: value} of a PHP version"""

    def make():
        rows = api('php_ini_get_directives', 'version=' + v).get('directives') or []
        return {d['key']: str(d.get('value') or '') for d in rows if d['key'] in LIMITS}

    if not re.match(r'^ea-php\d+$', v or ''):
        return {}
    return soft(lambda: core.cached('sites-ini-' + v, 600, make), {})


def ini(t, form=r'(?im)^\s*(%s)\s*=\s*"?(-?\d+[KMG]?)"?\s*(?:;.*)?$'):
    return {m.group(1).lower(): m.group(2).upper() for m in re.finditer(form % '|'.join(LIMITS), t)}


def limits(name, p):
    """What counts for this site now: the PHP-FPM pool if it fixes a value, then the site's own file, then the PHP
    version."""
    out = dict.fromkeys(LIMITS)
    out.update({k: v.upper() for k, v in base(p['v']).items()})
    pool = ''
    if p['fpm'] and re.match(r'^[\w.-]+$', name):
        pool = text('%s%s/root/etc/php-fpm.d/%s.conf' % (EA, p['v'], name))
    out.update(ini(pool, r'(?im)^\s*php_value\[(%s)\]\s*=\s*"?(-?\d+[KMG]?)"?\s*$'))
    out.update(ini(peek(p['root'] + '/.user.ini')))
    out.update(ini(pool, r'(?im)^\s*php_admin_value\[(%s)\]\s*=\s*"?(-?\d+[KMG]?)"?\s*$'))
    return out


def mega(v):
    """'128M' as a number of MB"""
    m = re.match(r'^(-?\d+)([KMG]?)$', v or '')
    if not m:
        return None
    return int(m.group(1)) * {'': 1 / 1048576, 'K': 1 / 1024, 'M': 1, 'G': 1024}[m.group(2)]


def same(a, b):
    return a == b or (mega(a) is not None and mega(a) == mega(b))


def holds(have, values):
    return all(same(have[k], v) for k, v in values.items())


def said_limits(l):
    if not any(l.values()):
        return 'The limits could not be read.'
    words = (
        ('memory_limit', 'Memory %s'),
        ('upload_max_filesize', 'upload %s'),
        ('post_max_size', 'form %s'),
        ('max_execution_time', '%s seconds'),
        ('max_input_vars', '%s fields'),
    )
    return ', '.join(w % (l[k] or '?') for k, w in words)


def begin(do, args):
    if os.path.exists(PEND):
        raise Problem('An earlier change did not finish. Put the earlier settings back first.')
    save(PEND, {'do': do, 'args': args})


def settle(sites_, before, waits):
    """Sites that worked before and fail now. Asks a few times, because Apache and PHP need a moment."""
    after = {}
    for n, w in enumerate(waits):
        pause(w)
        ask = sites_ if n < 2 else [s for s in sites_ if after[s['domain']]['k'] in BROKEN]
        after.update(visits(ask))
        bad = [d for d, r in after.items() if r['k'] in BROKEN and before[d]['k'] not in BROKEN]
        if n and not bad:
            break
    keep(after)
    return bad, after


def set_version(version, list_):
    """cPanel queues its own Apache restart for later. Reloading now keeps the time between old and new PHP short."""
    if list_:
        hosts = ['vhost-%d=%s' % (i, d) for i, d in enumerate(sorted(list_))]
        api('php_set_vhost_versions', 'version=' + version, *hosts)


def put_php(old):
    for v in sorted(set(old.values())):
        set_version(v, [d for d, o in old.items() if o == v])
    tasks.reload_apache()
    phps(True)


def site_rows(list_):
    by = {s['domain']: s for s in known()}
    return [by[d] for d in list_ if d in by and not by[d]['off']]


def with_folder(list_, now):
    """Sites in the same folder share one PHP setting."""
    roots = {now[d]['root'] for d in list_ if d in now}
    return sorted(d for d, p in now.items() if p['root'] in roots)


def may_use(version, list_, now):
    if version not in core.php_versions():
        raise Problem('This PHP version is not installed.')
    if any(now[d]['fpm'] for d in list_) and not os.path.exists('%s%s/root/usr/sbin/php-fpm' % (EA, version)):
        raise Problem(
            'These sites use PHP-FPM, but %s has no FPM on this server. Install the package %s-php-fpm first.'
            % (php_name(version), version)
        )


def own_version(p):
    return p['v'] if p['own'] else 'inherit'


def php_failed(version, bad, still, done):
    said = '%s stopped working with %s, so the earlier version is back there.' % (names(bad), php_name(version))
    if still:
        said += ' Not open yet: %s. Look at the site now.' % names(still)
    else:
        said += ' Checked: open again.'
    if done:
        said += ' The other %s changed.' % many(len(done), 'site')
    return said


def change_php(version, list_):
    with alone():
        now = phps(True)
        all_ = [d for d in with_folder(list_, now) if not now[d]['off']]
        may_use(version, all_, now)
        old = {d: own_version(now[d]) for d in all_ if now[d]['v'] != version}
        if not old:
            return 'Nothing to change, %s was already in use.' % php_name(version)
        rows = site_rows(old)
        before = visits(rows)
        begin('php', {'to': version, 'old': old})
        try:
            set_version(version, old)
            tasks.reload_apache()
        except Problem as e:
            put_php(old)
            os.unlink(PEND)
            raise Problem('The change was not accepted, so the earlier versions are back. %s' % e)
        bad, _after = settle(rows, before, (4, 12, 5, 8))
        still = []
        now = phps(True)
        if bad:
            put_php({d: old[d] for d in with_folder(bad, now) if d in old})
            still, _after = settle(site_rows(bad), before, (4, 10, 6))
            now = phps(True)
        done = {d: o for d, o in old.items() if now.get(d, {}).get('v') == version and d not in bad}
        if done:
            title = '%s for %s: %s' % (php_name(version), many(len(done), 'site'), names(done))
            core.record('sites', title, 'php', {'to': version, 'old': done})
        os.unlink(PEND)
        if bad:
            raise Problem(php_failed(version, bad, still, done))
        left = [d for d in old if d not in done]
        if left:
            raise Problem('cPanel kept the earlier version for %s.' % names(left))
        sick = [d for d in before if before[d]['k'] in BROKEN]
        said = 'Every site was checked after the change.'
        return said + (' Already broken before it: %s.' % names(sick) if sick else '')


def undo_php(a, strict=True):
    """strict is off when a change was cut off: then some sites have the new version and some the old one."""
    with alone():
        now = phps(True)
        old = {d: v for d, v in a['old'].items() if d in now}
        if strict:
            if not old:
                raise Problem('These sites are no longer on this server.')
            back = [d for d in old if own_version(now[d]) == old[d]]
            moved = [d for d in old if now[d]['v'] != a['to'] and d not in back]
            if len(back) == len(old):
                moved = back
            if moved:
                raise Problem('The PHP version of %s was changed again since. Nothing was changed.' % names(moved))
            gone = sorted(set(old.values()) - {'inherit'} - set(core.php_versions()))
            if gone:
                raise Problem('%s is no longer installed. Nothing was changed.' % php_name(gone[0]))
        else:
            old = {d: v for d, v in old.items() if v == 'inherit' or v in core.php_versions()}
        put_php(old)
        pause(4)
        after = visits(site_rows(old), workers=12, limit=6)
        keep(after)
        bad = [d for d, r in after.items() if r['k'] in BROKEN]
        said = 'The earlier PHP version is back for %s.' % many(len(old), 'site')
        return said + (' Not open now: %s.' % names(bad) if bad else '')


def set_ini(name, user, new):
    directives = ['directive-%d=%s:%s' % (i, k, new[k]) for i, k in enumerate(sorted(new))]
    call = ['LangPHP', 'php_ini_set_user_basic_directives', 'type=vhost', 'vhost=' + name]
    r = answer(UAPI, '--output=json', '--user=' + user, *call, *directives).get('result') or {}
    if r.get('status'):
        return
    e = ' '.join(str(x) for x in r.get('errors') or []) or 'cPanel refused the change.'
    if 'multiphp_ini_editor' in e:
        raise Problem('The feature list of this account does not include the MultiPHP INI Editor.')
    raise Problem(core.hide(e)[:250])


def want(v):
    """Checks the numbers of the form. An empty field stays as it is."""
    out = {}
    for k, (label, unit, low, high) in LIMITS.items():
        x = str(v.get(k) or '').strip()
        if not x:
            continue
        if not re.match(r'^\d{1,6}$', x) or not low <= int(x) <= high:
            raise Problem(
                '%s has to be a whole number from %d to %d%s.' % (label, low, high, ' ' + unit if unit else '')
            )
        out[k] = str(int(x)) + ('M' if unit == 'MB' else '')
    if not out:
        raise Problem('Fill in at least one limit.')
    return out


def fits(new, now):
    """PHP drops the whole form when it is larger than post_max_size, so an upload limit above it does nothing."""
    l = dict(now, **new)
    up, form = mega(l['upload_max_filesize']), mega(l['post_max_size'])
    return up is None or not form or up <= form


def one_each(list_, now):
    out = {}
    for d in sorted(list_):
        if d in now and not now[d]['off']:
            out.setdefault(now[d]['root'], d)
    return sorted(out.values())


def put_limits(list_, now, values, check=False):
    """Gives each site its values. Returns {site: reason} for those where it did not work."""

    def one(d):
        try:
            set_ini(d, now[d]['user'], values[d])
            if check and not holds(limits(d, now[d]), values[d]):
                raise Problem(
                    'Another setting of this site, for example its PHP-FPM settings, holds the earlier value.'
                )
        except Problem as e:
            return d, str(e)

    with ThreadPoolExecutor(3) as pool:
        return dict(x for x in pool.map(one, list_) if x)


def limits_to_change(new, list_, now):
    """{site: its present values} for the sites where something changes"""
    old = {}
    for d in one_each(list_, now):
        l = limits(d, now[d])
        o = {k: l[k] for k in new}
        if None in o.values():
            raise Problem('The present limits of %s could not be read, so nothing was changed.' % d)
        if not fits(new, l):
            raise Problem('For %s the largest upload would be above the largest form. Set both.' % d)
        if not holds(o, new):
            old[d] = o
    return old


def gives_less(new, old):
    """True if scripts get less memory or time than before. 0 and -1 mean without a limit."""
    for k in ('memory_limit', 'max_execution_time'):
        had = mega(old.get(k))
        if k in new and had is not None and (had <= 0 or mega(new[k]) < had):
            return True
    return False


def limits_failed(bad, stuck, fail, done):
    said = []
    if bad:
        said.append(
            '%s stopped working, so the earlier limits are back there. PHP reads them within five minutes.' % names(bad)
        )
    if stuck:
        said.append('The earlier limits could not be put back for %s: %s' % (names(stuck), list(stuck.values())[0]))
    if fail:
        said.append('Not changed: %s. %s' % (names(fail), list(fail.values())[0]))
    if said and done:
        said.append('The other %s changed.' % many(len(done), 'site'))
    return ' '.join(said)


def change_limits(new, list_):
    with alone():
        now = phps(True)
        old = limits_to_change(new, list_, now)
        if not old:
            return 'Nothing to change, these limits were already in use.'
        rows = site_rows(old)
        before = visits(rows)
        begin('limits', {'new': new, 'old': old})
        fail = put_limits(old, now, dict.fromkeys(old, new), check=True)
        ok = [s for s in rows if s['domain'] not in fail]
        bad = settle(ok, before, (2, 3, 5))[0] if ok else []
        # A site can fail with less memory only after PHP has read the file again
        rest = [s for s in ok if s['domain'] not in bad and gives_less(new, old[s['domain']])]
        if rest:
            bad += settle(rest, before, (INI_KEPT, 5))[0]
        half = [d for d in fail if not holds(limits(d, now[d]), old[d])]
        stuck = put_limits(bad + half, now, old)
        done = {d: o for d, o in old.items() if d not in fail and d not in bad}
        if done:
            title = 'PHP limits for %s: %s' % (many(len(done), 'site'), names(done))
            core.record('sites', title, 'limits', {'new': new, 'old': done})
        os.unlink(PEND)
        failed = limits_failed(bad, stuck, fail, done)
        if failed:
            raise Problem(failed)
        return 'The new limits are in use.' if rest else 'PHP reads the new limits within five minutes.'


def undo_limits(a, strict=True):
    with alone():
        now = phps(True)
        old = {d: o for d, o in a['old'].items() if d in now}
        if strict:
            if not old:
                raise Problem('These sites are no longer on this server.')
            have = {d: limits(d, now[d]) for d in old}
            back = [d for d in old if holds(have[d], old[d])]
            moved = [d for d in old if d not in back and not holds(have[d], a['new'])]
            if len(back) == len(old):
                moved = back
            if moved:
                raise Problem('The limits of %s were changed again since. Nothing was changed.' % names(moved))
        fail = put_limits(old, now, old)
        if fail:
            raise Problem('Not put back for %s: %s' % (names(fail), list(fail.values())[0]))
        return 'The earlier limits are back for %s.' % many(len(old), 'site')


FINDER = r'''
import os, re, sys, json, stat, signal

signal.alarm(55)
KINDS = (
    ('env', r'^\.env(\..+)?$'),
    ('old', r'^wp-config(\.php)?\.\w+$(?<!\.php)|(\.(bak|old|orig|save|swp|swo|bkp)|~)$'),
    ('sql', r'\.(sql|dump|sqlite3?)(\.(gz|zip|bz2|xz))?$'),
    ('log', r'^((php_)?error_log|debug\.log)$'),
    ('zip', r'\.(zip|tar|tgz|rar|7z|wpress|jpa|tar\.(gz|bz2|xz))$'),
    ('tool', r'^adminer[\w.-]*\.php$'),
)
INFO = r'(?i)^(php_?info|info|i|test|php|pi|phpversion|phptest)\d*\.php$'


def head(p, n):
    try:
        fd = os.open(p, os.O_RDONLY | os.O_NONBLOCK)
    except OSError:
        return ''
    with os.fdopen(fd, 'rb') as f:
        return f.read(n).decode('utf-8', 'replace') if stat.S_ISREG(os.fstat(f.fileno()).st_mode) else ''


def wordpress(root):
    m = re.search(
        r"\$wp_version\s*=\s*'([\d.]+[\w.-]*)'", head(os.path.join(root, 'wp-includes/version.php'), 20000)
    )
    if not m:
        return None
    here = head(os.path.join(root, 'wp-config.php'), 100000)
    t = here or head(os.path.join(os.path.dirname(root), 'wp-config.php'), 100000)
    t = re.sub(r'(?ms)/\*.*?\*/|^\s*(//|#).*?$', '', t)

    def defined(k, v):
        return bool(re.search(r"(?i)define\s*\(\s*['\"]%s['\"]\s*,\s*['\"]?(%s)\b" % (k, v), t))

    debug = defined('WP_DEBUG', 'true|1') and not defined('WP_DEBUG_DISPLAY', 'false|0')
    return {'v': m.group(1)[:20], 'debug': debug}


def look(root):
    out = []
    seen = 0

    def add(name, kind):
        try:
            s = os.stat(os.path.join(root, name))
        except OSError:
            return
        if stat.S_ISREG(s.st_mode) and s.st_size and len(name) < 200 and len(out) < 60:
            out.append([name, kind, s.st_size, int(s.st_mtime)])

    for e in os.scandir(root):
        seen += 1
        if seen > 20000:
            break
        kind = next((k for k, rx in KINDS if re.search(rx, e.name, re.I)), None)
        if kind == 'env' and re.search(r'(?i)example|sample|dist|template', e.name):
            kind = None
        if not kind and re.match(INFO, e.name) and 'phpinfo' in head(e.path, 4096).lower():
            kind = 'tool'
        if kind:
            add(e.name, kind)
    for n in ('.git/config', '.git/HEAD'):
        add(n, 'git')
    add('wp-content/debug.log', 'log')
    return {'files': out, 'wp': wordpress(root)}


all_ = {}
for root in sys.argv[1:]:
    try:
        all_[root] = look(root)
    except OSError:
        all_[root] = None
print('\n' + json.dumps(all_))
'''
WHAT = {
    'env': ('Settings with passwords', 'bad'),
    'git': ('Code history, may hold passwords', 'bad'),
    'sql': ('Database copy', 'bad'),
    'old': ('Old copy of a file, shows its code', 'bad'),
    'log': ('Error log', 'warn'),
    'tool': ('Admin or test page', 'warn'),
    'backup': ('Archive that looks like a backup', 'warn'),
    'zip': ('Archive. Fine if it is meant as a download', 'grey'),
}
BACKUP = (
    r'(?i)backup|bkup|bkp|public_html|htdocs|wwwroot|\bfull\b|\bsite\b|database|\bdb\b|cpmove|\.(wpress|jpa)$'
    r'|\d{4}[-_.]?\d\d[-_.]?\d\d'
)


def harm(item):
    """bad, warn or grey for one found file"""
    return WHAT[item[1]][1]


def rank(item):
    return ('bad', 'warn', 'grey').index(harm(item))


def given(r, c, path, size):
    """True if the web server gives out the file. c is its answer for a name that does not exist: some sites answer
    200 to everything."""
    if r['code'] != 200 or r['path'] != path or r.get('to') or r.get('loop'):
        return False
    if c['code'] != 200:
        return True
    if path.endswith('.php'):
        return False
    if r['length'] == size and c.get('length') != size:
        return True
    return r['type'] not in (c.get('type'), 'text/html')


def ask_files(s, files, tls):
    """Those of the files that a visitor would get"""
    out = []
    control = {}
    for name, sort, size, at in files[:40]:
        raw = name.encode('utf-8', 'surrogateescape')
        end = re.search(r'(\.[A-Za-z0-9]{1,8})?$', name).group(0)
        path = '/' + quote(raw)
        r = fetch(s['ip'], s['domain'], tls, path, 'HEAD', 8)
        if r['code'] == 200:
            if end not in control:
                nothing = '/wab%d%s' % (random.randrange(10**9), end)
                control[end] = fetch(s['ip'], s['domain'], tls, nothing, 'HEAD', 8)
            if given(r, control[end], path, size):
                if sort == 'zip' and re.search(BACKUP, name):
                    sort = 'backup'
                out.append([raw.decode('utf-8', 'replace'), sort, size, at])
        if not r['code'] and not r.get('why', '').startswith('The web server closed'):
            break
    return out


def newest():
    """The current WordPress version from wordpress.org. Nothing about this server is sent."""

    def make():
        said = json.loads(run('curl', '-fsS', '-m', '10', 'https://api.wordpress.org/core/version-check/1.7/'))
        found = [o.get('current') for o in said.get('offers') or []]
        found = [v for v in found if re.match(r'^\d+(\.\d+)+$', str(v))]
        if not found:
            raise Problem('No answer.')
        return max(found, key=lambda v: [int(x) for x in v.split('.')])

    return soft(lambda: core.cached('sites-wp', 86400, make), '')


def older(v, new):
    a, b = [[int(x) for x in re.findall(r'\d+', t.split('-')[0])] for t in (v, new)]
    n = max(len(a), len(b))
    return a + [0] * (n - len(a)) < b + [0] * (n - len(b))


def good_file(i):
    if not isinstance(i, list) or [type(x) for x in i] != [str, str, int, int]:
        return False
    name, sort, size, _at = i
    return len(name) < 200 and sort in WHAT and 0 <= size < 1 << 60


def good_wp(w):
    v = w.get('v') if isinstance(w, dict) else None
    if not isinstance(v, str) or not re.match(r'^\d+(\.\d+)*([.-][\w.-]*)?$', v):
        return None
    return {'v': v[:20], 'debug': bool(w.get('debug'))}


def tidy(v):
    """The answer of the finder comes from a process of the account, so only the expected form is kept."""
    if not isinstance(v, dict):
        return None
    files = v.get('files') if isinstance(v.get('files'), list) else []
    kept = [i[:3] + [min(max(i[3], 0), 1 << 32)] for i in files if good_file(i)]
    return {'files': kept[:60], 'wp': good_wp(v.get('wp'))}


def folders(only=None):
    """{(account, folder): site}. An alias or a subdomain stands for a folder only if no other site does."""
    by = {}
    for s in sorted(known(), key=lambda s: (s['kind'] == 'parked', s['kind'] == 'sub')):
        if not s['off'] and s['root'].startswith('/'):
            by.setdefault((s['user'], s['root']), s)
    return {k: s for k, s in by.items() if not only or s['domain'] in only}


def ask_finder(user, roots):
    try:
        said = core.as_user(user, PY, '-I', '-B', '-c', FINDER, *roots, limit=60)
        got = json.loads(said.strip().splitlines()[-1])
    except (Problem, ValueError, IndexError, RecursionError):
        return None
    return got if isinstance(got, dict) else None


def look_inside(by):
    """({(account, folder): tidy answer}, accounts that could not be read)"""
    users = {}
    for u, r in by:
        users.setdefault(u, []).append(r)
    seen = {}
    lost = set()

    def walk(u):
        parts = [users[u][i : i + 200] for i in range(0, len(users[u]), 200)]
        return u, [ask_finder(u, p) for p in parts]

    with ThreadPoolExecutor(4) as pool:
        for u, answers in pool.map(walk, sorted(users)):
            for got in answers:
                if got is None:
                    lost.add(u)
                else:
                    seen.update({(u, r): tidy(v) for r, v in got.items() if (u, r) in by})
    return seen, sorted(lost)


def scan(only=None):
    """Looks for private files in the main folder of each site as its account, then asks the web server for them
    (HEAD, so nothing is sent)."""
    with alone('sites-files'):
        by = folders(only)
        have = soft(certs, {})
        seen, lost = look_inside(by)
        todo = [(by[k], v['files']) for k, v in seen.items() if v and v['files']]
        with ThreadPoolExecutor(6) as pool:
            open_ = pool.map(lambda x: ask_files(x[0], x[1], x[0]['domain'] in have), todo)
            files = {s['domain']: f for (s, _files), f in zip(todo, open_) if f}
        wp = {by[k]['domain']: v['wp'] for k, v in seen.items() if v and v.get('wp')}
        at = int(time.time())
        unread = lost
        if only:
            old = read(FILES, {})
            mine = {s['domain'] for s in by.values()}
            files = dict({d: f for d, f in old.get('files', {}).items() if d not in mine}, **files)
            wp = dict({d: w for d, w in old.get('wp', {}).items() if d not in mine}, **wp)
            at = old.get('at', 0)
            unread = old.get('lost', [])
        save(FILES, {'at': at, 'files': files, 'wp': wp, 'new': newest() if wp else '', 'lost': unread})
    n = sum(bool(files.get(s['domain'])) for s in by.values())
    said = '%s looked at. ' % many(len(by), 'folder')
    said += '%s with open files.' % many(n, 'site') if n else 'No open private file was found.'
    return said + (' Not readable: %s.' % names(lost) if lost else '')


HIDE = (
    r'(?i)^(\.env(\..*)?|.*\.(sql|dump|sqlite3?)(\.(gz|zip|bz2|xz))?|.*\.(bak|old|orig|save|swp|swo|bkp)|.*~'
    r'|wp-config(\.php)?\.(?!php$)\w+|(php_)?error_log|debug\.log)$'
)
PACKED = r'(?i)\.(zip|tar|tgz|rar|7z|wpress|jpa|tar\.(gz|bz2|xz))$'


def rules():
    m = re.search(r'(?m)^# weareboss: (\{.*\})$', text(RULES))
    try:
        r = json.loads(m.group(1)) if m else {}
    except ValueError:
        r = {}
    return {'all': bool(r.get('all')), 'zip': bool(r.get('zip')), 'roots': sorted(r.get('roots') or [])}


def closed(rx):
    """An address below /.well-known is always let through, certificate checks need it. AuthMerging keeps a password
    that a site asks for."""
    return (
        '<FilesMatch "%s">\n'
        '    AuthMerging And\n'
        '    Require expr "%%{REQUEST_URI} =~ m#^/\\.well-known/#"\n'
        '</FilesMatch>\n' % rx
    )


def rule_text(r):
    if not r['all'] and not r['roots']:
        return None
    both = closed(HIDE) + (closed(PACKED) if r['zip'] else '')
    git = '<DirectoryMatch "%s\\.(git|svn|hg)(/|$)">\n    Require all denied\n</DirectoryMatch>\n'
    out = (
        '# Written by WeAreBoss (WHM > Plugins > WeAreBoss > Sites > Safety check). Edits here are lost.\n'
        '# To stop it by hand, delete this file and restart Apache.\n'
        '# weareboss: %s\n'
        % json.dumps(r, sort_keys=True)
    )
    if r['all']:
        return out + both + git % '/'
    for p in r['roots']:
        if not re.match(r'^/[A-Za-z0-9._/@+-]+$', p):
            raise Problem(
                'The folder of this site has an unusual name, so it cannot be closed alone. Close the files on all'
                ' sites.'
            )
        out += '<Directory "%s">\n%s</Directory>\n' % (p, both)
        out += git % ('^%s/(.*/)?' % re.escape(p))
    return out


def place(t):
    if t is None:
        if os.path.exists(RULES):
            os.unlink(RULES)
    else:
        put(RULES, t, 0o644)


def sample(roots):
    """Sites that show if Apache still does its work: up to ten that are open, and those in the folders named."""
    last = read(CHECK, {}).get('sites', {})
    had = read(FILES, {}).get('files', {})
    pick = {}
    for s in sorted(known(), key=lambda s: (s['domain'] not in had, s['kind'] != 'main')):
        named = s['root'] in roots
        is_open = last.get(s['domain'], {}).get('k', 'open') == 'open'
        if not s['off'] and (is_open and len(pick) < 10 or named and len(pick) < 20):
            pick.setdefault(s['root'] if named else s['user'], s)
    return list(pick.values())


def set_rules(new):
    """Writes the rule, reloads Apache and puts the earlier rule back if Apache or a site does not like it."""
    old = text(RULES) or None
    t = rule_text(new)
    if t == old:
        return
    rows = sample(new['roots'])
    before = visits(rows) if rows else {}
    place(t)
    try:
        tasks.reload_apache()
        bad = settle(rows, before, (2, 3, 4))[0] if rows else []
        if bad:
            raise Problem('%s stopped working.' % names(bad))
    except Exception as e:
        place(old)
        tasks.reload_apache()
        why = e if isinstance(e, Problem) else 'Unexpected problem (%s).' % type(e).__name__
        raise Problem('The rule was taken back. %s' % why)


def lets_through(old, new):
    """True if the new rule leaves something open that the old one closed."""
    if old['all'] and not new['all'] or old['zip'] and not new['zip']:
        return True
    return not new['all'] and bool(set(old['roots']) - set(new['roots']))


def look_after(old, new):
    """Looks at the open files again after the rule was changed. Returns what to say about it."""
    d = read(FILES, {})
    had = d.get('files', {})
    everywhere = lets_through(old, new) or had and not d.get('at')
    if not everywhere and not had:
        return ''
    try:
        said = scan() if everywhere else scan(sorted(had))
    except Problem:
        stale()
        return 'Press Look now to see the result.'
    if everywhere:
        return said
    n = sum(map(len, had.values()))
    left = sum(map(len, read(FILES, {}).get('files', {}).values()))
    said += ' %d of %s closed now.' % (max(0, n - left), many(n, 'open file'))
    return said + (' For the others see the list.' if left else '')


def change_rules(new, title):
    with alone():
        old = rules()
        begin('rules', {'new': new, 'old': old})
        try:
            set_rules(new)
        except Problem:
            if rules() == old:
                os.unlink(PEND)
            raise
        core.record('sites', title, 'rules', {'new': new, 'old': old})
        os.unlink(PEND)
    return look_after(old, new)


def stale():
    with lock('sites-files'):
        d = read(FILES, {})
        d['at'] = 0
        save(FILES, d)


def undo_rules(a, strict=True):
    with alone():
        if strict and rules() != a['new']:
            raise Problem('The rule was changed again since. Nothing was changed.')
        set_rules(a['old'])
        stale()
        if not strict:
            tasks.reload_apache()
    return 'The earlier rule is back.'


BACK = {'php': undo_php, 'limits': undo_limits, 'rules': undo_rules}


def put_back():
    p = read(PEND, None)
    if not p:
        return 'Nothing was left over.'
    said = BACK[p['do']](p['args'], strict=False)
    os.unlink(PEND)
    core.record('sites', 'Put back a change that was cut off')
    return said


def leave():
    with alone():
        if not os.path.exists(PEND):
            raise Problem('Nothing was left over.')
        os.unlink(PEND)
        core.record('sites', 'Left a change that was cut off as it is')


EVERY = [('0', 'Never'), ('1', 'Every hour'), ('6', 'Every 6 hours'), ('24', 'Every day')]


def every():
    m = re.search(r'(?m)^\d+ (\S+) \* \* \* root ', text(CRON))
    if not m:
        return '0'
    return {'*': '1', '*/6': '6'}.get(m.group(1), '24')


def schedule(v):
    if v == '0':
        if os.path.exists(CRON):
            os.unlink(CRON)
        return
    hours = {'1': '*', '6': '*/6', '24': '5'}[v]
    line = '%d %s * * * root [ -x %s ] && %s cron >/dev/null 2>&1\n' % (random.randrange(5, 55), hours, ME, ME)
    put(CRON, '# Written by WeAreBoss. Change it in WHM > Plugins > WeAreBoss > Sites\n' + line, 0o644)


def undo_schedule(a):
    if every() != a['new']:
        raise Problem('The schedule was changed again since. Nothing was changed.')
    schedule(a['old'])
    return 'The earlier schedule is back.'


def cron():
    try:
        look()
        if read(FILES, {}).get('at', 0) < time.time() - 20 * 3600:
            scan()
    except Exception as e:
        why = core.hide(e if isinstance(e, Problem) else repr(e))
        log('Sites: the scheduled check did not finish. %s' % why[:500])


def off():
    schedule('0')
    print('{}')


def used(s, c):
    return not s['domain'].startswith(SERVICE) and c.get(s['domain'], {}).get('dns') != 'no'


def due(s, c, have):
    return not s['off'] and used(s, c) and s['domain'] in have and have[s['domain']][0] < time.time() + SOON


def check_issue(at):
    """The schedule is on, but nothing was checked for two days."""
    if every() == '0' or max(at, os.path.getmtime(CRON)) >= time.time() - 2 * 86400:
        return None
    if at:
        why = (
            'The last full check is from %s, so a broken site would not be noticed. Press Check now to see why.'
            % core.when(at)
        )
    else:
        why = 'No check has finished yet. Press Check now to see why.'
    return core.issue('check', 'warn', 'The scheduled check of the sites does not run', why, 'sites')


def down_issue(live, c):
    recent = time.time() - RECENT
    down = {k: [] for k in BROKEN}
    for s in live:
        r = c.get(s['domain'], {})
        if used(s, c) and r.get('k') in BROKEN and r['at'] > recent:
            down[r['k']].append(s['domain'])
    n = sum(map(len, down.values()))
    if not n:
        return None
    said = []
    if down['error']:
        said.append('Error from the site: %s.' % names(down['error']))
    if down['none']:
        said.append('No answer: %s.' % names(down['none']))
    title = '%s not open' % many(n, 'site does', 'sites do')
    return core.issue('down', 'bad', title, ' '.join(said), 'sites', tab='all', show='problem')


def ssl_issue(live, c, have):
    late = [s['domain'] for s in live if due(s, c, have)]
    if not late:
        return None
    gone = [d for d in late if have[d][0] < time.time()]
    ending = [d for d in late if d not in gone]
    said = []
    if gone:
        said.append('Expired: %s.' % names(gone))
    if ending:
        said.append('Ends within 14 days: %s.' % names(ending))
    said.append('Visitors see a warning when a certificate has expired.')
    if gone and ending:
        what = 'expired or about to expire'
    else:
        what = 'expired' if gone else 'about to expire'
    title = '%s %s' % (many(len(late), 'certificate'), what)
    return core.issue('ssl', 'bad' if gone else 'warn', title, ' '.join(said), 'sites', tab='ssl', show='problem')


def files_issue(live):
    f = read(FILES, {})
    if f.get('at', 0) <= time.time() - 8 * 86400:
        return None
    here = {s['domain'] for s in live}
    open_ = {d: [i for i in l if i[1] != 'zip'] for d, l in f.get('files', {}).items() if d in here}
    open_ = {d: l for d, l in open_.items() if l}
    if not open_:
        return None
    bad = any(harm(i) == 'bad' for l in open_.values() for i in l)
    title = 'Private files are open to everyone on %s' % many(len(open_), 'site')
    said = 'For example %s.' % names(sorted(open_))
    return core.issue('files', 'bad' if bad else 'warn', title, said, 'sites', tab='safety')


def issues():
    live = [s for s in known() if not s['off']]
    chk = read(CHECK, {})
    c = chk.get('sites', {})
    found = (
        check_issue(chk.get('at', 0)) if live else None,
        down_issue(live, c),
        ssl_issue(live, c, soft(certs, {})),
        files_issue(live),
    )
    return [i for i in found if i]


TABS = ('all', 'ssl', 'php', 'safety')
KIND = {'main': 'Main site', 'sub': 'Subdomain', 'addon': 'Addon domain', 'parked': 'Alias'}


def H(*parts):
    return ui.Html(' '.join(parts))


def site_link(d):
    return ui.page_link('sites', d, site=d)


def state(s, c):
    r = c.get(s['domain'])
    if s['off']:
        return 'grey', 'Suspended', 'The account is suspended.'
    if not r:
        return 'grey', 'Not checked', 'No check yet.'
    t = '%.2f seconds' % (r.get('ms', 0) / 1000)
    return {
        'open': ('good', 'Opens', 'Answers in %s.' % t),
        'none': ('bad', 'No answer', r.get('why') or 'No answer.'),
        'error': ('bad', 'Error %s' % r['code'], 'The site answers with an error of its own or of PHP.'),
        'closed': (
            'grey',
            'Closed (%s)' % r['code'],
            'It asks for a sign-in or refuses visitors. Fine if that is intended.',
        ),
        'empty': ('grey', 'No front page', 'The site works, but has nothing at its first address.'),
        'other': ('grey', 'Answer %s' % r['code'], 'The site refuses this kind of visit.'),
        'away': ('grey', 'Leads elsewhere', 'Visitors go to %s.' % core.hide(r.get('to', ''))),
        'loop': (
            'warn',
            'Goes in a circle',
            'It sends visitors back to the same address. Open the site yourself to see if it works.',
        ),
    }[r['k']]


def trouble(s, c, have, files):
    if s['off']:
        return False
    if c.get(s['domain'], {}).get('k') in BROKEN + ('loop',):
        return True
    if used(s, c) and cert(s['domain'], have)[0] != 'ok':
        return True
    return any(i[1] != 'zip' for i in files.get(s['domain'], []))


def cert_pill(s, c, have):
    _state, _days, word, colour = cert(s['domain'], have)
    return ui.pill('grey' if s['off'] or not used(s, c) else colour, word)


def day(t):
    return core.when(t).split(',')[0]


def used_disk(u, d):
    if u not in d:
        return 'Not known'
    a, b = d[u]
    return core.size(a * 1048576) + (' of ' + core.size(b * 1048576) if b else '')


def finder(tab, f, shows, extra=''):
    users = [('', 'All accounts')] + [(u, u) for u in sorted(core.accounts())]
    return ui.form(
        'sites',
        ui.acts(
            ui.field('q', 'Search', f.get('q', ''), 'search', placeholder='Site or account', autocomplete='off'),
            ui.choose('show', 'Show', shows, f.get('show', '')),
            ui.choose('user', 'Account', users, f.get('user', '')),
            extra,
            ui.button('find', 'Search'),
        ),
        tab=tab,
    )


def chosen(all_, f):
    q = f.get('q', '').strip().lower()
    u = f.get('user', '')
    return [s for s in all_ if (not u or s['user'] == u) and (not q or q in s['domain'] or q in s['user'])]


def cut(n):
    if n <= ROWS:
        return ''
    return ui.hint('Showing the first %d of %d. Search or choose an account to see the others.' % (ROWS, n))


def button_form(tab, do, label, main=False, ask='', off=False, plain=False, **hidden):
    return ui.form('sites', ui.button(do, label, main=main, ask=ask, off=off, plain=plain), tab=tab, **hidden)


def all_stats(all_, chk, have, slow):
    c = chk.get('sites', {})
    live = [s for s in all_ if not s['off']]
    seen = [s for s in live if s['domain'] in c]
    down = [s for s in seen if c[s['domain']]['k'] in BROKEN]
    late = [s for s in live if due(s, c, have)]
    return ui.three(
        ui.stat('Sites', len(all_), 'in %s' % many(len({s['user'] for s in all_}), 'account')),
        ui.stat(
            'Not open',
            len(down) if seen else 'Not checked',
            'Checked ' + ago(chk['at']) if chk.get('at') else 'Press Check now',
            'bad' if down else '',
        ),
        ui.stat(
            'Slow, over 2 seconds',
            len(slow) if seen else 'Not checked',
            'First answer of the front page',
            'warn' if slow else '',
        ),
        ui.stat(
            'Certificates',
            len(late) if have else 'Not readable',
            'expired or ending within 14 days',
            'warn' if late else '',
        ),
    )


def all_row(s, c, have, disk):
    colour, word, why = state(s, c)
    r = c.get(s['domain'], {})
    if colour in ('bad', 'warn'):
        more = ui.now(why)
    elif r.get('dns') == 'no' and not s['off']:
        more = ui.now('Not in DNS, visitors cannot find it')
    else:
        more = ''
    return [
        H(site_link(s['domain']), more),
        H(ui.pill(colour, word)),
        '%.2f s' % (r['ms'] / 1000) if r.get('ms') and r['k'] == 'open' else '',
        php_name(s['php']),
        s['user'],
        KIND.get(s['kind'], s['kind']),
        used_disk(s['user'], disk),
        H(cert_pill(s, c, have)),
    ]


def check_card(busy):
    return ui.card(
        'Check all sites',
        ui.hint(
            'Asks this server once for the front page of every site, a few at a time. DNS and Cloudflare play no part'
            ' in this. Each site sees one visit in its log.'
        )
        + ui.acts(button_form('all', 'check', 'Check now', main=True, off=busy))
        + ui.form('sites', ui.acts(ui.choose('every', 'Check by itself', EVERY, every()), ui.button('every', 'Save')))
        + ui.hint(
            'The scheduled check also looks for open private files once a day. A site that fails then shows up on the'
            ' Dashboard and in the alerts.'
        ),
    )


def tab_all(f, busy):
    all_ = known()
    chk = read(CHECK, {})
    c = chk.get('sites', {})
    have = soft(certs, {})
    disk = soft(disks, {})
    files = read(FILES, {}).get('files', {})
    slow = set()
    for s in all_:
        r = c.get(s['domain'], {})
        if not s['off'] and r.get('k') == 'open' and r['ms'] >= 2000:
            slow.add(s['domain'])
    rows = chosen(all_, f)
    show = f.get('show')
    if show == 'problem':
        rows = [s for s in rows if trouble(s, c, have, files)]
    elif show == 'slow':
        rows = [s for s in rows if s['domain'] in slow]
    elif show == 'off':
        rows = [s for s in rows if s['off']]
    first = {'bad': 0, 'warn': 1}
    rows.sort(key=lambda s: (first.get(state(s, c)[0], 2), s['domain']))
    shows = [('', 'All sites'), ('problem', 'Problems only'), ('slow', 'Slow ones'), ('off', 'Suspended')]
    table = ui.table(
        ['Site', 'State', 'Answer', 'PHP', 'Account', 'Kind', 'Account disk', 'Certificate'],
        [all_row(s, c, have, disk) for s in rows[:ROWS]],
        empty='No site matches this choice.',
    )
    return (
        all_stats(all_, chk, have, slow)
        + check_card(busy)
        + ui.card('Sites', finder('all', f, shows) + cut(len(rows)) + table)
    )


def site_card(s, c, busy):
    d = s['domain']
    r = c.get(d, {})
    colour, word, why = state(s, c)
    kind_ = KIND.get(s['kind'], s['kind'])
    if s['kind'] != 'main':
        kind_ += ' of ' + s['main']
    return ui.card(
        d,
        ui.facts([
            ('State', why),
            ('Last check', ago(r['at']) if r.get('at') else 'Never'),
            ('In DNS', {'yes': 'Yes', 'no': 'No. Visitors cannot find this name.'}.get(r.get('dns'), 'Not known')),
            ('Account', s['user']),
            ('Kind', kind_),
            ('Folder', s['root']),
            ('Account disk', used_disk(s['user'], soft(disks, {}))),
        ])
        + ui.acts(
            ui.form('sites', ui.button('check', 'Check now', main=True, off=busy or s['off']), site=d),
            ui.link('https://%s/' % d, 'Open the site'),
            ui.page_link('debug', 'Find the cause', tab='site', domain=d),
        ),
        ui.pill(colour, word),
    )


def site_ssl_card(s, chk, busy):
    d = s['domain']
    www = 'www.' + d
    have = soft(certs, {})
    said = soft(lambda: autossl_said(s['user']), None) or (chk.get('ssl') or {}).get(s['user']) or {'p': {}, 'out': []}
    if www not in have:
        covered = 'No www name here'
    else:
        covered = 'Covered' if www_fine(d, have) else 'Not covered'
    rows = [
        ('Made by', have[d][1] if d in have else 'None'),
        ('Ends', core.when(have[d][0]) if d in have else ''),
        ('With www', covered),
    ]
    rows += [('AutoSSL, ' + n, plain(said['p'][n][1])) for n in (d, www) if n in said['p']]
    left_out = [n for n in said['out'] if n in (d, www)]
    if left_out:
        rows.append(('Left out', names(left_out)))
    _state, _days, word, colour = cert(d, have)
    return ui.card(
        'Certificate',
        ui.facts(rows)
        + ui.acts(ask_ssl(s['user'], busy or s['off'], site=d), ui.page_link('sites', 'All certificates', tab='ssl')),
        ui.pill(colour, word),
    )


def php_facts(p, l):
    if p['fpm']:
        runs = 'PHP-FPM, up to %s at once' % many(p['kids'], 'process', 'processes')
    else:
        runs = 'Another PHP handler'
    rows = [
        ('Version', 'Set for this site' if p['own'] else 'Follows the main setting of the account or server'),
        ('Runs with', runs),
    ]
    for k, (label, _unit, _low, _high) in LIMITS.items():
        value = l.get(k) or 'Not known'
        if k == 'max_execution_time' and l.get(k):
            value += ' seconds'
        rows.append((label, value))
    return ui.facts(rows)


def site_php_card(s):
    d = s['domain']
    all_ = soft(phps, {})
    p = php_of(s, all_)
    if p:
        body = php_facts(p, limits(d if d in all_ else s['main'], p))
    else:
        body = ui.hint('The PHP settings could not be read.')
    ver = p['v'] if p else s['php']
    old = ended(ver)
    return ui.card(
        'PHP',
        body
        + ui.acts(
            ui.page_link('sites', 'Change version or limits', tab='php', q=d),
            ui.whm('scripts7/multiphp-manager', 'MultiPHP Manager in WHM'),
        ),
        ui.pill('warn' if old else 'grey', php_name(ver) + (', no more fixes' if old else '')),
    )


def site_files_card(d):
    f = read(FILES, {})
    mine = f.get('files', {}).get(d, [])
    wp = f.get('wp', {}).get(d)
    if mine:
        body = ui.table(['File', 'What it is'], [[core.hide(i[0]), WHAT[i[1]][0]] for i in mine])
    else:
        body = ui.hint('No open private file was found.' if f.get('at') else 'Private files were not looked for yet.')
    if wp:
        version = wp['v']
        if f.get('new') and older(wp['v'], f['new']):
            version += ', update to %s is waiting' % f['new']
        body += ui.facts([
            ('WordPress', version),
            ('Errors shown', 'Yes, visitors can see them' if wp['debug'] else 'No'),
        ])
    return ui.card(
        'Safety',
        body + ui.acts(ui.page_link('sites', 'Open private files', tab='safety')),
        ui.pill('bad', many(len(mine), 'open file')) if mine else '',
    )


def tab_site(d, busy):
    s = next((x for x in known() if x['domain'] == d), None)
    if not s:
        raise Problem('This site is not on this server.')
    chk = read(CHECK, {})
    return (
        ui.acts(ui.page_link('sites', 'Back to all sites', tab='all'))
        + ui.two(site_card(s, chk.get('sites', {}), busy), site_ssl_card(s, chk, busy))
        + ui.two(site_php_card(s), site_files_card(d))
    )


def ask_ssl(user, off=False, label='Run AutoSSL', **hidden):
    return button_form(
        'ssl',
        'autossl',
        label,
        off=off,
        ask=(
            'Run AutoSSL for the account %s? It checks every name of the account and asks for new certificates where'
            ' they are missing or about to end. Valid ones stay.'
        )
        % user,
        user=user,
        **hidden,
    )


def ssl_row(s, c, have, auto, button):
    d = s['domain']
    www = 'www.' + d
    fine = cert(d, have)[0] == 'ok'
    hit = None
    if www not in have:
        covered = 'No www'
    elif www_fine(d, have):
        covered = 'Covered'
    else:
        covered = 'Not covered'
        hit = auto['p'].get(www)
    if not fine:
        hit = auto['p'].get(d)
    elif hit and 'does not resolve' in hit[1]:
        covered = 'Not in DNS'
        hit = None
    if hit:
        said = ui.now(('For www: ' if fine else '') + plain(hit[1]))
    elif d in auto['out'] or www in auto['out']:
        said = ui.esc('Left out of AutoSSL')
    else:
        said = ''
    maker = ''
    if d in have:
        maker = 'This server' if cert(d, have)[0] == 'self' else have[d][1]
    return [
        H(site_link(d)),
        H(cert_pill(s, c, have)),
        day(have[d][0]) if d in have else '',
        maker,
        covered,
        H(said),
        s['user'],
        H(button),
    ]


def tab_ssl(f, busy):
    if f.get('log'):
        return renewal.log_card(f['log'])
    chk = read(CHECK, {})
    c = chk.get('sites', {})
    auto = chk.get('ssl') or {}
    have = soft(certs, None)
    if have is None:
        return ui.card('Certificates', ui.hint('WHM did not give the list of certificates. Try again in a moment.'))

    def bad(s):
        return not s['off'] and used(s, c) and cert(s['domain'], have)[0] != 'ok'

    def order(s):
        end = have.get(s['domain'], [0])[0] if bad(s) else 0
        return not bad(s), end, s['domain']

    all_ = chosen(known(), f)
    if f.get('show') == 'problem':
        all_ = [s for s in all_ if bad(s)]
    if f.get('show') == 'www':
        all_ = [s for s in all_ if not www_fine(s['domain'], have)]
    all_.sort(key=order)
    rows = []
    for s in all_[:ROWS]:
        said = auto.get(s['user']) or {'p': {}, 'out': []}
        rows.append(ssl_row(s, c, have, said, ask_ssl(s['user'], busy) if bad(s) else ''))
    note = ''
    if not chk.get('at'):
        note = ui.hint('The reasons from AutoSSL appear after the first check on the All sites tab.')
    table = ui.table(
        ['Site', 'State', 'Ends', 'Made by', 'With www', 'AutoSSL', 'Account', ''],
        rows,
        empty='No site matches this choice.',
    )
    find = finder('ssl', f, [('', 'All sites'), ('problem', 'Problems only'), ('www', 'www not covered')])
    users = sorted({s['user'] for s in known() if not s['off']})
    return renewal.card(users, f.get('user', ''), busy) + ui.card('Certificates', find + note + cut(len(all_)) + table)


def php_list(f):
    """(phps(), the sites that match the search)"""
    now = phps()
    v = f.get('ver', '')
    q = f.get('q', '').strip().lower()
    u = f.get('user', '')
    out = []
    for d, p in sorted(now.items()):
        if p['off'] or (v and p['v'] != v):
            continue
        if (not u or p['user'] == u) and (q in d or q in p['user']):
            out.append(d)
    return now, out


def fixes(v):
    if ended(v):
        return H(ui.pill('warn', 'Ended ' + month(ENDS[v[6:]])))
    return 'Until ' + month(ENDS[v[6:]]) if v[6:] in ENDS else 'Not known'


def versions_card(every_, count):
    old = sum(n for v, n in count.items() if ended(v))
    said = '%s on a PHP version without security fixes. ' % many(old, 'site runs', 'sites run') if old else ''
    return ui.card(
        'Versions on this server',
        ui.table(
            ['Version', 'Sites', 'Security fixes'],
            [[php_name(v), count.get(v, 0) or 'Not used', fixes(v)] for v in every_],
        )
        + ui.hint(
            said
            + 'A newer version is safer and often faster, but an old app may only work with the older one. Change one'
            ' site first and look at it.'
        )
        + ui.acts(
            ui.page_link('programs', 'Install another version'),
            ui.whm('scripts7/multiphp-manager', 'MultiPHP Manager in WHM'),
        ),
    )


def php_item(d, p):
    fpm = 'PHP-FPM.' if p['fpm'] else 'Without PHP-FPM.'
    follows = '' if p['own'] else ' Follows the main setting.'
    return {
        'name': d,
        'badge': ui.pill('warn' if ended(p['v']) else 'grey', php_name(p['v'])),
        'text': 'Account %s. %s%s' % (p['user'], fpm, follows),
        'now': said_limits(limits(d, p)),
        'pick': 's:' + d,
    }


def version_form(have, busy):
    options = [(v, php_name(v) + (', no more fixes' if ended(v) else '')) for v in sorted(have, reverse=True)]
    return ui.card(
        'PHP version',
        ui.acts(
            ui.choose('to', 'New version', options),
            ui.button('php', 'Look at the change', main=True, off=busy),
        )
        + ui.hint(
            'The next page lists the sites and asks once more. A site that worked before and fails after gets its'
            ' earlier version back.'
        ),
    )


def limits_form(busy):
    fields = [
        ui.field(k, label + (', ' + unit if unit else ''), '', 'number', min=low, max=high)
        for k, (label, unit, low, high) in LIMITS.items()
    ]
    return ui.card(
        'PHP limits',
        ui.acts(*fields)
        + ui.acts(ui.button('limits', 'Look at the change', off=busy))
        + ui.hint(
            'An empty field stays as it is. Cloudflare lets through at most 100 MB for one upload on its free plan.'
        ),
    )


def tab_php(f, busy):
    try:
        now, list_ = php_list(f)
    except Problem as e:
        return ui.card('PHP', ui.hint('The PHP settings could not be read. %s' % core.hide(e)))
    count = Counter(p['v'] for p in now.values())
    have = core.php_versions()
    every_ = sorted(set(have) | set(count), reverse=True)
    top = versions_card(every_, count)
    find = finder('php', dict(f, show=f.get('ver', '')), [('', 'All versions')] + [(v, php_name(v)) for v in every_])
    rows = [php_item(d, now[d]) for d in list_[:ROWS]]
    if not rows:
        return top + ui.card('Sites', find + ui.hint('No site matches this choice.'))
    which = ui.choose(
        'which',
        'For',
        [('picked', 'the sites ticked below'), ('all', 'all %s in this list' % many(len(list_), 'site'))],
    )
    change = ui.acts(which) + ui.two(version_form(have, busy), limits_form(busy))
    # The search stands outside, a form inside a form does not work
    return (
        top
        + ui.card('Find sites', find + cut(len(list_)))
        + ui.form(
            'sites',
            ui.group('Change PHP', change) + ui.group('Sites', ui.items(rows)),
            tab='php',
            q=f.get('q', ''),
            ver=f.get('ver', ''),
            user=f.get('user', ''),
        )
    )


def picked(f):
    now, list_ = php_list(f)
    if f.get('sites'):
        out = [d for d in f['sites'].split(',') if d in now and not now[d]['off']]
    elif f.get('which') == 'all':
        out = list_
    else:
        out = [d for d in sorted(now) if f.get('s:' + d) and not now[d]['off']]
    if not out:
        raise Problem('Tick at least one site.')
    return now, out


def neighbours(list_, now):
    """Sites that change too because they share a folder with one of the list."""
    return [d for d in with_folder(list_, now) if d not in list_ and not now[d]['off']]


def long_table(heads, rows):
    table = ui.table(heads, rows[:500], find='Search in this list')
    return table + (ui.hint('And %d more.' % (len(rows) - 500)) if len(rows) > 500 else '')


def review_php(f):
    now, list_ = picked(f)
    v = f.get('to', '')
    more = neighbours(list_, now)
    may_use(v, list_ + more, now)
    todo = [d for d in list_ + more if now[d]['v'] != v]
    if not todo:
        raise Problem('All of these sites already use %s.' % php_name(v))
    back = [d for d in todo if now[d]['v'][6:].isdigit() and int(now[d]['v'][6:]) > int(v[6:])]
    said = ''
    if ended(v):
        said += ui.note(
            'warn',
            '%s has had no security fixes since %s. Use it only for an app that needs it.'
            % (php_name(v), month(ENDS[v[6:]])),
        )
    if more:
        they = 'it changes' if len(more) == 1 else 'they change'
        said += ui.hint(
            '%s in the same folder as a chosen one, so %s with it: %s.'
            % (many(len(more), 'site is', 'sites are'), they, names(more, 5))
        )
    said += ui.hint(
        'An old app may need its older PHP version. Pages behind a sign-in are not tested, so look at each site'
        ' yourself after the change.'
        + (' %s to an older version.' % many(len(back), 'site goes', 'sites go') if back else '')
        + ' Apache reloads once for every %d sites. A site can pause for a few seconds.' % PACK
    )
    rows = [[d, php_name(now[d]['v']), php_name(v), now[d]['user']] for d in todo]
    go = ui.button(
        'php-go',
        'Change %s' % many(len(todo), 'site'),
        main=True,
        ask='Change the PHP version of %s to %s?' % (names(todo, 5), php_name(v)),
    )
    return ui.card(
        'Change %s to %s' % (many(len(todo), 'site'), php_name(v)),
        said
        + long_table(['Site', 'Now', 'New', 'Account'], rows)
        + ui.acts(
            ui.form('sites', go, tab='php', to=v, sites=','.join(list_)),
            ui.page_link('sites', 'Cancel', tab='php'),
        ),
    )


def limit_rows(each, now, new):
    """A line for each site where something changes: its name, then each limit as 'old to new'."""
    rows = []
    for d in each:
        l = limits(d, now[d])
        if not fits(new, l):
            raise Problem('For %s the largest upload would be above the largest form. Fill in both.' % d)
        if not holds(l, new):
            rows.append([d] + [v if same(l[k], v) else '%s to %s' % (l[k] or '?', v) for k, v in new.items()])
    return rows


def review_limits(f):
    now, list_ = picked(f)
    new = want(f)
    each = one_each(list_, now)
    rows = limit_rows(each, now, new)
    if not rows:
        raise Problem('These sites already have these limits.')
    said = ''
    if 'memory_limit' in new:
        most = max(now[d]['kids'] if now[d]['fpm'] else 0 for d in each) * mega(new['memory_limit'])
        ram = core.specs()['ram']
        if ram and most > ram:
            said += ui.note(
                'warn',
                'One of these sites may start so many PHP processes that they could together use %s of memory, more'
                ' than this server has. That happens only if all of them use the full limit at once.'
                % core.size(most * 1048576),
            )
    more = neighbours(each, now)
    if more:
        said += ui.hint('Sites in the same folder share their limits, so these change too: %s.' % names(more, 5))
    said += ui.hint(
        'They are saved in the site folder with cPanel\'s own MultiPHP INI Editor and count within five minutes. A'
        ' site that worked before and fails after gets its earlier limits back. With less memory or run time that'
        ' check takes about six minutes for every %d sites.' % PACK
    )
    go = ui.button(
        'limits-go',
        'Change %s' % many(len(rows), 'site'),
        main=True,
        ask='Change the PHP limits of %s?' % names([r[0] for r in rows], 5),
    )
    return ui.card(
        'New PHP limits for %s' % many(len(rows), 'site'),
        said
        + long_table(['Site'] + [LIMITS[k][0] for k in new], rows)
        + ui.acts(
            ui.form('sites', go, tab='php', sites=','.join(list_), **{k: f.get(k, '') for k in LIMITS}),
            ui.page_link('sites', 'Cancel', tab='php'),
        ),
    )


def close_button(d, busy):
    return button_form(
        'safety',
        'close-site',
        'Close for this site',
        site=d,
        off=busy,
        ask='Refuse settings files, code history, database copies, old file copies and logs on %s? Apache reloads once.'
        % d,
    )


def file_rows(s, found, r, busy):
    """The five worst files of a site, the first one with the button that closes them."""
    d = s['domain']
    found = sorted(found, key=rank)
    can = not r['all'] and s['root'] not in r['roots'] and any(i[1] not in ('zip', 'backup', 'tool') for i in found)
    rows = []
    for n, i in enumerate(found[:5]):
        name, sort, size, at = i
        name = core.hide(name)
        if n == 4 and len(found) > 5:
            name += ' and %s' % many(len(found) - 5, 'other file')
        rows.append([
            H(site_link(d)),
            name,
            core.size(size),
            day(at),
            H(ui.pill(harm(i), WHAT[sort][0])),
            H(close_button(d, busy) if can and not n else ''),
        ])
    return rows


def found_files(d, files, order, rows):
    """What the last look brought"""
    lost = d.get('lost') or []
    unread = ' These accounts could not be read: %s.' % names(lost) if lost else ''
    return (
        ui.hint('Last look %s.%s' % (ago(d['at']), unread))
        + cut(len(order))
        + ui.table(['Site', 'File', 'Size', 'Changed', 'State', ''], rows, empty='No open private file was found.')
    )


def open_card(d, by, r, busy):
    files = d.get('files', {})
    order = sorted((x for x in files if x in by), key=lambda x: (min(map(rank, files[x])), x))
    rows = []
    for x in order[:ROWS]:
        rows += file_rows(by[x], files[x], r, busy)
    body = ui.hint(
        'Looks in the main folder of each site for passwords, code history, database copies and logs, and asks the'
        ' web server if it would give them to a visitor. Nothing is downloaded, only the names are shown.'
    ) + ui.acts(button_form('safety', 'scan', 'Look now', main=not d.get('at'), off=busy))
    body += found_files(d, files, order, rows) if d.get('at') else ui.hint('Not looked at yet.')
    if rows:
        body += ui.hint(
            'Closing hides a file from visitors, but someone may have seen it before. Change the passwords in it,'
            ' and delete copies nobody needs.'
        )
    if any(i[1] == 'tool' for l in files.values() for i in l):
        body += ui.hint(
            'Admin and test pages are not closed here, because somebody may use them. Delete them in the File'
            ' Manager of the account if nobody does.'
        )
    badge = ''
    if order:
        bad = any(harm(i) == 'bad' for x in order for i in files[x])
        badge = ui.pill('bad' if bad else 'warn', many(len(order), 'site'))
    elif d.get('at'):
        badge = ui.pill('good', 'None found')
    return ui.card('Private files open to everyone', body, badge)


def closed_folders(roots, busy):
    rows = []
    for p in roots:
        ask = 'Take the rule for this folder back? Its private files are open to everyone again.'
        rows.append([p, H(button_form('safety', 'open-site', 'Take back', root=p, off=busy, ask=ask))])
    return ui.card('Closed for single sites', ui.table(['Folder', ''], rows))


def rule_card(r, busy):
    on = r['all']
    roots = r['roots']
    close = (
        'Apache then refuses .env, .git, database copies, old file copies and logs on all sites. Apache reloads once,'
        ' and a few sites are checked after it.'
    )
    leave = 'Turn the rule off? The private files are open to everyone again.'
    buttons = ''
    if on:
        buttons += ui.button('close-all', 'Save', ask=close, off=busy)
    elif roots:
        buttons += ui.button('close-off', 'Turn off for these sites too', plain=True, ask=leave, off=busy)
    card = ui.card(
        'Close them on all sites',
        ui.hint(
            'One rule for Apache, for sites of today and later: .env, .git, *.sql, *.bak, *.old, copies of'
            ' wp-config.php, error logs. Certificate checks in /.well-known are never touched. An app that answers'
            ' through its own program, such as Node.js, has to protect its files itself.'
        )
        + ui.check(
            'zip',
            'Also archives (zip, tar.gz, rar, 7z)',
            'Do not tick this if a site offers such files as downloads.',
            r['zip'],
        )
        + (ui.acts(buttons) if buttons else ''),
        ui.pill('grey', many(len(roots), 'site')) if roots and not on else '',
        side=ui.toggle('close-off' if on else 'close-all', 'Close them on all sites', on, leave if on else close, busy),
    )
    return ui.form('sites', card, tab='safety') + (closed_folders(roots, busy) if roots else '')


def wordpress_card(d, by):
    wp = {x: w for x, w in d.get('wp', {}).items() if x in by}
    new = d.get('new', '')
    late = {x for x, w in wp.items() if new and older(w['v'], new)}
    order = sorted(wp, key=lambda x: (not wp[x]['debug'], x not in late, x))
    rows = []
    for x in order[:ROWS]:
        if x in late:
            update = H(ui.pill('warn', new + ' is waiting'))
        else:
            update = H(ui.pill('good', 'Up to date')) if new else 'Not known'
        shown = H(ui.pill('warn', 'Yes, turn off WP_DEBUG')) if wp[x]['debug'] else 'No'
        rows.append([H(site_link(x)), wp[x]['v'], shown, update])
    link = ui.page_link('wordpress', 'Update them on the WordPress page', tab='updates')
    empty = 'No WordPress was found in the main folder of a site.' if d.get('at') else 'Shown after the first look.'
    return ui.card(
        'WordPress',
        ui.table(['Site', 'Version', 'Errors shown to visitors', 'State'], rows, empty=empty)
        + cut(len(order))
        + ui.hint('Only the main folder of each site is looked at. Plugins and themes are not checked here.')
        + ui.acts(link),
        ui.pill('warn', '%d to update' % len(late)) if late else '',
    )


def tab_safety(f, busy):
    d = read(FILES, {})
    r = rules()
    by = {s['domain']: s for s in known()}
    return open_card(d, by, r, busy) + rule_card(r, busy) + wordpress_card(d, by)


def packs(list_):
    return [list_[i : i + PACK] for i in range(0, len(list_), PACK)]


def tab_of(f):
    return f.get('tab') if f.get('tab') in TABS else 'all'


def address(**query):
    """The page with a query, empty values left out"""
    return 'sites' + ''.join('&%s=%s' % (k, ui.quote(v)) for k, v in query.items() if v)


def step(name, call, *args):
    return {'name': name, 'call': call, 'args': list(args)}


def new_rule(do, f):
    """(the rule after a button of the safety tab, its title)"""
    r = rules()
    if do == 'close-all':
        new = {'all': True, 'zip': bool(f.get('zip')), 'roots': []}
        said = 'Closed private files on all sites' + (', archives too' if new['zip'] else '')
    elif do == 'close-off':
        new = {'all': False, 'zip': False, 'roots': []}
        said = 'Turned off the rule for private files'
    elif do == 'close-site':
        d = f.get('site', '')
        root = next((s['root'] for s in known() if s['domain'] == d), None)
        if root is None:
            raise Problem('This site is not on this server.')
        new = dict(r, roots=sorted(set(r['roots']) | {root}))
        said = 'Closed private files on ' + d
    else:
        if f.get('root') not in r['roots']:
            raise Problem('This folder has no rule of its own.')
        new = dict(r, roots=[p for p in r['roots'] if p != f['root']])
        said = 'Took back the rule for ' + f['root']
    if new == r:
        raise Problem('This is already the case.')
    rule_text(new)
    return new, said


def set_every(new):
    old = every()
    if new not in dict(EVERY):
        raise Problem('Choose one of the times in the list.')
    if new != old:
        schedule(new)
        core.record('sites', 'Scheduled check: ' + dict(EVERY)[new].lower(), 'every', {'new': new, 'old': old})


def steps_for(do, f):
    """The steps of the job that a button starts"""
    if do == 'check':
        d = f.get('site')
        if not d:
            return [step('Check every site once', 'check')]
        if d not in {s['domain'] for s in known()}:
            raise Problem('This site is not on this server.')
        return [step('Check ' + d, 'check', [d])]
    if do == 'autossl-all':
        return [step('AutoSSL for all accounts', 'autossl')]
    if do == 'autossl':
        if f.get('user') not in core.accounts():
            raise Problem('Choose an account.')
        return [step('AutoSSL for the account ' + f['user'], 'autossl', f['user'])]
    if do == 'php-go':
        now, list_ = picked(f)
        v = f.get('to', '')
        may_use(v, list_, now)
        return [step('%s for %s' % (php_name(v), names(p, 5)), 'php', v, p) for p in packs(with_folder(list_, now))]
    if do == 'limits-go':
        now, list_ = picked(f)
        new = want(f)
        return [step('PHP limits for ' + names(p, 5), 'limits', new, p) for p in packs(one_each(list_, now))]
    if do == 'scan':
        return [step('Look for open private files', 'scan')]
    if do in ('close-all', 'close-off', 'close-site', 'open-site'):
        new, said = new_rule(do, f)
        return [step(said, 'rules', new, said)]
    if do == 'putback':
        return [step('Put back the change that was cut off', 'putback')]
    raise Problem('Unknown button.')


def act(do, f):
    tab = tab_of(f)
    if do == 'find':
        query = {'q': f.get('q', '').strip()[:80], 'user': f.get('user', '')}
        query['ver' if tab == 'php' else 'show'] = f.get('show', '')
        return {'go': address(tab=tab, **query)}
    if do == 'php':
        return {'html': review_php(f)}
    if do == 'limits':
        return {'html': review_limits(f)}
    if do == 'every':
        set_every(f.get('every', ''))
    elif do == 'leave':
        leave()
    elif do in ('auto-on', 'auto-off'):
        set_auto(f.get('key', ''), do == 'auto-on')
    elif do == 'provider':
        core.record('sites', 'AutoSSL turned on with ' + renewal.use(f.get('provider', '')))
    else:
        core.start('sites', steps_for(do, f))
    if f.get('site') and tab in ('all', 'ssl'):
        return {'go': address(site=f['site'])}
    return {'go': address(tab=tab)}


def cut_off_card(tab):
    return ui.card(
        'The last change did not finish',
        ui.hint(
            'It stopped in the middle, so some sites may have the new setting and some the earlier one. Bring all'
            ' of them back to the earlier one, then try again.'
        )
        + ui.acts(
            button_form(tab, 'putback', 'Put the earlier settings back', main=True),
            button_form(
                tab,
                'leave',
                'Leave it as it is',
                plain=True,
                ask='Leave the sites as they are now? The earlier settings are then forgotten.',
            ),
        ),
    )


def page(req):
    f = {k: str(v) for k, v in req['form'].items()}
    if req['do']:
        out = act(req['do'], f)
        if 'html' in out:
            out['tab'] = 'php'
        return out
    tab = tab_of(f)
    j = core.job('sites')
    busy = bool(j and j.get('running'))
    top = ui.progress(j)
    if not busy and os.path.exists(PEND) and (not j or time.time() - j['at'] > 10):
        top += cut_off_card(tab)
    if f.get('site') and tab in ('all', 'ssl'):
        return {'tab': 'all', 'html': top + tab_site(f['site'], busy)}
    show = {'all': tab_all, 'ssl': tab_ssl, 'php': tab_php, 'safety': tab_safety}[tab]
    return {'tab': tab, 'html': top + show(f, busy)}


JOBS = {
    'check': look,
    'autossl': autossl,
    'php': change_php,
    'limits': change_limits,
    'scan': scan,
    'rules': change_rules,
    'putback': put_back,
}
UNDO = {'php': undo_php, 'limits': undo_limits, 'rules': undo_rules, 'every': undo_schedule, 'auto': undo_auto}
if __name__ == '__main__':
    core.serve(page, issues=issues, jobs=JOBS, undo=UNDO, more={'cron': cron, 'off': off})
