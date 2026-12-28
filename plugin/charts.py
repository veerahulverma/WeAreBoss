"""WeAreBoss: line charts made of [[time, value, ...], ...], used by the Dashboard and the Monitor page."""

import json, math, time
import ui


def clock(t):
    return time.strftime('%H:%M', time.localtime(t))


def unbroken(points, gap):
    """Splits the points where the server recorded nothing for longer than gap seconds."""
    runs = [[points[0]]]
    for a, b in zip(points, points[1:]):
        if b[0] - a[0] > gap:
            runs.append([])
        runs[-1].append(b)
    return runs


def round_top(value):
    """The next 1, 2 or 5 above the value, times ten, a hundred and so on"""
    size = 10 ** math.floor(math.log10(value)) if value > 0 else 1
    return next(n * size for n in (1, 2, 4, 5, 10) if n * size >= value)


def moment(t, days):
    """The time alone in a chart of one day, otherwise with the date"""
    return time.strftime('%H:%M' if days == 1 else '%-d %b, %H:%M', time.localtime(t))


def thin(points, seconds):
    """Averages of so many seconds, so that a month fits into one line"""
    parts = {}
    for p in points:
        parts.setdefault(p[0] // seconds, []).append(p)
    return [[sum(v) / len(v) for v in zip(*parts[k])] for k in sorted(parts)]


def plot(points, top, limit, days=1):
    """The lines as SVG on a field of 1000 by 100. Made from numbers only."""
    start = time.time() - 86400 * days
    unit = 86.4 * days

    def path(run, i):
        spots = ((max(0, (p[0] - start) / unit), 100 - 100 * min(1, p[i] / top)) for p in run)
        return 'L'.join('%.1f %.1f' % spot for spot in spots)

    step = sorted(b[0] - a[0] for a, b in zip(points, points[1:]))[len(points) // 2 - 1]
    runs = unbroken(points, 3 * step)
    out = ''
    if len(points[0]) == 2:
        for run in runs:
            ends = (max(0, (run[-1][0] - start) / unit), max(0, (run[0][0] - start) / unit))
            out += '<path class="area" d="M%sL%.1f 100L%.1f 100Z"/>' % ((path(run, 1),) + ends)
    if limit and limit < top:
        out += '<path class="limit" d="M0 {0:.1f}H1000"/>'.format(100 - 100 * limit / top)
    for i in range(1, len(points[0])):
        line = ''.join('M' + path(run, i) + ('h1' if len(run) == 1 else '') for run in runs)
        out += '<path class="%s" d="%s"/>' % ('ab'[i - 1], line)
    return '<svg viewBox="0 0 1000 100" preserveAspectRatio="none" aria-hidden="true">%s</svg>' % out


def by_time(points, show, days=1):
    """Rows of a table, newest first: time, then average and highest of each line"""
    form = '%H' if days == 1 else ''
    parts = {}
    for p in points:
        parts.setdefault(time.strftime('%Y-%m-%d ' + form, time.localtime(p[0])), []).append(p)
    rows = []
    for _name, group in sorted(parts.items(), reverse=True):
        row = [clock(group[0][0]) if days == 1 else time.strftime('%a, %-d %b', time.localtime(group[0][0]))]
        for values in list(zip(*group))[1:]:
            row += [show(sum(values) / len(values)), show(max(values))]
        rows.append(row)
    return rows


def chart(title, points, names, show, top=0, limit=0, said='', days=1):
    """names: one for each line. show turns a value into text. top fixes the scale, limit adds a dashed line."""
    start = time.time() - 86400 * days
    high = max(points, key=lambda p: p[1])
    line = points if days == 1 else thin(points, 300 * days)
    top = top or round_top(1.1 * max(max(p[1:]) for p in line))
    summary = '%s Highest %s at %s.' % (said, show(high[1]), moment(high[0], days))
    spots = [[round((p[0] - start) / (864 * days), 2), moment(p[0], days)] + [show(v) for v in p[1:]] for p in line]
    legend = ''.join('<span>%s</span>' % ui.esc(name) for name in names)
    heads = ['From' if days == 1 else 'Day']
    for name in names:
        heads += ['Average', 'Highest'] if len(names) == 1 else [name + ', average', name + ', highest']
    return (
        '<section class="card chart" data-points="%s"><div class="top"><h3>%s</h3><b>%s</b></div>'
        '<div class="line"><p class="hint">%s</p><div class="legend"%s>%s</div></div><div class="graph">'
        '<div class="scale"><span>%s</span><span>%s</span><span>0</span></div>'
        '<div class="plot" tabindex="0" role="img" aria-label="%s, %s. %s">%s'
        '<i class="cursor"></i><div class="tip"></div></div>'
        '<div class="times"><span>%s</span><span>%s</span><span>Now</span></div></div>%s</section>'
        % (
            ui.esc(json.dumps(spots)),
            ui.esc(title),
            ui.esc(show(points[-1][1])),
            ui.esc(summary.strip()),
            ' hidden' if len(names) == 1 else '',
            legend,
            ui.esc(show(top)),
            ui.esc(show(top / 2)),
            ui.esc(title),
            'last 24 hours' if days == 1 else 'last %d days' % days,
            ui.esc(summary.strip()),
            plot(line, top, limit, days),
            moment(start, days),
            moment(start + 43200 * days, days),
            ui.more('Hour by hour' if days == 1 else 'Day by day', ui.table(heads, by_time(points, show, days))),
        )
    )
