// Loads each view into the page without a full reload, and runs what a view needs.
(() => {
  const root = document.querySelector('.wab');
  const bar = document.createElement('div');
  const toasts = document.createElement('div');
  const menuButton = root.querySelector('.menu-btn');
  const ready = new Map();
  let turn = 0;
  let busy = false;
  let timers = [];

  bar.className = 'progress-bar';
  toasts.className = 'toasts';
  toasts.setAttribute('role', 'status');
  root.append(bar, toasts);

  const main = () => root.querySelector('#wab-main');
  const all = (selector, from = main()) => [...from.querySelectorAll(selector)];
  const later = (fn, ms) => timers.push(setTimeout(fn, ms));
  const isOurs = (url) => url.pathname === location.pathname && url.searchParams.has('page');

  function shown(url) {
    const clean = new URL(url, location.href);
    clean.searchParams.delete('part');
    return clean.href;
  }

  // ---- Talking to the server

  async function ask(url, body) {
    const part = new URL(url, location.href);
    part.searchParams.set('part', '1');
    part.hash = '';
    const reply = await fetch(part, {
      method: body ? 'POST' : 'GET',
      body,
      credentials: 'same-origin',
      cache: 'no-store',
    });
    const holder = document.createElement('template');
    holder.innerHTML = await reply.text();
    const page = holder.content.querySelector('#wab-main');
    if (!page)
      throw new Error(
        reply.status === 200 || reply.status === 401 || reply.status === 403 ? 'signed out' : 'no answer',
      );
    return { page, menu: holder.content.querySelector('#wab-menu'), url: shown(reply.url || part) };
  }

  function fetchAhead(href) {
    if (ready.has(href) || busy) return;
    const answer = ask(href);
    answer.catch(() => {});
    ready.set(href, answer);
    setTimeout(() => ready.delete(href), 10000);
  }

  function failed(error, href) {
    if (error.message === 'signed out' && href) {
      location.href = href;
      return;
    }
    toast(
      error.message === 'signed out'
        ? 'WHM asks you to sign in again. Reload this page.'
        : 'The server did not answer. Check your connection and try again.',
      'bad',
    );
  }

  // ---- Showing a view

  // Changes only what is different, so open parts, the focus and the scroll position stay.
  function morph(old, fresh) {
    if (old.nodeType !== fresh.nodeType || old.nodeName !== fresh.nodeName || old.id !== fresh.id) {
      old.replaceWith(fresh);
      return;
    }
    if (old.nodeType !== Node.ELEMENT_NODE) {
      if (old.nodeValue !== fresh.nodeValue) old.nodeValue = fresh.nodeValue;
      return;
    }
    for (const { name } of [...old.attributes]) {
      if (!fresh.hasAttribute(name) && !(name === 'open' && old.nodeName === 'DETAILS')) old.removeAttribute(name);
    }
    for (const { name, value } of fresh.attributes) {
      if (old.getAttribute(name) !== value) old.setAttribute(name, value);
    }
    if (old.matches('input, select, textarea') && old !== document.activeElement) {
      if (old.matches('[type=checkbox], [type=radio]')) old.checked = fresh.checked;
      else if (old.nodeName !== 'SELECT') old.value = fresh.value;
    }
    const next = [...fresh.childNodes];
    [...old.childNodes].slice(next.length).forEach((node) => node.remove());
    next.forEach((node, i) => (old.childNodes[i] ? morph(old.childNodes[i], node) : old.append(node)));
    if (old.nodeName === 'SELECT' && old !== document.activeElement) {
      const chosen = [...old.options].findIndex((option) => option.defaultSelected);
      old.selectedIndex = Math.max(0, chosen);
    }
  }

  function show({ page, menu, url }, { keep, push }) {
    if (page.dataset.build && page.dataset.build !== root.dataset.build) {
      location.href = url;
      return;
    }
    timers.forEach(clearTimeout);
    timers = [];
    if (push && url !== location.href) history.pushState(null, '', url);
    else history.replaceState(null, '', url);

    const said = keep ? [...page.querySelectorAll(':scope > .note.ok')] : [];
    said.forEach((note) => {
      toast(note.textContent);
      note.remove();
    });
    if (menu) morph(root.querySelector('#wab-menu'), menu);
    if (keep) morph(main(), page);
    else main().replaceWith(page);
    start();
  }

  function leaveOpen() {
    return main().querySelector('.save.dirty') && !main().classList.contains('loading');
  }

  async function go(href, push = true) {
    if (busy) return;
    if (leaveOpen() && !(await confirmed('Leave without saving your changes?', 'Leave'))) return;
    const mine = ++turn;
    const link = all('a', root).find((a) => a.href === href && a.closest('.side, .tabs'));
    if (link) {
      all('.on', link.closest('nav')).forEach((a) => a.classList.remove('on'));
      link.classList.add('on');
    }
    closeMenu();
    bar.classList.add('run');
    const wait = setTimeout(() => main().classList.add('loading'), 120);
    try {
      const answer = await (ready.get(href) || ask(href));
      ready.delete(href);
      if (mine !== turn) return;
      show(answer, { push });
      if (root.getBoundingClientRect().top < 0) root.scrollIntoView();
      root.querySelector('#wab-title').focus({ preventScroll: true });
    } catch (error) {
      if (mine === turn) failed(error, href);
    } finally {
      clearTimeout(wait);
      if (mine === turn) {
        bar.classList.remove('run');
        main().classList.remove('loading');
      }
    }
  }

  async function refresh() {
    if (busy || document.hidden || root.querySelector('dialog[open]') || leaveOpen()) {
      later(refresh, 2000);
      return;
    }
    const mine = ++turn;
    try {
      const answer = await ask(location.href);
      if (mine === turn) show(answer, { keep: true });
    } catch (error) {
      if (mine === turn) later(refresh, 5000);
    }
  }

  async function send(form, button) {
    if (busy) return;
    const data = new FormData(form);
    if (button?.name) data.append(button.name, button.value);
    const target = new URL(form.getAttribute('action') || location.href, location.href);
    if ((form.getAttribute('method') || 'get').toLowerCase() === 'get') {
      for (const [name, value] of data) target.searchParams.set(name, value);
      go(target.href);
      return;
    }
    busy = true;
    turn++;
    ready.clear();
    bar.classList.add('run');
    button?.classList.add('working');
    if (button?.getAttribute('role') === 'switch') {
      button.setAttribute('aria-checked', button.getAttribute('aria-checked') !== 'true');
    }
    try {
      const before = main().dataset.view;
      const answer = await ask(target.href, new URLSearchParams(data));
      const same = answer.page.dataset.view === before;
      show(answer, { keep: same, push: !same });
      main().querySelector(':scope > .note')?.scrollIntoView({ block: 'center' });
    } catch (error) {
      failed(error);
      if (button?.getAttribute('role') === 'switch') {
        button.setAttribute('aria-checked', button.getAttribute('aria-checked') !== 'true');
      }
    } finally {
      busy = false;
      bar.classList.remove('run');
      button?.classList.remove('working');
    }
  }

  // ---- Messages and questions

  function toast(text, kind = 'ok') {
    const box = document.createElement('div');
    box.className = `toast ${kind}`;
    box.textContent = text;
    toasts.append(box);
    setTimeout(() => box.remove(), kind === 'bad' ? 9000 : 5000);
  }

  function confirmed(question, action) {
    const box = document.createElement('dialog');
    const danger = /^(delete|remove|uninstall|turn off|stop|leave|refuse|hold|empty)/i.test(action);
    box.innerHTML = '<p></p><div class="acts"><button value="no">Cancel</button><button value="yes"></button></div>';
    box.querySelector('p').textContent = question;
    const [cancel, yes] = box.querySelectorAll('button');
    yes.className = danger ? 'danger' : 'main';
    yes.textContent = action;
    root.append(box);
    box.showModal();
    (danger ? cancel : yes).focus();
    return new Promise((resolve) => {
      cancel.onclick = () => box.close('no');
      yes.onclick = () => box.close('yes');
      box.onclick = (event) => event.target === box && box.close('no');
      box.onclose = () => {
        box.remove();
        resolve(box.returnValue === 'yes');
      };
    });
  }

  // ---- Clicks

  function closeMenu() {
    root.classList.remove('menu-open');
    menuButton.setAttribute('aria-expanded', 'false');
  }

  menuButton.addEventListener('click', () => {
    menuButton.setAttribute('aria-expanded', root.classList.toggle('menu-open'));
  });

  root.addEventListener('click', (event) => {
    const link = event.target.closest('a[href]');
    if (!link || link.target || event.button || event.ctrlKey || event.metaKey || event.shiftKey) return;
    if (!isOurs(new URL(link.href))) return;
    event.preventDefault();
    go(link.href);
  });

  root.addEventListener('submit', async (event) => {
    const form = event.target;
    if (form.closest('dialog')) return;
    event.preventDefault();
    const button = event.submitter;
    const question = button?.dataset.ask;
    const action = button?.dataset.action || button?.textContent.trim() || 'Continue';
    if (!question || (await confirmed(question, action))) send(form, button);
  });

  // Enter in a field presses the button next to it, never a switch
  root.addEventListener('keydown', (event) => {
    const field = event.target;
    if (event.key !== 'Enter' || field.nodeName !== 'INPUT' || !field.form || field.closest('dialog')) return;
    event.preventDefault();
    const near = field.closest('.row') || field.form;
    near.querySelector('button[name=do]:not(.switch, .first, .plain)')?.click();
  });

  let hover;
  root.addEventListener('pointerover', (event) => {
    clearTimeout(hover);
    const link = event.target.closest('.side a, .tabs a');
    if (link && !link.classList.contains('on')) hover = setTimeout(() => fetchAhead(link.href), 90);
  });

  window.addEventListener('popstate', () => go(location.href, false));

  // ---- Parts of single views

  function tableSearch() {
    all('[data-find]').forEach((box) => {
      const table = box.closest('.tbl');
      const rows = all('tbody tr', table);
      const filter = () => {
        const text = box.value.trim().toLowerCase();
        rows.forEach((row) => (row.hidden = !row.textContent.toLowerCase().includes(text)));
        table.querySelector('[data-none]').hidden = rows.some((row) => !row.hidden);
      };
      box.onkeydown = (event) => event.key === 'Enter' && event.preventDefault();
      box.oninput = filter;
      if (box.value) filter();
    });
  }

  // Chips that show one group of a list. The choice is kept while you move around.
  function groupFilter() {
    const chips = all('.cats .chip');
    if (!chips.length) return;
    const key = `wab-group-${main().dataset.view}`;
    const pick = (group) => {
      chips.forEach((chip) => chip.setAttribute('aria-pressed', chip.value === group));
      all('.grp[data-g]').forEach((part) => (part.hidden = group !== 'all' && part.dataset.g !== group));
      sessionStorage.setItem(key, group);
    };
    chips.forEach((chip) => (chip.onclick = () => pick(chip.value)));
    const kept = sessionStorage.getItem(key);
    if (chips.some((chip) => chip.value === kept)) pick(kept);
  }

  // The save bar says how many choices of a form are not saved yet
  function tracked() {
    all('form.tracked').forEach((form) => {
      const bar = form.querySelector('.save');
      const text = bar.querySelector('span');
      const said = text.textContent;
      form.onchange = () => {
        const count = all('input', form).filter((box) => box.checked !== box.defaultChecked).length;
        bar.classList.toggle('dirty', count > 0);
        text.textContent = count ? `${count} ${count === 1 ? 'change' : 'changes'} not saved` : said;
      };
      form.onchange();
    });
  }

  // Which programs lose their outside access with this list of ports
  function portList() {
    const form = main().querySelector('#wab-ports');
    if (!form) return;
    const listening = form.dataset.listen.split(';').filter(Boolean);
    const tell = () => {
      const open = `${form.elements.open.value},80,443,${form.dataset.ssh}`
        .split(/[\s,]+/)
        .filter(Boolean)
        .map((entry) => entry.split('/')[0].split('-').map(Number));
      const closed = listening
        .map((entry) => entry.split('='))
        .filter(([port]) => !open.some(([from, to = from]) => +port >= from && +port <= to))
        .map(([port, name]) => (name ? `${port} (${name})` : port));
      form.querySelector('.now').textContent = closed.length
        ? `Closed to the outside with this list: ${closed.join(', ')}.`
        : 'No running program loses its outside access.';
    };
    form.oninput = tell;
    tell();
  }

  function countdown() {
    const clock = main().querySelector('[data-left]');
    if (!clock) return;
    const end = Date.now() + clock.dataset.left * 1000;
    const tick = () => {
      const seconds = Math.max(0, Math.round((end - Date.now()) / 1000));
      clock.textContent = `${Math.floor(seconds / 60)}:${String(seconds % 60).padStart(2, '0')}`;
      if (seconds) later(tick, 1000);
      else later(refresh, 3000);
    };
    tick();
  }

  // Domains and who may open WHM and cPanel through them. Nothing is sent until Save.
  function access() {
    const form = main().querySelector('#wab-access');
    if (!form) return;
    const find = (name) => main().querySelector(`[data-part="${name}"]`);
    const [search, bulk, save, none, everyone] = ['search', 'bulk', 'save', 'none', 'everyone'].map(find);
    const chips = all('.bar .chip');
    const rows = all('.row:not(.titles)', form).map((el) => ({
      el,
      name: el.querySelector('.name span').textContent.toLowerCase(),
      pick: el.querySelector('.pick'),
      radios: all('input[type=radio]', el),
    }));
    const modes = (row) => row.radios.filter((radio) => radio.checked).map((radio) => radio.value);
    const changes = (row) => row.radios.filter((radio) => radio.checked && !radio.defaultChecked).length;
    const visible = () => rows.filter((row) => !row.el.hidden);
    let filter = 'all';

    const update = () => {
      const total = rows.reduce((sum, row) => sum + changes(row), 0);
      const picked = visible().filter((row) => row.pick.checked).length;
      rows.forEach((row) => row.el.classList.toggle('changed', changes(row) > 0));
      chips.forEach((chip) => {
        const fits = rows.filter((row) => chip.value === 'all' || modes(row).includes(chip.value));
        chip.querySelector('b').textContent = fits.length;
        chip.setAttribute('aria-pressed', chip.value === filter);
      });
      save.classList.toggle('dirty', total > 0);
      save.querySelector('span').textContent = total
        ? `${total} ${total === 1 ? 'change' : 'changes'} not saved`
        : 'No unsaved changes';
      find('undo').hidden = !total;
      bulk.hidden = !picked;
      bulk.querySelector('b').textContent = `${picked} selected`;
      everyone.checked = picked > 0 && picked === visible().length;
      everyone.indeterminate = picked > 0 && picked < visible().length;
    };
    const apply = () => {
      const text = search.value.trim().toLowerCase();
      rows.forEach((row) => {
        row.el.hidden = !row.name.includes(text) || (filter !== 'all' && !modes(row).includes(filter));
        // a hidden domain is never changed by a bulk choice
        if (row.el.hidden) row.pick.checked = false;
      });
      form.querySelector('.list').hidden = !visible().length;
      none.hidden = visible().length > 0;
      update();
    };

    search.oninput = apply;
    form.onchange = update;
    chips.forEach((chip) => {
      chip.onclick = () => {
        filter = chip.value;
        apply();
      };
    });
    everyone.onchange = () => {
      visible().forEach((row) => (row.pick.checked = everyone.checked));
      update();
    };
    all('[data-mode]', bulk).forEach((button) => {
      button.onclick = () => {
        const port = find('port').value;
        visible()
          .filter((row) => row.pick.checked)
          .flatMap((row) => row.radios)
          .filter((radio) => radio.value === button.dataset.mode)
          .filter((radio) => port === 'both' || radio.name.startsWith(`${port}:`))
          .forEach((radio) => (radio.checked = true));
        update();
      };
    });
    find('clear').onclick = () => {
      rows.forEach((row) => (row.pick.checked = false));
      update();
    };
    find('undo').onclick = () => {
      rows.flatMap((row) => row.radios).forEach((radio) => (radio.checked = radio.defaultChecked));
      apply();
    };
    apply();
  }

  // A line that follows the pointer over a chart, with the values at that time
  function charts() {
    all('.chart[data-points]').forEach((chart) => {
      const points = JSON.parse(chart.dataset.points);
      const area = chart.querySelector('.plot');
      const line = chart.querySelector('.cursor');
      const tip = chart.querySelector('.tip');
      const names = all('.legend span', chart).map((name) => name.textContent);
      const at = (index) => {
        const [x, time, ...values] = points[index];
        line.style.left = `${x}%`;
        tip.style.left = `${x}%`;
        tip.classList.toggle('flip', x > 60);
        tip.replaceChildren(
          ...[time, ...values.map((value, i) => `${names[i] || ''} ${value}`)].map((text) => {
            const row = document.createElement('span');
            row.textContent = text.trim();
            return row;
          }),
        );
        chart.classList.add('reading');
        chart.dataset.at = index;
      };
      area.onpointermove = (event) => {
        const box = area.getBoundingClientRect();
        const share = ((event.clientX - box.left) / box.width) * 100;
        at(
          points.reduce(
            (best, point, i) => (Math.abs(point[0] - share) < Math.abs(points[best][0] - share) ? i : best),
            0,
          ),
        );
      };
      area.onpointerleave = area.onblur = () => chart.classList.remove('reading');
      area.onkeydown = (event) => {
        const step = { ArrowLeft: -1, ArrowRight: 1 }[event.key];
        if (!step) return;
        event.preventDefault();
        at(Math.min(points.length - 1, Math.max(0, +(chart.dataset.at ?? points.length - 1) + step)));
      };
    });
  }

  // A page of another plugin, without the menu and header that WHM draws around it
  function frames() {
    all('iframe.frame').forEach((frame) => {
      frame.addEventListener('load', () => {
        try {
          const style = frame.contentDocument.createElement('style');
          style.textContent =
            '.cp-layout-header,.cp-layout-main-menu,.cp-layout-footer,#breadcrumbsContainer{display:none!important}' +
            '.cp-layout-wrapper{margin:0!important}';
          frame.contentDocument.head.append(style);
        } catch {
          // A plugin may lead to another address, which is shown as it is
        }
        frame.classList.add('ready');
      });
      later(() => frame.classList.add('ready'), 8000);
    });
  }

  function start() {
    [frames, tableSearch, groupFilter, tracked, portList, countdown, access, charts].forEach((part) => part());
    if (main().querySelector('[data-run]')) later(refresh, 1500);
  }

  history.replaceState(null, '', shown(location.href));
  start();
})();
