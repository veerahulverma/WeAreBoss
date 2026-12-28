#!/usr/libexec/platform-python -B
"""WeAreBoss: the first page. Is the server fine, and what should be done now."""

import os, re, time
from collections import Counter
import core, ui, checks, sites, debug
from charts import chart
from core import Problem, many


def go(page, text, **query):
    return ui.page_link(page, text, **query).replace('<a ', '<a class="btn-link" ', 1)


def small(do, text, label, **hidden):
    return ui.form('dashboard', ui.button(do, text, plain=True, label=label), **hidden)


def cpu_tile():
    cpus = os.cpu_count() or 1
    load = os.getloadavg()[1]
    part = load / cpus
    kind = ''
    if part < 0.3:
        word = 'Quiet'
    elif part < 0.9:
        word = 'Normal'
    elif part < 1.5:
        word, kind = 'Busy', 'warn'
    else:
        word, kind = 'Too much to do', 'bad'
    return ui.stat(
        'CPU load', '%.1f of %d' % (load, cpus), '%s. Up to %d is fine' % (word, cpus), kind, int(100 * part)
    )


def memory_tile():
    total, free = checks.memory()
    used = 100 - 100 * free / total if total else 0
    kind = ''
    if used < 80:
        word = 'Enough free'
    elif used <= 90:
        word = 'Fairly full'
    else:
        word = 'Almost full'
        kind = 'warn' if used <= 96 else 'bad'
    said = '%s. %s free of %s' % (word, core.size(free), core.size(total))
    return ui.stat('Memory', '%d%% in use' % round(used), said, kind, int(used))


def disk_kind(percent):
    if percent < 85:
        return ''
    return 'warn' if percent < 90 else 'bad'


def disk_tile(disks):
    """The disk of the sites. Another one is only named when it is nearly full."""
    home = checks.home_disk(disks)
    if not home:
        return ui.stat('Disk', 'Not known', 'This kind of disk cannot be read here')
    _mount, size, free, percent = home
    word = {'': 'Enough space', 'warn': 'Filling up', 'bad': 'Almost full'}[disk_kind(percent)]
    said = '%s. %s free of %s.' % (word, core.size(free), core.size(size))
    worst = max(disks, key=lambda d: d[3])
    if worst != home and disk_kind(worst[3]):
        said += ' %s is %d%% full.' % (worst[0], worst[3])
    return ui.stat('Disk', '%d%% in use' % percent, said, disk_kind(percent) or disk_kind(worst[3]), percent)


def uptime():
    up = checks.uptime()
    if up >= 86400:
        return many(up // 86400, 'day')
    return many(up // 3600, 'hour') if up >= 3600 else many(up // 60, 'minute')


def sites_tile():
    said = 'In %s. Server up for %s' % (many(len(core.accounts()), 'account'), uptime())
    return ui.stat('Sites', len(core.sites()), said)


def tiles():
    return '<div class="tiles">%s</div>' % ''.join((
        cpu_tile(),
        memory_tile(),
        disk_tile(checks.disks()),
        sites_tile(),
    ))


# ---- Charts of the last 24 hours


def past():
    """The charts, as far as this server keeps the numbers for them"""
    out = []
    points = checks.past('load')
    if points:
        cpus = os.cpu_count() or 1
        said = 'Up to %d is fine.' % cpus
        out.append(chart('CPU load', points, ['Load'], lambda v: '%.1f' % v, limit=cpus, said=said))
    points = checks.past('memory')
    if points:
        out.append(
            chart('Memory in use', points, ['In use'], lambda v: '%.0f%%' % v, 100, said='Without the file cache.')
        )
    points = checks.past('traffic')
    if points:
        out.append(chart('Traffic', points, ['Out', 'In'], lambda v: '%.*f Mbit/s' % (v < 10, v)))
    return out


# ---- Bars


def kept(name):
    """What another page worked out last, without asking for it again"""
    return core.read('%s/cache-%s.json' % (core.DIR, name), {}).get('value')


def protection_card(guard):
    if not guard or not guard.get('groups'):
        return ''
    rows = [
        (name, '%d of %d' % (on, of), 100 * on / of, 'good' if on == of else 'warn') for name, on, of in guard['groups']
    ]
    badge = ui.pill('good' if guard['on'] == guard['of'] else 'warn', '%d of %d on' % (guard['on'], guard['of']))
    return ui.card('Protection', ui.bars(rows) + ui.foot(ui.page_link('security', 'Open the settings')), badge)


def websites_card():
    certs = kept('sites-certs')
    php = kept('sites-php')
    body = ''
    if certs:
        found = Counter(sites.cert(s['domain'], certs)[0] for s in core.sites())
        body += ui.now('Certificates') + ui.split([
            ('good', 'valid', found['ok']),
            ('warn', 'end soon', found['soon']),
            ('bad', 'expired', found['ended']),
            ('grey', 'other or none', found['self'] + found['other'] + found['none']),
        ])
    if php:
        used = Counter(s['v'] for s in php.values() if s.get('v')).most_common(4)
        most = used[0][1] if used else 1
        rows = [(php_name(v), many(n, 'site'), 100 * n / most, '') for v, n in used]
        body += '<div class="foot">%s%s</div>' % (ui.now('PHP versions'), ui.bars(rows))
    return ui.card('Websites', body + ui.foot(ui.page_link('sites', 'Open all sites'))) if body else ''


def php_name(version):
    digits = re.sub(r'\D', '', version)
    return 'PHP %s.%s' % (digits[0], digits[1:]) if digits else version


def space_card():
    used = kept('sites-disk')
    if not used:
        return ''
    most = sorted(used.items(), key=lambda a: -a[1][0])[:5]
    top = most[0][1][0] or 1
    rows = [(user, core.size(mb * 1048576), 100 * mb / top, '') for user, (mb, _limit) in most]
    return ui.card('Largest accounts', ui.bars(rows) + ui.foot(ui.page_link('debug', 'Open disk space', tab='disk')))


def errors_card():
    found = kept('debug-errors')
    if not found:
        return ''
    sums = Counter()
    for g in found.get('groups') or []:
        if g['level'] != 'grey':
            sums[g.get('site') or 'The server itself'] += g['n'][1]
    most = [(name, n) for name, n in sums.most_common(5) if n]
    if most:
        body = ui.bars([(name, '{:,}'.format(n), 100 * n / most[0][1], '') for name, n in most])
    else:
        body = ui.hint('No errors in the last 24 hours.')
    return ui.card('Errors in 24 hours', body + ui.foot(ui.page_link('debug', 'Open the errors', tab='errors')))


def services_card():
    try:
        found = debug.services()
    except Problem:
        return ''
    rows = [(s['state'] != 'bad', s['name']) for s in found if s['state'] != 'grey']
    down = sum(not good for good, _name in rows)
    badge = ui.pill('bad', '%d not running' % down) if down else ui.pill('good', 'All running')
    return ui.card(
        'Services', ui.lights(rows) + ui.foot(ui.page_link('debug', 'Open the services', tab='services')), badge
    )


def upkeep_card(waiting):
    run = checks.backup_run()
    backup = 'Last run %s' % core.ago(run) if run else 'No run found'
    if not checks.backups_on():
        backup += '. cPanel backups are off'
    sent = kept('mails-sent') or {}
    day = sum(u.get('d', 0) for u in (sent.get('users') or {}).values())
    rows = [
        ('Backups', backup),
        ('Mail waiting', 'Not known right now' if waiting is None else many(waiting, 'message')),
        ('Mail sent', '%s in 24 hours' % many(day, 'message') if sent else 'Not counted yet'),
        ('Speed profile', speed_set() or 'None chosen here'),
        ('Alerts', 'On' if alerts_on() else 'Off'),
        ('System', core.specs()['os']),
    ]
    return ui.card('This server', ui.facts(rows))


def grid(cards):
    return '<div class="two">%s</div>' % ''.join(c for c in cards if c)


def alerts_on():
    s = core.read(core.DIR + '/settings.json', {})
    return bool((s.get('alerts') or {}).get('on')) if isinstance(s, dict) else False


def speed_set():
    """The name of the profile that was chosen on the Speed page, or ''."""
    p = core.read(core.DIR + '/speed.json', {})
    p = p.get('profile') if isinstance(p, dict) else None
    key = p.get('key') if isinstance(p, dict) else None
    return {'fast': 'Fast', 'balanced': 'Balanced', 'busy': 'Busy', 'custom': 'Custom'}.get(key, '')


def steps(r):
    """[(id, title, text, link)] of what a new owner has not done yet."""
    g = r.get('guard')
    out = []
    if g and g['missing']:
        out.append((
            'step:programs',
            'Install the missing programs',
            '%s. One click installs them.' % ', '.join(g['missing']),
            go('security', 'Open'),
        ))
    if g and g['of'] and g['on'] < g['of'] / 2:
        out.append((
            'step:setup',
            'Run Auto setup',
            'Turns on the recommended protections. %d of %d are on now.' % (g['on'], g['of']),
            go('security', 'Open'),
        ))
    if not speed_set():
        out.append((
            'step:speed',
            'Choose a speed profile',
            'Fast, Balanced or Busy: sets PHP, Apache and the database for this server.',
            go('speed', 'Open'),
        ))
    if not alerts_on():
        out.append((
            'step:alerts',
            'Turn on alerts',
            'You get a message when something breaks, by email or Telegram.',
            go('settings', 'Open', tab='alerts'),
        ))
    return out


def hide(id):
    r = checks.last() or {'issues': []}
    for i in r['issues']:
        if i['id'] == id:
            return checks.hide_issue(id, i['title'], i.get('mark'))
    for key, title, _text, _link in steps(r):
        if key == id:
            return checks.hide_issue(id, title)
    raise Problem('This is no longer in the list.')


def change(do, form):
    id = str(form.get('id', ''))
    if do == 'check':
        checks.refresh(fresh=True)
    elif do == 'hide':
        hide(id)
    elif do == 'show':
        if not checks.show_issue(id):
            raise Problem('This is already shown.')
    else:
        raise Problem('Unknown choice.')


MARKS = {
    'good': '<path d="m5 12.5 4.5 4.5L19 7.5"/>',
    'warn': '<path d="M12 6v7M12 17.5v.01"/>',
    'bad': '<path d="M12 6v7M12 17.5v.01"/>',
    'wait': '<path d="M20 12a8 8 0 1 1-2.5-5.8"/>',
}


def head(kind, title, said, busy, button=''):
    return (
        '<section class="card state"%s><span class="mark %s"><svg viewBox="0 0 24 24"'
        ' aria-hidden="true">%s</svg></span><div><h3>%s</h3>%s</div>%s</section>'
        % (' data-run="1"' if busy else '', kind, MARKS[kind], ui.esc(title), ui.hint(said), button)
    )


def first_head(busy, again):
    if busy:
        return head('wait', 'Checking the server for the first time', 'This takes a few seconds.', busy)
    said = 'Press Check again. The details are in /var/log/weareboss.log.'
    return head('warn', 'The first check did not finish', said, busy, again)


def result_head(r, todo, busy, again):
    names = sorted(checks.NAMES.get(a, a).replace('The server', 'the server') for a in checks.unknown(r))
    bad = sum(i['level'] == 'bad' for i in todo)
    if todo:
        title = '%s attention' % many(len(todo), 'thing needs', 'things need')
    elif names:
        title = 'Nothing found that needs attention'
    else:
        title = 'Everything is fine'
    said = []
    if bad:
        said.append('%s urgent.' % many(bad, 'is', 'are') if bad < len(todo) else 'Urgent.')
    said.append('Checking again now.' if busy else 'Checked %s.' % core.ago(r['at']))
    if names:
        said.append('No full answer from: %s.' % ', '.join(names))
    kind = 'bad' if bad else 'warn' if todo or names else 'good'
    return head(kind, title, ' '.join(said), busy, again)


def todo_row(i):
    if i['id'] == 'server:reboot':
        link = '<a class="btn-link" href="../../%s">Restart page in WHM</a>' % checks.REBOOT
    else:
        link = go(i['page'], 'Open', **i['query'])
    return {
        'name': i['title'],
        'badge': ui.pill('bad', 'Urgent') if i['level'] == 'bad' else ui.pill('warn', 'Plan it'),
        'text': i['text'],
        'controls': link + small('hide', 'Hide', 'Hide: ' + i['title'], id=i['id']),
    }


def step_row(step):
    id, title, text, link = step
    return {'name': title, 'text': text, 'controls': link + small('hide', 'Hide', 'Hide: ' + title, id=id)}


def hidden_row(id, entry):
    title = entry.get('title', id)
    return {
        'name': title,
        'text': 'Hidden ' + core.ago(entry.get('at', 0)),
        'controls': small('show', 'Show again', 'Show again: ' + title, id=id),
    }


def later(r):
    """The first steps and what was hidden"""
    hidden = checks.hidden()
    out = ''
    first = [s for s in steps(r) if s[0] not in hidden]
    if first:
        out += ui.group('First steps', ui.items([step_row(s) for s in first]))
    if hidden:
        said = (
            'These are not shown and not sent as an alert. A security notice comes back by itself when more is'
            ' affected.'
        )
        rows = [hidden_row(id, entry) for id, entry in reversed(list(hidden.items()))]
        out += ui.more('Hidden (%d)' % len(hidden), ui.hint(said) + ui.items(rows))
    return out


def page(req):
    if req['do']:
        change(req['do'], req['form'])
        return {'go': 'dashboard'}
    r = checks.last()
    fresh = r and r['at'] >= time.time() - checks.FRESH
    busy = checks.running() if fresh else checks.refresh()
    again = ui.form('dashboard', ui.button('check', 'Check again'))
    if not r:
        body = first_head(busy, again) + tiles() + grid(past() + [services_card()])
    else:
        todo = checks.shown(r['issues'])
        body = result_head(r, todo, busy, again) + tiles()
        if todo:
            body += ui.group('What to do now', ui.items([todo_row(i) for i in todo]))
        body += ui.group('Last 24 hours', grid(past() + [errors_card()]))
        body += ui.group(
            'Details',
            grid([
                protection_card(r.get('guard')),
                websites_card(),
                space_card(),
                upkeep_card(r.get('queue')),
            ]),
        )
        body += services_card() + later(r)
    return {'html': '<div class="dash">%s</div>' % body}


def collect(how=''):
    checks.collect(how == 'fresh')


if __name__ == '__main__':
    core.serve(page, more={'collect': collect})
