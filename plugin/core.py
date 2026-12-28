"""WeAreBoss: what every page shares. Pages are root programs, so everything read from a customer's folder is untrusted.
A page module defines page(req) and ends with: if __name__ == '__main__': core.serve(page, issues=issues, jobs=JOBS, undo=UNDO, more=MORE)
See docs/pages.md for the contract."""

import sys

sys.dont_write_bytecode = True  # the updater compares this folder with GitHub
import os, re, json, time, glob, pwd, stat, subprocess

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import tasks
from tasks import Problem, run, read, save, put, lock, contact, mail, reload_apache

os.environ['HOME'] = '/root'
DIR = tasks.DIR
HOME = '/usr/local/cpanel/whostmgr/docroot/cgi/weareboss'
HISTORY = DIR + '/history.json'
SCRIPTS = '/usr/local/cpanel/scripts/'


def log(text):
    """A full disk does not stop the work that is being logged."""
    try:
        tasks.log(text)
    except OSError:
        pass


def api(call, *args):
    """WHM API 1. api('listaccts', 'want=user,domain') returns the data part or raises Problem."""
    out = run('/usr/local/cpanel/bin/whmapi1', '--output=json', call, *args, limit=120)
    d = None
    for m in re.finditer(r'(?m)^\{', out):  # cPanel can print a warning before or after the answer
        try:
            d = json.JSONDecoder().raw_decode(out, m.start())[0]
        except ValueError:
            continue
        if isinstance(d.get('metadata'), dict):
            break
    else:
        raise Problem('WHM gave no readable answer to %s.' % call)
    if not d['metadata'].get('result'):
        raise Problem(d['metadata'].get('reason') or call)
    return d.get('data') or {}


def text(path):
    """A system file as text. Never use it for files in /home, use peek() there."""
    try:
        with open(path, newline='', errors='replace') as f:
            return f.read()
    except (FileNotFoundError, NotADirectoryError):
        return ''


def rewrite(path, new):
    """Replaces a system file at once, with the same owner and mode."""
    if '\ufffd' in new:
        raise Problem('%s has characters that cannot be read, so it was not changed.' % path)
    st = os.stat(path)
    put(path + '.wab', new, st.st_mode & 0o777)
    os.chown(path + '.wab', st.st_uid, st.st_gid)
    os.rename(path + '.wab', path)


def peek(path, last=200000):
    """The last bytes of a file that a customer may control. Follows no link at the end, opens no pipe or device."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except OSError:
        return ''
    st = os.fstat(fd)
    own = re.match(r'^/home\d*/([a-z][a-z0-9_-]*)/', path)
    mine = True
    if own:  # a linked folder on the way must not lead to somebody else's file
        try:
            mine = st.st_uid == pwd.getpwnam(own.group(1)).pw_uid
        except KeyError:
            mine = False
    if not stat.S_ISREG(st.st_mode) or not mine:
        os.close(fd)
        return ''
    with os.fdopen(fd, 'rb') as f:
        f.seek(max(0, st.st_size - last))
        return f.read(last).decode('utf-8', 'replace')


def as_user(user, *cmd, **k):
    """Runs a command as the account. Use it for everything that walks or changes a customer's folder."""
    if not re.match(r'^[a-z][a-z0-9_-]{0,31}$', user) or user == 'root':
        raise Problem('Unknown account.')
    return run('runuser', '-u', user, '--', *cmd, **k)


def hide(t):
    """Masks passwords, tokens, keys, cookies and email addresses before text is shown or sent."""
    t = tasks.hide(str(t))
    word = r'(?i)((?:pass(?:word|wd|phrase)?|pwd|secret|token|api[_-]?key|auth|cookie|sess(?:ion)?(?:id)?|bearer|signature|key)'
    t = re.sub(r'(?s)(-----BEGIN [A-Z ]*PRIVATE KEY-----).*?(-----END|\Z)', r'\1 [hidden] \2', t)
    t = re.sub(
        r'(?i)((?:__construct|connect|login|authenticate|signon|password|imap_open)\w*\()[^)\n]+', r'\1[hidden]', t
    )
    t = re.sub(r'(?i)(\b(?:authorization|cookie)\\?["\']?\s*:\s*)[^\r\n"\']{4,}', r'\1[hidden]', t)
    t = re.sub(
        r'(?i)(\b(?:mysql|mariadb)\w*\s(?:[^\n|;]*?\s)?-p)[^\s"\']+|(\s--?(?:password|passwd|pass|token|secret)['
        r' =])\S+',
        lambda m: (m.group(1) or m.group(2)) + '[hidden]',
        t,
    )
    t = re.sub(
        word + r'(?:\\?["\']?\s*(?:=>|=|:)|["\']\s*,)\s*)(\\?["\'])(?:(?!\2)[^\n]){1,300}\2', r'\1\2[hidden]\2', t
    )
    t = re.sub(word + r'\\?["\']?\s*(?:=>|=|:)\s*\\?["\']?|bearer\s+)(?!YES\)|NO\))[^\s"\'&,;<>]{4,}', r'\1[hidden]', t)
    t = re.sub(r'\bcpsess\d{4,}', 'cpsess[hidden]', t)
    t = re.sub(r'(://[^/\s:@]+:)[^\s/]+@', r'\1[hidden]@', t)
    t = re.sub(r'\b\d{6,12}:[A-Za-z0-9_-]{30,}', '[hidden]', t)
    t = re.sub(r'\b[A-Za-z0-9_-]{40,}\b', '[hidden]', t)
    return re.sub(r'\b([A-Za-z0-9])[A-Za-z0-9._%+-]*@([A-Za-z0-9.-]+\.[A-Za-z]{2,})\b', r'\1***@\2', t)


def cached(name, seconds, make, fresh=False):
    """Keeps a slow answer in the data folder. make() has to return something JSON can hold."""
    p = '%s/cache-%s.json' % (DIR, name)
    c = read(p, {})
    if not fresh and c.get('at', 0) > time.time() - seconds:
        return c['value']
    v = make()
    try:
        save(p, {'at': time.time(), 'value': v})
    except OSError:
        pass
    return v


def needs_reboot():
    # cPanel takes two seconds to answer this. An answer from before the last restart is not used.
    up = float(text('/proc/uptime').split()[0])
    return cached('reboot', min(600, up), lambda: str(api('system_needs_reboot').get('needs_reboot') or '0') != '0')


def specs():
    """{'ram': MB, 'swap': MB, 'cpus': n, 'ssd': bool, 'os': text, 'cpanel': text}. ssd is about the disk that holds
    /home."""
    m = dict(re.findall(r'(?m)^(\w+):\s+(\d+)', text('/proc/meminfo')))
    rot = '0'
    try:
        dev = run('findmnt', '-no', 'SOURCE', '-T', '/home').strip().split('[')[0]
        # -s also lists the disks below a RAID or LVM
        rot = '1' if '1' in run('lsblk', '-sno', 'ROTA', dev).split() else '0'
    except Problem:
        pass
    return {
        'ram': int(m.get('MemTotal', 0)) // 1024,
        'swap': int(m.get('SwapTotal', 0)) // 1024,
        'cpus': os.cpu_count() or 1,
        'ssd': rot == '0',
        'os': (re.search(r'PRETTY_NAME="([^"]+)"', text('/etc/os-release')) or [0, ''])[1],
        'cpanel': text('/usr/local/cpanel/version').strip(),
    }


def accounts():
    """{user: main domain}"""
    out = {}
    for l in text('/etc/trueuserdomains').splitlines():
        d, _s, u = l.partition(':')
        if re.match(r'^[a-z][a-z0-9_-]*$', u.strip()):
            out[u.strip()] = d.strip().lower()
    return out


def sites():
    """[{'domain','user','kind': main|sub|addon|parked,'main','root','php'}] for every site on this server."""
    out = []
    for l in text('/etc/userdatadomains').splitlines():
        d, _s, rest = l.partition(': ')
        f = rest.split('==')
        if len(f) >= 5 and '*' not in d:
            out.append({
                'domain': d.strip(),
                'user': f[0],
                'kind': f[2],
                'main': f[3],
                'root': f[4],
                'php': f[9] if len(f) > 9 else '',
            })
    return out


def php_versions():
    return [p.split('/')[3] for p in sorted(glob.glob('/opt/cpanel/ea-php*/root/usr/bin/php'))]


def is_active(unit):
    return subprocess.run(['systemctl', 'is-active', '--quiet', unit]).returncode == 0


def has(package):
    return subprocess.run(['rpm', '-q', package], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode == 0


def when(t):
    return time.strftime('%d %b %Y, %H:%M', time.localtime(t)).lstrip('0')


def ago(t):
    s = max(0, int(time.time() - t))
    for n, w in ((86400, 'day'), (3600, 'hour'), (60, 'minute')):
        if s >= n:
            return '%d %s%s ago' % (s // n, w, '' if s // n == 1 else 's')
    return 'just now'


def size(b):
    b = float(b)
    for u in ('B', 'KB', 'MB', 'GB', 'TB'):
        if b < 1024 or u == 'TB':
            return ('%d %s' if u in ('B', 'KB') or b >= 100 else '%.1f %s') % (b, u)
        b /= 1024


def many(n, one, more=None):
    return '%d %s' % (n, one if n == 1 else more or one + 's')


def record(page, title, undo=None, args=None):
    """Call it after each change. undo is a name in the page's UNDO, args is JSON data it gets back."""
    held = lock('history')
    h = read(HISTORY, [])
    h.append({
        'id': '%d-%d' % (time.time() * 1000, os.getpid()),
        'at': int(time.time()),
        'page': page,
        'title': title,
        'undo': undo,
        'args': args,
        'undone': False,
    })
    save(HISTORY, h[-300:])
    log('%s: %s' % (page.capitalize(), title))
    held.close()


def job_file(page):
    return '%s/job-%s.json' % (DIR, page)


def job(page):
    """The last job of a page or None. ui.progress() shows it and keeps the page fresh."""
    p = job_file(page)
    j = read(p, None)
    if j and j.get('running') and time.time() - j['at'] > 5 and not is_active('weareboss-' + page):
        j = read(p, j)
        if j.get('running'):
            j.update(running=False, stopped=True, ended=int(os.stat(p).st_mtime))
    return j


def start(page, steps):
    """steps: [{'name': 'shown to people', 'call': 'name in JOBS', 'args': [JSON data]}]. One job per page at a time."""
    held = lock('start-' + page)
    j = job(page)
    if j and j.get('running'):
        raise Problem('An earlier change is still running. Wait until it has finished.')
    for s in steps:
        s.update(result='waiting')
    save(job_file(page), {'running': True, 'at': int(time.time()), 'steps': steps})
    try:
        run('systemd-run', '--quiet', '--collect', '--unit=weareboss-' + page, HOME + '/' + page + '.py', 'job')
    except Problem as e:
        for s in steps:
            s.update(result='failed', why='It could not be started, so nothing was changed.')
        save(job_file(page), {'running': False, 'at': int(time.time()), 'steps': steps})
        raise Problem('The work could not be started, so nothing was changed. %s' % e)
    held.close()


def work(page, jobs):
    p = job_file(page)
    j = read(p, {})
    for s in j.get('steps', []):
        s['result'] = 'running'
        save(p, j)
        try:
            s['said'] = jobs[s['call']](*(s.get('args') or [])) or ''
            s['result'] = 'done'
        except Problem as e:
            s.update(result='failed', why=hide(e)[:500])
        except Exception as e:
            s.update(result='failed', why='Unexpected problem (%s).' % type(e).__name__)
            log('%s: %s %s' % (page, s['name'], hide(repr(e))[:300]))
        save(p, j)
        if s['result'] == 'failed' and s.get('stop'):
            for x in j['steps']:
                x['result'] = 'skipped' if x['result'] == 'waiting' else x['result']
            break
    j.update(running=False, ended=int(time.time()))
    save(p, j)


def issue(id, level, title, text, page, **query):
    """One thing that needs attention, for the Dashboard and the alerts. level: bad or warn. id stays the same while
    the problem lasts."""
    return {'id': page + ':' + id, 'level': level, 'title': title, 'text': text, 'page': page, 'query': query}


def ask(page, cmd, data=None, limit=60):
    """Runs another page's program and returns its JSON: ask('sites', 'issues')"""
    try:
        p = subprocess.run(
            [HOME + '/' + page + '.py', cmd],
            input=json.dumps(data or {}).encode(),
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            timeout=limit,
        )
    except (OSError, subprocess.TimeoutExpired):
        raise Problem('The %s page did not answer in time.' % page)
    try:
        return json.loads(p.stdout.decode())
    except ValueError:
        raise Problem('The %s page gave no answer.' % page)


def serve(page, issues=None, jobs=None, undo=None, more=None):
    """Commands: page (request as JSON on stdin) | issues | job | undo (JSON on stdin) | the names in more, for cron
    and tests."""
    name = os.path.basename(sys.argv[0])[:-3]
    cmd = sys.argv[1] if len(sys.argv) > 1 else 'page'
    os.makedirs(DIR, 0o700, exist_ok=True)
    if cmd == 'job':
        return work(name, jobs or {})
    if more and cmd in more:
        return more[cmd](*sys.argv[2:])
    out = {}
    try:
        if cmd == 'issues':
            out = {'issues': issues() if issues else []}
        elif cmd == 'undo':
            a = json.load(sys.stdin)
            out = {'ok': (undo or {})[a['undo']](a.get('args')) or 'Undone.'}
        elif cmd == 'page':
            raw = sys.stdin.read() if not sys.stdin.isatty() else ''
            req = json.loads(raw or '{}')
            req.setdefault('form', {})
            req.setdefault('post', False)
            req['do'] = req['form'].get('do', '') if req['post'] else ''
            try:
                out = page(req)
            except Problem as e:
                if not req['do']:
                    raise
                out = page(dict(req, post=False, do=''))
                out['bad'] = hide(e)
        else:
            raise Problem('Unknown command.')
    except Problem as e:
        out = {'bad': hide(e), 'html': ''}
    except Exception as e:
        import traceback

        log('%s: %s' % (name, hide(traceback.format_exc())[-1500:]))
        out = {
            'bad': 'Unexpected problem (%s). The details are in /var/log/weareboss.log.' % type(e).__name__,
            'html': '',
        }
    # A file name can hold bytes that are no text, and Perl refuses the whole answer because of one
    print(json.dumps(json.loads(json.dumps(out, ensure_ascii=False).encode('utf-8', 'replace').decode())))
