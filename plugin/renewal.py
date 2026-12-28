"""WeAreBoss: AutoSSL, the part of cPanel that makes and renews the free certificates."""

import calendar, re, time
from concurrent.futures import ThreadPoolExecutor
import core, ui
from core import Problem, api

PROVIDERS = {'LetsEncrypt': "Let's Encrypt", 'cPanel': 'cPanel (Sectigo)', 'Sectigo': 'Sectigo'}
STAMP = re.compile(r'\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ')
LOST = ('notify_autossl_expiry', 'notify_autossl_expiry_coverage', 'notify_autossl_renewal_coverage_reduced')
SETTINGS = {
    'replace': (
        ('clobber_externally_signed',),
        'Replace certificates from elsewhere',
        (
            'When a certificate that you installed yourself is no longer valid, or is about to end, a free one takes'
            ' its place.'
        ),
    ),
    'mail': (
        LOST,
        'E-mail you when a site loses its certificate',
        'Sent to the contact address of the server when a certificate could not be renewed.',
    ),
    'owner': (
        tuple(k + '_user' for k in LOST),
        'E-mail the owner of the account too',
        'The same message, sent to the contact address of the account.',
    ),
}


def seconds(stamp):
    return calendar.timegm(time.strptime(stamp, '%Y-%m-%dT%H:%M:%SZ')) if STAMP.fullmatch(str(stamp)) else 0


def soft(call, *args):
    try:
        return api(call, *args)
    except Problem:
        return {}


def state():
    calls = ('get_autossl_providers', 'get_autossl_check_schedule', 'get_autossl_logs_catalog', 'get_autossl_metadata')
    with ThreadPoolExecutor(4) as pool:
        providers, plan, runs, values = pool.map(soft, calls)
    providers = providers.get('payload') or []
    runs = sorted(runs.get('payload') or [], key=lambda r: r.get('start_time', ''), reverse=True)
    return {
        'known': bool(providers),
        'providers': providers,
        'on': next((p for p in providers if p.get('enabled')), None),
        'next': seconds(plan.get('next_time')),
        'runs': runs,
        'values': values.get('payload') or {},
    }


def name_of(provider):
    key = str(provider.get('module_name') or provider.get('provider') or '')
    return PROVIDERS.get(key, key)


def is_on(s, key):
    return all(str(s['values'].get(k)) == '1' for k in SETTINGS[key][0])


def switch(key, on):
    """Turns one of SETTINGS on or off. Returns what happened."""
    if key not in SETTINGS:
        raise Problem('Unknown setting.')
    keys, title, _text = SETTINGS[key]
    for k in keys:
        api('set_autossl_metadata_key', 'key=' + k, 'value=%d' % on)
    return '%s: %s' % (title, 'on' if on else 'off')


def use(module):
    """Chooses who makes the certificates and agrees to the terms that the question showed."""
    found = [p for p in state()['providers'] if p.get('module_name') == module]
    if not found:
        raise Problem('Choose one of the providers in the list.')
    terms = str(found[0].get('x_terms_of_service') or '')
    api('set_autossl_provider', 'provider=' + module, *(['x_terms_of_service_accepted=' + terms] if terms else []))
    return name_of(found[0])


def form(body, **hidden):
    return ui.form('sites', body, tab='ssl', **hidden)


def off_card(s):
    if not s['known']:
        return ui.card('AutoSSL', ui.hint('WHM did not say how AutoSSL is set. Try again in a moment.'))
    rows = []
    for p in s['providers']:
        terms = str(p.get('x_terms_of_service') or '')
        ask = 'Turn AutoSSL on with %s?' % name_of(p)
        if terms:
            ask += ' This accepts their terms: ' + terms
        rows.append({
            'name': name_of(p),
            'text': 'Free certificates that are renewed by themselves.',
            'controls': form(ui.button('provider', 'Turn on', main=True, ask=ask), provider=p.get('module_name', '')),
        })
    return ui.card(
        'AutoSSL', ui.hint('No site gets a new certificate while it is off.') + ui.items(rows), ui.pill('bad', 'Off')
    )


def runs_table(s):
    rows = []
    for r in s['runs'][:12]:
        who = r.get('username')
        rows.append([
            core.when(seconds(r.get('start_time'))),
            'All accounts' if who == '*' else who or '',
            name_of(r),
            ui.Html(ui.pill('grey', 'Running') if r.get('in_progress') else ui.pill('good', 'Done')),
            ui.Html(ui.page_link('sites', 'Log', tab='ssl', log=r.get('start_time', ''))),
        ])
    return ui.table(['Started', 'For', 'Made by', 'State', ''], rows, empty='AutoSSL has not run yet.')


def card(users, user, busy):
    s = state()
    if not s['on']:
        return off_card(s)
    last = next((r for r in s['runs'] if r.get('username') == '*'), None)
    settings = [
        {
            'name': title,
            'text': text,
            'controls': form(ui.toggle('auto-off' if is_on(s, key) else 'auto-on', title, is_on(s, key)), key=key),
        }
        for key, (_keys, title, text) in SETTINGS.items()
    ]
    return ui.card(
        'AutoSSL',
        ui.facts([
            ('Certificates from', name_of(s['on'])),
            ('Last run for all', core.when(seconds(last['start_time'])) if last else 'Not yet'),
            ('Next run by itself', core.when(s['next']) if s['next'] else 'Not known'),
        ])
        + ui.hint(
            'It asks for new certificates where they are missing or about to end. Valid ones stay. Run it by hand after'
            ' a DNS change or for a new site.'
        )
        + ui.acts(
            form(
                ui.button(
                    'autossl-all',
                    'Run for all accounts',
                    main=True,
                    off=busy,
                    ask='Run AutoSSL for all %d accounts? With many sites this can take some minutes.' % len(users),
                )
            ),
            form(
                ui.acts(
                    ui.choose('user', 'One account', [('', 'Choose')] + [(u, u) for u in users], user),
                    ui.button('autossl', 'Run', off=busy, label='Run AutoSSL for this account'),
                ),
            ),
        )
        + ui.more('Last runs', runs_table(s))
        + ui.more('Settings', ui.items(settings)),
        ui.pill('good', 'On'),
    )


def log_card(stamp):
    """The log of one run, problems first"""
    if not STAMP.fullmatch(stamp):
        raise Problem('This log does not exist.')
    lines = api('get_autossl_log', 'start_time=' + stamp).get('payload') or []

    def text(i):
        return '  ' * min(8, int(i.get('indent') or 0)) + str(i.get('contents') or '').rstrip()

    bad = [text(i).strip() for i in lines if i.get('type') in ('error', 'warn')]
    whole = '\n'.join(text(i) for i in lines)
    if len(whole) > 200000:
        whole = whole[:200000] + '\n(The rest is left out here.)'
    body = ui.hint('%s in this run.' % core.many(len(bad), 'problem')) if bad else ui.hint('No problem in this run.')
    if bad:
        body += ui.code('\n'.join(dict.fromkeys(bad[:300])))
    return ui.card(
        'AutoSSL log from ' + core.when(seconds(stamp)),
        body
        + ui.more('Every line', ui.code(whole))
        + ui.foot(ui.page_link('sites', 'Back to the certificates', tab='ssl')),
        ui.pill('warn', core.many(len(bad), 'problem')) if bad else ui.pill('good', 'Fine'),
    )
