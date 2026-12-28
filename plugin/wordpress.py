#!/usr/libexec/platform-python -B
"""WeAreBoss: every WordPress site, its updates, plugins, themes and switches, and new sites. WP Toolkit does the work,
and WP-CLI runs through it as the account. Everything a site says about itself is untrusted.
Commands besides page, issues, job and undo: cron (the daily look) | off (removes the schedule)"""

import core, ui, sites
from core import Problem, run, read, save, put, lock, log, text, many, ago
from sites import soft, older, names, known, H
import os, re, pwd, json, time, glob, random, secrets, string
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import urlsplit, quote

ME = core.HOME + '/wordpress.py'
WPT = '/usr/local/bin/wp-toolkit'
CRON = '/etc/cron.d/weareboss-wordpress'
LIST = core.DIR + '/wordpress-list.json'
LAST = core.DIR + '/wordpress-look.json'
FOUND = core.DIR + '/wordpress-found.json'
PEND = core.DIR + '/wordpress-pending.json'
ONCE = core.DIR + '/wordpress-once.json'
COPIES = '.weareboss-wordpress'
PY = '/usr/libexec/platform-python'
ROWS = 100
KEEP = 3
RECENT = 26 * 3600
MANY = 5
SLUG = r'^[A-Za-z0-9_][\w.-]{0,100}$'
VERSION = r'^\d[\w.+-]{0,30}$'
LOGIN = r'^[A-Za-z0-9_][\w .@-]{0,59}$'
FILE = r'^[A-Za-z0-9_][\w.@:+-]{0,200}$'
FOLDER = r'^(/[A-Za-z0-9_][A-Za-z0-9._-]{0,60}){0,3}$'
SKIP = ('--skip-plugins', '--skip-themes')
pause = time.sleep


def tool(*args, limit=60):
    """Runs WP Toolkit. A site can print without end, so only the first part of the answer is read."""
    cut = '"$@" 2>&1 | head -c 16000000'
    try:
        return run('bash', '-o', 'pipefail', '-c', cut, 'wpt', WPT, *args, limit=limit)
    except Problem as e:
        t = re.sub(r'\[error\].*?(\[/error\]|\Z)', ' ', str(e), flags=re.S)
        if 'took too long' in t:
            raise Problem('WP Toolkit did not finish in time.')
        said = re.findall(r'Error: *([^\n]+)', t)
        if not said and re.search(r'\.php\(\d+\)|#\d+ ', t):
            log('WordPress: ' + core.hide(t)[-300:])
            raise Problem('WP Toolkit stopped with an error of its own. The end of it is in /var/log/weareboss.log.')
        said = said or [t.replace('bash:', '', 1)]
        raise Problem(' '.join(core.hide(said[-1]).split())[:300] or 'WP Toolkit gave an error without a reason.')


def wp(s, *args, limit=60, skip=False):
    """One WP-CLI command, run by WP Toolkit as the account. skip leaves out plugins and themes, for a broken site."""
    return tool('--wp-cli', '-instance-id', str(s['id']), '--', *args, *(SKIP if skip else ()), limit=limit)


def data(out, sort):
    """The JSON in an answer. Warnings of PHP can stand before it."""
    for m in list(re.finditer(r'(?m)^[\[{]', out))[:50]:
        try:
            v = json.JSONDecoder().raw_decode(out, m.start())[0]
        except (ValueError, RecursionError):
            continue
        if isinstance(v, sort):
            return v
    raise Problem('The answer was not readable.')


def word(v, n=80):
    return ' '.join(re.sub(r'[\x00-\x1f\x7f-\x9f\u200b-\u200f\u2028-\u202e\u2066-\u2069]', ' ', str(v or '')).split())[
        :n
    ]


def fits(rx, v):
    return v if isinstance(v, str) and re.match(rx + r'(?!\n)', v) else ''


def alone():
    f = lock('wordpress', False)
    if not f:
        raise Problem('Another change is still running. Try again in a moment.')
    return f


# ---- The list of sites


def docroots():
    """{folder: site}. An alias or a subdomain stands for a folder only if no other site does."""
    by = {}
    for s in sorted(known(), key=lambda s: (s['kind'] == 'parked', s['kind'] == 'sub')):
        by.setdefault(s['root'].rstrip('/'), s)
    return by


def place(path, roots):
    """(site of the server, folder below it) for a folder, or (None, '')"""
    root = path
    while root.count('/') > 1:
        if root in roots:
            return roots[root], path[len(root) :]
        root = root.rpartition('/')[0]
    return None, ''


def own_link(url, user, host, by):
    """A link that the site gave, if it leads to a domain of the same account"""
    try:
        u = urlsplit(url if isinstance(url, str) else '')
        name = (u.hostname or '').lower()
        port = u.port
    except ValueError:
        return ''
    owner = by.get(sites.bare(name))
    if u.scheme not in ('http', 'https') or port or not owner or owner['user'] != user:
        return ''
    return '%s://%s%s' % (u.scheme, name, quote(u.path[:300], safe='/%~._-'))


def tidy_site(x, roots, by):
    path = x.get('fullPath')
    if not isinstance(x.get('id'), int) or x['id'] < 1 or not isinstance(path, str) or x.get('hidden'):
        return None
    path = os.path.normpath(path)
    at, sub = place(path, roots)
    s = {
        'id': x['id'],
        'guid': word(x.get('guid')),
        'path': path,
        'title': word(x.get('name')),
        'v': fits(VERSION, x.get('version')),
        'broken': bool(x.get('broken')),
        'infected': bool(x.get('infected')),
        'alive': x.get('alive') is not False,
        'user': at['user'] if at else '',
        'domain': at['domain'] if at else '',
        'sub': sub,
        'plugins': parts(x.get('plugins')),
        'themes': parts(x.get('themes')),
    }
    if at:
        home = own_link(x.get('siteUrl'), at['user'], at['domain'], by)
        host = sites.bare(urlsplit(home).hostname or '')
        if host in by and by[host]['root'].rstrip('/') == at['root'].rstrip('/'):
            s['domain'] = host
        s['url'] = home or 'http://%s%s/' % (at['domain'], quote(sub))
        s['login'] = own_link(x.get('loginUrl'), at['user'], at['domain'], by) or s['url'].rstrip('/') + '/wp-login.php'
    s['name'] = (s['domain'] + s['sub'])[:200] or word(path, 200)
    return s


def parts(v):
    """Plugins or themes in the form of WP Toolkit ({slug: {...}}) or of WP-CLI ([{...}]), with only what is used"""
    rows = v if isinstance(v, list) else [dict(p, name=k) for k, p in v.items() if isinstance(p, dict)] if v else []
    out = []
    for p in rows[:400]:
        if not isinstance(p, dict):
            continue
        slug = word(p.get('name'), 100)
        status = word(p.get('status'), 20)
        if not slug or status in ('must-use', 'dropin'):
            continue
        new = fits(VERSION, p.get('update_version'))
        out.append({
            'slug': slug,
            'title': word(p.get('title')) or slug,
            'v': fits(VERSION, p.get('version')),
            'new': new if new != p.get('version') else '',
            'on': status.startswith('active'),
            'net': status == 'active-network',
            'auto': p.get('auto_update') == 'on' or p.get('autoUpdates') is True,
        })
    return sorted(out, key=lambda p: (not p['on'], p['title'].lower()))


def listing(fresh=False, age=600, limit=60):
    """Every WordPress site that WP Toolkit knows, with the updates it has seen"""
    c = read(LIST, {})
    if not fresh and c.get('at', 0) > time.time() - age:
        return c['sites']
    try:
        raw = data(tool('--list', '-plugins', '-themes', '-format', 'json', limit=limit), list)
    except Problem:
        if fresh or 'sites' not in c:
            raise
        return c['sites']
    roots = docroots()
    by = {s['domain']: s for s in known()}
    all_ = [tidy_site(x, roots, by) for x in raw[:5000] if isinstance(x, dict)]
    all_ = sorted([s for s in all_ if s], key=lambda s: s['name'])
    save(LIST, {'at': time.time(), 'sites': all_})
    return all_


def newest():
    """The current WordPress version that WP Toolkit knows"""

    def make():
        return fits(VERSION, data(tool('--versions', '-format', 'json', limit=20), list)[0])

    return soft(lambda: core.cached('wordpress-newest', 6 * 3600, make), '')


def one(id, guid='', fresh=False):
    s = next((s for s in listing(fresh) if str(s['id']) == str(id)), None)
    if not s or guid and s['guid'] != guid:
        raise Problem('This WordPress site is not in the list any more.')
    return s


def workable(s):
    """The site row of the server, after a check that the folder belongs to the account"""
    at = next((d for d in known() if d['domain'] == s['domain'] and d['user'] == s['user']), None)
    if not at:
        raise Problem('This folder belongs to no domain of this server, so it is left alone.')
    if at['off']:
        raise Problem('The account is suspended.')
    home = home_of(s['user'])
    if not re.match(r'^/[\w./-]+$', home) or not s['path'].startswith(home + '/'):
        raise Problem('The site is outside the home folder of its account, so it is left alone.')
    return at


def home_of(user):
    try:
        return pwd.getpwnam(user).pw_dir.rstrip('/')
    except KeyError:
        raise Problem('Unknown account.')


# ---- One site, asked directly


def note_file(id):
    return '%s/wordpress-%d.json' % (core.DIR, id)


def seen(s, age=RECENT):
    """What the site itself said last, or {}"""
    f = read(note_file(s['id']), {})
    return f if f.get('guid') == s['guid'] and f.get('at', 0) > time.time() - age else {}


FIELDS = '--fields=name,title,status,version,update_version,auto_update'


def ask_parts(s, kind):
    """(plugins or themes, why the site could not start)"""
    cmd = (kind, 'list', FIELDS, '--format=json')
    try:
        return parts(data(wp(s, *cmd, limit=40), list)), ''
    except Problem as e:
        why = str(e)
    return soft(lambda: parts(data(wp(s, *cmd, limit=40, skip=True), list)), None), why


def ask_core(s):
    offers = [o for o in data(wp(s, 'core', 'check-update', '--format=json', limit=40), list) if isinstance(o, dict)]
    found = [(fits(VERSION, o.get('version')), o.get('update_type')) for o in offers[:20]]
    found = [(v, t) for v, t in found if v]
    new = ''
    for v, _t in found:
        if not new or older(new, v):
            new = v
    minor = next((v for v, t in found if t == 'minor'), '')
    return {'new': new, 'minor': minor if minor != new else ''}


def ask_admins(s):
    said = data(wp(s, 'user', 'list', '--role=administrator', '--field=user_login', '--format=json', limit=30), list)
    return [a for a in said[:200] if fits(LOGIN, a)]


def ask_info(s):
    d = data(tool('--info', '-instance-id', str(s['id']), '-format', 'json', limit=30), dict)
    return {'v': fits(VERSION, d.get('version')), 'public': d.get('blog_public'), 'forced': word(d.get('forceUpdates'))}


def ask_backups(s):
    """[(file, size and day as text)]. The answer has no documented form, so a name is searched in it."""
    out = []
    said = data(tool('--backup', '-instance-id', str(s['id']), '-operation', 'list', '-format', 'json', limit=30), list)
    for x in said[:200]:
        d = x if isinstance(x, dict) else {'filename': x}
        d = {re.sub(r'[^a-z]', '', str(k).lower()): v for k, v in d.items()}
        name = next((d[k] for k in ('filename', 'file', 'name') if fits(FILE, d.get(k))), '')
        size = d.get('size') if isinstance(d.get('size'), int) else d.get('filesize')
        made = word(d.get('date') or d.get('created') or d.get('createdat'), 40)
        if name:
            out.append([name, core.size(size) if isinstance(size, int) and 0 <= size < 1 << 60 else '', made])
    return out


def facts(s, full=True, age=0):
    """Asks the site about itself and keeps the answer. A part that cannot be read is None."""
    old = seen(s, age) if age else {}
    if old and (old.get('full') or not full):
        return old
    asks = {
        'plugins': lambda: ask_parts(s, 'plugin'),
        'themes': lambda: ask_parts(s, 'theme'),
        'core': lambda: ask_core(s),
        'info': lambda: ask_info(s),
    }
    if full:
        asks.update(
            debug=lambda: flag(s, 'WP_DEBUG'),
            admins=lambda: ask_admins(s),
            backups=lambda: ask_backups(s),
            maint=lambda: helper(s, 'maint')['on'],
        )
    with ThreadPoolExecutor(6 if full else 2) as pool:
        got = dict(zip(asks, pool.map(lambda ask: soft(ask, None), asks.values())))
    plugins, why = got.pop('plugins') or (None, '')
    f = dict(got, plugins=plugins, themes=(got['themes'] or (None,))[0], why=why)
    f.update(got.pop('info') or {'v': s['v'], 'public': None, 'forced': ''})
    f.pop('info')
    f.update(guid=s['guid'], at=int(time.time()), full=full)
    save(note_file(s['id']), f)
    return f


def view(s):
    """The site with the newest facts: its own if they are recent, or else those of WP Toolkit"""
    f = seen(s)
    known_new = newest()
    v = f.get('v') or s['v']
    core_ = f.get('core') or {'new': known_new if v and known_new and older(v, known_new) else '', 'minor': ''}
    lists = {k: f[k] if f.get(k) is not None else s[k] for k in ('plugins', 'themes')}
    return dict(
        s,
        v=v,
        new=core_['new'],
        minor=core_['minor'],
        why=f.get('why', ''),
        at=f.get('at', 0),
        maint=f.get('maint'),
        **lists,
    )


def waiting(s):
    """[{'kind', 'slug', 'title', 'v', 'new'}] for a site from view()"""
    out = [{'kind': 'core', 'slug': 'core', 'title': 'WordPress', 'v': s['v'], 'new': s['new']}] if s['new'] else []
    for kind in ('plugin', 'theme'):
        out += [dict(p, kind=kind) for p in s[kind + 's'] if p['new'] and fits(SLUG, p['slug'])]
    return out


def look():
    """Asks every site for its updates. WordPress asks wordpress.org at the same time."""
    held = lock('wordpress-look', False)
    if not held:
        raise Problem('Another check is still running.')
    all_ = listing(True)
    keep = {note_file(s['id']) for s in all_}
    for p in glob.glob(core.DIR + '/wordpress-[0-9]*.json'):
        if p not in keep:
            os.unlink(p)
    off = {d['domain'] for d in known() if d['off']}
    todo = [s for s in all_ if s['user'] and s['domain'] not in off]
    with ThreadPoolExecutor(3) as pool:
        got = list(pool.map(lambda s: facts(s, full=False), todo))
    save(LAST, {'at': int(time.time())})
    lost = [s['name'] for s, f in zip(todo, got) if f['why']]
    n = sum(len(waiting(view(s))) for s in all_)
    said = '%s, %s waiting.' % (many(len(todo), 'site'), many(n, 'update'))
    return said + (' WordPress does not start on %s.' % names(lost) if lost else '')


# ---- Work in the folder of a site, always as its account

HELPER = r'''
import sys, os, re, json, shutil, time

def fail(t):
    print('\n' + json.dumps({'why': t})); sys.exit()

def inside(root, kind, slug):
    if kind == 'core':
        top = [n for n in os.listdir(root) if os.path.isfile(os.path.join(root, n)) and n != 'wp-config.php'
               and (re.match(r'(wp-[\w-]+|index|xmlrpc)\.php$', n) or n in ('license.txt', 'readme.html'))]
        return ['wp-admin', 'wp-includes'] + sorted(top)
    base = 'wp-content/%ss/%s' % (kind, slug)
    if kind == 'plugin' and not os.path.isdir(os.path.join(root, base)):
        base += '.php'
    return [base]

def weigh(p):
    if not os.path.isdir(p):
        return os.path.getsize(p)
    return sum(os.lstat(os.path.join(d, f)).st_size for d, _s, fs in os.walk(p) for f in fs)

def copy(a, b):
    os.makedirs(os.path.dirname(b), exist_ok=True)
    if os.path.isdir(a):
        shutil.copytree(a, b, symlinks=True)
    else:
        shutil.copy2(a, b)

def replace(a, b, aside):
    """Puts a copy of a at b. The earlier b comes back if that fails."""
    new = b + '.wab-new'
    if os.path.lexists(new):
        shutil.rmtree(new) if os.path.isdir(new) else os.unlink(new)
    copy(a, new)
    old = os.path.join(aside, str(time.time()))
    if os.path.lexists(b):
        os.rename(b, old)
    try:
        os.rename(new, b)
    except OSError:
        if os.path.lexists(old):
            os.rename(old, b)
        raise

def save(root, dest, extra, *parts):
    todo = []
    for p in parts:
        kind, _s, slug = p.partition(':')
        for rel in inside(root, kind, slug):
            a = os.path.join(root, rel)
            if os.path.islink(a) or not os.path.exists(a):
                fail('%s is not in its usual folder, or it is a link.' % slug)
            todo.append((p, rel))
    top = os.path.dirname(dest)
    os.makedirs(top, 0o700, exist_ok=True)
    if os.path.islink(top):
        fail('The folder for copies is a link.')
    need = sum(weigh(os.path.join(root, rel)) for _p, rel in todo) + int(extra)
    fs = os.statvfs(top)
    if fs.f_bavail * fs.f_frsize < need * 2 + (1 << 29):
        fail('There is not enough free disk space for a copy.')
    os.mkdir(dest, 0o700)
    made = {}
    for p, rel in todo:
        copy(os.path.join(root, rel), os.path.join(dest, 'files', rel))
        made.setdefault(p, []).append(rel)
    with open(os.path.join(dest, 'files.json'), 'w') as f:
        json.dump(made, f)
    return {'ok': 1}

def back(root, dest, *parts):
    with open(os.path.join(dest, 'files.json')) as f:
        made = json.load(f)
    aside = os.path.join(dest, 'aside')
    os.makedirs(aside, 0o700, exist_ok=True)
    for p in parts:
        for rel in made[p]:
            replace(os.path.join(dest, 'files', rel), os.path.join(root, rel), aside)
    shutil.rmtree(aside, ignore_errors=True)
    return {'ok': 1}

def prune(top, id, n):
    mine = sorted(x for x in os.listdir(top) if re.match(id + r'-\d{8}-\d{9}$', x))
    for x in mine[:max(0, len(mine) - int(n))]:
        shutil.rmtree(os.path.join(top, x), ignore_errors=True)
    return {'ok': 1}

def there(dest, *rest):
    p = os.path.join(dest, *rest)
    return {'ok': int(os.path.exists(p) and (os.path.isdir(p) or os.path.getsize(p) > 0))}

def maint(root, to=''):
    p = os.path.join(root, '.maintenance')
    if to == 'on':
        with open(p, 'x') as f:  # WordPress ends it after ten minutes if a fixed time stands here
            f.write('<?php $upgrading = time();\n')
    if to == 'off':
        os.unlink(p)
    if not os.path.exists(p):
        return {'on': False}
    with open(p) as f:
        t = re.search(r'upgrading\s*=\s*(\d+)\s*;', f.read(1000))
    return {'on': not t or time.time() - int(t.group(1)) < 600}

def empty(root):
    if not os.path.lexists(root):
        return {'other': []}
    if os.path.islink(root) or not os.path.isdir(root):
        fail('This is not a folder.')
    fine = ('cgi-bin', '.well-known', '.htaccess', '.user.ini', 'php.ini', 'error_log', '.ftpquota')
    return {'other': [n for n in sorted(os.listdir(root)) if n not in fine][:5]}

def find(*roots):
    found = []
    left = 3000
    for root in roots:
        todo = [(root, 0)]
        while todo and left:
            d, deep = todo.pop(0)
            left -= 1
            try:
                if os.path.isfile(d + '/wp-includes/version.php') and os.path.isfile(d + '/wp-config.php'):
                    found.append(d)
                if deep < 2:
                    todo += [(e.path, deep + 1) for e in os.scandir(d) if e.is_dir(follow_symlinks=False)
                             and e.name[0] != '.' and e.name not in ('wp-admin', 'wp-content', 'wp-includes', 'cgi-bin')][:500]
            except OSError:
                pass
    return {'found': sorted(set(found))[:200]}

try:
    said = globals()[sys.argv[1]](*sys.argv[2:])
except (OSError, ValueError, KeyError, shutil.Error) as e:
    fail('%s' % (getattr(e, 'strerror', None) or type(e).__name__))
print('\n' + json.dumps(said))
'''


def as_account(user, do, *args, limit=60):
    out = core.as_user(user, PY, '-I', '-B', '-c', HELPER, do, *args, limit=limit)
    try:
        d = json.loads(out.strip().splitlines()[-1])
    except (ValueError, IndexError, RecursionError):
        d = None
    if not isinstance(d, dict):
        raise Problem('The folder of the site could not be read.')
    if d.get('why'):
        raise Problem(word(d['why'], 200))
    return d


def helper(s, do, *args, limit=60):
    workable(s)
    d = as_account(s['user'], do, s['path'], *args, limit=limit)
    return {'on': bool(d.get('on'))} if do == 'maint' else d


# ---- Is the site still fine


def visit(s, limit=15):
    """Asks for the front page as a visitor would. The question mark passes a page cache."""
    at = workable(s)
    tls = s['url'].startswith('https:')
    host = urlsplit(s['url']).hostname
    path = '%s/?weareboss=%d' % (quote(s['sub']), random.randrange(10**9))
    r = sites.fetch(at['ip'], host, tls, path, limit=limit)
    return dict(r, k=sites.kind(r))


BAD = sites.BROKEN + ('loop',)


def health(s, limit=15):
    r = visit(s, limit)
    try:
        wp(s, 'option', 'get', 'home', limit=30)
        r['wp'] = True
    except Problem as e:
        r.update(wp=False, said=str(e))
    return r


def worse(was, now):
    return (
        (now['k'] in BAD and was['k'] not in BAD)
        or (was['k'] == 'open' and now['k'] != 'open')
        or (was['wp'] and not now['wp'])
    )


def broke(s, was, tries=3, limit=15):
    """What is wrong now and was fine before, or ''. One bad answer is not enough."""
    for i in range(tries):
        now = health(s, limit)
        if not worse(was, now):
            return ''
        if i + 1 < tries:
            pause(3)
    if was['wp'] and not now['wp']:
        return now.get('said') or 'WordPress did not start.'
    return now.get('why') or 'Its front page answered with %s.' % (now['code'] or 'an error')


# ---- Copies and updates


class Stuck(Problem):
    pass  # the earlier version could not be put back, so the notes about the update stay


def pid(p):
    return p['kind'] + ':' + p['slug']


def version(s, p):
    cmd = ('core', 'version') if p['kind'] == 'core' else (p['kind'], 'get', p['slug'], '--field=version')
    lines = [fits(VERSION, l.strip()) for l in wp(s, *cmd, skip=True).splitlines()]
    return next((l for l in reversed(lines) if l), '')


def make_copy(s, todo, db=True):
    """Copies the folders that get replaced, and the database, into the home folder of the account."""
    top = home_of(s['user']) + '/' + COPIES
    now = time.time()
    dest = '%s/%d-%s%03d' % (top, s['id'], time.strftime('%Y%m%d-%H%M%S', time.localtime(now)), now % 1 * 1000)
    size = re.findall(r'(?m)^\d+$', soft(lambda: wp(s, 'db', 'size', '--size_format=b', skip=True), '')) if db else []
    helper(s, 'save', dest, size[-1] if size else '0', *map(pid, todo), limit=1200)
    if db:
        try:
            wp(s, 'db', 'export', dest + '/database.sql', '--single-transaction', skip=True, limit=1800)
        except Problem as e:
            raise Problem('The database could not be copied first, so nothing was changed. %s' % e)
        if not as_account(s['user'], 'there', dest, 'database.sql').get('ok'):
            raise Problem('The copy of the database is empty, so nothing was changed.')
    return dest


def prune(s):
    top = home_of(s['user']) + '/' + COPIES
    soft(lambda: as_account(s['user'], 'prune', top, str(s['id']), str(KEEP)), None)


def put_back(s, copy, todo):
    helper(s, 'back', copy, *map(pid, todo), limit=1200)


def with_database(s, copy):
    wp(s, 'db', 'import', copy + '/database.sql', skip=True, limit=1800)


def after_core(s):
    """WordPress asks for this step after its files changed. On a network it runs for every site of it."""
    net = soft(lambda: wp(s, 'core', 'is-installed', '--network', skip=True), None) is not None
    wp(s, 'core', 'update-db', *(['--network'] if net else []), limit=900)


def apply(s, p, minor):
    if p['kind'] == 'core':
        wp(s, 'core', 'update', *(['--minor'] if minor else []), limit=1200)
        after_core(s)
    else:
        wp(s, p['kind'], 'update', p['slug'], limit=1200)


def refresh(s):
    """After a change: WP Toolkit and this page forget what they knew about the site."""
    soft(lambda: tool('--clear-cache', '-instance-id', str(s['id']), '-main-information', '-plugins', '-themes'), None)
    soft(lambda: facts(s), None)
    soft(lambda: listing(True), None)


def choose_parts(s, want, minor):
    """The parts that still wait, read from the site just now. want: [[kind, slug]] or None for all"""
    f = facts(s)
    if f['why']:
        raise Problem('WordPress does not start on this site, so nothing was updated. %s' % f['why'])
    if f['maint']:
        raise Problem('Turn off maintenance mode first. Without it nobody can see if the update went well.')
    s = view(s)
    todo = [p for p in waiting(s) if want is None or [p['kind'], p['slug']] in want]
    for p in todo:
        if p['kind'] == 'core' and minor and s['minor']:
            p['new'] = s['minor']
    return todo


def update(id, guid, want=None, minor=False):
    held = alone()
    if os.path.exists(PEND):
        raise Problem('An earlier update was cut off. Decide about it first, on the WordPress page.')
    s = one(id, guid, True)
    workable(s)
    todo = choose_parts(s, want, minor)
    if not todo:
        return 'Already up to date.'
    was = health(s)
    if was['k'] in BAD:
        raise Problem(
            'The site does not open even before the update, so nothing was changed. %s' % (was.get('why') or '')
        )
    copy = make_copy(s, todo)
    save(PEND, {'id': s['id'], 'guid': s['guid'], 'name': s['name'], 'copy': copy, 'parts': todo})
    done = []
    bad = []
    for p in todo:
        try:
            said = update_part(s, p, minor, was, copy)
        except Stuck as e:
            refresh(s)
            raise Problem('%s: %s' % (p['title'], str(e)[:400]))
        if said:
            bad.append('%s: %s' % (p['title'], said))
        else:
            done.append(p)
    os.unlink(PEND)
    prune(s)
    refresh(s)
    if done:
        what = names(['%s %s' % (p['title'], p['new']) for p in done])
        args = {'id': s['id'], 'guid': s['guid'], 'copy': copy, 'parts': done}
        core.record('wordpress', 'Updated %s: %s' % (s['name'], what), 'update', args)
    good = 'Updated %s. ' % names([p['title'] for p in done], 5) if done else ''
    if bad:
        raise Problem((good + ' '.join(bad))[:450])
    return good + 'The site opens as before. The copy from before is in %s.' % copy


def update_part(s, p, minor, was, copy):
    """Updates one part. Returns '' or why it has its earlier version."""
    why = ''
    try:
        apply(s, p, minor)
    except Problem as e:
        why = str(e)
    now = soft(lambda: version(s, p), '')
    hurt = broke(s, was)
    if now and now != p['v'] and not hurt:
        p['new'] = now
        return ''
    if now == p['v'] and not hurt:
        return 'not updated. %s' % (why or 'Its maker may offer the file only with a licence.')
    return take_back(s, p, was, copy, hurt or why or 'Its version could not be read.')


def take_back(s, p, was, copy, why):
    """Puts the earlier folder back, and the database only if the folder alone does not help."""
    try:
        put_back(s, copy, [p])
        if p['kind'] == 'core':
            soft(lambda: after_core(s), None)
        if not broke(s, was):
            return 'the site had a problem with it, so the earlier version is back. %s' % why
        with_database(s, copy)
        if not broke(s, was):
            return 'the site had a problem with it. The earlier version and the database from before are back. %s' % why
        end = 'The earlier version and database are back, but the site still has a problem.'
    except Problem as e:
        end = 'The earlier version could not be put back: %s' % e
    raise Stuck('%s The copy from before is in %s. %s' % (end, copy, why))


def undo_update(a):
    held = alone()
    s = one(a['id'], a['guid'], True)
    workable(s)
    if not as_account(s['user'], 'there', a['copy'], 'files.json').get('ok'):
        raise Problem('The copy from before the update is no longer there. Nothing was changed.')
    for p in a['parts']:
        if version(s, p) != p['new']:
            raise Problem('%s was changed again since. Nothing was changed.' % p['title'])
    was = health(s)
    current = make_copy(s, a['parts'], db=False)
    put_back(s, a['copy'], a['parts'])
    if any(p['kind'] == 'core' for p in a['parts']):
        soft(lambda: after_core(s), None)
    why = broke(s, was)
    if why:
        put_back(s, current, a['parts'])
        refresh(s)
        raise Problem('The site has a problem with the earlier version, so the newer one is back. %s' % why)
    prune(s)
    refresh(s)
    return 'The earlier version is back. The database was left as it is, so nothing written since is lost.'


def finish():
    """Puts back an update that was cut off."""
    held = alone()
    p = read(PEND, None)
    if not p:
        return 'Nothing was left over.'
    s = one(p['id'], p['guid'], True)
    put_back(s, p['copy'], p['parts'])
    if any(x['kind'] == 'core' for x in p['parts']):
        soft(lambda: after_core(s), None)
    os.unlink(PEND)
    refresh(s)
    core.record('wordpress', 'Put back an update of %s that was cut off' % s['name'])
    r = visit(s)
    if r['k'] in BAD:
        raise Problem('The earlier files are back, but the site does not open. Its database is in %s.' % p['copy'])
    return 'The earlier files are back and the site opens. The database was left as it is.'


# ---- Backups by WP Toolkit


def backup(id, guid):
    held = alone()
    s = one(id, guid)
    workable(s)
    had = ask_backups(s)
    tool('--backup', '-instance-id', str(s['id']), '-operation', 'backup', '-format', 'json', limit=3500)
    new = [b[0] for b in ask_backups(s) if b not in had]
    soft(lambda: facts(s), None)
    if not new:
        raise Problem('WP Toolkit reported no problem, but the new backup is not in its list.')
    core.record('wordpress', 'Backup of ' + s['name'])
    return 'The backup is %s.' % new[0]


def restore(id, guid, file):
    held = alone()
    s = one(id, guid)
    workable(s)
    had = ask_backups(s)
    if file not in [b[0] for b in had]:
        raise Problem('This backup is not in the list any more.')
    base = ('--backup', '-instance-id', str(s['id']), '-operation')
    tool(*base, 'backup', '-format', 'json', limit=3500)
    safe = [b[0] for b in ask_backups(s) if b not in had]
    if not safe:
        raise Problem('The site as it is now could not be backed up first, so nothing was changed.')
    try:
        tool(*base, 'restore', '-filename', file, '-format', 'json', limit=3500)
        why = visit(s)
        why = why.get('why') or 'Answer %s.' % why['code'] if why['k'] in BAD else ''
    except Problem as e:
        why = str(e)
    refresh(s)
    core.record('wordpress', 'Restored a backup of %s' % s['name'])
    if why:
        raise Problem('The site has a problem now. %s The backup from just before is %s.' % (why, safe[0]))
    return 'The backup is restored and the site opens. The site from just before is in the backup %s.' % safe[0]


# ---- Switches


def flag(s, name):
    """True, False, or None if wp-config.php does not set it"""
    try:
        return wp(s, 'config', 'get', name, skip=True, limit=30).strip().lower() in ('1', 'true')
    except Problem as e:
        if 'is not defined' in str(e):
            return None
        raise


def value(s, what):
    """What a switch is set to now"""
    kind, _s, slug = what.partition(':')
    if what == 'maint':
        return helper(s, 'maint')['on']
    if what == 'public':
        return '1' in wp(s, 'option', 'get', 'blog_public', skip=True, limit=30).split()
    if what == 'debug':
        return flag(s, 'WP_DEBUG')
    if kind == 'auto':
        return sorted(p['slug'] for p in installed(s, slug) if p['auto'])
    if kind == 'plugin':
        return next((p['on'] for p in installed(s, 'plugin') if p['slug'] == slug), None)
    return next((p['slug'] for p in installed(s, 'theme') if p['on']), '')


def installed(s, kind):
    cmd = (kind, 'list', FIELDS, '--format=json')
    return [p for p in parts(data(wp(s, *cmd, skip=True, limit=30), list)) if fits(SLUG, p['slug'])]


def set_value(s, what, new):
    kind, _s, slug = what.partition(':')
    if what == 'maint':
        helper(s, 'maint', 'on' if new else 'off')
    elif what == 'public':
        wp(s, 'option', 'update', 'blog_public', '1' if new else '0', skip=True)
    elif what == 'debug' and new is None:
        wp(s, 'config', 'delete', 'WP_DEBUG', skip=True)
    elif what == 'debug':
        wp(s, 'config', 'set', 'WP_DEBUG', 'true' if new else 'false', '--raw', skip=True)
    elif kind == 'auto':
        now = value(s, what)
        for do, slugs in ('enable', set(new) - set(now)), ('disable', set(now) - set(new)):
            if slugs:
                wp(s, slug, 'auto-updates', do, *sorted(slugs), skip=True)
    elif kind == 'plugin' and new:
        wp(s, 'plugin', 'activate', slug, limit=30)
    elif kind == 'plugin':
        wp(s, 'plugin', 'deactivate', slug, skip=True, limit=30)
    else:
        wp(s, 'theme', 'activate', new, limit=30)


def switch(s, what, new):
    """Sets a switch and checks the site. Returns the earlier value."""
    old = value(s, what)
    if old == new or what == 'debug' and bool(old) == bool(new) and new is not None:
        raise Problem('This is already the case.')
    risky = what.partition(':')[0] in ('plugin', 'theme', 'debug')
    was = health(s, 8) if risky else None
    try:
        set_value(s, what, new)
        why = '' if value(s, what) == new else 'The site did not take the new setting.'
        if not why and risky:
            why = broke(s, was, 2, 8)
    except Problem as e:
        why = str(e)
    if why:
        if soft(lambda: value(s, what), None) != old:
            set_value(s, what, old)
        raise Problem('The earlier setting is back, because the site had a problem with the new one. %s' % why)
    return old


TITLES = {
    'maint': 'maintenance mode',
    'public': 'search engines',
    'debug': 'debug mode',
    'auto:plugin': 'automatic updates of plugins',
    'auto:theme': 'automatic updates of themes',
}


def press(s, what, on):
    """A click on a switch of the page"""
    workable(s)
    kind, _s, slug = what.partition(':')
    if what not in TITLES and (kind not in ('plugin', 'theme') or slug not in [p['slug'] for p in installed(s, kind)]):
        raise Problem('This is not on the site any more.')
    new = on
    if kind == 'auto':
        new = sorted(p['slug'] for p in installed(s, slug)) if on else []
    elif kind == 'theme':
        what = 'theme'
        new = slug
    held = alone()
    old = switch(s, what, new)
    facts(s)
    if what == 'theme':
        title = 'Theme of %s: %s' % (s['name'], slug)
    else:
        title = 'Turned %s %s on %s' % ('on' if on else 'off', TITLES.get(what, slug), s['name'])
    core.record('wordpress', title, 'switch', {'id': s['id'], 'guid': s['guid'], 'what': what, 'old': old, 'new': new})


def undo_switch(a):
    held = alone()
    s = one(a['id'], a['guid'])
    workable(s)
    if value(s, a['what']) != a['new']:
        raise Problem('This was changed again since. Nothing was changed.')
    switch(s, a['what'], a['old'])
    soft(lambda: facts(s), None)
    return 'The earlier setting is back.'


# ---- Passwords, new sites and sites that are not in the list


def fresh_password():
    return ''.join(secrets.choice(string.ascii_letters + string.digits) for _i in range(20))


def with_password(new, *args, limit):
    """WP Toolkit reads a password only from this variable, so it is in no command line."""
    os.environ['ADMIN_PASSWORD'] = new
    try:
        return tool(*args, limit=limit)
    except Problem as e:
        raise Problem(str(e).replace(new, '[hidden]'))
    finally:
        del os.environ['ADMIN_PASSWORD']


def use_once(ticket):
    """A reload of the answer sends the button press again. It must not make another password."""
    with lock('wordpress-once'):
        used = read(ONCE, [])
        if not re.match(r'^[0-9a-f]{16}$', ticket or '') or ticket in used:
            raise Problem('This password was already made and shown. Press New password to make another one.')
        save(ONCE, (used + [ticket])[-200:])


def new_password(s, login, ticket):
    workable(s)
    if login not in ask_admins(s):
        raise Problem('This administrator is not on the site any more.')
    use_once(ticket)
    held = alone()
    new = fresh_password()
    base = ('--site-admin-reset-password', '-instance-id', str(s['id']))
    with_password(new, *base, '-admin-login', login, '-format', 'json', limit=60)
    core.record('wordpress', 'New password for an administrator of ' + s['name'])
    return new


def install(domain, folder, title, login, email):
    held = alone()
    at = next((s for s in known() if s['domain'] == domain), None)
    if not at or at['off']:
        raise Problem('This domain is not on this server, or its account is suspended.')
    path = at['root'].rstrip('/') + folder
    if not path.startswith(home_of(at['user']) + '/'):
        raise Problem('The folder of this domain is outside the home folder of the account.')
    must_be_empty(at, path)
    have = soft(sites.certs, {})
    secure = sites.cert(domain, have)[0] in ('ok', 'soon')
    args = ['--install', '-domain-name', domain, '-username', login, '-admin-email', email, '-site-title', title]
    args += ['-path', folder] if folder else []
    args += ['-protocol', 'https' if secure else 'http', '-auto-updates', 'minor', '-format', 'json']
    with_password(fresh_password(), *args, limit=1800)
    s = next((s for s in listing(True) if s['path'] == path), None)
    if not s:
        raise Problem('WP Toolkit reported no problem, but the new site is not in its list.')
    core.record('wordpress', 'Installed WordPress on ' + s['name'])
    r = visit(s)
    end = 'It opens.' if r['k'] == 'open' else 'Its front page does not open yet, so check the domain.'
    return 'WordPress is on %s. %s Open the site in the list and press New password to sign in.' % (s['name'], end)


def must_be_empty(at, path):
    other = as_account(at['user'], 'empty', path).get('other')
    if other or not isinstance(other, list):
        raise Problem(
            'The folder is not empty, so nothing was installed. It has %s.' % names([word(n, 60) for n in other or []])
        )


def find():
    """Looks for WordPress in the folder of every domain and two levels below it."""
    here = {s['path'] for s in listing(True)}
    roots = docroots()
    users = {}
    for root, s in roots.items():
        if not s['off']:
            users.setdefault(s['user'], []).append(root)

    def ask(user):
        return user, soft(lambda: as_account(user, 'find', *users[user][:300], limit=60).get('found'), None)

    out = []
    lost = []
    odd = 0
    with ThreadPoolExecutor(3) as pool:
        for user, got in pool.map(ask, sorted(users)):
            if not isinstance(got, list):
                lost.append(user)
                continue
            for p in got[:200]:
                at, sub = place(p, roots) if isinstance(p, str) else (None, '')
                if not at or at['user'] != user or p in here:
                    continue
                if re.match(FOLDER, sub):
                    out.append({'path': p, 'domain': at['domain'], 'sub': sub, 'user': user})
                else:
                    odd += 1
    save(FOUND, {'at': int(time.time()), 'sites': sorted(out, key=lambda x: x['path'])})
    said = '%s found that WP Toolkit does not list.' % many(len(out), 'site') if out else 'No other site was found.'
    if odd:
        said += ' %s with an unusual folder name left out.' % many(odd, 'more')
    return said + (' These accounts could not be read: %s.' % names(lost) if lost else '')


def missing():
    here = {s['path'] for s in listing()}
    return [x for x in read(FOUND, {}).get('sites', []) if x['path'] not in here]


def register(path):
    held = alone()
    x = next((x for x in missing() if x['path'] == path), None)
    if not x:
        raise Problem('This site is in the list already, or it is gone.')
    tool('--register', '-domain-name', x['domain'], '-path', x['sub'] or '/', '-format', 'json', limit=300)
    s = next((s for s in listing(True) if s['path'] == path), None)
    if not s:
        raise Problem('WP Toolkit reported no problem, but the site is not in its list.')
    core.record('wordpress', 'Added %s to the list' % s['name'], 'register', {'id': s['id'], 'guid': s['guid']})
    return '%s is in the list now.' % s['name']


def undo_register(a):
    held = alone()
    s = one(a['id'], a['guid'], True)
    tool('--detach', '-instance-id', str(s['id']), limit=300)
    if any(x['guid'] == a['guid'] for x in listing(True)):
        raise Problem('WP Toolkit still lists the site.')
    return 'The site is out of the list. Its files were not touched.'


# ---- Schedule and what needs attention


def schedule(on):
    if not on:
        if os.path.exists(CRON):
            os.unlink(CRON)
        return
    when = '%d %d' % (random.randrange(5, 55), random.randrange(2, 5))
    line = '%s * * * root [ -x %s ] && %s cron >/dev/null 2>&1\n' % (when, ME, ME)
    put(CRON, '# Written by WeAreBoss. Change it in WHM > Plugins > WeAreBoss > WordPress\n' + line, 0o644)


def undo_schedule(a):
    if os.path.exists(CRON) != a['new']:
        raise Problem('The schedule was changed again since. Nothing was changed.')
    schedule(a['old'])
    return 'The earlier schedule is back.'


def cron():
    try:
        look()
    except Exception as e:
        log('WordPress: the daily look did not finish. %s' % core.hide(e if isinstance(e, Problem) else repr(e))[:500])


def off():
    schedule(False)
    print('{}')


def down_domains():
    """Domains that the Sites page reports as not open, so they are not reported twice"""
    c = read(sites.CHECK, {}).get('sites', {})
    return {d for d, r in c.items() if r.get('k') in sites.BROKEN and r.get('at', 0) > time.time() - sites.RECENT}


def issues():
    if not os.path.exists(WPT):
        return []
    off_ = {s['domain'] for s in known() if s['off']}
    all_ = [view(s) for s in listing(age=3600, limit=4) if s['domain'] not in off_]
    down = down_domains()
    out = []
    ill = [s for s in all_ if s['infected'] or s['broken'] and s['domain'] not in down]
    if ill:
        title = '%s broken or infected' % many(len(ill), 'WordPress site is', 'WordPress sites are')
        said = 'WP Toolkit reports: %s.' % names([s['name'] for s in ill])
        out.append(core.issue('state', 'bad', title, said, 'wordpress', tab='all', show='problem'))
    mute = [s for s in all_ if s['why'] and s not in ill and s['domain'] not in down]
    if mute:
        title = 'WordPress does not start on %s' % many(len(mute), 'site')
        said = '%s. The reason is on the page of the site.' % names([s['name'] for s in mute])
        out.append(core.issue('start', 'warn', title, said, 'wordpress', tab='all', show='problem'))
    late = [s for s in all_ if s['new']]
    if late:
        title = 'A new WordPress version waits on %s' % many(len(late), 'site')
        said = '%s. A copy is made before each update.' % names([s['name'] for s in late])
        out.append(core.issue('core', 'warn', title, said, 'wordpress', tab='updates'))
    much = [s for s in all_ if sum(p['kind'] != 'core' for p in waiting(s)) >= MANY]
    if much:
        title = 'Many plugin and theme updates wait on %s' % many(len(much), 'site')
        said = '%d or more on %s. Old plugins are the most common way into a site.' % (
            MANY,
            names([s['name'] for s in much]),
        )
        out.append(core.issue('parts', 'warn', title, said, 'wordpress', tab='updates'))
    if os.path.exists(CRON) and max(read(LAST, {}).get('at', 0), os.path.getmtime(CRON)) < time.time() - 3 * 86400:
        title = 'The daily look at WordPress does not run'
        out.append(core.issue('check', 'warn', title, 'Press Look for updates to see why.', 'wordpress', tab='all'))
    return out


# ---- The page

TABS = ('all', 'updates', 'install')
KIND = {'core': 'WordPress', 'plugin': 'Plugin', 'theme': 'Theme'}


def step(name, call, *args):
    return {'name': name, 'call': call, 'args': list(args)}


def address(**query):
    return 'wordpress' + ''.join('&%s=%s' % (k, ui.quote(v)) for k, v in query.items() if v)


def site_link(s):
    return ui.page_link('wordpress', s['name'], id=s['id'])


def btn(do, label, main=False, ask='', off=False, plain=False, aria='', **hidden):
    return ui.form('wordpress', ui.button(do, label, main=main, ask=ask, off=off, plain=plain, label=aria), **hidden)


def state(s, off_, down):
    """(colour, word, more) for a site from view()"""
    if s['domain'] in off_:
        return 'grey', 'Suspended', 'The account is suspended.'
    if s['infected']:
        return 'bad', 'Infected', 'WP Toolkit found harmful code.'
    if s['broken']:
        return 'bad', 'Broken', s['why'] or 'WP Toolkit cannot work with this site.'
    if s['why']:
        return 'bad', 'Does not start', s['why']
    if s['maint']:
        return 'warn', 'Maintenance', 'Visitors see a notice instead of the site.'
    if not s['alive'] or s['domain'] in down:
        return 'bad', 'Does not open', 'The front page gave an error at the last check.'
    if not s['user']:
        return 'grey', 'No domain', 'Its folder belongs to no domain of this server.'
    return 'good', 'Works', ''


def suspended():
    return {d['domain'] for d in known() if d['off']}


def chosen(all_, f):
    q = f.get('q', '').strip().lower()
    u = f.get('user', '')
    return [s for s in all_ if (not u or s['user'] == u) and (not q or q in s['name'] or q in s['user'])]


def finder(tab, f, shows, all_):
    users = [('', 'All accounts')] + [(u, u) for u in sorted({s['user'] for s in all_ if s['user']})]
    return ui.form(
        'wordpress',
        ui.acts(
            ui.field('q', 'Search', f.get('q', ''), 'search', placeholder='Site or account', autocomplete='off'),
            ui.choose('show', 'Show', shows, f.get('show', '')),
            ui.choose('user', 'Account', users, f.get('user', '')),
            ui.button('find', 'Search'),
        ),
        tab=tab,
    )


def cut(n):
    if n <= ROWS:
        return ''
    return ui.hint('Showing the first %d of %d. Search or choose an account to see the others.' % (ROWS, n))


def tab_all(f, busy):
    all_ = [view(s) for s in listing()]
    off_ = suspended()
    down = down_domains()
    states = {s['id']: state(s, off_, down) for s in all_}
    waits = {s['id']: waiting(s) for s in all_}
    ready = [waits[s['id']] for s in all_ if s['domain'] not in off_]
    total = sum(map(len, ready))
    ill = sum(s['infected'] or s['broken'] for s in all_)
    shut = sum(states[s['id']][1] in ('Does not start', 'Does not open') for s in all_)
    stats = ui.three(
        ui.stat('Sites', len(all_), 'in %s' % many(len({s['user'] for s in all_ if s['user']}), 'account')),
        ui.stat(
            'Updates waiting',
            total,
            'on %s' % many(sum(map(bool, ready)), 'site'),
            'warn' if total else '',
        ),
        ui.stat('Broken or infected', ill, 'As WP Toolkit reports', 'bad' if ill else ''),
        ui.stat('Not opening', shut, 'Or WordPress does not start', 'bad' if shut else ''),
    )
    rows = chosen(all_, f)
    if f.get('show') == 'problem':
        rows = [s for s in rows if states[s['id']][0] == 'bad']
    elif f.get('show') == 'updates':
        rows = [s for s in rows if waits[s['id']]]
    rows.sort(key=lambda s: (states[s['id']][0] != 'bad', s['name']))
    lines = []
    for s in rows[:ROWS]:
        colour, said, why = states[s['id']]
        n = len(waits[s['id']])
        lines.append([
            H(site_link(s)),
            s['v'] or 'Not known',
            H(ui.pill('warn', many(n, 'update'))) if n else 'None',
            s['user'] or 'None',
            H(ui.pill(colour, said), ui.now(why) if colour in ('bad', 'warn') else ''),
        ])
    heads = ['Site', 'Version', 'Updates waiting', 'Account', 'State']
    shows = [('', 'All sites'), ('problem', 'Problems only'), ('updates', 'With updates')]
    empty = 'No site matches this choice.' if all_ else 'WP Toolkit knows no WordPress site on this server yet.'
    table = finder('all', f, shows, all_) if all_ else ''
    table += cut(len(rows)) + ui.table(heads, lines, empty=empty)
    return stats + ui.card('Sites', table) + look_card(busy) + lost_card(busy)


def look_card(busy):
    on = os.path.exists(CRON)
    at = read(LAST, {}).get('at')
    rows = [
        {
            'name': 'Look for updates now',
            'text': 'Asks every site itself. WP Toolkit also looks from time to time on its own.',
            'now': 'Last time: ' + ago(at) if at else '',
            'controls': btn('look', 'Look for updates', off=busy, tab='all'),
        },
        {
            'name': 'Look every day',
            'text': 'At night. New updates and broken sites then show up on the Dashboard and in the alerts.',
            'controls': ui.form(
                'wordpress', ui.toggle('cron', 'Look for updates every day', on), tab='all', on='0' if on else '1'
            ),
        },
    ]
    return ui.card('Keep the list fresh', ui.items(rows))


def lost_card(busy):
    d = read(FOUND, {})
    found = missing() if d else []
    body = ui.hint(
        'Finds WordPress that somebody installed by hand. It looks in the folder of every domain and two levels below.'
    )
    rows = [
        {
            'name': (x['domain'] + x['sub'])[:200],
            'text': 'Account ' + x['user'],
            'badge': ui.pill('grey', 'Not in the list'),
            'controls': btn('add', 'Add', off=busy, aria='Add ' + x['domain'] + x['sub'], path=x['path'], tab='all'),
        }
        for x in found[:ROWS]
    ]
    if rows:
        body += ui.items(rows) + cut(len(found))
    elif d:
        body += ui.now('Last time: %s. Every site found is in the list.' % ago(d['at']))
    body += ui.acts(
        btn('scan', 'Look for other sites', off=busy, tab='all'),
        btn('add-all', 'Add all', main=True, off=busy, tab='all') if len(found) > 1 else '',
    )
    return ui.card('Sites that are not in the list', body)


UPDATE_ASK = (
    ' A copy of the files and the database is made first. If the site does not open afterwards, the earlier version'
    ' comes back by itself.'
)


def tab_updates(f, busy):
    all_ = [view(s) for s in listing()]
    off_ = suspended()
    rows = [(s, p) for s in chosen(all_, f) if s['user'] and s['domain'] not in off_ for p in waiting(s)]
    show = f.get('show', '')
    if show in KIND:
        rows = [(s, p) for s, p in rows if p['kind'] == show]
    total = sum(len(waiting(s)) for s in all_ if s['user'] and s['domain'] not in off_)
    shows = [('', 'All updates'), ('core', 'WordPress only'), ('plugin', 'Plugins only'), ('theme', 'Themes only')]
    if not total:
        body = ui.hint('No update is waiting. Every plugin, theme and WordPress itself is up to date.')
        return ui.card('Updates', body + ui.acts(btn('look', 'Look for updates', off=busy, tab='updates')))
    list_ = [
        {
            'name': p['title'],
            'text': '%s on %s' % (KIND[p['kind']] if p['kind'] != 'core' else 'WordPress itself', s['name']),
            'badge': H(ui.pill('warn', '%s to %s' % (p['v'] or '?', p['new']))),
            'pick': 'u:%d:%s' % (s['id'], pid(p)),
        }
        for s, p in rows[:ROWS]
    ]
    if not list_:
        body = ui.hint('No update matches this choice.')
    else:
        n = len({s['id'] for s, _p in rows})
        body = ui.form(
            'wordpress',
            ui.items(list_)
            + ui.acts(
                ui.button(
                    'update-picked', 'Update the chosen ones', main=True, ask='Update them now?' + UPDATE_ASK, off=busy
                ),
                ui.button(
                    'update-list',
                    'Update all %d' % len(rows),
                    ask='Make %s on %s now?%s' % (many(len(rows), 'update'), many(n, 'site'), UPDATE_ASK),
                    off=busy,
                ),
            ),
            tab='updates',
            q=f.get('q', ''),
            user=f.get('user', ''),
            show=show,
        )
    return ui.card(
        'Updates',
        finder('updates', f, shows, all_) + cut(len(rows)) + body,
        ui.pill('warn', '%d waiting' % total),
    )


def tab_install(f, busy):
    off_ = {'parked'}
    all_ = [s for s in known() if not s['off'] and s['kind'] not in off_ and not s['domain'].startswith(sites.SERVICE)]
    if not all_:
        return ui.card('New WordPress site', ui.hint('There is no domain on this server yet. Create an account first.'))
    options = [('', 'Choose a domain')] + [(s['domain'], '%s (%s)' % (s['domain'], s['user'])) for s in all_]
    body = ui.form(
        'wordpress',
        ui.acts(
            ui.choose('domain', 'Domain', options, f.get('domain', '')),
            ui.field('folder', 'Folder, empty for the domain itself', '', placeholder='blog', maxlength=60),
        )
        + ui.acts(
            ui.field('title', 'Name of the site', '', maxlength=80, required=True),
            ui.field('login', 'Administrator login', '', maxlength=40, required=True, autocomplete='off'),
            ui.field('email', 'Administrator email', '', 'email', maxlength=120, required=True, autocomplete='off'),
        )
        + ui.acts(
            ui.button('install', 'Install WordPress', main=True, ask='Install WordPress on this domain now?', off=busy)
        ),
        tab='install',
    )
    return ui.card(
        'New WordPress site',
        ui.hint(
            'WP Toolkit installs the newest version with its own database. The folder has to be empty, nothing is'
            ' replaced. Security updates of WordPress are on from the start.'
        )
        + body
        + ui.hint(
            'No password is kept on this page. When the site is ready, open it in the list and press New password'
            ' to sign in for the first time.'
        ),
    )


def facts_card(s, f, at, busy):
    colour, said, why = state(s, suspended(), down_domains())
    have = soft(sites.certs, {})
    _s, _d, secure, _c = sites.cert(at['domain'], have)
    forced = {'true': 'All versions', 'minor': 'Security updates only', 'false': 'Off'}.get(f['forced'], 'Not known')
    todo = waiting(s)
    pairs = [
        ('Name', s['title'] or 'None'),
        ('Address', H(ui.link(s['url'], s['url'][:200]))),
        ('Sign-in page', H(ui.link(s['login'], 'Open wp-admin'))),
        ('Account', s['user']),
        ('Folder', s['path']),
        ('WordPress', s['v'] or 'Not known'),
        ('PHP', sites.php_name(at['php'])),
        ('HTTPS', ('Used. ' if s['url'].startswith('https:') else 'Not used by the site. ') + 'Certificate: ' + secure),
        ('WordPress updates itself', forced),
        ('Checked', ago(f['at'])),
    ]
    everything = btn(
        'update-all',
        'Update everything (%d)' % len(todo),
        main=True,
        ask='Make %s on %s now?%s' % (many(len(todo), 'update'), s['name'], UPDATE_ASK),
        off=busy,
        id=s['id'],
    )
    return ui.card(
        s['name'],
        (ui.note('warn', why) if colour in ('bad', 'warn') else '')
        + ui.facts(pairs)
        + ui.acts(
            everything if todo else '',
            btn('check', 'Check again', off=busy, plain=True, id=s['id']),
        ),
        ui.pill(colour, said),
    )


def switch_form(s, what, label, on, busy, ask=''):
    return ui.form('wordpress', ui.toggle('set', label, on, ask, busy), id=s['id'], what=what, on='0' if on else '1')


def switches_card(s, f, busy):
    rows = []

    def add(what, name, text, on, ask=''):
        if on is None:
            badge, controls = ui.pill('grey', 'Not readable'), ''
        else:
            badge, controls = '', switch_form(s, what, name, on, busy, ask)
        rows.append({'name': name, 'text': text, 'badge': badge, 'controls': controls})

    add(
        'maint',
        'Maintenance mode',
        'Visitors see a short notice instead of the site. A page cache can still show old pages.',
        f['maint'],
        '' if f['maint'] else 'Close the site for visitors until you turn this off again?',
    )
    add(
        'public',
        'Search engines may list the site',
        'Google and others are asked to stay away while this is off.',
        f['public'] if isinstance(f['public'], bool) else None,
        'Ask search engines to drop this site? It can disappear from Google.' if f['public'] else '',
    )
    add(
        'debug',
        'Debug mode',
        'WordPress shows its errors on the page, to visitors too. Turn it off when you are done.',
        bool(f['debug']),
        '' if f['debug'] else 'Show errors of the site on its pages? Visitors can see them too.',
    )
    for kind in ('plugin', 'theme'):
        list_ = [p for p in f[kind + 's'] or [] if fits(SLUG, p['slug'])]
        n = sum(p['auto'] for p in list_)
        if list_:
            add(
                'auto:' + kind,
                'Automatic updates of %ss' % kind,
                'On for %d of %d. WordPress makes them itself, without the copy and the check of this page.'
                % (n, len(list_)),
                n == len(list_),
            )
    return ui.card('Switches', ui.items(rows))


def update_button(s, p, busy):
    ask = 'Update %s to %s now?%s' % (p['title'], p['new'], UPDATE_ASK)
    return btn('update', 'Update', ask=ask, off=busy, aria='Update ' + p['title'], id=s['id'], part=pid(p))


def parts_card(s, kind, busy):
    rows = []
    for p in s[kind + 's']:
        plain = bool(fits(SLUG, p['slug']))
        controls = update_button(s, dict(p, kind=kind), busy) if p['new'] and plain else ''
        text = 'Version ' + (p['v'] or 'not known')
        if not plain:
            text += '. Its folder has an unusual name, so change it in wp-admin.'
        elif kind == 'theme' and p['on']:
            text += ', in use'
        elif kind == 'theme':
            ask = 'Use the theme %s? The site looks different at once.' % p['title']
            controls += btn(
                'set', 'Use', ask=ask, off=busy, plain=True, id=s['id'], what=pid(dict(p, kind=kind)), on='1'
            )
        elif p['net']:
            text += ', on for the whole network'
        else:
            ask = 'Turn off %s? What it does on the site stops.' % p['title'] if p['on'] else ''
            controls += switch_form(s, pid(dict(p, kind=kind)), p['title'], p['on'], busy, ask)
        badge = ui.pill('warn', 'New ' + p['new']) if p['new'] else ''
        rows.append({'name': p['title'], 'text': text, 'badge': badge, 'controls': controls})
    n = sum(bool(p['new']) for p in s[kind + 's'])
    body = ui.items(rows) if rows else ui.hint('None found.')
    return ui.card(
        {'plugin': 'Plugins', 'theme': 'Themes'}[kind], body, ui.pill('warn', many(n, 'update')) if n else ''
    )


def core_card(s, busy):
    if not s['new']:
        return ''
    p = {'kind': 'core', 'slug': 'core', 'title': 'WordPress', 'new': s['new']}
    rows = [{
        'name': 'WordPress ' + s['new'],
        'text': 'Now %s' % (s['v'] or 'not known'),
        'badge': ui.pill('warn', 'New'),
        'controls': update_button(s, p, busy),
    }]
    if s['minor']:
        ask = 'Update WordPress to %s now?%s' % (s['minor'], UPDATE_ASK)
        rows.append({
            'name': 'WordPress ' + s['minor'],
            'text': 'Only fixes for the version in use, no new features',
            'controls': btn('update', 'Update', ask=ask, off=busy, id=s['id'], part='core:core', minor='1'),
        })
    return ui.card('New WordPress version', ui.items(rows))


def admins_card(s, f, busy):
    if not f['admins']:
        body = ui.hint(
            'The administrators could not be read.' if f['admins'] is None else 'No administrator was found.'
        )
        return ui.card('Administrators', body)
    body = ui.hint('Makes a new password and shows it once. The earlier one stops working, and nothing is sent.')
    body += ui.form(
        'wordpress',
        ui.acts(
            ui.choose('login', 'Login', [(a, a) for a in f['admins']]),
            ui.button('password', 'New password', ask='Replace the password of this administrator?', off=busy),
        ),
        id=s['id'],
        ticket=secrets.token_hex(8),
    )
    return ui.card('Administrators', body)


def backups_card(s, f, busy):
    body = ui.hint(
        'WP Toolkit packs the whole site, files and database, into the account. A copy that leaves this server is on'
        ' the Backups page.'
    )
    rows = []
    for name, size, made in f['backups'] or []:
        ask = (
            'Put the site back to this backup? What was written since is gone. The site as it is now is backed up'
            ' first.'
        )
        rows.append({
            'name': name,
            'text': ', '.join(x for x in (made, size) if x),
            'controls': btn('restore', 'Restore', ask=ask, off=busy, aria='Restore ' + name, id=s['id'], file=name),
        })
    if rows:
        body += ui.items(rows)
    elif f['backups'] is None:
        body += ui.hint('The list of backups could not be read.')
    else:
        body += ui.now('No backup yet.')
    return ui.card('Backups of this site', body + ui.acts(btn('backup', 'Back up now', off=busy, id=s['id'])))


def tab_site(id, busy):
    s = one(id)
    back = ui.foot(ui.page_link('wordpress', 'All sites', tab='all'))
    try:
        at = workable(s)
    except Problem as e:
        return ui.card(s['name'], ui.hint(str(e)) + ui.facts([('Folder', s['path'])])) + back
    f = facts(s, age=86400 if busy else 600)
    s = view(s)
    return (
        facts_card(s, f, at, busy)
        + core_card(s, busy)
        + parts_card(s, 'plugin', busy)
        + parts_card(s, 'theme', busy)
        + switches_card(s, f, busy)
        + ui.two(admins_card(s, f, busy), backups_card(s, f, busy))
        + back
    )


def password_page(s, login, new):
    return ui.card(
        'The new password',
        ui.hint('It is shown only now and kept nowhere on this page. Copy it before you leave.')
        + ui.facts([('Site', s['name']), ('Login', login)])
        + ui.code(new)
        + ui.acts(ui.link(s['login'], 'Open wp-admin'), ui.page_link('wordpress', 'Back to the site', id=s['id'])),
    )


def missing_page():
    return ui.card(
        'WP Toolkit is not installed',
        ui.hint(
            'This page works through WP Toolkit, which cPanel offers for free. It updates and protects WordPress sites'
            ' as their own account.'
        )
        + ui.acts(
            ui.form(
                'programs',
                ui.button(
                    'one:wpt', 'Install WP Toolkit', main=True, ask='Install WP Toolkit now? It takes a few minutes.'
                ),
            )
        ),
    )


def cut_off_card():
    p = read(PEND, {})
    return ui.card(
        'An update did not finish',
        ui.hint(
            'The update of %s stopped in the middle. Put the earlier files back, then try again. The copy from before,'
            ' with the database, is in %s.' % (p.get('name', 'a site'), p.get('copy', 'the account'))
        )
        + ui.acts(
            btn('putback', 'Put the earlier files back', main=True),
            btn(
                'leave',
                'Leave it as it is',
                plain=True,
                ask='Leave the site as it is now? The copy stays in the account.',
            ),
        ),
    )


def update_steps(rows):
    """One step for each site. rows: [(site, part)]"""
    by = {}
    for s, p in rows:
        by.setdefault(s['id'], (s, []))[1].append(p)
    if not by:
        raise Problem('Choose at least one update.')
    return [
        step(
            'Update %s: %s' % (s['name'], names([p['title'] for p in list_])),
            'update',
            s['id'],
            s['guid'],
            [[p['kind'], p['slug']] for p in list_],
        )
        for s, list_ in by.values()
    ]


def install_step(f):
    domain = f.get('domain', '')
    if domain not in {s['domain'] for s in known() if not s['off'] and s['kind'] != 'parked'}:
        raise Problem('Choose a domain of this server.')
    folder = f.get('folder', '').strip().strip('/')
    folder = '/' + folder if folder else ''
    if folder and not fits(FOLDER, folder):
        raise Problem('A folder may have letters, digits, dots, dashes and underscores.')
    title = word(f.get('title'))
    if not title or title.startswith('-'):
        raise Problem('Give the site a name that does not start with a dash.')
    login = f.get('login', '').strip()
    if not fits(r'^[A-Za-z0-9_][\w.-]{2,39}$', login):
        raise Problem('The login needs 3 to 40 letters, digits, dots, dashes or underscores.')
    email = f.get('email', '').strip()
    if not fits(r'^[A-Za-z0-9][\w.+-]{0,63}@([A-Za-z0-9-]+\.)+[A-Za-z]{2,}$', email):
        raise Problem('This is not an email address.')
    return step('Install WordPress on ' + domain + folder, 'install', domain, folder, title, login, email)


def picked(do, f):
    show = f.get('show', '')
    rows = [(s, p) for s in map(view, listing()) for p in waiting(s) if s['user']]
    if do == 'update-picked':
        return [(s, p) for s, p in rows if f.get('u:%d:%s' % (s['id'], pid(p)))]
    here = {s['id'] for s in chosen([s for s, _p in rows], f)}
    off_ = suspended()
    return [
        (s, p)
        for s, p in rows
        if s['id'] in here and s['domain'] not in off_ and (show not in KIND or p['kind'] == show)
    ]


def site_steps(do, f):
    """The steps of a button on the page of one site"""
    s = one(f['id'])
    if do == 'backup':
        return [step('Back up ' + s['name'], 'backup', s['id'], s['guid'])]
    if do == 'restore':
        if f.get('file') not in [b[0] for b in seen(s, 86400).get('backups') or []]:
            raise Problem('This backup is not in the list any more.')
        return [step('Restore ' + s['name'], 'restore', s['id'], s['guid'], f['file'])]
    todo = [p for p in waiting(view(s)) if do == 'update-all' or pid(p) == f.get('part')]
    steps = update_steps([(s, p) for p in todo])
    if f.get('minor'):
        steps[0]['args'].append(True)
    return steps


def steps_for(do, f):
    if do == 'look':
        return [step('Ask every site for updates', 'look')]
    if do == 'scan':
        return [step('Look for WordPress in the folders of all domains', 'find')]
    if do in ('add', 'add-all'):
        todo = [x for x in missing() if do == 'add-all' or x['path'] == f.get('path')]
        if not todo:
            raise Problem('This site is in the list already, or it is gone.')
        return [step('Add %s%s' % (x['domain'], x['sub']), 'register', x['path']) for x in todo]
    if do in ('update-picked', 'update-list'):
        return update_steps(picked(do, f))
    if do == 'install':
        return [install_step(f)]
    if do == 'putback':
        return [step('Put back the update that was cut off', 'putback')]
    if do in ('backup', 'restore', 'update', 'update-all') and f.get('id'):
        return site_steps(do, f)
    raise Problem('Unknown button.')


def act(do, f):
    tab = f.get('tab') if f.get('tab') in TABS else ''
    if do == 'find':
        return {'go': address(tab=tab, q=f.get('q', '').strip()[:80], user=f.get('user', ''), show=f.get('show', ''))}
    if not os.path.exists(WPT):
        raise Problem('WP Toolkit is not installed.')
    if do == 'check':
        facts(one(f.get('id')))
    elif do == 'set':
        press(one(f.get('id')), f.get('what', ''), f.get('on') == '1')
    elif do == 'password':
        s = one(f.get('id'))
        return {
            'tab': 'all',
            'html': password_page(s, f.get('login', ''), new_password(s, f.get('login', ''), f.get('ticket'))),
        }
    elif do == 'cron':
        old = os.path.exists(CRON)
        new = f.get('on') == '1'
        if old != new:
            schedule(new)
            title = 'Daily look at WordPress turned ' + ('on' if new else 'off')
            core.record('wordpress', title, 'cron', {'old': old, 'new': new})
    elif do == 'leave':
        held = alone()
        if os.path.exists(PEND):
            os.unlink(PEND)
            core.record('wordpress', 'Left an update that was cut off as it is')
    else:
        core.start('wordpress', steps_for(do, f))
    return {'go': address(id=f['id']) if f.get('id') else address(tab=tab)}


def page(req):
    f = {k: str(v) for k, v in req['form'].items()}
    if req['do']:
        return act(req['do'], f)
    tab = f.get('tab') if f.get('tab') in TABS else 'all'
    if not os.path.exists(WPT):
        return {'tab': tab, 'html': missing_page()}
    j = core.job('wordpress')
    busy = bool(j and j.get('running'))
    top = ui.progress(j)
    if not busy and os.path.exists(PEND):
        top += cut_off_card()
    show = {'all': tab_all, 'updates': tab_updates, 'install': tab_install}[tab]
    try:
        if f.get('id'):
            return {'tab': 'all', 'html': top + tab_site(f['id'], busy)}
        return {'tab': tab, 'html': top + show(f, busy)}
    except Problem as e:
        return {'tab': tab, 'bad': str(e), 'html': top}


JOBS = {
    'look': look,
    'find': find,
    'register': register,
    'update': update,
    'backup': backup,
    'restore': restore,
    'install': install,
    'putback': finish,
}
UNDO = {'update': undo_update, 'switch': undo_switch, 'register': undo_register, 'cron': undo_schedule}
if __name__ == '__main__':
    core.serve(page, issues=issues, jobs=JOBS, undo=UNDO, more={'cron': cron, 'off': off})
