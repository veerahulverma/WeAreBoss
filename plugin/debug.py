#!/usr/libexec/platform-python -B
"""WeAreBoss: the Problems and Services pages. It finds problems and explains them. It changes only two things, each after a question:
it restarts one of cPanel's services, and it turns the slow query log of the database on or off.
errors.py reads the logs and has the explanations."""

import core, ui, errors, guard
import os, re, ssl, glob, json, math, pwd, time, socket, struct, ipaddress, subprocess
from concurrent.futures import ThreadPoolExecutor
from core import Problem, run, many, size
from ui import Html

DIR = core.DIR
MYCNF = '/etc/my.cnf'
CPCONF = '/var/cpanel/cpanel.config'
BACKUPS = '/var/cpanel/backups/config'
PILL = {'bad': ('bad', 'Serious'), 'warn': ('warn', 'Warning'), 'grey': ('grey', 'Minor')}


def unescape(cell_text):
    return re.sub(r'\\(.)', lambda m: {'n': '\n', 't': '\t', '0': ' '}.get(m.group(1), m.group(1)), cell_text)


def sql(q, limit=10):
    """Rows of a query. The client can write a warning beside its answer, so the two are read apart."""
    try:
        p = subprocess.run(
            ['mysql', '-N', '-B', '--connect-timeout=4', '-e', q],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=limit,
        )
    except subprocess.TimeoutExpired:
        raise Problem('The database took too long.')
    except OSError:
        raise Problem('The program mysql was not found on this server.')
    if p.returncode:
        raise Problem('mysql: %s' % (errors.mask(p.stderr.decode('utf-8', 'replace').strip()[-300:]) or 'failed'))
    lines = p.stdout.decode('utf-8', 'replace').rstrip('\n').split('\n')
    return [[unescape(c) for c in l.split('\t')] for l in lines if l]


def whmapi(call, *args):
    """Like core.api(), but a warning that WHM writes beside its answer does no harm."""
    try:
        p = subprocess.run(
            ['/usr/local/cpanel/bin/whmapi1', '--output=json', call] + list(args),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            timeout=30,
        )
        d = json.loads(p.stdout.decode('utf-8', 'replace'))
    except (OSError, ValueError, subprocess.TimeoutExpired):
        raise Problem('WHM gave no answer.')
    if not d.get('metadata', {}).get('result'):
        raise Problem(d.get('metadata', {}).get('reason') or call)
    return d.get('data') or {}


def kept(name):
    return core.read('%s/cache-debug-%s.json' % (DIR, name), {}).get('value')


def keep(name, value):
    return core.cached('debug-' + name, 0, lambda: value, True)


def loose(cmd, limit, most=8 << 20):
    """(output, was it cut) of a command that may end with an error, such as du in a folder it may not fully read."""
    p = subprocess.Popen(
        ['timeout', '-k', '5', str(limit)] + list(cmd),
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
    )
    b = p.stdout.read(most)
    more = p.stdout.read(1)
    p.stdout.close()
    code = p.wait()
    return b.decode('utf-8', 'replace'), bool(more) or code in (124, 137)


def start(tab, name, call, *args):
    core.start('debug', [{'name': name, 'call': call, 'args': list(args), 'tab': tab}])


def cell(*parts):
    return Html('<div>%s</div>' % ''.join(parts))  # on a phone each part of a table cell would become its own column


def account(form):
    u = form.get('user', '')
    if u not in core.accounts():
        raise Problem('Choose an account of this server.')
    return u


def found(fresh=False):
    """The last reading of the logs. A deep one from the background counts for longer."""
    c = core.read(DIR + '/cache-debug-errors.json', {})
    last = c.get('value')
    if last and not fresh and time.time() - c['at'] < (1800 if last['deep'] else 300):
        return last
    held = core.lock('debug-errors', wait=False)
    if not held and last:
        return last
    try:
        return core.cached('debug-errors', 0, errors.scan, True)
    finally:
        if held:
            held.close()


def job_errors():
    r = core.cached('debug-errors', 0, lambda: errors.scan(True, None, 240), True)
    return '%s read, %s found.' % (
        many(r['read'], 'file'),
        many(len(r['groups']) + r['more'], 'kind of error', 'kinds of errors'),
    )


def job_clear():
    held = core.lock('debug-errors')
    try:
        done, failed, folder = errors.clear()
        core.cached('debug-errors', 0, errors.scan, True)
    finally:
        held.close()
    core.record('debug', 'Cleared the errors in %s' % many(done, 'log file'))
    left = ' %s could not be emptied.' % many(failed, 'file') if failed else ''
    return '%s emptied.%s Copies are in %s.' % (many(done, 'log file'), left, folder)


PERIOD = [('1', 'Last hour'), ('24', 'Last 24 hours'), ('168', 'Last 7 days')]


def short(g, n=150):
    t = re.sub(r'^PHP |^AH\d+: ', '', g['text'])
    return t if len(t) <= n else t[: n - 1] + '\u2026'


def told(g):
    """(title, meaning, what to do) of an error."""
    k = errors.KNOW.get(g['known'])
    return k[4:7] if k else (short(g, 110), '', '')


def wanted(g, src, site, level, search):
    """Does an error fit the choices above the list? Serious errors stay visible at every level."""
    if src and g['src'] != src or site and site not in (g['site'], g['user']):
        return False
    if level and g['level'] != 'bad' and not (level == 'warn' and g['level'] == 'warn'):
        return False
    return search in ' '.join([g['text'], g['site'], g['user'], told(g)[0]]).lower()


def error_details(g):
    _title, why, do = told(g)
    if why:
        pairs = [('What it means', why), ('What to do', do)]
    else:
        pairs = [('What it means', 'This page has no explanation for this message.')]
    pairs += [
        ('Times', '%d in the last hour, %d in 24 hours, %d in 7 days' % tuple(g['n'])),
        ('First and last', '%s, %s' % (core.when(g['first']), core.when(g['last']))),
        ('File', g['file']),
    ]
    if g['rough']:
        pairs.append(('Note', 'The lines of this file have no time. The time is when the file was last written.'))
    check_link = ui.page_link('debug', 'Check this site', tab='site', domain=g['site']) if g['site'] else ''
    return ui.facts(pairs) + ui.code(g['text']) + check_link


def error_row(g, times):
    title, why, _do = told(g)
    return [
        cell(
            '<b>%s</b>' % ui.esc(title),
            ui.now(short(g)) if why else '',
            ui.more('Details', error_details(g)),
        ),
        g['site'] or g['user'] or 'Server',
        dict(errors.SOURCES)[g['src']],
        str(times),
        core.ago(g['last']),
        cell(ui.pill(*PILL[g['level']])),
    ]


def log_name(path):
    if '/home' in path:
        return '/'.join(path.split('/')[2:3] + [os.path.basename(path)])
    names = {errors.APACHE: 'Apache error_log', errors.CPANEL: 'cPanel error_log'}
    return names.get(path, os.path.basename(path))


def not_read(r):
    """Sentences about what a reading of the logs left out."""
    out = []
    if r['cut']:
        files = ', '.join('%s from %s' % (log_name(p), core.when(t)) for p, t in r['cut'][:4])
        if len(r['cut']) > 4:
            files += ' and more'
        out.append('Only the newest part of %s was read (%s).' % (many(len(r['cut']), 'big file'), files))
    if r['left']:
        out.append(
            '%s not read, because this page stops after a few seconds.' % many(r['left'], 'file was', 'files were')
        )
    if r['more']:
        out.append('%d rare kinds are left out.' % r['more'])
    return out


CLEAR = (
    'Clear all errors now? This empties the error logs of the server and of all accounts. A copy is kept for you in the'
    ' data folder of WeAreBoss.'
)


def errors_tab(f):
    r = found()
    hours = f.get('hours') if f.get('hours') in dict(PERIOD) else '24'
    n = {'1': 0, '24': 1, '168': 2}[hours]
    src = f.get('src', '')
    site = f.get('site', '')
    level = f.get('level', '')
    search = f.get('q', '')[:100].lower()
    live = [g for g in r['groups'] if g['n'][n]]
    names = sorted({g['site'] or g['user'] for g in live} - {''})
    if site and site not in names:
        names.append(site)
    show = [g for g in live if wanted(g, src, site, level, search)]
    show.sort(key=lambda g: ({'bad': 0, 'warn': 1, 'grey': 2}[g['level']], -g['n'][n]))
    choices = ui.form(
        'debug',
        ui.acts(
            ui.choose('hours', 'Period', PERIOD, hours),
            ui.choose('src', 'From', [('', 'Everything')] + errors.SOURCES, src),
            ui.choose('site', 'Site', [('', 'All sites')] + [(x, x) for x in names], site),
            ui.choose(
                'level', 'Show', [('', 'Everything'), ('warn', 'Serious and warnings'), ('bad', 'Serious only')], level
            ),
            ui.field('q', 'Search', search, 'search', maxlength=100, autocomplete='off'),
            ui.button('filter', 'Show', main=True),
        ),
        tab='errors',
    )
    said = '%s. Equal errors are one line. Read %s from %s.' % (
        many(len(show), 'kind of error', 'kinds of errors'),
        core.ago(r['at']),
        many(r['read'], 'log file'),
    )
    if len(show) > 150:
        said += ' The first 150 are shown. Use the choices above to see fewer.'
    if errors.cleared():
        said += ' Cleared %s.' % core.when(errors.cleared())
    gaps = not_read(r)
    deeper = ui.button('deep', 'Read more in the background') if gaps and not r['deep'] else ''
    wipe = ui.button('clear', 'Clear all errors', ask=CLEAR, off=not r['groups'])
    state = ui.form(
        'debug',
        ui.hint(said)
        + (ui.hint(' '.join(gaps)) if gaps else '')
        + ui.acts(ui.button('refresh', 'Refresh'), deeper, wipe),
        tab='errors',
    )
    rows = [error_row(g, g['n'][n]) for g in show[:150]]
    return ui.card(
        'Errors of this server',
        choices
        + state
        + ui.table(['Problem', 'Site', 'From', 'Times', 'Last', 'State'], rows, empty='No errors for this choice.')
        + ui.hint('Attack messages of ModSecurity are not listed here.'),
    )


CF = [
    ipaddress.ip_network(n)
    for n in '173.245.48.0/20 103.21.244.0/22 103.22.200.0/22 103.31.4.0/22 141.101.64.0/18 108.162.192.0/18 190.93.240.0/20 188.114.96.0/20 197.234.240.0/22 198.41.128.0/17 162.158.0.0/15 104.16.0.0/13 104.24.0.0/14 172.64.0.0/13 131.0.72.0/22 2400:cb00::/32 2606:4700::/32 2803:f800::/32 2405:b500::/32 2405:8100::/32 2a06:98c0::/29 2c0f:f248::/32'.split()
]


def is_cf(ip):
    a = ipaddress.ip_address(ip)
    return any(a.version == n.version and a in n for n in CF)


def own_ips():
    out = set(run('hostname', '-I', limit=5).split())
    return out | {x for l in core.text('/var/cpanel/cpnat').splitlines() for x in l.split()}


def site_ip(domain):
    m = re.search(r'(?m)^%s: (.*)$' % re.escape(domain), core.text('/etc/userdatadomains'))
    f = m.group(1).split('==') if m else []
    return f[5].rsplit(':', 1)[0].strip('[]') if len(f) > 5 and ':' in f[5] else '127.0.0.1'


def dig(domain):
    """Asks a public DNS server, because this server may answer from its own records. {'status', 'ips', 'public'}"""
    for at in (['@1.1.1.1'], []):
        t = ''
        ok = ''
        for kind in ('A', 'AAAA'):
            p = subprocess.run(
                ['dig'] + at + ['+time=2', '+tries=1', '+noall', '+comments', '+answer', domain, kind],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                timeout=8,
            )
            o = p.stdout.decode('utf-8', 'replace')
            t += o
            m = re.search(r'status: (\w+)', o)
            ok = ok or (m.group(1) if m else '')
        if ok:
            return {'status': ok, 'ips': re.findall(r'\sIN\s+(?:A|AAAA)\s+([0-9a-fA-F.:]+)', t), 'public': bool(at)}
    return {'status': '', 'ips': [], 'public': False}


def fetch(ip, port, host, path='/', limit=5, most=65536):
    """One page from one given address. It follows nothing, checks no certificate and stops after `limit` seconds."""
    r = {'code': 0, 'head': {}, 'body': '', 'why': '', 'ms': 0}
    t0 = time.time()
    b = b''
    s = None
    try:
        s = socket.create_connection((ip, port), timeout=min(3, limit))
        if port == 443:
            c = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
            c.check_hostname = False
            c.verify_mode = ssl.CERT_NONE
            s = c.wrap_socket(s, server_hostname=host)
        s.sendall(
            (
                'GET %s HTTP/1.1\r\nHost: %s\r\nUser-Agent: Mozilla/5.0 (WeAreBoss check)\r\nAccept:'
                ' text/html,*/*\r\nConnection: close\r\n\r\n' % (path, host)
            ).encode()
        )
        while len(b) < most:
            left = t0 + limit - time.time()
            if left <= 0:
                raise socket.timeout()
            s.settimeout(left)
            x = s.recv(16384)
            if not x:
                break
            b += x
    except socket.timeout:
        r['why'] = 'slow' if s else 'silent'
    except ConnectionRefusedError:
        r['why'] = 'refused'
    except ssl.SSLError:
        r['why'] = 'tls'
    except OSError:
        r['why'] = 'broken' if s else 'unreachable'
    finally:
        if s:
            s.close()
    r['ms'] = int((time.time() - t0) * 1000)
    head, _s, body = b.partition(b'\r\n\r\n')
    m = re.match(rb'HTTP/\d(?:\.\d)? (\d{3})', head)
    if m:
        r['code'] = int(m.group(1))
        r['head'] = {
            k.strip().lower(): v.strip()
            for k, _c, v in (l.partition(':') for l in head.decode('latin-1').split('\r\n')[1:])
        }
        r['body'] = body.decode('utf-8', 'replace')
    return r


def certificate(ip, host):
    """{'days', 'name': fits, 'self', 'origin': made by Cloudflare for the way to this server, 'trusted'} or {'why'}"""
    try:
        c = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        c.check_hostname = False
        c.verify_mode = ssl.CERT_NONE
        with socket.create_connection((ip, 443), timeout=3) as raw, c.wrap_socket(raw, server_hostname=host) as s:
            der = s.getpeercert(True)
    except (OSError, ssl.SSLError):
        return {'why': 'No encrypted connection could be made.'}
    trusted = False
    try:
        with socket.create_connection((ip, 443), timeout=3) as raw, ssl.create_default_context().wrap_socket(
            raw, server_hostname=host
        ):
            trusted = True
    except (OSError, ssl.CertificateError):
        pass
    try:
        text = subprocess.run(
            ['openssl', 'x509', '-inform', 'DER', '-noout', '-enddate', '-issuer', '-subject', '-checkhost', host],
            input=der,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            timeout=5,
        ).stdout.decode('utf-8', 'replace')
    except (OSError, subprocess.TimeoutExpired):
        return {'why': 'The certificate could not be read.'}
    end = re.search(r'notAfter=(.+)', text)
    if not end:
        return {'why': 'The certificate could not be read.'}
    issuer = re.search(r'issuer=\s*(.*)', text)
    subject = re.search(r'subject=\s*(.*)', text)
    return {
        'days': int((ssl.cert_time_to_seconds(end.group(1).strip()) - time.time()) // 86400),
        'name': 'does match' in text,
        'self': bool(issuer and subject) and issuer.group(1) == subject.group(1),
        'origin': bool(issuer) and 'cloudflare origin' in issuer.group(1).lower(),
        'trusted': trusted,
    }


def pool(s):
    """The PHP-FPM settings of a site as a dict, or None. Extra domains use the pool of the main one."""
    if not re.match(r'^ea-php\d+$', s['php']):
        return None
    for d in [s['domain'], s['main']] + [x['domain'] for x in core.sites() if x['root'] == s['root']]:
        t = core.text('/opt/cpanel/%s/root/etc/php-fpm.d/%s.conf' % (s['php'], d))
        if t:
            return dict(re.findall(r'(?m)^\s*([\w.]+)\s*=\s*"?(.*?)"?\s*$', t))


def ping(path, ask='/ping', limit=4):
    """Asks a PHP-FPM pool for a sign of life: ok, busy, down or none (no answer to understand)."""
    pack = lambda kind, c: struct.pack('>BBHHBB', 1, kind, 1, len(c), 0, 0) + c
    env = b''.join(
        bytes([len(k), len(v)]) + k.encode() + v.encode()
        for k, v in (
            ('SCRIPT_NAME', ask),
            ('SCRIPT_FILENAME', ask),
            ('REQUEST_URI', ask),
            ('REQUEST_METHOD', 'GET'),
            ('QUERY_STRING', ''),
            ('SERVER_PROTOCOL', 'HTTP/1.1'),
        )
    )
    try:
        with socket.socket(socket.AF_UNIX) as s:
            s.settimeout(limit)
            s.connect(path)
            s.sendall(pack(1, struct.pack('>HB5x', 1, 0)) + pack(4, env) + pack(4, b'') + pack(5, b''))
            return 'ok' if b'pong' in s.recv(4096) else 'none'
    except (socket.timeout, BlockingIOError):
        return 'busy'
    except OSError:
        return 'down'


def used(user):
    """Space and files of an account against its limits, from cPanel: {'suspended', 'disk': (used MB, limit MB or 0),
    'files': (used, limit or 0)}"""
    a = whmapi('accountsummary', 'user=' + user)['acct'][0]
    return {
        'suspended': str(a.get('suspended')) == '1',
        'disk': (mb(a.get('diskused')), mb(a.get('disklimit'))),
        'files': (mb(a.get('inodesused')), mb(a.get('inodeslimit'))),
    }


def mb(v):
    m = re.match(r'\s*(\d+(?:\.\d+)?)', str(v or ''))
    return int(float(m.group(1))) if m else 0


CODES = {
    400: 'Apache did not understand the request.',
    401: 'The site asks for a password before it opens.',
    403: 'Apache refuses the page.',
    404: 'The start page was not found.',
    408: 'The request took too long.',
    429: 'The site refuses because of too many requests.',
    500: 'The site has an internal error.',
    502: 'PHP or the program behind the site broke off.',
    503: 'PHP or the program behind the site is not available, or the site is in maintenance.',
    504: 'PHP or the program behind the site was too slow.',
    508: 'The account has reached its resource limit.',
    520: 'Cloudflare got an answer from this server that it did not understand.',
    521: 'Cloudflare cannot connect to this server.',
    522: 'Cloudflare waited too long for this server.',
    523: 'Cloudflare cannot reach the address of this server.',
    524: 'The site took longer than Cloudflare waits.',
    525: 'Cloudflare could not make an encrypted connection to this server.',
    526: 'Cloudflare does not accept the certificate of this server.',
    530: 'Cloudflare could not find this server.',
}
WHYS = {
    'silent': 'does not answer',
    'refused': 'refuses connections',
    'unreachable': 'cannot be reached',
    'slow': 'did not finish its answer in 5 seconds',
    'tls': 'could not make an encrypted connection',
    'broken': 'broke off the connection',
}
BODIES = [
    (
        r'error establishing a (database|redis) connection',
        'The site cannot reach its database.',
        'Compare the database name, user and password in the settings of the site with cPanel > MySQL Databases.',
    ),
    (
        r'there has been a critical error on (this|your) website',
        'WordPress stopped with a critical error.',
        'The newest serious PHP error of this site shows the plugin or theme. Rename its folder to turn it off.',
    ),
    (
        r'account suspended|suspendedpage\.cgi',
        'The page says that the account is suspended.',
        'Unsuspend it in WHM > Manage Account Suspension.',
    ),
    (
        r'defaultwebpage\.cgi',
        'Visitors see the standard page of cPanel instead of the site.',
        (
            'Apache does not know this domain at this address yet. Check its DNS address and its entry in cPanel >'
            ' Domains.'
        ),
    ),
    (
        r'<title>index of /',
        'The folder has no start page, so its list of files is shown.',
        'Upload index.php or index.html. Turn off folder lists in cPanel > Indexes.',
    ),
]


def known_site(v):
    """The entry of core.sites() for what somebody typed or pasted."""
    d = re.sub(r'^[a-z]+://', '', (v or '').strip().lower())
    d = re.split(r'[/:?#]', d)[0].strip('.')
    try:
        d = d.encode('idna').decode() if d else ''
    except UnicodeError:
        d = ''
    s = {x['domain']: x for x in core.sites()}
    hit = s.get(d) or s.get(re.sub(r'^www\.', '', d))
    if not hit:
        raise Problem(
            'This domain is not on this server. Only sites of this server can be checked. If it should be here, add it'
            ' in cPanel > Domains.'
        )
    return hit


PAGE_HELP = {
    401: 'If that is not wanted, look at cPanel > Directory Privacy.',
    403: 'Check the index file, the permissions of the folder (755) and the rules in .htaccess.',
    404: 'Check that the files of the site are in the folder and that .htaccess is complete.',
    503: 'Check PHP-FPM below. If the site is in maintenance, wait or end it.',
    521: 'Check in Security > Open ports that Cloudflare may reach ports 80 and 443.',
    522: 'Check in Security > Open ports that Cloudflare may reach ports 80 and 443.',
}


def attempt(call, *args):
    """The answer of a check, or None if it could not be made."""
    try:
        return call(*args)
    except (Problem, OSError, ValueError, LookupError, subprocess.SubprocessError):
        return None


def measure(site, conf):
    """Asks everything that check() needs at the same time."""
    domain = site['domain']
    ip = site_ip(domain)
    with ThreadPoolExecutor(12) as workers:
        ask = lambda *a: workers.submit(attempt, *a)
        jobs = {
            'dns': ask(dig, domain),
            'ips': ask(own_ips),
            80: ask(fetch, ip, 80, domain),
            443: ask(fetch, ip, 443, domain),
            'cert': ask(certificate, ip, domain),
            'account': ask(used, site['user']),
            'db': ask(sql, 'select 1'),
            'logs': ask(errors.scan, False, domain, 2.5),
        }
        if conf and conf.get('listen'):
            jobs['ping'] = ask(ping, conf['listen'], conf.get('ping.path') or '/ping')
        dns = jobs['dns'].result() or {'status': '', 'ips': [], 'public': False}
        own = (jobs['ips'].result() or set()) | {ip}
        here = [x for x in dns['ips'] if x in own]
        cloudflare = [x for x in dns['ips'] if is_cf(x)]
        # Only an address of this server or of Cloudflare is asked. A customer can enter any address in the DNS
        ask_at = cloudflare or here
        public = {port: ask(fetch, ask_at[0], port, domain) for port in (443, 80)} if ask_at else {}
        out = {name: job.result() for name, job in jobs.items()}
        out['public'] = {port: job.result() for port, job in public.items()}
    for reply in (out[443], out['public'].get(443)):
        if reply:
            reply['tls'] = True
    away = [x for x in dns['ips'] if x not in here and x not in cloudflare]
    out.update(ip=ip, dns=dns, here=here, cloudflare=cloudflare, away=away)
    return out


def step(name, kind, text, rank=0, cause='', do=''):
    """One line of check(). With a rank it is also a possible cause: the lowest rank is the most likely one."""
    return name, kind, text, rank, cause or text, do


def autossl(user):
    return 'Run WHM > Manage AutoSSL for the account %s.' % user


def account_step(user, limits):
    if os.path.exists('/var/cpanel/suspended/' + user) or limits and limits['suspended']:
        return step(
            'Account',
            'bad',
            'The account %s is suspended.' % user,
            1,
            'The account is suspended, so visitors see a notice instead of the site.',
            'Unsuspend it in WHM > Manage Account Suspension.',
        )
    return step('Account', 'good', 'The domain belongs to the account %s, which is active.' % user)


def folder_steps(root):
    if not os.path.isdir(root):
        return [
            step(
                'Site folder',
                'bad',
                'The folder %s does not exist.' % root,
                8,
                'The folder of the site is missing.',
                'Create it, or correct the document root in cPanel > Domains.',
            )
        ]
    names = ('index.php', 'index.html', 'index.htm', 'index.cgi')
    index = next((x for x in names if os.path.lexists(root + '/' + x)), '')
    if index:
        text = 'The folder exists and has %s.' % index
    else:
        text = 'The folder exists, but it has no index file. A site that runs as a program does not need one.'
    try:
        rules = os.lstat(root + '/.htaccess').st_size
    except OSError:
        rules = -1
    if rules < 0:
        text += ' It has no .htaccess.'
    elif rules > 100000:
        text += ' Its .htaccess is very big (%s), which slows every page.' % size(rules)
    else:
        text += ' It has an .htaccess.'
    steps = [step('Site folder', 'good' if index and rules <= 100000 else 'warn', text)]
    if os.path.lexists(root + '/.maintenance'):
        steps.append(
            step(
                'Maintenance',
                'warn',
                'WordPress is in maintenance mode.',
                6,
                'WordPress is in maintenance mode. An update may have stopped half-way.',
                'Wait ten minutes. If it stays, delete the file .maintenance in the folder of the site.',
            )
        )
    return steps


def dns_step(seen):
    dns, here, cloudflare, away = seen['dns'], seen['here'], seen['cloudflare'], seen['away']
    view = '' if dns['public'] else ' No public DNS server answered, so this is the view of this server.'
    if not dns['ips']:
        text = {
            'NXDOMAIN': 'The name does not exist in the public DNS.',
            'SERVFAIL': 'The name servers of the domain give no usable answer.',
            '': 'No DNS server answered this server.',
        }.get(dns['status'], 'The domain has no address in the DNS.')
        return step(
            'DNS',
            'bad' if dns['status'] else 'warn',
            text + view,
            4 if dns['status'] else 0,
            text,
            'Check that the domain is paid for and that its name servers are right. Then add an A record with the'
            ' address of this server.',
        )
    if here and not away:
        return step('DNS', 'good', 'The name points to this server (%s).%s' % (', '.join(here), view))
    if not away:
        return step('DNS', 'good', 'The name points to Cloudflare, which passes visitors on.' + view)
    partly = bool(here or cloudflare)
    return step(
        'DNS',
        'warn' if partly else 'bad',
        'The name points to %s, which is neither this server nor Cloudflare.%s' % (', '.join(away[:3]), view),
        5,
        'Some visitors are sent to another server.' if partly else 'Visitors are sent to another server.',
        'If the site should be here, change the A and AAAA records to %s. If another proxy or CDN is in front, this'
        ' can be right.'
        % seen['ip'],
    )


def cloudflare_step(front, dns):
    if front:
        text = 'Cloudflare is in front of this site.'
    elif dns['ips']:
        text = 'Cloudflare is not in front of this site.'
    else:
        text = 'Not known without a DNS answer.'
    return step('Cloudflare', 'grey', text)


def port_step(port, reply):
    name = {80: 'Port 80 (http)', 443: 'Port 443 (https)'}[port]
    why = reply['why'] if reply else 'unreachable'
    if why == 'slow' or reply and reply['code']:
        return step(name, 'good', 'The web server of this server answers.')
    if why == 'tls':
        cause = 'The web server cannot make an encrypted connection for this site.'
        do = 'Install a certificate for the site in WHM > Manage AutoSSL.'
    else:
        cause = 'The web server does not answer.'
        do = 'Look at Apache on the Services page.'
    rank = 7 if port == 443 or why in ('refused', 'silent') else 0
    return step(name, 'bad', 'Port %d on this server %s.' % (port, WHYS.get(why, 'gives no answer')), rank, cause, do)


def certificate_step(cert, user, front, hidden):
    """hidden: visitors see the certificate of Cloudflare and not this one."""
    if 'why' in cert:
        return step('Certificate', 'warn', cert['why'])
    left = cert['days']
    kind = 'warn' if hidden else 'bad'
    strict = 'Cloudflare accepts it only while its SSL mode is not Full (strict).'
    note = ' ' + strict if hidden else ''
    if left < 0:
        if hidden:
            cause = 'The certificate on this server has expired. ' + strict
        else:
            cause = 'The certificate has expired, so browsers show a warning.'
        return step(
            'Certificate',
            kind,
            'The certificate on this server ended %s ago.%s' % (many(-left, 'day'), note),
            14 if hidden else 11,
            cause,
            autossl(user),
        )
    if cert['origin'] and front:
        return step(
            'Certificate',
            'good',
            'A Cloudflare certificate for the way between Cloudflare and this server, valid for %s.'
            % many(left, 'day'),
        )
    if not cert['name']:
        return step(
            'Certificate',
            kind,
            'The certificate on this server is for another name.' + note,
            0 if hidden else 11,
            'The certificate does not fit the name of the site.',
            autossl(user),
        )
    if cert['self'] or cert['origin']:
        return step(
            'Certificate',
            kind,
            'Browsers do not trust the certificate on this server.' + note,
            0 if hidden else 11,
            'The certificate is not from a trusted authority.',
            autossl(user),
        )
    if not cert['trusted']:
        return step(
            'Certificate',
            'warn',
            'The certificate fits, but it could not be confirmed as trusted. A certificate in between may be missing.',
            0 if hidden else 12,
            '',
            autossl(user),
        )
    return step('Certificate', 'warn' if left < 7 else 'good', 'Valid, fits the name, %s left.' % many(left, 'day'))


def known_page(body):
    """The entry of BODIES for a page that says itself what is wrong, or None."""
    return next((b for b in BODIES if re.search(b[0], body[:60000], re.I)), None)


def redirect_step(reply, where, rank, domain, text):
    to = reply['head'].get('location', '')
    same_host = 'https://' + re.escape(domain)
    if reply.get('tls') and re.match(same_host + r'(:443)?/?$', to, re.I):
        return step(
            where,
            'bad',
            text + 'The site sends visitors to the same address again without end.',
            rank,
            'The site redirects in a circle.',
            'If Cloudflare is in front, set its SSL mode to Full (strict). Otherwise look at the redirect rules in'
            ' .htaccess and in the site.',
        )
    host = re.match(r'https?://([^/:?#]+)', to)
    if re.match(same_host + r'/?$', to, re.I):
        target = 'https'
    elif host and host.group(1).lower() != domain:
        target = core.hide(host.group(1)[:100])
    else:
        target = 'another address of the same site'
    return step(where, 'good', text + 'It sends visitors to %s, which this page does not follow.' % target)


def page_step(reply, where, rank, site):
    """Judges an answer of the site, asked on this server or through its public address."""
    if not reply or not reply['code']:
        slow = bool(reply) and reply['why'] == 'slow'
        return step(
            where,
            'bad',
            'No page came back: the server %s.' % WHYS.get(reply['why'] if reply else '', 'gave no answer'),
            rank,
            'The site gives no answer%s.' % (' in 5 seconds' if slow else ''),
            (
                'Look at the errors of this site below, and at slow queries in the Database tab.'
                if slow
                else 'Look at Apache on the Services page.'
            ),
        )
    code = reply['code']
    text = 'Answer %d after %d ms. ' % (code, reply['ms'])
    if reply['head'].get('cf-mitigated'):
        return step(
            where,
            'grey',
            text + 'Cloudflare wants to check the visitor first, so this server cannot see the page from outside.',
        )
    known = known_page(reply['body'])
    if known:
        return step(where, 'bad', text + known[1], rank - 1, known[1], known[2])
    if 300 <= code < 400:
        return redirect_step(reply, where, rank, site['domain'], text)
    if code == 401:
        return step(where, 'grey', text + CODES[401])
    if code >= 400:
        do = PAGE_HELP.get(code, 'The errors of this site below show the reason.')
        return step(
            where,
            'bad',
            text + CODES.get(code, 'The site answers with an error.'),
            rank,
            CODES.get(code, 'The site answers with error %d.' % code),
            autossl(site['user']) if code in (525, 526) else do,
        )
    if not reply['body'].strip() and reply['head'].get('content-length', '0') == '0':
        return step(
            where,
            'bad',
            text + 'The page is empty.',
            rank,
            'The site sends an empty page. That is often a PHP error.',
            'The errors of this site below show the reason.',
        )
    if reply['ms'] > 3000:
        return step(
            where,
            'warn',
            text + 'The page comes, but slowly.',
            13,
            'The site works, but it is slow.',
            'Look at Problems > Server slow and at slow queries in the Database tab.',
        )
    return step(where, 'good', text + 'The page comes.')


def page_steps(seen, best, site):
    """The page asked on this server and asked the way visitors do. best: the public answer that says most."""
    inside = page_step(
        seen[443] if seen[443] and seen[443]['code'] else seen[80], 'Page, asked on this server', 10, site
    )
    visitors_fine = 200 <= best.get('code', 0) < 400 and not known_page(best['body'])
    if visitors_fine and inside[1] == 'bad':
        text = inside[2] + ' Visitors do get a page, so this concerns only requests from the server itself.'
        inside = step(inside[0], 'warn', text)
    if seen['public']:
        where = 'Page, asked through %s' % ('Cloudflare' if seen['cloudflare'] else 'its public address')
        return [inside, page_step(best, where, 11, site)]
    if seen['dns']['ips']:
        text = 'Not asked, because the name points neither to this server nor to Cloudflare.'
    else:
        text = 'Not asked, because the name has no address.'
    return [inside, step('Page, asked from outside', 'grey', text)]


def php_step(php, conf, answer):
    version = 'PHP ' + re.sub(r'ea-php(\d)(\d+)', r'\1.\2', php) if php else 'PHP version not known'
    if not conf:
        return step('PHP', 'grey', version + '. This site does not use PHP-FPM.')
    if answer == 'down':
        return step(
            'PHP',
            'bad',
            version + '. Its PHP-FPM pool does not answer.',
            9,
            'PHP does not run for this site.',
            'Restart PHP-FPM on the Services page.',
        )
    if answer == 'busy':
        return step(
            'PHP',
            'bad',
            version + '. All %s PHP processes of this site are busy.' % conf.get('pm.max_children', ''),
            9,
            'All PHP processes of this site are busy, so visitors have to wait.',
            'Look for slow queries and slow calls to other servers. The Speed page sets the number of processes.',
        )
    return step('PHP', 'good', version + (' answers.' if answer == 'ok' else '. Its PHP-FPM pool accepts connections.'))


def database_step(answers):
    if answers:
        return step('Database', 'good', 'The database service answers.')
    return step(
        'Database',
        'bad',
        'The database does not answer.',
        8,
        'The database does not run, so sites that need it fail.',
        'Look at the database on the Services page.',
    )


def server_disk_steps(user):
    try:
        home = pwd.getpwnam(user).pw_dir if core.accounts().get(user) else ''
        fs = os.statvfs(home or '/home')
    except (OSError, KeyError):
        return []
    free = fs.f_bavail * fs.f_frsize
    if free >= 100 << 20 and not (fs.f_files and fs.f_favail < 1000):
        return [step('Disk of the server', 'good', '%s free.' % size(free))]
    return [
        step(
            'Disk of the server',
            'bad',
            'Almost no space or file entries are left.',
            2,
            'The disk of the server is full.',
            'Open the Disk tab and free some space.',
        )
    ]


def account_space_step(limits):
    if not limits:
        return step('Space of the account', 'grey', 'cPanel gave no answer about the limits of the account.')
    both = [limits['disk'], limits['files']]
    full = any(most and now >= most for now, most in both)
    near = any(most and now > 0.95 * most for now, most in both)
    (disk, disk_most), (files, files_most) = both
    text = '%s of %s used, %d files%s.' % (
        size(disk << 20),
        size(disk_most << 20) if disk_most else 'unlimited space',
        files,
        ' of %d allowed' % files_most if files_most else '',
    )
    if full:
        return step(
            'Space of the account',
            'bad',
            text,
            3,
            'The account has used all its space.',
            'Raise the limit in WHM > Modify an Account, or delete old files.',
        )
    return step('Space of the account', 'warn' if near else 'good', text)


def site_errors_step(logs, bad):
    name = 'Errors of this site'
    if not logs:
        return step(name, 'grey', 'The log files could not be read.')
    if not bad:
        return step(name, 'good', 'No serious errors in the last 24 hours in the part of the logs that was read.')
    text = '%s in the last 24 hours. The newest, %s: %s' % (
        many(len(bad), 'kind of serious error', 'kinds of serious errors'),
        core.ago(bad[0]['last']),
        told(bad[0])[0],
    )
    return step(name, 'warn', text)


def check(domain):
    """Looks at a site step by step. Returns (site, steps, causes, serious errors): steps are (name, kind, sentence),
    causes are (rank, sentence, what to do), the most likely one first."""
    site = known_site(domain)
    user = site['user']
    conf = pool(site)
    seen = measure(site, conf)
    best = seen['public'].get(443) or {}
    if not best.get('code'):
        best = seen['public'].get(80) or best
    front = bool(seen['cloudflare']) or 'cf-ray' in best.get('head', {})
    hidden = front and best.get('code') not in (525, 526)
    logs = seen['logs']
    bad = [g for g in logs['groups'] if g['n'][1] and g['level'] == 'bad'] if logs else []
    bad.sort(key=lambda g: -g['last'])
    results = [
        account_step(user, seen['account']),
        *folder_steps(site['root']),
        dns_step(seen),
        cloudflare_step(front, seen['dns']),
        port_step(80, seen[80]),
        port_step(443, seen[443]),
        certificate_step(seen['cert'] or {'why': 'The certificate could not be read.'}, user, front, hidden),
        *page_steps(seen, best, site),
        php_step(site['php'], conf, seen.get('ping')),
        database_step(seen['db']),
        *server_disk_steps(user),
        account_space_step(seen['account']),
        site_errors_step(logs, bad),
    ]
    causes = sorted((rank, cause, do) for _name, _kind, _text, rank, cause, do in results if rank)
    if bad and causes and causes[0][0] in (9, 10) and time.time() - bad[0]['last'] < 3600:
        rank, cause, do = causes[0]
        title, _why, help_text = told(bad[0])
        causes.insert(0, (rank - 0.5, '%s Newest error of the site: %s.' % (cause, title), help_text or do))
    return site, [r[:3] for r in results], causes, bad


def site_form(domain):
    names = sorted(s['domain'] for s in core.sites())
    options = ''.join('<option value="%s"></option>' % ui.esc(n) for n in names[:3000])
    return ui.form(
        'debug',
        ui.hint(
            'Choose or type a site of this server. Every step from the domain name to the database is checked. Nothing'
            ' is changed.'
        )
        + ui.acts(
            ui.field(
                'domain',
                'Site',
                domain,
                list='hosts',
                autocomplete='off',
                maxlength=253,
                placeholder='example.com',
                required=True,
            ),
            ui.button('check', 'Check now', main=True),
        )
        + '<datalist id="hosts">%s</datalist>' % options,
        tab='site',
    )


def cause_card(domain, causes):
    if not causes:
        return ui.card(
            'No fault found',
            ui.hint(
                'Every step works when it is asked from this server. If visitors still cannot open the site, the reason'
                ' may be their own network, a rule in Cloudflare or the firewall. A firewall that blocks visitors'
                ' cannot be seen from inside the server.'
            ),
            ui.pill('good', domain),
        )
    rank, cause, do = causes[0]
    also = [x for x in dict.fromkeys(c[1] for c in causes[1:]) if x not in cause][:3]
    facts = [('Cause', cause), ('What to do', do or 'See the steps below.')] + [('Also', x) for x in also]
    return ui.card('Most likely cause', ui.facts(facts), ui.pill('bad' if rank < 12 else 'warn', domain))


def site_errors_card(bad):
    rows = []
    for g in bad[:10]:
        title, _why, do = told(g)
        help_text = ui.more('What to do', ui.hint(do)) if do else ''
        rows.append([cell(ui.esc(title), ui.now(short(g)), help_text), str(g['n'][1]), core.ago(g['last'])])
    return ui.card(
        'Serious errors of this site in 24 hours',
        ui.table(['Problem', 'Times', 'Last'], rows)
        + ui.page_link('debug', 'All errors of this site', tab='errors', site=bad[0]['site']),
    )


def site_tab(f):
    domain = f.get('domain', '')
    out = ui.card('Why is a site not working', site_form(domain))
    if not domain:
        return out
    site, steps, causes, bad = check(domain)
    word = {'good': 'Good', 'bad': 'Problem', 'warn': 'Look', 'grey': 'Info'}
    rows = [[name, Html(ui.pill(kind, word[kind])), text] for name, kind, text in steps]
    out += cause_card(site['domain'], causes)
    out += ui.card('What was checked', ui.table(['Step', 'State', 'What was found'], rows))
    return out + site_errors_card(bad) if bad else out


def processes():
    """{pid: [user id, name, CPU ticks, own memory in bytes, state, parent]}"""
    out = {}
    page = os.sysconf('SC_PAGE_SIZE')
    for p in os.listdir('/proc'):
        if not p.isdigit():
            continue
        try:
            with open('/proc/%s/stat' % p, errors='replace') as f:
                t = f.read()
            with open('/proc/%s/statm' % p) as f:
                m = f.read().split()
            i = t.rindex(')')
            x = t[i + 2 :].split()
            out[int(p)] = [
                os.stat('/proc/' + p).st_uid,
                t[t.index('(') + 1 : i],
                int(x[11]) + int(x[12]),
                max(0, int(m[1]) - int(m[2])) * page,
                x[0],
                int(x[1]),
            ]
        except (OSError, ValueError, IndexError):
            pass
    return out


def counters():
    cpu = [int(x) for x in core.text('/proc/stat').split('\n', 1)[0].split()[1:9]]
    vm = dict(l.split()[:2] for l in core.text('/proc/vmstat').splitlines())
    disk = {}
    for l in core.text('/proc/diskstats').splitlines():
        f = l.split()
        if len(f) > 12 and re.match(r'(sd[a-z]+|x?vd[a-z]+|nvme\d+n\d+)$', f[2]):
            disk[f[2]] = int(f[12])
    return {
        't': time.time(),
        'cpu': cpu,
        'swap': int(vm.get('pswpin', 0)) + int(vm.get('pswpout', 0)),
        'disk': disk,
        'procs': processes(),
    }


def command(pid, name):
    """What a process runs: the program and its script. Other arguments can hold passwords, so they are left out."""
    try:
        with open('/proc/%d/cmdline' % pid, 'rb') as f:
            args = f.read(4000).decode('utf-8', 'replace').split('\0')
    except OSError:
        args = []
    if not args or not args[0]:
        return name
    if re.match(r'(php-fpm|nginx|PM2|sshd|dovecot|postgres)\b.*[: ]', args[0]):
        return errors.mask(re.split(r'\s-{1,2}\w', args[0])[0])[:110]
    text = os.path.basename(args[0].split(' ')[0])
    script = next((x for x in args[1:] if re.match(r'^[\w./@+-]+\.(php|js|mjs|cjs|ts|py|pl|sh|cgi|rb)$', x)), '')
    return errors.mask(text + ' ' + script if script else text)[:110]


def apache_status():
    """{'busy', 'idle', 'sites': [(site, requests now)]} from Apache's own status page, or None."""
    place = re.search(r'<Location\s+"?(/[^\s">]+)"?>\s*SetHandler\s+server-status', core.text(errors.HTTPD))
    port = re.search(r'(?m)^apache_port=.*?(\d+)\s*$', core.text(CPCONF))
    if not place:
        return None
    r = fetch('127.0.0.1', int(port.group(1)) if port else 80, 'localhost', place.group(1), 3, 4 << 20)
    busy = re.search(r'(\d+) requests currently being processed', r['body'])
    idle = re.search(r'(\d+) idle workers', r['body'])
    if r['code'] != 200 or not busy or not idle:
        return None
    known = {s['domain'] for s in core.sites()}
    seen = {}
    for row in re.findall(r'<tr><td><b>.*?</tr>', r['body'], re.S):
        c = [re.sub(r'<[^>]+>|\s+', '', x) for x in re.findall(r'<td[^>]*>(.*?)</td>', row, re.S)]
        if len(c) > 5 and c[3] in ('R', 'W', 'D', 'L'):
            site = re.sub(r'^www\.', '', c[-2].rsplit(':', 1)[0].lower())
            if site not in known:
                site = 'Other or not known yet'
            seen[site] = seen.get(site, 0) + 1
    return {
        'busy': max(0, int(busy.group(1)) - 1),
        'idle': int(idle.group(1)),
        'sites': sorted(seen.items(), key=lambda x: -x[1])[:8],
    }


WHO = {
    'mysql': 'Database',
    'root': 'System (root)',
    'nobody': 'Apache',
    'mailnull': 'Mail (Exim)',
    'dovecot': 'Mailboxes',
    'dovenull': 'Mailboxes',
    'named': 'DNS',
    '_imunify': 'Malware scanner',
    'cpanelphpmyadmin': 'phpMyAdmin',
}


def queries():
    """Queries that run for more than 2 seconds, with the values taken out. None if the database does not answer."""
    try:
        rows = sql(
            "select time, user, ifnull(db,''), ifnull(state,''), left(ifnull(info,''),5000) from"
            " information_schema.processlist where command not in ('Sleep','Daemon','Binlog Dump','Binlog Dump"
            " GTID','Slave_IO','Slave_SQL') and time>2 and id<>connection_id() and user not in ('system"
            " user','event_scheduler') order by time desc limit 50",
            6,
        )
    except Problem:
        return None
    return [
        {'secs': int(r[0]), 'user': r[1], 'db': r[2], 'state': r[3], 'sql': errors.sqlmask(r[4])[:300] or 'No text'}
        for r in rows
        if len(r) == 5
    ]


def meminfo():
    """{name: bytes}"""
    return {k: int(v) << 10 for k, v in re.findall(r'(?m)^(\w+):\s+(\d+)', core.text('/proc/meminfo'))}


def cpu_percent(new, old, seconds):
    """CPU use of a process between two readings of processes(), in percent of one thread. old: None for a new one"""
    hz = os.sysconf('SC_CLK_TCK')
    if not old and new[2] / hz >= seconds * 2:
        return 0
    before = old[2] if old and old[1] == new[1] else 0
    return max(0, new[2] - before) * 100 / hz / seconds


def look(wait=1.0):
    a = counters()
    time.sleep(wait)
    b = counters()
    dt = b['t'] - a['t']
    ticks = [max(0, y - x) for x, y in zip(a['cpu'], b['cpu'])]
    total = sum(ticks) or 1
    mem = meminfo()
    accounts = core.accounts()
    by = {}
    ps = []
    for pid, p in b['procs'].items():
        cpu = cpu_percent(p, a['procs'].get(pid), dt)
        try:
            user = pwd.getpwuid(p[0]).pw_name
        except KeyError:
            user = str(p[0])
        ps.append((cpu, p[3], pid, user, p[1]))
        x = by.setdefault(user, [0, 0, 0])
        x[0] += cpu
        x[1] += p[3]
        x[2] += 1
    top = sorted(ps, reverse=True)[:8]
    top += [p for p in sorted(ps, key=lambda p: -p[1])[:5] if p not in top]
    return {
        'load': [float(x) for x in core.text('/proc/loadavg').split()[:3]],
        'cpus': os.cpu_count() or 1,
        'cpu': 100 - 100 * (ticks[3] + ticks[4]) / total,
        'wait': 100 * ticks[4] / total,
        'steal': 100 * ticks[7] / total,
        'swap': (b['swap'] - a['swap']) / dt,
        'disk': max([(b['disk'][k] - v) / dt / 10 for k, v in a['disk'].items() if k in b['disk']] or [0]),
        'stuck': sum(p[4] == 'D' for p in b['procs'].values()),
        'mem': mem.get('MemTotal', 0),
        'free': mem.get('MemAvailable', 0),
        'swapped': mem.get('SwapTotal', 0) - mem.get('SwapFree', 0),
        'swaptotal': mem.get('SwapTotal', 0),
        'by': sorted(([u] + v + [u in accounts] for u, v in by.items()), key=lambda x: (-x[1], -x[2])),
        'top': [{'cpu': cpu, 'mem': own, 'user': user, 'cmd': command(pid, name)} for cpu, own, pid, user, name in top],
    }


def name_of(u, ours):
    return 'the account ' + u if ours else WHO.get(u, 'the system user ' + u)


def verdict(s, q, web):
    """(kind, what is the main cause, what to do)"""
    cpu = s['by'][0] if s['by'] else ['', 0, 0, 0, False]
    mem = max(s['by'], key=lambda x: x[2]) if s['by'] else cpu
    low = s['free'] < 0.05 * s['mem']
    if low or s['swap'] > 500:
        return (
            'bad',
            'Memory is short. Only %s are free%s. Most of it is used by %s (%s).'
            % (
                size(s['free']),
                ', and memory is being moved to the disk' if s['swap'] > 500 else '',
                name_of(mem[0], mem[4]),
                size(mem[2]),
            ),
            'Lower the number of PHP processes on the Speed page, stop a program that nobody needs, or add RAM.',
        )
    if s['wait'] > 20 or s['disk'] > 90 and s['stuck'] > 1:
        return (
            'bad',
            'The disk cannot keep up. The disk is busy %d%% of the time and %s for it.'
            % (min(100, s['disk']), many(s['stuck'], 'process waits', 'processes wait')),
            (
                'A backup, a malware scan or a big database query often causes it. Look at the queries and processes'
                ' below.'
            ),
        )
    if s['steal'] > 15:
        return (
            'bad',
            'The provider gives this server less CPU than it asks for (%d%% taken away).' % s['steal'],
            'Other customers on the same machine are busy. Ask the provider.',
        )
    if s['cpu'] > 85:
        return (
            'bad',
            'The CPU is full. Most of it is used by %s (%d%% of one thread, the server has %d).'
            % (name_of(cpu[0], cpu[4]), cpu[1], s['cpus']),
            (
                'Look at the processes below. If it is the database, look at the running queries. If it is one site,'
                ' look at its errors and visitors.'
            ),
        )
    if web and web['idle'] == 0 and web['busy'] > 10:
        return (
            'bad',
            'All Apache workers are busy, so new visitors have to wait.',
            'See below which site has the most requests. The Speed page sets how many visitors Apache serves at once.',
        )
    if q and (len(q) >= 5 or q[0]['secs'] > 30):
        return (
            'warn',
            '%s. The longest has run for %d seconds in the database %s.'
            % (
                many(len(q), 'slow database query runs', 'slow database queries run'),
                q[0]['secs'],
                q[0]['db'] or 'of the server',
            ),
            'Pages that need the same data wait for it. The Database tab shows which kinds of queries are slow.',
        )
    if s['load'][0] > 1.5 * s['cpus']:
        return (
            'warn',
            'More work is waiting than the CPU can take (load %.1f with %s).'
            % (s['load'][0], many(s['cpus'], 'CPU thread')),
            'If it was only a short peak, it ends by itself. Look again in a minute.',
        )
    return (
        'good',
        'The server is not slow at this moment. CPU, memory and disk have room.',
        (
            'If one site is slow, the cause is in that site: check it in Problems > Site not working and look at slow'
            ' queries. If it is slow only at certain times, look again then.'
        ),
    )


def grade(value, warn, bad):
    if value >= bad:
        return 'bad'
    return 'warn' if value >= warn else 'good'


def slow_stats(s):
    memory = 100 * (s['mem'] - s['free']) / (s['mem'] or 1)
    if s['swaptotal']:
        swap = '%s of %s used. Swap is memory on the disk.' % (size(s['swapped']), size(s['swaptotal']))
    else:
        swap = 'This server has no swap.'
    return ui.three(
        ui.stat(
            'CPU in use',
            '%d%%' % s['cpu'],
            'Load %.1f, %.1f, %.1f with %s' % (*s['load'], many(s['cpus'], 'thread')),
            grade(s['cpu'], 70, 85),
            s['cpu'],
        ),
        ui.stat(
            'Memory in use',
            '%d%%' % memory,
            '%s of %s free' % (size(s['free']), size(s['mem'])),
            grade(memory, 85, 95),
            memory,
        ),
        ui.stat(
            'Disk busy',
            '%d%%' % min(100, s['disk']),
            'CPU waits for the disk %d%% of the time' % s['wait'],
            grade(max(s['disk'] - 10, s['wait'] * 4), 70, 85),
            s['disk'],
        ),
        ui.stat('Swap', '%d a second' % s['swap'] if s['swap'] >= 1 else 'Quiet', swap, grade(s['swap'], 100, 500)),
    )


def slow_users(by):
    """Two tables of who uses CPU and memory. by: [[user, CPU, memory, processes, is it an account]]"""

    def rows(users):
        return [[WHO.get(u, u), '%d%%' % cpu, size(mem), str(n)] for u, cpu, mem, n, _ours in users]

    ours = [x for x in by if x[4]]
    most_memory = sorted(ours, key=lambda x: -x[2])[:4]
    busiest = ours[:8] + [x for x in most_memory if x not in ours[:8]]
    system = [x for x in by if not x[4]][:8]
    return ui.two(
        ui.card(
            'Accounts',
            ui.table(['Account', 'CPU', 'Memory', 'Processes'], rows(busiest), empty='No account runs a process.'),
        ),
        ui.card('System', ui.table(['Part', 'CPU', 'Memory', 'Processes'], rows(system))),
    )


def running_queries(q):
    if q is None:
        return ui.hint('The database does not answer.')
    rows = [[str(x['secs']), x['db'], x['user'], x['sql']] for x in q[:15]]
    return ui.table(['Seconds', 'Database', 'User', 'Query'], rows, empty='None at this moment.')


def apache_requests(web):
    if not web:
        return ui.hint('Apache has no status page to read here.')
    return ui.hint('%s right now, %s free.' % (many(web['busy'], 'request'), many(web['idle'], 'worker'))) + ui.table(
        ['Site', 'Requests now'],
        [[d, str(n)] for d, n in web['sites']],
        empty='No request is being worked on at this moment.',
    )


def slow_tab(f):
    with ThreadPoolExecutor(2) as workers:
        q = workers.submit(queries)
        web = workers.submit(apache_status)
        s = look()
        q = q.result()
        web = web.result()
    kind, cause, do = verdict(s, q, web)
    busiest = [[p['cmd'], WHO.get(p['user'], p['user']), '%d%%' % p['cpu'], size(p['mem'])] for p in s['top']]
    out = ui.card(
        'Main cause',
        ui.facts([('Now', cause), ('What to do', do)])
        + ui.form('debug', ui.acts(ui.button('again', 'Look again', main=True)), tab='slow'),
        ui.pill(kind, {'bad': 'Slow', 'warn': 'Look', 'good': 'Fine'}[kind]),
    )
    out += slow_stats(s) + slow_users(s['by'])
    out += ui.card(
        'Busiest processes',
        ui.hint(
            '100%% CPU is one thread of %d. Memory is the part that belongs to the process alone. Arguments of programs'
            ' are left out.'
            % s['cpus']
        )
        + ui.table(['Process', 'User', 'CPU', 'Memory'], busiest),
    )
    out += ui.card('Database queries that run for more than 2 seconds', running_queries(q))
    return out + ui.card('Busiest sites in Apache', apache_requests(web))


# key: name, systemd units (the first that exists counts), script to restart, files that say "turned off", question
SERVICES = [
    (
        'httpd',
        'Apache (websites)',
        ['httpd', 'lshttpd', 'lsws'],
        'restartsrv_httpd',
        'httpd',
        'Restart Apache now? Open pages can break off for a few seconds.',
    ),
    (
        'mysql',
        'Database',
        ['mariadb', 'mysqld', 'mysql'],
        'restartsrv_mysql',
        'mysql',
        'Restart the database now? All sites show an error until it is back, usually under a minute.',
    ),
    (
        'exim',
        'Mail delivery (Exim)',
        ['exim'],
        'restartsrv_exim',
        'exim',
        'Restart mail delivery now? Waiting mail is kept.',
    ),
    (
        'dovecot',
        'Mailboxes (Dovecot)',
        ['dovecot'],
        'restartsrv_dovecot',
        'imap',
        'Restart the mailboxes now? Mail apps connect again by themselves.',
    ),
    (
        'dns',
        'DNS',
        ['pdns', 'named'],
        'restartsrv_named',
        'named',
        'Restart DNS now? Names are not answered for a few seconds.',
    ),
    (
        'ftp',
        'FTP',
        ['pure-ftpd', 'proftpd'],
        'restartsrv_ftpserver',
        'ftpd',
        'Restart FTP now? Running uploads break off.',
    ),
    (
        'crond',
        'Scheduled jobs (cron)',
        ['crond'],
        'restartsrv_crond',
        'crond',
        'Restart scheduled jobs now? Jobs that run now go on.',
    ),
    ('cpsrvd', 'cPanel, WHM and webmail', ['cpanel'], None, 'cpsrvd', ''),
    (
        'cpfpm',
        'PHP of cPanel and webmail',
        ['cpanel_php_fpm'],
        'restartsrv_cpanel_php_fpm',
        'cpanel_php_fpm',
        'Restart the PHP of cPanel now? Webmail and phpMyAdmin can break off for a few seconds.',
    ),
    (
        'queue',
        'Background jobs of cPanel',
        ['queueprocd'],
        'restartsrv_queueprocd',
        'queueprocd',
        'Restart the background jobs of cPanel now?',
    ),
    (
        'dnsadmin',
        'DNS changes of cPanel',
        ['dnsadmin'],
        'restartsrv_dnsadmin',
        'dnsadmin',
        'Restart the DNS changes of cPanel now?',
    ),
    (
        'watch',
        'Log watcher of cPanel',
        ['tailwatchd'],
        'restartsrv_tailwatchd',
        'tailwatchd',
        'Restart the log watcher now?',
    ),
    (
        'stats',
        'Visitor statistics',
        ['cpanellogd'],
        'restartsrv_cpanellogd',
        'cpanellogd',
        'Restart the statistics now?',
    ),
    ('spamd', 'Spam filter', ['spamd'], 'restartsrv_spamd', 'spamd', 'Restart the spam filter now?'),
    ('clamd', 'Virus scanner', ['clamd'], 'restartsrv_clamd', 'clamd', 'Restart the virus scanner now?'),
    ('rsyslog', 'System log', ['rsyslog'], 'restartsrv_rsyslog', 'rsyslogd', 'Restart the system log now?'),
    ('firewalld', 'Firewall', ['firewalld'], None, '', ''),
    ('redis', 'Redis or Valkey', ['redis', 'valkey', 'ea-redis62', 'ea-valkey72'], None, '', ''),
    ('memcached', 'Memcached', ['memcached', 'ea-memcached16'], None, '', ''),
    ('nginx', 'NGINX', ['nginx'], None, '', ''),
]
OFF = {
    'named': ('named', 'bind', 'dns'),
    'ftpd': ('ftpd', 'ftpserver'),
    'httpd': ('httpd', 'apache', 'http'),
    'imap': ('imap', 'imapd', 'cpimap'),
    'mysql': ('mysql', 'mysqld'),
    'rsyslogd': ('rsyslogd', 'rsyslog'),
    'tailwatchd': ('tailwatchd', 'tailwatch'),
    'spamd': ('spamd', 'exim'),
}


def turned_off(name):
    return any(os.path.exists('/etc/%sdisable' % n) for n in OFF.get(name, (name,)))


OWN = ('cpsrvd', 'cpfpm', 'queue', 'dnsadmin', 'watch', 'stats', 'spamd', 'clamd', 'rsyslog')
FPM = (
    'restartsrv_apache_php_fpm',
    'Restart PHP-FPM now? This restarts all PHP versions. Pages that are being made can break off.',
)
FPM_UNIT = '-php-fpm'


def units(names):
    """{unit: properties}. systemctl answers in blocks with an empty line between them."""
    if not names:
        return {}
    keys = (
        'LoadState,ActiveState,SubState,UnitFileState,WantedBy,ActiveEnterTimestampMonotonic,'
        'InactiveEnterTimestampMonotonic,MemoryCurrent,Result'
    )
    text = loose(['systemctl', 'show', '-p', keys] + names, 20)[0]
    blocks = [dict(l.split('=', 1) for l in b.splitlines() if '=' in l) for b in text.strip('\n').split('\n\n')]
    return dict(zip(names, blocks))


def uptime():
    return float((core.text('/proc/uptime').split() or ['0'])[0])


def has_pools(version):
    """Does a PHP version serve sites? The pools of cPanel itself do not count."""
    pools = glob.glob('/opt/cpanel/%s/root/etc/php-fpm.d/*.conf' % version)
    return any(not os.path.basename(p).startswith(('www', '_')) for p in pools)


def service_state(p, should):
    """(state, word, sentence) from the properties of a unit"""

    def since(key):
        t = p.get(key) or '0'
        return core.when(time.time() - uptime() + int(t) / 1e6) if t.isdigit() and int(t) else ''

    active = p.get('ActiveState', '')
    if active == 'active':
        begun = since('ActiveEnterTimestampMonotonic')
        memory = p.get('MemoryCurrent', '')
        said = 'Since %s. ' % begun if begun else ''
        if memory.isdigit() and int(memory) < 1 << 60:
            said += 'Memory %s.' % size(int(memory))
        return 'good', 'Running', said
    if active in ('activating', 'reloading', 'deactivating'):
        return 'warn', 'Changing', 'It is starting or stopping right now.'
    if should:
        ended = since('InactiveEnterTimestampMonotonic')
        said = 'It should run.'
        if ended:
            said += ' Stopped since %s.' % ended
        if p.get('Result') not in ('success', '', None):
            said += ' It ended with a fault (%s).' % p['Result']
        return 'bad', 'Stopped', said
    if active == 'failed':
        return 'grey', 'Off', 'It ended with a fault, but it is not set to run.'
    return 'grey', 'Off', 'It is turned off.'


def services():
    """[{'key','name','unit','state': good|bad|warn|grey,'word','said','should','script','ask'}] for the programs that
    are on this server"""
    plan = list(SERVICES)
    plan[1:1] = [
        ('fpm' + v[6:], 'PHP-FPM %s.%s' % (v[6], v[7:]), [v + FPM_UNIT], FPM[0], 'apache_php_fpm', FPM[1])
        for v in core.php_versions()
    ]
    found = units([unit for p in plan for unit in p[2]])
    out = []
    for key, name, names, script, off, ask in plan:
        have = [x for x in names if found.get(x, {}).get('LoadState') == 'loaded']
        if not have:
            continue
        running = [x for x in have if found[x].get('ActiveState') == 'active']
        enabled = [x for x in have if found[x].get('UnitFileState', '').startswith('enabled')]
        unit = (running or enabled or have)[0]
        p = found[unit]
        # cPanel's own services are never "enabled", cpanel.service wants them
        should = unit in enabled or bool(p.get('WantedBy'))
        if off and turned_off(off):
            should = False
        if key == 'mysql' and guard.remote_db():
            should = False
            script = None
        if unit in ('lshttpd', 'lsws'):
            name = 'LiteSpeed (websites)'
            script = None
        if key.startswith('fpm'):
            should = should and has_pools(unit[: -len(FPM_UNIT)])
        state, word, said = service_state(p, should)
        out.append({
            'key': key,
            'name': name,
            'unit': unit,
            'state': state,
            'word': word,
            'said': said,
            'should': should,
            'script': script if should or p.get('ActiveState') == 'active' else None,
            'ask': ask,
        })
    return out


BEFORE = {'httpd': ['httpd', '-t'], 'exim': ['exim', '-bV'], 'dovecot': ['doveconf', '-n'], 'dns': ['named-checkconf']}


def tests_of(s):
    """Commands that check the settings. A restart with broken ones would end the service."""
    if s['key'].startswith('fpm'):
        return [
            ['/opt/cpanel/%s/root/usr/sbin/php-fpm' % x['unit'][: -len(FPM_UNIT)], '-t']
            for x in services()
            if x['key'].startswith('fpm') and x['script']
        ]
    if s['key'] == 'mysql':
        programs = ('/usr/sbin/mysqld', '/usr/libexec/mysqld', '/usr/sbin/mariadbd')
        return [[p, '--user=mysql', '--verbose', '--help'] for p in programs if os.path.exists(p)][:1]
    if s['key'] == 'dns' and s['unit'] != 'named':
        return []
    return [BEFORE[s['key']]] if s['key'] in BEFORE else []


def runs_again(key, names):
    """Waits up to 30 seconds. It has to run twice in a row, because a service can start and end at once."""
    before = False
    for _try in range(15):
        now = all(core.is_active(x) for x in names)
        if now and key == 'mysql':
            try:
                sql('select 1')
            except Problem:
                now = False
        if now and before:
            return True
        before = now
        time.sleep(2)
    return before


def restart(key):
    """Restarts one service with cPanel's own script and looks whether it really runs afterwards."""
    s = next((x for x in services() if x['key'] == key and x['script']), None)
    if not s:
        raise Problem('This service cannot be restarted here.')
    fpm = key.startswith('fpm')
    held = core.lock('debug')
    try:
        for c in tests_of(s):
            try:
                run(*c, limit=60)
            except Problem as e:
                raise Problem('Nothing was restarted, because the settings of this service have a fault. %s' % e)
        said = ''
        try:
            run(core.SCRIPTS + s['script'], limit=300)
        except Problem as e:
            said = str(e)
        need = [x['unit'] for x in services() if x['key'].startswith('fpm') and x['should']] if fpm else [s['unit']]
        if not runs_again(key, need):
            log, _cut = loose(['journalctl', '-u', s['unit'], '-n', '4', '-o', 'cat', '--no-pager'], 10, 4000)
            raise Problem(
                '%s does not run after the restart. %s %s'
                % (s['name'], said, errors.mask(' '.join(log.split()))[-300:])
            )
        core.record('debug', 'Restarted %s' % ('PHP-FPM' if fpm else s['name']))
        return 'It runs again.' + (' The script said: ' + errors.mask(said)[-200:] if said else '')
    finally:
        held.close()


def pm2_starts(text, now):
    """{id of a program: {'name', 'hour': starts in the last hour, 'day', 'last': online or exited}} from PM2's log"""
    out = {}
    for m in re.finditer(
        r'(?m)^(\d{4})-(\d\d)-(\d\d)T(\d\d):(\d\d):(\d\d): PM2 log: App (?:\[|name:)([\w .@/-]{1,60}?)(?::|'
        r' id:)(\d+)\]? (online|exited)',
        text,
    ):
        at = errors.stamp(*m.groups()[:6])
        h = out.setdefault(m.group(8), {'hour': 0, 'day': 0})
        h.update(name=m.group(7), last=m.group(9))
        if h['last'] == 'online':
            h['hour'] += at > now - 3600
            h['day'] += at > now - 86400
    return out


def pm2_program(pid):
    """(id, name, start time) that PM2 gave to a process, or None if it has ended."""
    try:
        with open('/proc/%d/environ' % pid, 'rb') as f:
            env = f.read(1 << 18).decode('utf-8', 'replace').split('\0')
        with open('/proc/%d/stat' % pid, errors='replace') as f:
            stat = f.read()
        ticks = int(stat[stat.rindex(')') + 2 :].split()[19])
    except (OSError, ValueError, IndexError):
        return None
    env = dict(x.split('=', 1) for x in env if x.startswith(('name=', 'pm_id=')))
    begun = time.time() - uptime() + ticks / os.sysconf('SC_CLK_TCK')
    return env.get('pm_id', ''), env.get('name', ''), begun


def pm2():
    """PM2 of each account, read from its processes and its own log. PM2 itself is not started for this."""
    out = []
    ps = processes()
    now = time.time()
    accounts = core.accounts()
    for pid, p in ps.items():
        try:
            with open('/proc/%d/cmdline' % pid, 'rb') as f:
                cmd = f.read(300).decode('utf-8', 'replace')
            if 'God Daemon' not in cmd or not cmd.startswith('PM2'):
                continue
            u = pwd.getpwuid(p[0])
        except (OSError, KeyError):
            continue
        log = errors.tail(u.pw_dir + '/.pm2/pm2.log', 1 << 20, {p[0]})
        starts = pm2_starts(log[0].decode('utf-8', 'replace') if log else '', now)
        apps = []
        seen = set()
        for child, c in ps.items():
            program = pm2_program(child) if c[5] == pid else None
            if not program:
                continue
            id_, name, begun = program
            h = starts.get(id_, {})
            seen.add(id_)
            apps.append({
                'name': core.hide(name or c[1])[:60],
                'on': True,
                'since': begun,
                'mem': c[3],
                'hour': h.get('hour', 0),
                'day': h.get('day', 0),
            })
        for id_, h in starts.items():
            if id_ not in seen and h['last'] == 'exited' and h['day']:
                apps.append({
                    'name': core.hide(h['name']),
                    'on': False,
                    'since': 0,
                    'mem': 0,
                    'hour': h['hour'],
                    'day': h['day'],
                })
        apps.sort(key=lambda a: a['name'])
        out.append({'user': u.pw_name, 'ours': u.pw_name in accounts, 'apps': apps})
    return sorted(out, key=lambda x: x['user'])


def pm2_user(unit):
    return unit[len('pm2-') : -len('.service')]


def pm2_dead(running):
    """Units of PM2 that should start with the server but do not run. PM2 can also have been started by hand, then
    nothing is wrong."""
    text = loose(['systemctl', 'list-unit-files', 'pm2-*.service', '--no-legend', '--no-pager'], 10)[0]
    names = [l.split()[0] for l in text.splitlines() if l.split()]
    return [
        unit
        for unit, p in units(names).items()
        if p.get('UnitFileState') == 'enabled'
        and p.get('ActiveState') in ('failed', 'inactive')
        and pm2_user(unit) not in running
    ]


def service_row(s, busy):
    said = s['said']
    if s['key'] == 'cpsrvd':
        said += ' It has no button here, because a restart would close this page.'
    controls = ''
    if s['script']:
        word = 'Start' if s['state'] == 'bad' else 'Restart'
        button = ui.button('restart:' + s['key'], word, ask=s['ask'], off=busy, label='Restart ' + s['name'])
        controls = ui.form('debug', button, tab='services')
    return {'name': s['name'], 'badge': ui.pill(s['state'], s['word']), 'text': said, 'controls': controls}


def pm2_row(user, a):
    if a['hour'] >= 10:
        state = ui.pill('bad', 'Keeps restarting')
    elif a['on']:
        state = ui.pill('good', 'Running')
    else:
        state = ui.pill('warn', 'Stopped')
    return [
        user,
        a['name'],
        Html(state),
        core.when(a['since']) if a['since'] else 'Not running',
        size(a['mem']) if a['on'] else '',
        '%d in 1 hour, %d in 24 hours' % (a['hour'], a['day']),
    ]


def pm2_card():
    rows = []
    apps = pm2()
    for p in apps:
        rows += [pm2_row(p['user'], a) for a in p['apps']]
        if not p['apps']:
            rows.append([p['user'], 'PM2 runs without a program', Html(ui.pill('grey', 'Empty')), '', '', ''])
    stopped = Html(ui.pill('bad', 'Stopped'))
    for unit in pm2_dead({p['user'] for p in apps}):
        rows.append([pm2_user(unit), 'PM2 itself', stopped, 'It should start with the server.', '', ''])
    if not rows:
        return ''
    return ui.card(
        'PM2 programs',
        ui.table(['Account', 'Program', 'State', 'Since', 'Memory', 'Starts'], rows)
        + ui.hint('Starts are counted from the log of PM2. A start after a planned restart counts too.'),
    )


def services_tab(f):
    busy = bool((core.job('debug') or {}).get('running'))
    main = []
    behind = []
    for s in sorted(services(), key=lambda s: s['state'] != 'bad'):
        (behind if s['key'] in OWN else main).append(service_row(s, busy))
    out = ui.group(
        'Websites, mail and data',
        ui.items(main) + ui.hint('Memory counts the files that a service keeps ready too.'),
    )
    return out + ui.group('Behind the scenes', ui.items(behind)) + pm2_card()


SLOW = ('slow_query_log', 'long_query_time', 'log_output')
ALIAS = {'slow_query_log': 'log_slow_query', 'long_query_time': 'log_slow_query_time'}


def slowlog():
    r = sql(
        'select @@global.slow_query_log, @@global.long_query_time, @@global.log_output, @@global.slow_query_log_file,'
        ' @@global.datadir'
    )
    if not r or len(r[0]) != 5 or not re.match(r'\d+(\.\d+)?$', r[0][1]):
        raise Problem('The database gave an unexpected answer.')
    r = r[0]
    return {
        'slow_query_log': '1' if r[0] in ('1', 'ON') else '0',
        'long_query_time': '%g' % float(r[1]),
        'log_output': r[2],
        'file': os.path.join(r[4], r[3]),
    }


def cnf_values(t):
    """The lines of [mysqld] in my.cnf that belong to the slow query log: {name: value or None}"""
    now = dict.fromkeys(list(SLOW) + list(ALIAS.values()))
    part = ''
    for l in t.splitlines():
        m = re.match(r'\s*\[([^\]]+)\]', l)
        if m:
            part = m.group(1).strip()
            continue
        m = re.match(r'\s*([\w-]+)\s*(?:=\s*([^#]*?))?\s*(?:#.*)?$', l)
        if m and part == 'mysqld':
            name = m.group(1).replace('-', '_')
            if name in now:
                now[name] = m.group(2) if m.group(2) is not None else '1'
    return now


def use(vals):
    sql('; '.join('set global %s=%s' % (k, "'%s'" % v if k == 'log_output' else v) for k, v in vals.items()))


def cnf_in_use():
    """{name: value} of the last setting in all settings files of the database, with one name for both spellings"""
    names = {new: old for old, new in ALIAS.items()}
    out = {}
    for l in run('my_print_defaults', 'mysqld', 'server', 'mariadb', limit=10).splitlines():
        name, _s, value = l[2:].partition('=')
        name = name.replace('-', '_')
        out[names.get(name, name)] = value
    return out


def slow_write(vals, lines):
    """Writes the lines to my.cnf and uses the values at once, without a restart. Puts both back if one of them
    fails."""
    path = os.path.realpath(MYCNF)
    old = core.text(path)
    now = slowlog()
    was = {k: now[k] for k in vals}
    if not old:
        raise Problem('The settings file %s was not found.' % MYCNF)
    core.rewrite(path, guard.cnf(old, lines))
    try:
        last = cnf_in_use()
        for k, v in vals.items():
            if str(last.get(k)) != str(v):
                raise Problem('Another settings file of the database also sets %s, so it would not last.' % k)
        use(vals)
        got = slowlog()
        if any(got[k] != v for k, v in vals.items()):
            raise Problem('The database did not take the new value.')
    except Exception as e:
        core.rewrite(path, old)
        try:
            use(was)
        except Problem:
            raise Problem(
                'It did not work. The settings file is as before, but the running database may keep the new values'
                ' until its next restart. %s' % e
            )
        raise Problem('Nothing was changed. %s' % e)


def change_lock():
    held = core.lock('debug', wait=False)
    if not held:
        raise Problem('An earlier change is still running. Wait until it has finished.')
    return held


def slow_set(on, secs='2'):
    if secs not in ('1', '2', '5', '10'):
        raise Problem('Choose 1, 2, 5 or 10 seconds.')
    if guard.remote_db():
        raise Problem('WHM uses a database on another server, so this cannot be set here.')
    held = change_lock()
    try:
        now = slowlog()
        before = cnf_values(core.text(os.path.realpath(MYCNF)))
        vals = {'slow_query_log': '1' if on else '0'}
        if on:
            vals['long_query_time'] = secs
        if on and 'FILE' not in now['log_output'].upper():
            vals['log_output'] = 'FILE'
        lines = dict(vals)
        lines.update({ALIAS[k]: None for k in vals if k in ALIAS})
        slow_write(vals, lines)
        core.record(
            'debug',
            'Slow query log turned %s' % ('on, for queries over %s seconds' % secs if on else 'off'),
            'slowlog',
            {'was': {k: now[k] for k in vals}, 'lines': {k: before[k] for k in lines}, 'set': vals},
        )
    finally:
        held.close()


def undo_slow(a):
    held = change_lock()
    try:
        now = slowlog()
        path = os.path.realpath(MYCNF)
        old = core.text(path)
        lines = cnf_values(old)
        if any(now.get(k) != v or lines[k] != v for k, v in a['set'].items()):
            raise Problem('The slow query log was changed again since, so it stays as it is.')
        was = {k: str(v) for k, v in a['was'].items() if k in SLOW}
        if not all(re.match(r'^[\w.,]+$', v) for v in was.values()):
            raise Problem('The kept value is damaged.')
        core.rewrite(path, guard.cnf(old, {k: v for k, v in a['lines'].items() if k in SLOW or k in ALIAS.values()}))
        try:
            use(was)
        except Problem:
            core.rewrite(path, old)
            raise
        return 'The slow query log is as it was before.'
    finally:
        held.close()


def owner(db):
    """The account of a database or database user, from the part before the first underscore."""
    head = db.split('_')[0].lower()
    accounts = core.accounts()
    if not head or '_' not in db and head not in accounts:
        return ''
    return next((u for u in accounts if head in (u, u[:16], u[:8])), '')


def slow_kinds(path):
    """Queries of the slow query log put together by kind. (kinds, was the file cut, its size) or None"""
    got = errors.tail(path, 3 << 20)
    if not got:
        return None
    data, cut, st = got
    kinds = {}
    db = ''
    for entry in re.split(r'(?m)^# User@Host: ', data.decode('utf-8', 'replace'))[1:]:
        cost = re.search(r'Query_time: ([\d.]+)\s+Lock_time: [\d.]+\s+Rows_sent: (\d+)\s+Rows_examined: (\d+)', entry)
        at = re.search(r'(?m)^SET timestamp=(\d+);\n', entry)
        # An entry without a database belongs to the one of the entry before
        base = re.search(r'(?m)^# Thread_id: \d+\s+Schema: (\S*)  ', entry) or re.search(
            r'(?m)^use `?([^`;]+)`?;', entry
        )
        if base:
            db = base.group(1)
        if not cost or not at:
            continue
        query = re.split(r'(?m)^# Time: |^/\S+, Version: ', entry[at.end() :])[0]
        if query.startswith('# administrator'):
            continue
        masked = errors.sqlmask(query)
        g = kinds.setdefault(
            (masked[:2000], db),
            {
                'sql': masked[:600],
                'db': db,
                'n': 0,
                'secs': 0.0,
                'max': 0.0,
                'sent': 0,
                'rows': 0,
                'last': 0,
                'dump': 'SQL_NO_CACHE */' in query[:80],
                'sleep': bool(re.search(r'\b(sleep|benchmark)\s*\(', masked, re.I)),
            },
        )
        g['n'] += 1
        g['secs'] += float(cost.group(1))
        g['max'] = max(g['max'], float(cost.group(1)))
        g['sent'] += int(cost.group(2))
        g['rows'] += int(cost.group(3))
        g['last'] = max(g['last'], int(at.group(1)))
    return sorted(kinds.values(), key=lambda g: -g['secs']), cut, st.st_size


def advice(g):
    if g['dump']:
        return 'This is a full copy of the table, made by a backup. It is normal.'
    if g['sleep']:
        return 'This query waits on purpose. That is a test or an attack on a form of the site.'
    read, sent = g['rows'] // g['n'], g['sent'] // g['n']
    if not re.match(r'\(?select\b', g['sql'], re.I):
        return ''
    if read > 10000 and read > 1000 * max(1, sent):
        if re.search(r'\b(count|sum|avg|min|max|group_concat)\s*\(|\bgroup by\b|\bdistinct\b', g['sql'], re.I):
            return (
                'It goes through {:,} rows each time to count or add up. The site should keep the result for a while'
                ' instead of asking again.'.format(read)
            )
        return (
            'It looks through {:,} rows to return {:,}. A fitting index would avoid that. The developer can check it'
            ' with EXPLAIN.'.format(read, sent)
        )
    if sent > 100000:
        return 'It returns more than 100,000 rows at once. The site should ask for smaller parts.'
    return ''


SYSTEM = "('mysql','information_schema','performance_schema','sys')"


def table_sizes(data):
    """[[database, table, bytes]] of the 25 biggest tables, from the files in the data folder"""
    sizes = {}
    for db in os.scandir(data):
        if not db.is_dir() or db.name in ('mysql', 'performance_schema', 'sys'):
            continue
        for f in os.scandir(db.path):
            name, end = os.path.splitext(f.name)
            if end not in ('.ibd', '.MYD', '.MYI', '.MAD', '.MAI'):
                continue
            key = (db.name, name.split('#')[0])
            try:
                sizes[key] = sizes.get(key, 0) + f.stat(follow_symlinks=False).st_size
            except OSError:
                pass

    def plain(name):
        return re.sub(r'@([0-9a-f]{4})', lambda m: chr(int(m.group(1), 16)), name)

    biggest = sorted(sizes.items(), key=lambda x: -x[1])[:25]
    return [[plain(db), plain(table), n] for (db, table), n in biggest]


def job_tables():
    """Sizes come from the files, so the database has no work with them. The rest is two questions with a time limit."""
    at = time.time()
    data = sql('select @@global.datadir')[0][0]
    big = table_sizes(data) if os.path.isdir(data) and not guard.remote_db() else []
    if 'mariadb' in sql('select version()')[0][0].lower():
        cap = 'set session max_statement_time=60; '
    else:
        cap = 'set session max_execution_time=60000; '
    keyed = sql(
        cap
        + "select distinct table_schema, table_name from information_schema.statistics where index_name='PRIMARY' and"
        " table_schema not in "
        + SYSTEM,
        90,
    )
    keyed = {tuple(r) for r in keyed}
    tables = sql(
        cap
        + "select table_schema, table_name, ifnull(engine,''), ifnull(table_rows,0),"
        " left(replace(ifnull(table_comment,''),'\\n',' '),200) from information_schema.tables where table_type='BASE"
        " TABLE' and table_schema not in "
        + SYSTEM,
        90,
    )
    broken = []
    nokey = []
    for r in tables:
        if len(r) < 5:
            continue
        db, table, engine, rows, comment = r[:5]
        if not engine:
            broken.append([db, table, errors.mask(comment)])
        elif (db, table) not in keyed:
            nokey.append([db, table, int(rows)])
    nokey.sort(key=lambda x: -x[2])
    keep('tables', {'at': at, 'big': big, 'nokey': nokey[:200], 'nokeys': len(nokey), 'broken': broken})
    return '%s without a primary key, %s that cannot be opened.' % (
        many(len(nokey), 'table'),
        many(len(broken), 'table'),
    )


def slow_log_card(s, far, kinds):
    """far: the database is on another server. kinds: the answer of slow_kinds()"""
    on = s['slow_query_log'] == '1'
    secs = s['long_query_time']
    if on and 'FILE' not in s['log_output'].upper():
        now = 'It is on, but it writes to a table and not to a file, so this page cannot read it.'
    else:
        if on:
            now = 'It writes queries that take more than %s seconds to a file.' % secs
        else:
            now = 'It is off, so slow queries are not kept.'
        if kinds:
            now += ' The file has %s.' % size(kinds[2])
    if far:
        form = ui.hint('WHM uses a database on another server, so this cannot be changed here.')
        switch = ''
    else:
        ask = 'Write slow queries to a file from now on? It takes disk space, more with a low number of seconds.'
        choices = [('1', '1 second'), ('2', '2 seconds'), ('5', '5 seconds'), ('10', '10 seconds')]
        form = ui.hint(
            'The database can write down queries that take long. That shows which site needs work. No restart is'
            ' needed, and the setting stays after one. The file grows, so look at its size now and then.'
        ) + ui.acts(
            ui.choose('secs', 'Keep queries over', choices, secs if secs in dict(choices) else '2'),
            ui.button('slow-on', 'Save', ask=ask) if on else '',
        )
        off = 'Stop writing slow queries? The file is kept.'
        switch = ui.toggle('slow-off' if on else 'slow-on', 'Slow query log', on, off if on else ask)
    return ui.form('debug', ui.card('Slow query log', ui.now(now) + form, side=switch), tab='database')


def slow_query_row(g):
    text = g['sql']
    account = owner(g['db'])
    long = len(text) > 160
    return [
        cell(
            ui.esc(text[:160] + ('\u2026' if long else '')),
            ui.now(advice(g)),
            ui.more('Whole query', ui.code(text)) if long else '',
        ),
        (g['db'] or 'Not given') + (' (%s)' % account if account not in ('', g['db']) else ''),
        str(g['n']),
        '{:,.0f} s'.format(g['secs']),
        '%.1f s' % (g['secs'] / g['n']),
        '{:,}'.format(g['rows'] // g['n']),
        core.ago(g['last']),
    ]


def slow_queries_card(kinds, on):
    groups, cut, _size = kinds
    fresh = [g for g in groups if g['last'] > time.time() - 7 * 86400]
    if fresh:
        return ui.card(
            'Slowest kinds of queries',
            ui.hint(
                'From the last 7 days, the longest total time first. Values are replaced by a question mark.%s'
                % (' Only the newest 3 MB of the file were read.' if cut else '')
            )
            + ui.table(
                ['Query', 'Database', 'Times', 'Total', 'Each', 'Rows read each', 'Last'],
                [slow_query_row(g) for g in fresh[:30]],
            ),
        )
    return ui.card('Slowest kinds of queries', ui.hint('No slow query in the last 7 days.')) if on else ''


def tables_cards(t):
    """t: what job_tables() kept, or None"""
    if t:
        said = 'Looked at %s. Damage inside a table that still opens is not found this way.' % core.ago(t['at'])
        if t['broken']:
            said = 'Repair them in WHM > Repair a MySQL Database, after a backup. ' + said
    else:
        said = 'Finds the biggest tables, tables without a primary key and tables that cannot be opened. It only reads.'
    button = ui.button('tables', 'Look at the tables again' if t else 'Look at the tables')
    form = ui.form('debug', ui.hint(said) + ui.acts(button), tab='database')
    if not t:
        return ui.card('Tables', form)
    broken = ui.card(
        'Tables that cannot be opened',
        ui.table(['Database', 'Table', 'The database says'], t['broken'][:50], empty='None.') + form,
        ui.pill('bad', str(len(t['broken']))) if t['broken'] else ui.pill('good', 'None'),
    )
    biggest = ui.card(
        'Biggest tables',
        ui.table(
            ['Database', 'Table', 'On disk'],
            [[db, table, size(n)] for db, table, n in t['big'][:15]],
            empty='The files of the database are not on this server.',
        ),
    )
    nokey = ui.card(
        'Tables without a primary key',
        ui.hint(
            'Changes in them are slower, because the database cannot find a row directly. The developer of the site can'
            ' add one.'
        )
        + ui.table(
            ['Database', 'Table', 'Rows, about'],
            [[db, table, '{:,}'.format(n)] for db, table, n in t['nokey'][:15]],
            empty='None.',
        )
        + (ui.hint('%d more.' % (t['nokeys'] - 15)) if t['nokeys'] > 15 else ''),
    )
    return broken + ui.two(biggest, nokey)


def database_tab(f):
    try:
        s = slowlog()
    except Problem as e:
        return ui.card(
            'Database',
            ui.hint('The database does not answer. %s' % core.hide(e))
            + ui.page_link('debug', 'Look at the services', tab='services'),
            ui.pill('bad', 'No answer'),
        )
    far = guard.remote_db()
    kinds = slow_kinds(s['file']) if 'FILE' in s['log_output'].upper() and not far else None
    out = slow_log_card(s, far, kinds)
    if kinds:
        out += slow_queries_card(kinds, s['slow_query_log'] == '1')
    return out + tables_cards(kept('tables'))


def filesystems():
    """[{'at','type','size','used','free','percent','inodes': percent}] of the disks in this server, without network
    disks"""
    out = {}
    skip = ['-x', 'tmpfs', '-x', 'devtmpfs', '-x', 'squashfs', '-x', 'overlay', '-x', 'iso9660']
    space = loose(['df', '-PlTk'] + skip, 10)[0]  # not run(): df fails when a single mount cannot be read
    for l in space.splitlines()[1:]:
        f = l.split(None, 6)
        if len(f) == 7 and f[0].startswith('/') and f[2].isdigit() and int(f[2]) and f[0] not in out:
            out[f[0]] = {
                'at': f[6],
                'type': f[1],
                'size': int(f[2]) << 10,
                'used': int(f[3]) << 10,
                'free': int(f[4]) << 10,
                'percent': int(f[5].rstrip('%') or 0),
                'inodes': 0,
            }
    for l in loose(['df', '-Pli'] + skip, 10)[0].splitlines()[1:]:
        f = l.split(None, 5)
        if len(f) == 6 and f[0] in out and f[5] == out[f[0]]['at'] and f[4].rstrip('%').isdigit():
            out[f[0]]['inodes'] = int(f[4].rstrip('%'))
    return sorted(out.values(), key=lambda x: -x['size'])


def usage():
    """[[account, MB used, MB limit or 0, files, file limit or 0]], biggest first. From the quota data of cPanel, no
    folder is walked."""
    keys = ('diskused', 'disklimit', 'inodesused', 'inodeslimit')

    def make():
        accounts = whmapi('listaccts', 'want=user,' + ','.join(keys)).get('acct', [])
        return sorted(([a['user']] + [mb(a.get(k)) for k in keys] for a in accounts), key=lambda x: -x[1])

    return core.cached('debug-usage', 600, make)


def du(path):
    m = re.match(r'(\d+)', loose(['nice', '-n', '19', 'ionice', '-c3', 'du', '-sxk', '--', path], 120)[0])
    return int(m.group(1)) << 10 if m else None


PLACES = [
    (
        '/var/log',
        'Logs of the system and Apache',
        'Big single files here mean that a program writes many errors. Find the reason in the Errors tab first.',
    ),
    ('/usr/local/cpanel/logs', 'Logs of cPanel', 'Normal up to a few GB.'),
    ('', 'Databases', 'Never delete files here. The Database tab shows the biggest tables.'),
    ('/tmp', 'Temporary files', 'Files of the last days can be in use.'),
    ('/var/tmp', 'Temporary files that stay after a restart', 'Files of the last days can be in use.'),
    ('/var/cache/dnf', 'Downloaded packages', 'Can be emptied with: dnf clean all'),
    ('/var/spool/exim', 'Waiting mail', 'If it is big, look at the queue on the Mail page.'),
    ('/boot', 'System kernels', ''),
]


def usual_places():
    """[[name, folder, bytes or None, what to know]], like the other functions for job_places()"""
    try:
        data = sql('select @@global.datadir')[0][0].rstrip('/')
    except Problem:
        data = '/var/lib/mysql'
    rows = []
    for path, name, tip in PLACES:
        path = path or data
        if not os.path.isdir(path) or os.path.islink(path):
            continue
        if path == '/boot' and core.has('kernel-core'):
            kernels = loose(['rpm', '-q', 'kernel-core'], 20)[0].split()
            tip = (
                '%s installed. The system keeps the newest ones and removes older ones itself. Never delete the one'
                ' that runs.'
                % many(len(kernels), 'kernel')
            )
        rows.append([name, path, du(path), tip])
    return rows


def backup_place():
    m = re.search(r'(?m)^\s*BACKUPDIR:\s*[\'"]?([^\s\'"]+)', core.text(BACKUPS))
    if not m or not os.path.isdir(m.group(1)):
        return []
    folder = m.group(1)
    total = 0
    unpacked = 0
    for depth in ('/*', '/*/*', '/*/*/*'):
        for path in glob.iglob(folder + depth):
            if re.search(r'\.(tar|gz|tgz|zst)$', path) and not os.path.islink(path):
                try:
                    total += os.path.getsize(path)
                except OSError:
                    pass
            elif re.search(r'/accounts/[^/.]+$', path) and os.path.isdir(path):
                unpacked += 1
    tip = 'WHM > Backup Configuration sets how many are kept.'
    if unpacked:
        folders = many(unpacked, 'backup is', 'backups are')
        tip = '%s stored as folders, their size is not counted. %s' % (folders, tip)
    return [['Backups of cPanel', folder, total, tip]]


def leftover_place():
    patterns = ('/home*/cpmove-*', '/home*/*.BIN_ADMIN_*.tmp', '/home*/cPanelInstall', '/home*/.cpanm')
    left = sorted({path for p in patterns for path in glob.glob(p) if not os.path.islink(path)})
    if not left:
        return []
    names = ', '.join(left[:4])
    if len(left) > 4:
        names += ' and %d more' % (len(left) - 4)
    tip = 'Can be deleted once the account works on this server. Check the date first: a move or backup may be running.'
    return [['Left over from account moves', names, sum(du(p) or 0 for p in left), tip]]


def account_logs_place():
    logs = []
    for user, (home, _uid) in errors.Map().homes().items():
        folder = home + '/logs'
        if os.path.islink(folder):
            continue
        try:
            files = [e for e in os.scandir(folder) if e.is_file(follow_symlinks=False)]
            logs.append([sum(e.stat(follow_symlinks=False).st_size for e in files), user])
        except OSError:
            pass
    logs.sort(reverse=True)
    biggest = ', '.join('%s %s' % (user, size(n)) for n, user in logs[:4] if n)
    tip = 'Biggest: %s.' % biggest if biggest else ''
    return [['Logs in the accounts', 'logs folder of each account', sum(n for n, _user in logs), tip]]


def job_places():
    """The usual places that grow. Homes are not walked here, only the size of the log files directly in ~/logs."""
    rows = usual_places() + backup_place() + leftover_place() + account_logs_place()
    keep('places', {'at': time.time(), 'rows': sorted(rows, key=lambda r: -(r[2] or 0))})
    return 'Done.'


def low(user, *cmd):
    return ['runuser', '-u', user, '--', 'nice', '-n', '19', 'ionice', '-c3'] + list(cmd)


def home_of(user):
    if user not in core.accounts():
        raise Problem('This account does not exist any more.')
    try:
        p = pwd.getpwnam(user)
    except KeyError:
        raise Problem('This account does not exist any more.')
    if p.pw_uid < 100 or not p.pw_dir.startswith('/home'):
        raise Problem('The home folder of this account is in an unusual place.')
    return p.pw_dir


def job_look(user):
    home = home_of(user)

    def listed(text, separator, unit):
        """[[bytes, path below the home]] from lines of size, tab and path"""
        found = [x.split('\t', 1) for x in text.split(separator) if re.match(r'\d+\t/', x)]
        return sorted(([int(n) * unit, core.hide(path[len(home) :] or '/')] for n, path in found), reverse=True)

    text, cut = loose(low(user, 'du', '-xk', '-t', '10M', '--max-depth=4', '--', home), 1500)
    dirs = listed(text, '\n', 1024)
    find = low(user, 'find', home, '-xdev', '-type', 'f', '-size', '+50M', '-printf', '%s\t%p\\0')
    text, cut_too = loose(find, 1500)
    if not dirs and cut:
        raise Problem('The account is too big to be counted in 25 minutes.')
    keep(
        'look',
        {
            'at': time.time(),
            'user': user,
            'dirs': dirs[:40],
            'files': listed(text, '\0', 1)[:25],
            'cut': cut or cut_too,
        },
    )
    return 'The biggest folders of %s are listed below.' % user


CODE_FILES = ('*.php', '*.phtml', '*.phar', '*.php[3-8]', '*.js', '*.cgi', '*.pl', '.htaccess', '.user.ini')


def any_of(test, values):
    """Arguments of find: test value -o test value ..."""
    return [x for v in values for x in ('-o', test, v)][1:]


def find_changed(home, days):
    """The find command of job_changed(). Folders that the account itself cannot read are printed with a dash."""
    skip = any_of('-path', [home + '/' + d for d in ('mail', '.cagefs', '.cpanel', 'tmp', 'logs')])
    skip += ['-o'] + any_of('-name', ['node_modules', '.git'])
    cmd = ['find', home, '-xdev', '('] + skip + [')', '-prune']
    cmd += ['-o', '-type', 'd', '!', '-readable', '-printf', '-\t-\t0\t%p\\0', '-prune']
    cmd += ['-o', '-type', 'f', '('] + any_of('-iname', CODE_FILES) + [')', '-ctime', '-' + days]
    return cmd + ['-printf', '%C@\t%T@\t%s\t%p\\0']


def is_odd(path):
    """PHP in a folder where only pictures or styles belong"""
    return bool(re.search(r'(?i)/(uploads|images?|cache|css|fonts?)/.*\.(php\d?|phtml|phar)$', path))


def job_changed(user, days):
    """By the time the system notes itself (ctime), because the date of a file can be set back by anybody who can
    write it."""
    if days not in ('1', '3', '7'):
        raise Problem('Choose 1, 3 or 7 days.')
    home = home_of(user)
    text, cut = loose(low(user, *find_changed(home, days)), 900, 20 << 20)
    rows = []
    closed = []
    for line in text.split('\0'):
        f = line.split('\t', 3)
        if len(f) != 4:
            continue
        path = f[3][len(home) :]
        if f[0] == '-':
            closed.append(errors.mask(path)[:200])
        else:
            rows.append([float(f[0]), float(f[1]), int(f[2]), path])
    rows.sort(reverse=True)
    pick = [r for r in rows if is_odd(r[3])][:100]
    pick += [r for r in rows if not is_odd(r[3])][: 300 - len(pick)]
    pick.sort(reverse=True)
    keep(
        'changed',
        {
            'at': time.time(),
            'user': user,
            'days': days,
            'n': len(rows),
            'cut': cut,
            'shut': closed[:20],
            'rows': [[int(c), int(m), n, core.hide(path)[:300], is_odd(path)] for c, m, n, path in pick],
        },
    )
    return '%s changed in %s.' % (many(len(rows), 'code file'), many(int(days), 'day'))


def disk_stats():
    return ui.three(*[
        ui.stat(
            x['at'],
            '%d%%' % x['percent'],
            '%s of %s free. File entries: %d%% used.' % (size(x['free']), size(x['size']), x['inodes']),
            grade(max(x['percent'], x['inodes']), 85, 90),
            x['percent'],
        )
        for x in filesystems()[:9]
    ])


def places_card(places):
    """places: what job_places() kept, or None"""
    if places:
        said = 'Measured %s. Nothing is deleted here.' % core.ago(places['at'])
        table = ui.table(
            ['Place', 'Folder', 'Size', 'Good to know'],
            [[name, at, 'Took too long' if n is None else size(n), tip] for name, at, n, tip in places['rows']],
        )
    else:
        said = (
            'Measures logs, databases, temporary files, backups and leftovers of account moves. It runs in the'
            ' background with low priority.'
        )
        table = ''
    button = ui.button('places', 'Measure again' if places else 'Measure now')
    return ui.card('Places that often grow', table + ui.form('debug', ui.hint(said) + ui.acts(button), tab='disk'))


def account_usage():
    try:
        rows = usage()
    except Problem:
        return ui.hint('cPanel gave no answer about the accounts. Reload this page in a minute.')
    if rows and not any(r[1] for r in rows):
        return ui.hint(
            'Disk quotas seem to be off, so the use of each account is not known. WHM > Initial Quota Setup turns them'
            ' on.'
        )
    cells = []
    for user, disk, disk_most, files, files_most in rows[:200]:
        limit = 'No limit'
        if disk_most:
            percent = 100 * disk / disk_most
            limit = cell(ui.esc(size(disk_most << 20)), ' ', ui.pill(grade(percent, 85, 90), '%d%%' % percent))
        count = '{:,}'.format(files) + (' of {:,}'.format(files_most) if files_most else '')
        cells.append([user, size(disk << 20), limit, count])
    said = 'From the quota data of cPanel, at most 10 minutes old.'
    if len(rows) > 200:
        said += ' These are the 200 biggest of %d accounts.' % len(rows)
    return ui.table(['Account', 'Used', 'Limit', 'Files'], cells, 'Search accounts') + ui.hint(said)


def big_folders(users, k):
    """k: what job_look() kept, or {}"""
    out = ui.form(
        'debug',
        ui.hint('Counts the folders of one account in the background, as that account and with low priority.')
        + ui.acts(ui.choose('user', 'Account', users, k.get('user', '')), ui.button('look', 'Find big folders')),
        tab='disk',
    )
    if not k:
        return out
    end = '. Not everything could be counted.' if k['cut'] else '.'
    dirs = [[path, size(n)] for n, path in k['dirs'][:20]]
    files = [[path, size(n)] for n, path in k['files']]
    return (
        out
        + ui.now('%s, counted %s%s' % (k['user'], core.ago(k['at']), end))
        + ui.table(['Folder', 'Size'], dirs, empty='No folder over 10 MB.')
        + ui.more('Files over 50 MB', ui.table(['File', 'Size'], files, empty='None.'))
    )


def changed_note(changed, dated, odd):
    if odd:
        return 'PHP in a folder for pictures or uploads. Look at it.'
    if changed - dated > 86400:
        return 'Its own date is older (%s): copied, unpacked or set back.' % core.when(dated)
    return ''


def changed_files(users, k):
    """k: what job_changed() kept, or {}"""
    out = ui.form(
        'debug',
        ui.hint(
            'Lists PHP, JavaScript and .htaccess files that changed. Useful after an attack: files you did not change'
            ' yourself are suspicious.'
        )
        + ui.acts(
            ui.choose('user', 'Account', users, k.get('user', '')),
            ui.choose('days', 'Changed in', [('1', '1 day'), ('3', '3 days'), ('7', '7 days')], k.get('days', '3')),
            ui.button('changed', 'Find changed files'),
        ),
        tab='disk',
    )
    if not k:
        return out
    said = '%s, looked %s: %s changed in %s' % (
        k['user'],
        core.ago(k['at']),
        many(k['n'], 'file'),
        many(int(k['days']), 'day'),
    )
    if k['n'] > len(k['rows']):
        said += ', %d shown' % len(k['rows'])
    said += '. It was too much, so the list is not complete.' if k['cut'] else '.'
    rows = [
        [path, core.when(changed), size(n), changed_note(changed, dated, odd)]
        for changed, dated, n, path, odd in k['rows']
    ]
    out += ui.now(said) + ui.table(['File', 'Changed', 'Size', 'Note'], rows, 'Search files', 'None.')
    if k.get('shut'):
        out += ui.hint(
            'These folders are closed even for the account itself, so nothing in them was looked at: %s.'
            % ', '.join(k['shut'])
        )
    return out + ui.hint('Not looked at: mail, tmp, logs, .cpanel, .cagefs, node_modules and .git.')


def disk_tab(f):
    users = [(u, u) for u in sorted(core.accounts())]
    return (
        disk_stats()
        + places_card(kept('places'))
        + ui.card('Accounts', account_usage())
        + ui.card('Big folders of one account', big_folders(users, kept('look') or {}))
        + ui.card('Code files that changed lately', changed_files(users, kept('changed') or {}))
    )


IPV6 = r'(?<![\w:])(?=[0-9a-fA-F]*:[0-9a-fA-F:]*:)(?=[0-9a-fA-F:]*(?:::|(?::[0-9a-fA-F]+){4}))[0-9a-fA-F:]+(?![\w])'


def masker():
    """A function that takes the names of accounts and sites, addresses and folders out of a text."""
    acc = {}
    site = {}
    for i, u in enumerate(sorted(core.accounts()), 1):
        for k in {u, u[:16], u[:8]}:
            acc.setdefault(k, 'account%d' % i)
    for i, s in enumerate(core.sites(), 1):
        site[s['domain']] = 'site%d.example' % i
        site[re.sub(r'\W', '_', s['domain'])] = 'site%d.example' % i
    site[socket.gethostname().lower()] = 'this-server'

    def word(m):
        """A name of a site, also with something before or after it, or a name that starts with an account"""
        t = m.group(0)
        l = t.lower().strip('._-')
        if l in site:
            return site[l]
        parts = l.split('.')
        for i in range(1, len(parts)):
            before, after = '.'.join(parts[:i]), '.'.join(parts[i:])
            if after in site:
                return site[after]
            if before in site:
                return site[before] + '.' + after
        if l in acc:
            return acc[l]
        head = re.split(r'[_.-]', l)[0]
        return acc[head] + '_name' if head in acc else t

    def folder(m):
        """/home/account3/.../file"""
        user, below = m.groups()
        last = '/.../' + below.rstrip('/').rpartition('/')[2] if below and below != '/' else ''
        return '/home/' + acc.get(user, 'other') + last

    def mask(t):
        t = re.sub(r'https?://[^\s"\'<>)]+', '[link]', t)
        t = re.sub(r'/home\d*/([a-z][a-z0-9_-]*)(/[^\s:,\'"()]*)?', folder, t)
        t = re.sub(r'(?<![\w.])\d{1,3}(?:\.\d{1,3}){3}(?![\w.]*\w)|' + IPV6, '[address]', t)
        return re.sub(r'[A-Za-z0-9][\w.-]*', word, t)

    return mask


def report_versions():
    def ask(*c):
        try:
            return run(*c, limit=15).strip()
        except Problem as e:
            return 'not known (%s)' % e

    try:
        database = sql('select version()')[0][0]
    except (Problem, LookupError):
        database = 'not known'
    s = core.specs()
    apache = re.search(r'Apache/[\d.]+', ask('httpd', '-v'))
    phps = ', '.join(re.sub(r'ea-php(\d)(\d+)', r'\1.\2', v) for v in core.php_versions())
    return [
        '== Versions',
        'WeAreBoss: ' + (core.text(core.HOME + '/VERSION').strip() or 'not known'),
        'System: ' + s['os'],
        'Kernel: ' + os.uname().release,
        'cPanel: ' + s['cpanel'],
        'Apache: ' + (apache.group(0) if apache else 'not known'),
        'PHP: ' + (phps or 'none'),
        'Database: ' + database,
        'Accounts: %d, sites: %d' % (len(core.accounts()), len(core.sites())),
    ]


def report_resources():
    mem = meminfo()
    swap = mem.get('SwapTotal', 0)
    load = ' '.join(core.text('/proc/loadavg').split()[:3])
    lines = [
        '== Resources',
        'CPU threads: %d, load: %s' % (os.cpu_count() or 1, load),
        'Memory: %s, free: %s' % (size(mem.get('MemTotal', 0)), size(mem.get('MemAvailable', 0))),
        'Swap: %s, used: %s' % (size(swap), size(swap - mem.get('SwapFree', 0))),
        'Running for: %d days' % (uptime() // 86400),
    ]
    for x in filesystems():
        lines.append(
            'Disk %s (%s): %d%% of %s used, file entries %d%%'
            % (x['at'], x['type'], x['percent'], size(x['size']), x['inodes'])
        )
    return lines


def report_services(names):
    lines = ['== Services'] + ['%s: %s. %s' % (x['name'], x['word'], x['said']) for x in services()]
    for p in pm2():
        apps = []
        for i, a in enumerate(p['apps'], 1):
            name = a['name'] if names else 'program %d' % i
            apps.append('%s %s (%d starts in 24 hours)' % (name, 'running' if a['on'] else 'stopped', a['day']))
        lines.append('PM2 of %s: %s' % (p['user'], ', '.join(apps) or 'no programs'))
    return lines


def report_errors():
    r = found()
    groups = [g for g in r['groups'] if g['n'][1]]
    top = groups[:40]
    sources = dict(errors.SOURCES)
    lines = ['== Errors of the last 24 hours, the %d most important of %d kinds' % (len(top), len(groups))]
    for g in top:
        where = g['site'] or g['user'] or 'server'
        lines.append('%dx %s, %s, %s: %s' % (g['n'][1], PILL[g['level']][1], sources[g['src']], where, short(g, 300)))
    if r['cut'] or r['left']:
        lines.append(
            'Not everything was read: %d files only in part, %d files not at all.' % (len(r['cut']), r['left'])
        )
    return lines


def report(names=False):
    lines = ['WeAreBoss support report', time.strftime('%Y-%m-%d %H:%M %z')]
    for part in (report_versions(), report_resources(), report_services(names), report_errors()):
        lines += [''] + part
    text = errors.mask('\n'.join(lines))
    if names:
        return text
    # The masker would take some version numbers for addresses
    versions, title, rest = text.partition('== Resources')
    return versions + title + masker()(rest)


def report_tab(f):
    names = f.get('names') == '1'
    head = ui.card(
        'Support report',
        ui.hint(
            'A text about this server for somebody who helps you: versions, resources, services and the errors of the'
            ' last 24 hours. Passwords, tokens and email addresses are hidden. Read it before you send it.'
        )
        + ui.form(
            'debug',
            ui.acts(
                ui.check(
                    'names',
                    'With names',
                    'Shows the names of accounts and sites, addresses and folders. Without it they are replaced by'
                    ' numbers.',
                    names,
                )
            )
            + ui.acts(ui.button('report', 'Make the report', main=True)),
            tab='report',
        ),
    )
    return head + (
        ui.card('Your report', ui.hint('Click into the text, mark it and copy it.') + ui.code(report(names)))
        if f.get('make') == '1'
        else ''
    )


def do_it(do, f):
    """A button was pressed. Returns the page to load."""
    q = lambda **k: 'debug' + ''.join('&%s=%s' % (a, ui.quote(b)) for a, b in k.items())
    if do == 'filter':
        return q(
            tab='errors',
            hours=f.get('hours', ''),
            src=f.get('src', ''),
            site=f.get('site', ''),
            level=f.get('level', ''),
            q=f.get('q', '')[:100],
        )
    if do == 'refresh':
        found(True)
        return q(tab='errors')
    if do == 'clear':
        start('errors', 'Clear all errors', 'clear')
        return q(tab='errors')
    if do == 'deep':
        start('errors', 'Read more of the logs', 'errors')
        return q(tab='errors')
    if do == 'check':
        return q(tab='site', domain=known_site(f.get('domain'))['domain'])
    if do == 'again':
        return q(tab='slow')
    if do.startswith('restart:'):
        s = next((x for x in services() if x['key'] == do[8:] and x['script']), None)
        if not s:
            raise Problem('This service cannot be restarted here.')
        start('services', 'Restart ' + ('PHP-FPM' if s['key'].startswith('fpm') else s['name']), 'restart', s['key'])
        return q(tab='services')
    if do == 'slow-on':
        slow_set(True, f.get('secs', ''))
        return q(tab='database', done='1')
    if do == 'slow-off':
        slow_set(False)
        return q(tab='database', done='1')
    if do == 'tables':
        start('database', 'Look at the tables', 'tables')
        return q(tab='database')
    if do == 'places':
        start('disk', 'Measure the usual places', 'places')
        return q(tab='disk')
    if do == 'look':
        u = account(f)
        start('disk', 'Count the folders of ' + u, 'look', u)
        return q(tab='disk')
    if do == 'changed':
        u = account(f)
        d = f.get('days', '')
        if d not in ('1', '3', '7'):
            raise Problem('Choose 1, 3 or 7 days.')
        start('disk', 'Find changed files of ' + u, 'changed', u, d)
        return q(tab='disk')
    if do == 'report':
        return q(tab='report', make='1', names='1' if f.get('names') else '0')
    raise Problem('Unknown button.')


SHOW = {
    'errors': errors_tab,
    'site': site_tab,
    'slow': slow_tab,
    'services': services_tab,
    'database': database_tab,
    'disk': disk_tab,
    'report': report_tab,
}


def page(req):
    f = {k: v if isinstance(v, str) else '' for k, v in req['form'].items()}
    tab = f.get('tab') if f.get('tab') in SHOW else 'errors'
    if req['do']:
        return {'go': do_it(req['do'], f)}
    j = core.job('debug')
    mine = j and j.get('steps') and j['steps'][0].get('tab') == tab
    out = {'tab': tab, 'html': ui.progress(j) if mine else ''}
    if tab == 'database' and f.get('done'):
        out['ok'] = 'Saved. It works now, without a restart.'
    try:
        out['html'] += SHOW[tab](f)
    except Problem as e:
        out['bad'] = core.hide(e)
        out['html'] += SHOW[tab]({}) if tab == 'site' else ''
    return out


def disk_issues(x):
    out = []
    # Other ids would send the alerts for these disks again
    if x['percent'] >= 85:
        out.append((
            'disk-spac-' + x['at'],
            'bad' if x['percent'] >= 90 else 'warn',
            'The disk %s is %d%% full' % (x['at'], x['percent']),
            '%s are free. A full disk stops databases and mail.' % size(x['free']),
        ))
    if x['inodes'] >= 85:
        out.append((
            'disk-file-' + x['at'],
            'bad' if x['inodes'] >= 90 else 'warn',
            'The disk %s has few file entries left (%d%% used)' % (x['at'], x['inodes']),
            'When none are left, no new file can be saved, even with free space.',
        ))
    return out


def issues():
    out = []
    add = lambda *a, **k: out.append(core.issue(*a, page='debug', **k))
    for s in services():
        if s['state'] == 'bad':
            add('service-' + s['key'], 'bad', '%s is stopped' % s['name'], s['said'], tab='services')
    apps = pm2()
    for unit in pm2_dead({p['user'] for p in apps}):
        add(
            'pm2-' + unit,
            'bad',
            'PM2 of %s is stopped' % pm2_user(unit),
            'It should start with the server, but it does not run.',
            tab='services',
        )
    for x in filesystems():
        for issue in disk_issues(x):
            add(*issue, tab='disk')
    r = found()
    now, usual = r['rise']
    if time.time() - r['at'] < 1800 and now >= 20 and now > 5 * max(1, usual):
        add(
            'php-rise',
            'warn',
            'Many more PHP errors than usual',
            '%d serious PHP errors in the last hour. Usual are about %d.' % (now, usual),
            tab='errors',
            hours='1',
            src='php',
        )
    for p in apps:
        for a in p['apps']:
            if a['hour'] >= 10:
                add(
                    'pm2-%s-%s' % (p['user'], a['name']),
                    'bad',
                    'A PM2 program of %s keeps restarting' % p['user'],
                    '%s started %d times in the last hour.' % (a['name'], a['hour']),
                    tab='services',
                )
    t = kept('tables') or {}
    crashed = any(g['known'] == 'dbcrash' and g['n'][1] and g['src'] == 'db' for g in r['groups'])
    if crashed or t.get('broken') and time.time() - t['at'] < 86400:
        add(
            'tables',
            'bad',
            'A database table was reported as damaged',
            'This was seen in the last 24 hours. If it is not repaired yet, do it in WHM > Repair a MySQL Database,'
            ' after a backup.',
            tab='database',
        )
    return out


JOBS = {
    'errors': job_errors,
    'clear': job_clear,
    'restart': restart,
    'tables': job_tables,
    'places': job_places,
    'look': job_look,
    'changed': job_changed,
}
UNDO = {'slowlog': undo_slow}
if __name__ == '__main__':
    core.serve(page, issues=issues, jobs=JOBS, undo=UNDO)
