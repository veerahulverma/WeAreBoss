#!/usr/libexec/platform-python -B
"""WeAreBoss: how busy the server was in the last day, week or month."""

import os, re
from concurrent.futures import ThreadPoolExecutor
import core, ui, checks
from charts import chart
from core import Problem

DAYS = {'day': 1, 'week': 7, 'month': 30}
PARTS = ('cpu', 'load', 'memory', 'disk', 'traffic')
ACCOUNT = re.compile(
    r'<tr[^>]*><td>([a-z][a-z0-9_-]*)</td><td>([a-z0-9.-]*)</td><td>([\d.]+)</td><td>([\d.]+)</td><td>([\d.]+)</td></tr>'
)


def percent(v):
    return '%.0f%%' % v


def per_second(unit):
    return lambda v: '%.*f %s' % (v < 10, v, unit)


def draw(what, points, days):
    if what == 'cpu':
        names = ['In use', 'Disk wait']
        return chart('Processor', points, names, percent, 100, days=days)
    if what == 'load':
        cpus = os.cpu_count() or 1
        said = 'Up to %d is fine.' % cpus
        return chart('CPU load', points, ['Load'], lambda v: '%.1f' % v, limit=cpus, said=said, days=days)
    if what == 'memory':
        return chart('Memory in use', points, ['In use'], percent, 100, said='Without the file cache.', days=days)
    if what == 'disk':
        return chart('Disk', points, ['Read', 'Written'], per_second('MB/s'), days=days)
    return chart('Traffic', points, ['Out', 'In'], per_second('Mbit/s'), days=days)


def accounts_card():
    """cPanel's own daily numbers. The command lines in this list can hold passwords, so only the totals are read."""
    try:
        said = core.run('/usr/local/cpanel/bin/dcpumonview', limit=20)
    except Problem:
        return ''
    rows = [
        [user, domain or '', percent_exact(cpu), percent_exact(memory), sql]
        for user, domain, cpu, memory, sql in ACCOUNT.findall(said)
        if float(cpu) or float(memory)
    ]
    if not rows:
        return ''
    return ui.card(
        'Accounts today',
        ui.hint('The average share of the whole server since midnight.')
        + ui.table(['Account', 'Main domain', 'Processor', 'Memory', 'Database queries'], rows, 'Search accounts'),
    )


def percent_exact(text):
    return '%.1f%%' % float(text)


def page(req):
    tab = req['form'].get('tab')
    tab = tab if tab in DAYS else 'day'
    days = DAYS[tab]
    with ThreadPoolExecutor(len(PARTS)) as pool:
        found = list(pool.map(lambda what: checks.past(what, days), PARTS))
    drawn = [draw(what, points, days) for what, points in zip(PARTS, found) if points]
    if not drawn:
        html = ui.card(
            'Nothing recorded yet',
            ui.hint('The program sysstat records these numbers every 10 minutes. The first charts need about an hour.')
            + ui.acts(ui.page_link('programs', 'Look at the programs')),
        )
    else:
        html = ui.two(*drawn)
    return {'tab': tab, 'html': html + (accounts_card() if tab == 'day' else '')}


if __name__ == '__main__':
    core.serve(page)
