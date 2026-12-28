// Security page: categories, custom selection, questions before a change, progress and countdown.
(function () {
  var $ = function (id) { return document.getElementById(id); };
  var form = $('wabg'); if (!form) return;
  var each = function (list, fn) { [].forEach.call(list, fn); };
  var bar = $('wabt'), picks = form.querySelectorAll('.pick'), chips = document.querySelectorAll('.wab .cats .chip');
  function name(p) { return p.closest('.row').querySelector('.what b').textContent; }
  function chosen() { return [].filter.call(picks, function (p) { return p.checked; }); }
  function refresh() {
    var n = chosen().length; bar.hidden = !n; bar.querySelector('span').textContent = n + ' selected';
  }
  form.addEventListener('change', refresh);
  $('wabx').addEventListener('click', function () { each(picks, function (p) { p.checked = false; }); refresh(); });
  function show(cat) {
    each(chips, function (c) { c.setAttribute('aria-pressed', c.value === cat); });
    each(document.querySelectorAll('.wab .grp'), function (g) { g.hidden = cat !== 'all' && g.getAttribute('data-g') !== cat; });
    try { sessionStorage.setItem('wabcat', cat); } catch (e) {}
  }
  each(chips, function (c) { c.addEventListener('click', function () { show(c.value); }); });
  try { var kept = sessionStorage.getItem('wabcat'); if (kept && [].some.call(chips, function (c) { return c.value === kept; })) show(kept); } catch (e) {}

  // One question that names everything that is about to change
  document.querySelector('.wab').addEventListener('click', function (ev) {
    var b = ev.target.closest('button[name=do]'); if (!b) return;
    var list = b.value === 'all' ? [].slice.call(picks) : b.value === 'picked' ? chosen() : null, q = b.getAttribute('data-ask');
    if (b.value === 'programs') q = 'Install:\n- ' + [].map.call(form.querySelectorAll('.prog [data-name]'), function (x) { return x.getAttribute('data-name'); }).join('\n- ') + '\n\nThis can take a few minutes.';
    if (list) {
      var notes = list.map(function (p) { return p.closest('.row').querySelector('.ctl [data-ask]').getAttribute('data-ask'); }).filter(Boolean);
      q = 'Set up:\n- ' + list.map(name).join('\n- ') + (notes.length ? '\n\n' + notes.join('\n') : '');
    }
    if (q && !confirm(q)) ev.preventDefault();
  });

  // Which programs lose their outside access with this list
  var ports = $('wabo');
  if (ports) {
    var tell = function () {
      var open = (ports.open.value + ',80,443,' + ports.getAttribute('data-ssh')).split(/[\s,]+/).filter(Boolean).map(function (x) { return x.split('/')[0].split('-').map(Number); });
      var shut = ports.getAttribute('data-listen').split(';').filter(Boolean).map(function (x) { return x.split('='); }).filter(function (x) {
        return !open.some(function (r) { return +x[0] >= r[0] && +x[0] <= (r[1] || r[0]); });
      }).map(function (x) { return x[0] + (x[1] ? ' (' + x[1] + ')' : ''); });
      $('wabw').textContent = shut.length ? 'Closed to the outside with this list: ' + shut.join(', ') + '.' : 'No running program loses its outside access.';
    };
    ports.addEventListener('input', tell); tell();
  }
  var clock = $('wabl');
  if (clock) {
    var end = Date.now() + clock.getAttribute('data-left') * 1000;
    var tick = setInterval(function () {
      var s = Math.max(0, Math.round((end - Date.now()) / 1000));
      clock.textContent = Math.floor(s / 60) + ':' + ('0' + s % 60).slice(-2);
      if (!s) { clearInterval(tick); setTimeout(function () { location.replace('index.cgi?page=security'); }, 3000); }
    }, 1000);
  }
  if ($('wabj') && $('wabj').getAttribute('data-run')) setTimeout(function () { location.replace('index.cgi?page=security'); }, 4000);
  refresh();
})();
