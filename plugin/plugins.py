#!/usr/libexec/platform-python -B
"""WeAreBoss: the other plugins of WHM, opened inside this panel. New ones appear by themselves."""

import glob, os, re
import core, ui
from core import Problem

APPS = '/var/cpanel/apps/*.conf'
CGI = '/usr/local/cpanel/whostmgr/docroot/cgi/'
ENTRY = re.compile(r'[\w-][\w.-]*(/[\w-][\w.-]*)*')
BUILT_IN = {
    'imunify-antivirus': ('malware', 'Malware', 'Scans, harmful files and ignored files.'),
    'clamavconnector': ('malware', 'Malware', 'Virus scanner for mail and files.'),
    'munin_addon': ('monitor', 'Monitor', 'Charts of the processor, memory, disk and network.'),
    'whm-wp-toolkit': ('wordpress', 'WordPress', 'Sites, updates, plugins and new WordPress sites.'),
}


def plugins():
    """[{name, title, text, entry}] of every plugin that shows a page in WHM"""
    found = []
    for path in sorted(glob.glob(APPS)):
        pairs = re.findall(r'(?m)^(\w+)=(.*)$', core.text(path))
        conf = {key: value.strip() for key, value in pairs}
        name = conf.get('name') or os.path.basename(path)[:-5]
        entry = conf.get('entryurl', '')
        if conf.get('service') != 'whostmgr' or not conf.get('displayname') or name == 'weareboss':
            continue
        if ENTRY.fullmatch(entry) and os.path.exists(CGI + entry):
            found.append({
                'name': name,
                'title': conf['displayname'],
                'text': conf.get('description', ''),
                'entry': entry,
            })
    return sorted(found, key=lambda p: p['title'].lower())


def button(link):
    return link.replace('<a ', '<a class="btn-link" ', 1)


def row(p):
    page, title, text = BUILT_IN.get(p['name'], ('', '', ''))
    links = button(ui.page_link('plugins', 'Open', open=p['name']))
    if page:
        links = button(ui.page_link(page, 'Open ' + title)) + ui.page_link('plugins', 'Original', open=p['name'])
    return {
        'name': p['title'],
        'text': text or p['text'] or 'A plugin of this server.',
        'badge': ui.pill('good', 'Built in') if page else '',
        'controls': links,
    }


def opened(name):
    p = next((p for p in plugins() if p['name'] == name), None)
    if not p:
        raise Problem('This plugin is not installed.')
    back = ui.page_link('plugins', 'All plugins')
    return '<div class="line"><h3>%s</h3>%s</div>%s' % (
        ui.esc(p['title']),
        ui.end(back),
        ui.frame('../' + p['entry'], p['title']),
    )


def page(req):
    name = req['form'].get('open')
    if name:
        return {'tab': '', 'html': opened(name)}
    found = plugins()
    if not found:
        return {'tab': '', 'html': ui.card('Plugins of WHM', ui.hint('No other plugin is installed in WHM.'))}
    said = 'Everything that is installed in WHM opens here too. Built in means that WeAreBoss has its own page for it.'
    return {'tab': '', 'html': ui.card('Plugins of WHM', ui.hint(said) + ui.items([row(p) for p in found]))}


if __name__ == '__main__':
    core.serve(page)
