#!/usr/libexec/platform-python
"""WeAreBoss: emails new ImunifyAV finds. ImunifyAV starts it with the details on stdin. It never touches files."""

import sys

sys.dont_write_bytecode = True
import os, json, socket, subprocess

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import tasks

to = tasks.read(tasks.DIR + '/guard.json', {}).get('to') or tasks.contact()
host = socket.gethostname()
clean = lambda s: ''.join(c if c.isprintable() else '?' for c in str(s))[:400]


def find(o, key):
    if isinstance(o, dict):
        if key in o:
            return o[key]
        o = list(o.values())
    for v in o if isinstance(o, list) else []:
        r = find(v, key)
        if r is not None:
            return r


if not to:
    sys.exit('No address is set.')
if sys.argv[1:] == ['--test']:
    subject = 'Test from WeAreBoss'
    body = ['The malware alert works. Nothing was found, this is only a test.']
else:
    try:
        d = json.loads(sys.stdin.read(5000000))
    except ValueError:
        d = {}
    files = find(d, 'malicious_files') or []
    files = files if isinstance(files, list) else [files]
    lines = []
    for f in files[:50]:
        if isinstance(f, dict):
            f = ' | '.join(
                '%s: %s' % (k, f[k]) for k in ('username', 'user', 'file', 'path', 'type', 'status') if f.get(k)
            )
        lines.append('- ' + clean(f))
    subject = 'Malware scanner found something'
    body = [
        'ImunifyAV found suspicious files on %s.' % host,
        '',
        'Number found: ' + clean(len(files) or find(d, 'total_malicious') or 'unknown'),
        '',
    ] + (lines or ['The scanner did not send a file list.'])
    body += [
        '',
        'See them in WHM > Plugins > WeAreBoss > Malware.',
        'It may be a false alarm: check a file before deleting it.',
    ]
msg = 'To: %s\nFrom: WeAreBoss <root@%s>\nSubject: [%s] %s\nContent-Type: text/plain; charset=utf-8\n\n%s\n' % (
    to,
    host,
    host,
    subject,
    '\n'.join(body),
)
sys.exit(
    subprocess.run(
        ['/usr/sbin/sendmail', '-oi', '-f', 'root@' + host, to], input=msg.encode('utf-8', 'replace'), timeout=60
    ).returncode
)
