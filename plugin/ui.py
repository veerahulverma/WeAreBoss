"""WeAreBoss: the building blocks of a page. Every function returns HTML. Text arguments are escaped here,
arguments named html or body are not, so build those only from these functions."""

from html import escape


def esc(t):
    return escape(str('' if t is None else t), quote=True)


def attrs(d):
    return ''.join(
        ' %s="%s"' % (k.rstrip('_').replace('_', '-'), esc(v)) if v is not True else ' ' + k.rstrip('_')
        for k, v in d.items()
        if v is not None and v is not False
    )


KINDS = {'good': '', 'bad': ' off', 'warn': ' new', 'grey': ' grey'}


def pill(kind, text):
    return '<span class="pill%s">%s</span>' % (KINDS[kind], esc(text))


def end(*parts):
    """The right end of a row: a state first, then what can be pressed"""
    return '<div class="end">%s</div>' % ''.join(parts)


def hint(text):
    return '<p class="hint">%s</p>' % esc(text)


def now(text):
    return '<p class="now">%s</p>' % esc(text) if text else ''


def note(kind, text):
    return '<div class="note %s" role="status">%s</div>' % (kind, esc(text))


def link(href, text):
    return '<a href="%s">%s</a>' % (esc(href), esc(text))


def page_link(page, text, **query):
    return link('index.cgi?' + '&'.join(['page=' + page] + ['%s=%s' % (k, quote(v)) for k, v in query.items()]), text)


def quote(v):
    from urllib.parse import quote as q

    return q(str(v), safe='')


def whm(path, text):
    """Link to one of WHM's own pages, for example whm('scripts2/tweaksettings', 'Tweak Settings')."""
    return '<a href="../../%s" class="out">%s</a>' % (esc(path.lstrip('/')), esc(text))


def code(text):
    return '<pre class="code">%s</pre>' % esc(text)


def card(title, body, badge='', side=''):
    """badge and side are shown at the right end of the title: a pill and a toggle."""
    head = '<h3>%s</h3>' % esc(title)
    if badge or side:
        head = '<div class="line">%s%s</div>' % (head, end(badge, side))
    return '<section class="card">%s%s</section>' % (head, body)


def group(title, body):
    return '<section class="grp"><h3>%s</h3>%s</section>' % (esc(title), body)


def two(*cards):
    return '<div class="two">%s</div>' % ''.join(cards)


def three(*cards):
    return '<div class="three">%s</div>' % ''.join(cards)


def stat(label, value, said='', kind='', percent=None):
    """A big number with a label. kind: good, warn, bad. percent adds a bar."""
    return '<section class="card stat%s"><p>%s</p><b>%s</b>%s%s</section>' % (
        ' ' + kind if kind else '',
        esc(label),
        esc(value),
        meter(percent, kind) if percent is not None else '',
        '<p>%s</p>' % esc(said) if said else '',
    )


def meter(percent, kind=''):
    return '<div class="meter %s"><i style="width:%d%%"></i></div>' % (esc(kind), max(0, min(100, percent)))


def bars(rows):
    """Compares numbers: [(name as text or Html, value as text, percent of the full width, kind)]"""
    return '<ul class="bars">%s</ul>' % ''.join(
        '<li><div>%s</div><span>%s</span>%s</li>'
        % (name if isinstance(name, Html) else esc(name), esc(value), meter(percent, kind))
        for name, value, percent, kind in rows
    )


def split(parts):
    """One bar made of several counts: [(kind, name, count)]. kind: good, warn, bad, grey."""
    parts = [p for p in parts if p[2]]
    return '<div class="split" aria-hidden="true">%s</div><ul class="parts">%s</ul>' % (
        ''.join('<i class="%s" style="flex-grow:%d"></i>' % (esc(kind), n) for kind, _name, n in parts),
        ''.join('<li class="%s">%d %s</li>' % (esc(kind), n, esc(name)) for kind, name, n in parts),
    )


def lights(rows):
    """Names with a green or red light: [(good, text)]"""
    return '<ul class="lights">%s</ul>' % ''.join(
        '<li%s>%s</li>' % ('' if good else ' class="bad"', esc(text)) for good, text in rows
    )


def foot(html):
    return '<div class="foot">%s</div>' % html


def facts(pairs):
    """[(label, text or Html)]"""
    return '<dl class="facts">%s</dl>' % ''.join(
        '<div><dt>%s</dt><dd>%s</dd></div>' % (esc(k), v if isinstance(v, Html) else esc(v)) for k, v in pairs
    )


class Html(str):
    pass  # marks a cell that is already HTML: Html(pill('good', 'On'))


def kind(right, cell):
    short = not isinstance(cell, Html) and len(str(cell)) < 20
    names = ' '.join(['r'] * right + ['short'] * short)
    return ' class="%s"' % names if names else ''


def table(heads, rows, find='', empty='Nothing to show.'):
    """rows: lists of text or Html cells. find: placeholder of a search box that filters the rows. A column called State
    is moved to the right end, before the buttons."""
    if not rows:
        return hint(empty)
    if 'State' in heads:
        n = heads.index('State')
        end_ = len(heads) - (heads[-1] == '')
        order = [i for i in range(end_) if i != n] + [n] + list(range(end_, len(heads)))
        heads = [heads[i] for i in order]
        rows = [[r[i] for i in order] for r in rows]
    side = {len(heads) - 1} if heads[-1] in ('', 'State', 'On') else set()
    side |= {i for i, h in enumerate(heads) if h == 'State'}
    box = (
        '<input type="search" class="find" data-find placeholder="%s" aria-label="%s" autocomplete="off">'
        % (esc(find), esc(find))
        if find
        else ''
    )
    return (
        '<div class="tbl">%s<div class="scroll"><table><thead><tr>%s</tr></thead><tbody>%s</tbody></table></div><p'
        ' class="hint" data-none hidden>Nothing matches your search.</p></div>'
        % (
            box,
            ''.join('<th scope="col"%s>%s</th>' % (' class="r"' * (i in side), esc(h)) for i, h in enumerate(heads)),
            ''.join(
                '<tr>%s</tr>'
                % ''.join(
                    '<td data-h="%s"%s>%s</td>' % (esc(h), kind(i in side, c), c if isinstance(c, Html) else esc(c))
                    for i, (h, c) in enumerate(zip(heads, r))
                )
                for r in rows
            ),
        )
    )


def frame(src, title):
    """Another page of WHM, shown inside this one"""
    return '<iframe class="frame" src="%s" title="%s"></iframe>' % (esc(src), esc(title))


def items(list_):
    """Rows with a name and buttons. Each: dict(name, badge, text, now, controls, pick). pick is a checkbox name."""
    picks = any(i.get('pick') for i in list_)
    return '<div class="list">%s</div>' % ''.join(
        '<div class="row item">%s<div class="what"><b>%s</b><p>%s</p>%s</div><div class="mark">%s</div>'
        '<div class="ctl">%s</div></div>'
        % (
            (
                '<div class="pickbox"><input type="checkbox" class="pick" name="%s" value="1" aria-label="Select'
                ' %s"></div>' % (esc(i['pick']), esc(i['name']))
                if i.get('pick')
                else '<div class="pickbox"></div>' if picks else ''
            ),
            esc(i['name']),
            esc(i.get('text', '')),
            now(i.get('now', '')),
            i.get('badge', ''),
            i.get('controls', ''),
        )
        for i in list_
    )


def more(title, body):
    return '<details class="more"><summary>%s</summary>%s</details>' % (esc(title), body)


def button(do, text, main=False, ask='', plain=False, off=False, label=''):
    """Submits the form around it with do=<do>. ask is a question shown first. Every change needs one if it can
    disturb a site."""
    return '<button name="do"%s>%s</button>' % (
        attrs({
            'value': do,
            'class': 'main' if main else 'plain' if plain else None,
            'data-ask': ask or None,
            'disabled': off,
            'aria-label': label or None,
        }),
        esc(text),
    )


def form(page, body, **hidden):
    """hidden values are sent along: form('sites', button('php', 'Save'), domain='example.com')"""
    return '<form method="post" action="index.cgi?page=%s">%s%s</form>' % (
        page,
        ''.join('<input type="hidden" name="%s" value="%s">' % (esc(k), esc(v)) for k, v in hidden.items()),
        body,
    )


def acts(*buttons):
    return '<div class="acts">%s</div>' % ''.join(buttons)


def field(name, label, value='', type='text', wide=False, **a):
    return '<label class="fld%s">%s <input type="%s" name="%s" value="%s"%s></label>' % (
        ' wide' if wide else '',
        esc(label),
        type,
        esc(name),
        esc(value),
        attrs(a),
    )


def choose(name, label, options, value=''):
    """options: [(value, text)]"""
    return '<label class="fld">%s <select name="%s">%s</select></label>' % (
        esc(label),
        esc(name),
        ''.join(
            '<option value="%s"%s>%s</option>' % (esc(v), ' selected' if str(v) == str(value) else '', esc(t))
            for v, t in options
        ),
    )


def toggle(do, label, on, ask='', off=False):
    """Turns something on or off as soon as it is clicked: form('sites', toggle('off' if on else 'on', 'Alerts', on))"""
    return '<button name="do"%s><i></i></button>' % attrs({
        'value': do,
        'class': 'switch',
        'role': 'switch',
        'aria-checked': 'true' if on else 'false',
        'aria-label': label,
        'data-action': 'Turn off' if on else 'Turn on',
        'data-ask': ask or None,
        'disabled': off,
    })


def check(name, title, text='', on=False):
    return '<label class="chk"><input type="checkbox" name="%s" value="1"%s><span><b>%s</b>%s</span></label>' % (
        esc(name),
        ' checked' if on else '',
        esc(title),
        esc(text),
    )


WORDS = {'waiting': 'Waiting', 'running': 'Working', 'done': 'Done', 'failed': 'Failed', 'skipped': 'Skipped'}


def progress(j):
    """The card of a background job: progress(core.job('speed')). Shown while it runs and for half an hour after."""
    import time

    if not j or not (j.get('running') or time.time() - (j.get('ended') or j['at']) < 1800):
        return ''
    if j.get('running'):
        head = 'Working on it'
    elif j.get('stopped'):
        head = 'The last change stopped before it finished'
    else:
        head = 'Last change'
    return '<section class="card job" role="status"%s><h3>%s</h3><ul>%s</ul></section>' % (
        ' data-run="1"' if j.get('running') else '',
        head,
        ''.join(
            '<li class="%s"><div>%s%s%s</div><span>%s</span></li>'
            % (
                esc(s['result']),
                esc(s['name']),
                '<p>%s</p>' % esc(s['why']) if s.get('why') else '',
                '<p class="said">%s</p>' % esc(s['said']) if s.get('said') else '',
                WORDS[s['result']],
            )
            for s in j['steps']
        ),
    )
