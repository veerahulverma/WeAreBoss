# How a page is built

For people who work on WeAreBoss. A page is one Python program in `plugin/`, for example `plugin/sites.py` for `index.cgi?page=sites`.
It runs as root with `/usr/libexec/platform-python` (Python 3.6 on version 8 systems, standard library only).

Protection, Firewall, HTTPS redirect, Cloudflare and About are older. `index.cgi` draws them itself, with `guard.py`, `engine.py`, `tasks.py` and `updater.py` behind it. This page is about all others.

```python
#!/usr/libexec/platform-python -B
"""WeAreBoss: what this page does."""
import core, ui
from core import Problem, run

def page(req):
    if req['do'] == 'fix':                       # only set for a button press (POST)
        start_fix(req['form']); return {'go': 'sites'}
    return {'html': ui.card('Sites', '...')}

def start_fix(form):
    core.start('sites', [{'name': 'Fix the site', 'call': 'fix', 'args': [form.get('domain', '')]}])

def fix(domain): ...                             # returns a sentence about the result, or raises Problem
def unfix(args): ...                             # gets the args of core.record(), returns a sentence
def issues(): return []                          # what needs attention, see below
JOBS = {'fix': fix}                              # work that takes longer than a few seconds
UNDO = {'fix': unfix}                            # how to take a change back
if __name__ == '__main__': core.serve(page, issues=issues, jobs=JOBS, undo=UNDO)
```

`core.py` has the shared functions, `ui.py` the building blocks of the page. Read both before you start.

`req` has `form` (all fields), `post` (true for a button press) and `do` (the value of the button, empty without a press).

`core.serve()` runs the program by its first argument: `page`, `issues`, `job`, `undo`, or a name in `more`, such as `more={'cron': cron, 'off': off}`. The names in `more` are for cron and `uninstall.sh`.

## Adding a page

1. `plugin/<page>.py`, name in small letters. It may not be named like a Python module (`email.py`, `queue.py`), because that would replace it.
2. An entry in `@menu` in `index.cgi`: the section and its tabs, each as `[page, tab, title]`. The menu, the tabs and the title of the page come from there, so a page never draws them itself.
3. The name in `PAGES` and `AREAS` in `checks.py`. Without it the Dashboard does not ask the page, and its changes get no Undo button.
4. If it has scheduled work, the name in the list for `off` in `uninstall.sh`.

## The answer of page()

| Key | Meaning |
|---|---|
| `html` | The page, built only from `ui` functions |
| `tab` | The tab that is shown, if the page chose another one than asked for |
| `ok`, `warn`, `bad` | One line above the page |
| `go` | After a change: the page to load, such as `sites` or `sites&tab=php`. Always answer a change this way, so a reload never repeats it. Pass values through `ui.quote()` |

`raise Problem('Plain sentence.')` shows the message. After a button press the page is then built once more as a normal visit, below the message. Any other exception becomes "Unexpected problem", with the details in `/var/log/weareboss.log`.

A page has 90 seconds before it is stopped.

## How it looks and moves

`app.js` catches links and buttons inside the plugin and asks `index.cgi` for the same address with `part=1`. That answer has only the menu and the page, and the parts that differ are replaced in place. A page needs no script for this. What it should keep in mind:

- A button is `ui.button()` or, for something that is on or off, `ui.toggle()`. With `ask=` a question comes first. The page is drawn again after the change, so it always shows the real state.
- The `ok` line of an answer appears for a moment in the corner. `warn` and `bad` stay on the page.
- While a job runs, `ui.progress()` lets the page refresh itself.
- Numbers as pictures: `ui.bars()` compares amounts, `ui.split()` shows parts of a whole, `ui.lights()` shows what runs. `charts.chart()` draws lines over a day, a week or a month. Always with the number or name as text next to it.
- States stand at the right end. `ui.card()` and `ui.items()` do that with `badge`, and `ui.table()` moves a column with the heading `State` before the buttons.
- Everything that a customer needs is done inside the panel. Link to a page of WHM only for what WeAreBoss does not do. Other plugins of WHM open in the panel through `plugins.py`.
- Everything works without JavaScript too, as normal links and forms. Do not write addresses by hand, use `ui.page_link()`.
- Colours and sizes come from WHM's own style (`--cp-...` in `style.css`). No inline styles.

## Rules

1. **Show, ask, change, check.** Show the value now and the new one. Ask with `ask=` on the button. After a change check that the service works, and put the earlier value back by itself if it does not.
2. **Undo.** Keep the earlier value and call `core.record(page, title, undo, args)` after each change. The Settings page lists it, with an Undo button if `undo` is a name in `UNDO`. Leave `undo` out for what cannot be taken back. An undo refuses when the value was changed again since.
3. **One change at a time.** Hold `core.lock('<page>')` around a change. Work over a few seconds goes through `core.start()`, one job per page at a time, and `ui.progress(core.job('<page>'))` shows it. A step with `'stop': True` ends the job when it fails.
4. **Use cPanel's own way.** WHM API, `/usr/local/cpanel/scripts`, `/etc/cpanel/ea4/ea4.conf` and local templates. Never edit files that cPanel generates, they are overwritten.
5. **Customers are not trusted.** Never open a path below `/home` as root with plain `open()`: use `core.peek()` to read, or `core.as_user()` for anything that walks or writes. Never build a shell command from text: give `run()` a list. Check every form value against what the page itself offered.
6. **Escape.** `ui` functions escape text. Arguments named `html` or `body` are not escaped, so build those only from other `ui` functions. A table cell is escaped too, unless it is wrapped in `ui.Html()`. Never put text into HTML in another way.
7. **No secrets.** Text from logs, processes, queries and files goes through `core.hide()` before it is shown, stored or sent.
8. **Fast.** A page answers within about 3 seconds, also with hundreds of accounts. Slow facts use `core.cached()`, or a job with a button.
9. **Works everywhere.** AlmaLinux, Rocky, CloudLinux and RHEL 8 and 9. A program can be missing: say so in plain words. No name, address, port or path of one certain server in the code.
10. **Scheduled work** is off after installation. It is a file `/etc/cron.d/weareboss-<page>` that exists only while the feature is on, and the page has a command `off` in `more=` that removes it. `uninstall.sh` calls that.

## issues()

Used by the Dashboard, the alerts and the weekly report. It returns a list of `core.issue(id, level, title, text, page, **query)` and should answer within 5 seconds. After 20 seconds the page counts as not checked. `id` stays the same while the problem lasts, because hiding an entry and sending an alert only once depend on it. `query` becomes part of the link, such as `tab='ssl'`. `bad` is for something broken or dangerous now, `warn` for something to plan. Nothing to do means an empty list. Do not report the same fact on two pages.

## Words and look

Short English sentences that a site owner without server knowledge understands. No exclamation marks, no jargon without a word of explanation. Name the thing and what to do. Use sentence case. Light and quiet: few colours, one `main` button in a card, details behind `ui.more()`.
