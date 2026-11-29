/* iPod Dropper - the window.  Plain JavaScript, no build step, no libraries.
   Talks to server.py over /api/*.  Layout of this file:
     helpers - api - state - rendering - selection/drag - playlists - importing - boot            */
(function () {
  'use strict';

  /* ================================================================= helpers */
  var $ = function (s, el) { return (el || document).querySelector(s); };
  function h(tag, attrs) {
    var el = document.createElement(tag);
    if (attrs) Object.keys(attrs).forEach(function (k) {
      var v = attrs[k];
      if (v == null || v === false) return;
      if (k === 'class') el.className = v;
      else if (k === 'text') el.textContent = v;
      else if (k === 'html') el.innerHTML = v;            // only ever our own static markup (icons)
      else if (k.slice(0, 2) === 'on') el.addEventListener(k.slice(2), v);
      else if (k === 'dataset') Object.assign(el.dataset, v);
      else el.setAttribute(k, v === true ? '' : v);
    });
    for (var i = 2; i < arguments.length; i++) append(el, arguments[i]);
    return el;
  }
  function append(el, kid) {
    if (kid == null || kid === false) return;
    if (Array.isArray(kid)) kid.forEach(function (k) { append(el, k); });
    else el.append(kid.nodeType ? kid : document.createTextNode(String(kid)));
  }
  var P = {
    note: '<path d="M9 18V5l11-2v13"/><circle cx="6.5" cy="18" r="2.5"/><circle cx="17.5" cy="16" r="2.5"/>',
    list: '<path d="M9 6h11M9 12h11M9 18h11"/><circle cx="4.6" cy="6" r=".9"/><circle cx="4.6" cy="12" r=".9"/><circle cx="4.6" cy="18" r=".9"/>',
    gear: '<circle cx="12" cy="12" r="3"/><path d="M12 3v2.5M12 18.5V21M3 12h2.5M18.5 12H21M5.6 5.6l1.8 1.8M16.6 16.6l1.8 1.8M5.6 18.4l1.8-1.8M16.6 7.4l1.8-1.8"/>',
    plus: '<path d="M12 5v14M5 12h14"/>',
    search: '<circle cx="11" cy="11" r="6.5"/><path d="m20 20-4-4"/>',
    x: '<path d="M7 7l10 10M17 7 7 17"/>',
    chev: '<path d="m6 9 6 6 6-6"/>',
    tray: '<path d="M12 3v12m0 0-4-4m4 4 4-4M4 17v2a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2v-2"/>',
    podcast: '<circle cx="12" cy="11" r="2"/><path d="M8 15a5.5 5.5 0 1 1 8 0M5.5 18a9 9 0 1 1 13 0"/>'
  };
  function icon(name) {
    return '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">' + P[name] + '</svg>';
  }
  var collator = new Intl.Collator(undefined, { sensitivity: 'base', numeric: true });
  function fold(s) { return String(s || '').normalize('NFD').replace(/[̀-ͯ]/g, '').toLowerCase(); }
  function plural(n, one, many) { return n.toLocaleString() + ' ' + (n === 1 ? one : (many || one + 's')); }
  function fmtTime(ms) {
    var s = Math.round((ms || 0) / 1000), m = Math.floor(s / 60);
    return m + ':' + String(s % 60).padStart(2, '0');
  }
  function fmtLong(ms) {
    var min = Math.round((ms || 0) / 60000);
    if (min < 60) return plural(min, 'min', 'min');
    var hr = Math.floor(min / 60);
    if (hr < 48) return hr + ' hr ' + (min % 60) + ' min';
    return Math.floor(hr / 24) + ' days ' + (hr % 24) + ' hr';
  }
  function fmtBytes(b) {
    // Same units as Windows Explorer and the iPod's own About screen: 1 GB = 1024 MB.
    var u = ['B', 'KB', 'MB', 'GB', 'TB'], i = 0, v = b || 0;
    while (v >= 1024 && i < u.length - 1) { v /= 1024; i++; }
    return (i >= 3 ? v.toFixed(1) : Math.round(v)) + ' ' + u[i];
  }
  function sleep(ms) { return new Promise(function (r) { setTimeout(r, ms); }); }

  /* ====================================================================== api */
  var TOKEN = (function () {
    var t = new URLSearchParams(location.search).get('t');
    try {
      if (t) sessionStorage.setItem('ipoddropper-token', t);
      else t = sessionStorage.getItem('ipoddropper-token');
    } catch (e) { /* storage blocked: fine, the URL token is enough for this load */ }
    if (location.search) history.replaceState(null, '', location.pathname);
    return t || '';
  })();

  function ApiError(status, message, network) { this.status = status; this.message = message; this.network = !!network; }
  function api(method, path, body) {
    var opts = { method: method, headers: { 'X-Token': TOKEN } };
    if (body !== undefined) { opts.headers['Content-Type'] = 'application/json'; opts.body = JSON.stringify(body); }
    return fetch('/api/' + path, opts).then(function (r) {
      return r.json().catch(function () { return null; }).then(function (data) {
        if (!r.ok) throw new ApiError(r.status, (data && data.error) || r.statusText);
        return data;
      });
    }, function () { throw new ApiError(0, 'Lost contact with the app.', true); });
  }

  /* ==================================================================== state */
  var ROW_H = 36;
  var S = {
    status: null, lib: null, byId: new Map(), view: 'songs',
    sort: { key: 'title', dir: 1 }, query: '',
    rows: [], sel: new Set(), anchor: -1,
    importing: false, renaming: null, lost: 0, statusJson: ''
  };
  var els = {};

  function ready() { return S.status && S.status.state === 'ready' && S.lib; }
  function playlists() { return S.lib ? S.lib.playlists.filter(function (p) { return p.kind !== 'master'; }) : []; }
  function playlistById(id) { return S.lib && S.lib.playlists.find(function (p) { return p.id === id; }); }
  function curPl() { return S.view === 'songs' ? null : playlistById(S.view) || null; }
  function canReorder() { var p = curPl(); return !!(p && p.editable && !S.query); }
  function exts() { return (S.status && S.status.extensions) || ['.mp3', '.m4a', '.wav', '.aif', '.aiff', '.flac', '.ogg', '.opus', '.wma']; }

  /* ================================================================== rendering */
  function buildRows() {
    var q = fold(S.query).trim(), pl = curPl(), rows = [];
    function hit(t) { return !q || fold(t.title + ' ' + t.artist + ' ' + t.album + ' ' + t.genre).indexOf(q) >= 0; }
    if (!pl) {
      S.lib.tracks.forEach(function (t) { if (hit(t)) rows.push({ key: 't' + t.id, id: t.id, t: t }); });
      var k = S.sort.key, d = S.sort.dir;
      rows.sort(function (a, b) {
        var x = a.t, y = b.t, c;
        if (k === 'ms') c = x.ms - y.ms;
        else {
          c = collator.compare(x[k], y[k]);
          if (!c && k !== 'title') c = collator.compare(x.title, y.title);
        }
        if (!c) c = collator.compare(x.artist, y.artist) || collator.compare(x.album, y.album) || (x.trk - y.trk);
        return c * d;
      });
    } else {
      pl.track_ids.forEach(function (id, i) {
        var t = S.byId.get(id);
        if (t && hit(t)) rows.push({ key: 'p' + i, id: id, t: t, pos: i });
      });
    }
    S.rows = rows;
  }

  function renderAll() { renderDevice(); renderNav(); renderToolbar(); renderList(); }

  /* ---- device card */
  function renderDevice() {
    var st = S.status, box = els.device;
    box.textContent = '';
    if (!st) { box.append(h('div', { class: 'device-model', text: 'Looking for your iPod…' })); return; }
    var model = st.model || {};
    var art = h('div', { class: 'device-art' + (st.state === 'ready' ? '' : ' dim'), html: window.iPodArt(model) });
    box.append(art);
    if (st.state === 'ready') {
      box.append(
        h('div', { class: 'device-name', text: st.name || 'iPod', title: st.name }),
        h('div', { class: 'device-model', text: model.summary || 'iPod' }));
      if (st.devices && st.devices.length > 1) {
        var sel = h('select', { 'aria-label': 'Choose iPod', onchange: function () { api('POST', 'select', { root: sel.value }); } },
          st.devices.map(function (d) { return h('option', { value: d.root, selected: d.root === st.root, text: d.label }); }));
        box.append(h('div', { class: 'device-switch' }, sel));
      }
      var total = st.total || 1, free = Math.min(total, Math.max(0, st.free)), used = total - free;
      var music = Math.min(used, st.music_bytes), other = used - music;       // the bar always adds up to what Windows reports
      var pct = function (n) { return (n / total * 100).toFixed(2) + '%'; };
      box.append(h('div', {
        class: 'storage',
        title: 'Free: ' + free.toLocaleString() + ' bytes\nUsed: ' + used.toLocaleString() + ' bytes\nTotal: ' + total.toLocaleString() + ' bytes\n(as reported by Windows for this drive)'
      },
        h('div', { class: 'storage-bar', role: 'img', 'aria-label': fmtBytes(free) + ' free of ' + fmtBytes(total) },
          h('i', { class: 'music', style: 'width:' + pct(music) }),
          h('i', { class: 'other', style: 'width:' + pct(other) })),
        h('div', { class: 'storage-text' },
          h('span', null, h('b', { text: fmtBytes(free) }), ' free'),
          h('span', { text: 'of ' + fmtBytes(total) })),
        h('div', { class: 'storage-legend' },
          h('span', null, h('i', { class: 'dot music' }), 'Music ' + fmtBytes(music)),
          h('span', null, h('i', { class: 'dot other' }), 'Other ' + fmtBytes(other)))));
    } else {
      box.append(
        h('div', { class: 'device-name', text: st.state === 'problem' ? 'iPod found' : 'No iPod' }),
        h('div', { class: 'device-model', text: st.state === 'problem' ? 'but it can’t be used yet' : 'Connect it to this computer' }));
    }
  }

  /* ---- sidebar */
  function navItem(opts) {
    var el = h('div', {
      class: 'nav-item' + (opts.active ? ' active' : '') + (opts.readonly ? ' readonly' : ''),
      role: 'button', tabindex: '0', dataset: opts.data || {},
      onclick: opts.onclick, oncontextmenu: opts.oncontextmenu
    }, h('span', { html: icon(opts.icon), style: 'display:contents' }),
      h('span', { class: 'name', text: opts.name }),
      h('span', { class: 'count', text: opts.count != null ? opts.count.toLocaleString() : '' }));
    el.addEventListener('keydown', function (e) { if (e.key === 'Enter') opts.onclick(e); });
    return el;
  }

  function renderNav() {
    var nav = els.nav;
    if (S.renaming && nav.querySelector('input')) return;      // don't pull the name field out from under the typist
    nav.textContent = '';
    nav.append(h('div', { class: 'nav-head' }, 'Library'));
    nav.append(navItem({
      icon: 'note', name: 'Songs', count: ready() ? S.lib.tracks.length : null, active: S.view === 'songs',
      data: { view: 'songs' }, onclick: function () { go('songs'); }
    }));
    var head = h('div', { class: 'nav-head' }, h('span', { text: 'Playlists' }),
      h('button', {
        class: 'icon-btn', id: 'new-playlist-btn', title: 'New playlist', 'aria-label': 'New playlist',
        html: icon('plus'), disabled: !ready(), onclick: function () { createPlaylist(); }
      }));
    nav.append(head);
    if (!ready()) { nav.append(h('div', { class: 'nav-empty', text: 'Playlists appear here once your iPod is connected.' })); return; }
    var list = playlists();
    if (!list.length) nav.append(h('div', { class: 'nav-empty', text: 'No playlists yet. Press + to make one, or drag songs onto the + button.' }));
    list.forEach(function (p) {
      var el = navItem({
        icon: p.kind === 'podcasts' ? 'podcast' : p.kind === 'smart' ? 'gear' : 'list', name: p.name, count: p.count,
        active: S.view === p.id, readonly: !p.editable,
        data: { pl: p.id, editable: p.editable ? '1' : '0', kind: p.kind },
        onclick: function () { if (S.suppressClick) return; go(p.id); },
        oncontextmenu: function (e) { e.preventDefault(); playlistMenu(p, e.clientX, e.clientY); }
      });
      if (S.renaming === p.id) startInlineRename(el.querySelector('.name'), p.name, function (v) { renamePlaylist(p, v); });
      nav.append(el);
    });
  }

  /* ---- toolbar (title, subtitle, search, actions) */
  function buildToolbar() {
    els.title = h('h1', { class: 'title' });
    els.subtitle = h('div', { class: 'subtitle' });
    els.search = h('div', { class: 'search' },
      h('span', { html: icon('search'), style: 'display:contents' }),
      els.searchInput = h('input', {
        type: 'search', placeholder: 'Search', 'aria-label': 'Search songs', spellcheck: 'false', autocomplete: 'off',
        oninput: function () {
          S.query = els.searchInput.value; els.search.classList.toggle('has-text', !!S.query);
          clearTimeout(buildToolbar.t); buildToolbar.t = setTimeout(function () { S.sel.clear(); renderList(); renderToolbar(); }, 70);
        },
        onkeydown: function (e) { if (e.key === 'Escape') { clearSearch(); els.searchInput.blur(); } }
      }),
      h('button', { class: 'clear', 'aria-label': 'Clear search', html: icon('x'), onclick: clearSearch }));
    els.sortBtn = h('button', { class: 'btn', onclick: function (e) { sortMenu(e.currentTarget); } }, 'Sort', h('span', { html: icon('chev') }));
    els.addBtn = h('button', { class: 'btn primary', onclick: function (e) { addMenu(e.currentTarget); } },
      h('span', { html: icon('plus') }), 'Add Songs');
    els.toolbar = h('div', { class: 'toolbar' }, h('div', { class: 'title-block' }, els.title, els.subtitle),
      h('div', { class: 'actions' }, els.search, els.sortBtn, els.addBtn));
  }
  function clearSearch() { els.searchInput.value = ''; S.query = ''; els.search.classList.remove('has-text'); S.sel.clear(); renderList(); renderToolbar(); }

  function renderToolbar() {
    var pl = curPl(), st = S.status;
    if (!els.title.querySelector('input')) els.title.textContent = pl ? pl.name : 'Songs';
    els.title.ondblclick = pl && pl.editable ? function () { S.renaming = pl.id; startInlineRename(els.title, pl.name, function (v) { renamePlaylist(pl, v); }); } : null;
    var n, ms;
    if (!ready()) { els.subtitle.textContent = st && st.state === 'problem' ? 'This iPod can’t be edited' : 'No iPod connected'; }
    else {
      n = pl ? pl.count : S.lib.tracks.length;
      ms = pl ? pl.ms : S.lib.tracks.reduce(function (a, t) { return a + t.ms; }, 0);
      var text = plural(n, 'song') + (n ? ' · ' + fmtLong(ms) : '');
      if (S.query) text = plural(S.rows.length, 'match', 'matches') + ' for “' + S.query + '”';
      els.subtitle.textContent = text;
    }
    els.sortBtn.style.display = pl && pl.editable ? '' : 'none';
    els.addBtn.disabled = !ready() || S.importing;
    els.sortBtn.disabled = !ready() || S.importing;
    els.searchInput.disabled = !ready();
  }

  /* ---- list */
  var COLS = [['num', '#', null], ['title', 'Title', 'title'], ['artist', 'Artist', 'artist'], ['album', 'Album', 'album'], ['time', 'Time', 'ms']];
  function renderColhead() {
    var songs = !curPl();
    els.colhead.textContent = '';
    COLS.forEach(function (c) {
      var on = songs && c[2] && S.sort.key === c[2];
      var cell = h('div', { class: 'c-' + c[0] + (songs && c[2] ? ' sortable' : '') + (on ? ' on' : '') },
        c[1], on ? h('span', { class: 'arrow', text: S.sort.dir > 0 ? '▲' : '▼' }) : null);
      if (songs && c[2]) cell.addEventListener('click', function () {
        if (S.sort.key === c[2]) S.sort.dir = -S.sort.dir; else S.sort = { key: c[2], dir: 1 };
        S.sel.clear(); renderList();
      });
      els.colhead.append(cell);
    });
  }

  function emptyState(kind) {
    var st = S.status;
    var model = (st && st.model) || {};
    if (kind === 'none') return h('div', { class: 'empty' },
      h('div', { class: 'art dim', html: window.iPodArt(model) }),
      h('h2', { text: 'Connect your iPod' }),
      h('p', { text: 'Plug it in with its USB cable. It should show up as a drive in File Explorer — this window notices by itself.' }));
    if (kind === 'problem') return h('div', { class: 'empty' },
      h('div', { class: 'art dim', html: window.iPodArt(model) }),
      h('h2', { text: 'This iPod can’t be used yet' }),
      h('p', { text: 'Nothing has been changed on it.' }),
      h('div', { class: 'problem', text: (st && st.problem) || '' }));
    if (kind === 'search') return h('div', { class: 'empty' }, h('h2', { text: 'No results' }),
      h('p', { text: 'Nothing matches “' + S.query + '”.' }));
    if (kind === 'playlist') return h('div', { class: 'empty' }, h('h2', { text: 'This playlist is empty' }),
      h('p', { html: 'Drag songs here from <b>Songs</b>, or drop song files from File Explorer. You can also copy files there and press <kbd>Ctrl</kbd> <kbd>V</kbd>.' }));
    return h('div', { class: 'empty' },
      h('div', { class: 'art', html: window.iPodArt(model) }),
      h('h2', { text: 'Drop your music here' }),
      h('p', { html: 'Drag songs or folders in from File Explorer, or copy them and press <kbd>Ctrl</kbd> <kbd>V</kbd>. FLAC, OGG and WMA are converted to MP3 for you.' }),
      h('button', { class: 'btn primary', onclick: function () { els.pickFiles.click(); } }, 'Add Songs…'));
  }

  function renderList() {
    var wrap = els.rows, list = els.list, keep = list.scrollTop;
    wrap.textContent = '';
    els.colhead.style.display = '';
    els.dropLine = null;
    if (!S.status || S.status.state !== 'ready' || !S.lib) {
      els.colhead.style.display = 'none';
      wrap.append(emptyState(S.status ? S.status.state : 'loading'));
      if (!S.status) wrap.textContent = '';
      return;
    }
    renderColhead();
    buildRows();
    var pl = curPl();
    if (!S.rows.length) {
      els.colhead.style.display = 'none';
      wrap.append(emptyState(S.query ? 'search' : pl ? 'playlist' : 'songs'));
      return;
    }
    var frag = document.createDocumentFragment();
    S.rows.forEach(function (r, i) {
      var t = r.t;
      frag.append(h('div', { class: 'row' + (S.sel.has(r.key) ? ' sel' : ''), dataset: { key: r.key, i: i }, role: 'row' },
        h('div', { class: 'c-num', text: pl ? (r.pos + 1) : (i + 1) }),
        h('div', { class: 'c-title', text: t.title, title: t.title }),
        h('div', { class: 'c-artist', text: t.artist }),
        h('div', { class: 'c-album', text: t.album }),
        h('div', { class: 'c-time', text: fmtTime(t.ms) })));
    });
    wrap.append(frag);
    list.scrollTop = keep;
  }

  function refreshSelection() {
    els.rows.querySelectorAll('.row').forEach(function (el) { el.classList.toggle('sel', S.sel.has(el.dataset.key)); });
  }

  /* ================================================================ navigation */
  function go(view) {
    if (S.view === view) return;
    S.view = view; S.sel.clear(); S.anchor = -1; S.renaming = null;
    clearSearchSilently();
    els.list.scrollTop = 0;
    renderNav(); renderToolbar(); renderList();
  }
  function clearSearchSilently() { S.query = ''; els.searchInput.value = ''; els.search.classList.remove('has-text'); }

  /* ================================================================ inline rename */
  function startInlineRename(host, initial, commit) {
    if (host.querySelector('input')) return;
    var input = h('input', { type: 'text', value: initial, 'aria-label': 'Playlist name', maxlength: '120' });
    host.textContent = '';
    host.append(input);
    input.focus(); input.select();
    setTimeout(function () { if (!done) { input.focus(); input.select(); } }, 0);   // again once the click that started this has settled
    var done = false;
    function finish(ok) {
      if (done) return; done = true;
      S.renaming = null;
      var v = input.value.trim(), change = ok && v && v !== initial;
      host.textContent = change ? v : initial;          // the field goes away either way
      if (change) commit(v); else { renderNav(); renderToolbar(); }
    }
    input.addEventListener('keydown', function (e) {
      e.stopPropagation();
      if (e.key === 'Enter') finish(true); else if (e.key === 'Escape') finish(false);
    });
    input.addEventListener('blur', function () { finish(true); });
    input.addEventListener('pointerdown', function (e) { e.stopPropagation(); });
  }

  /* ================================================================ toasts, dialogs, menus */
  function toast(message, o) {
    o = o || {};
    var el = h('div', { class: 'toast' + (o.kind === 'error' ? ' error' : '') },
      h('div', { class: 'msg' }, message, o.sub ? h('small', { text: o.sub }) : null));
    if (o.action) el.append(h('button', { class: 'act', text: o.action.label, onclick: function () { remove(); o.action.fn(); } }));
    var timer;
    function remove() { clearTimeout(timer); el.classList.add('out'); setTimeout(function () { el.remove(); }, 220); }
    els.toasts.append(el);
    while (els.toasts.children.length > 3) els.toasts.firstChild.remove();
    timer = setTimeout(remove, o.timeout || (o.kind === 'error' ? 9000 : 6500));
    return remove;
  }
  function toastError(e) { toast(e && e.message ? e.message : String(e), { kind: 'error' }); }

  function dialog(o) {
    return new Promise(function (resolve) {
      var box = els.dialog;
      var buttons = (o.buttons || [{ label: 'OK', value: true, kind: 'primary' }]);
      function close(v) { box.classList.remove('on'); box.textContent = ''; document.removeEventListener('keydown', onkey, true); resolve(v); }
      function onkey(e) {
        if (e.key === 'Escape') { e.preventDefault(); e.stopPropagation(); close(buttons.length > 1 ? false : true); }
        else if (e.key === 'Enter' && !(e.target && e.target.tagName === 'BUTTON')) { e.preventDefault(); var d = buttons.find(function (b) { return b.kind === 'primary' || b.kind === 'danger'; }); close(d ? d.value : true); }
      }
      box.textContent = '';
      box.append(h('div', { class: 'box' },
        h('h2', { text: o.title }),
        o.text ? h('p', { text: o.text }) : null,
        o.details ? h('div', { class: 'details' }, o.details.map(function (d) { return h('div', null, h('b', { text: d[0] }), d[1] ? ' — ' + d[1] : ''); })) : null,
        h('div', { class: 'buttons' }, buttons.map(function (b) {
          return h('button', { class: 'btn' + (b.kind ? ' ' + b.kind : ''), text: b.label, onclick: function () { close(b.value); } });
        }))));
      box.onclick = function (e) { if (e.target === box) close(buttons.length > 1 ? false : true); };
      document.addEventListener('keydown', onkey, true);
      box.classList.add('on');
      var def = box.querySelector('.btn.primary, .btn.danger'); if (def) def.focus();
    });
  }

  function hideMenu() { els.menu.classList.remove('on'); els.menu.textContent = ''; }
  function showMenu(x, y, items) {
    var m = els.menu;
    m.textContent = '';
    items.forEach(function (it) {
      if (it === '-') m.append(h('div', { class: 'sep' }));
      else if (it.header) m.append(h('div', { class: 'hd', text: it.header }));
      else m.append(h('div', {
        class: 'item' + (it.disabled ? ' disabled' : '') + (it.danger ? ' danger' : ''), role: 'menuitem', text: it.label,
        onclick: function (e) { e.stopPropagation(); if (it.disabled) return; hideMenu(); it.fn(); }
      }));
    });
    m.classList.add('on');
    var w = m.offsetWidth, hh = m.offsetHeight;
    m.style.left = Math.max(6, Math.min(x, innerWidth - w - 6)) + 'px';
    m.style.top = Math.max(6, Math.min(y, innerHeight - hh - 6)) + 'px';
  }
  function menuBelow(btn, items) { var r = btn.getBoundingClientRect(); showMenu(r.left, r.bottom + 6, items); }

  function addTarget() {
    var pl = curPl();
    return pl && pl.editable ? { playlist: pl.id, name: pl.name } : { playlist: null, name: null };
  }
  function addMenu(btn) {
    var t = addTarget();
    menuBelow(btn, [
      { header: t.playlist ? 'Add to “' + t.name + '”' : 'Add to Songs' },
      { label: 'Songs…', fn: function () { els.pickFiles.click(); } },
      { label: 'Folder…', fn: function () { els.pickFolder.dataset.mode = 'plain'; els.pickFolder.click(); } },
      '-',
      { label: 'Folder as New Playlist…', fn: function () { els.pickFolder.dataset.mode = 'playlist'; els.pickFolder.click(); } },
      { header: 'Tip: drag files in, or copy them and press Ctrl+V' }
    ]);
  }
  function sortMenu(btn) {
    var pl = curPl(); if (!pl) return;
    function by(label, cmp) { return { label: label, fn: function () { sortPlaylist(pl, cmp, 'Sorted by ' + label.toLowerCase()); } }; }
    function str(k) { return function (a, b) { return collator.compare(a[k], b[k]) || collator.compare(a.title, b.title); }; }
    menuBelow(btn, [
      { header: 'Reorder playlist by' },
      by('Title', str('title')), by('Artist', function (a, b) { return collator.compare(a.artist, b.artist) || collator.compare(a.album, b.album) || a.trk - b.trk; }),
      by('Album', function (a, b) { return collator.compare(a.album, b.album) || a.trk - b.trk; }),
      by('Length', function (a, b) { return a.ms - b.ms; }),
      '-',
      { label: 'Reverse order', fn: function () { setPlaylistTracks(pl, pl.track_ids.slice().reverse(), 'Reversed “' + pl.name + '”'); } }
    ]);
  }
  function playlistMenu(p, x, y) {
    var list = playlists(), i = list.indexOf(p);
    if (!p.editable) { showMenu(x, y, [{ label: 'Read-only playlist', disabled: true }]); return; }
    showMenu(x, y, [
      { label: 'Rename', fn: function () { S.renaming = p.id; renderNav(); } },
      { label: 'Move Up', disabled: i <= 0, fn: function () { movePlaylist(p, i - 1); } },
      { label: 'Move Down', disabled: i >= list.length - 1, fn: function () { movePlaylist(p, i + 1); } },
      '-',
      { label: 'Delete Playlist…', danger: true, fn: function () { deletePlaylist(p); } }
    ]);
  }
  function rowMenu(x, y) {
    var ids = selectedIds(), pl = curPl(), items = [];
    if (!ids.length) return;
    items.push({ header: plural(ids.length, 'song') });
    var targets = playlists().filter(function (p) { return p.editable && (!pl || p.id !== pl.id); });
    if (targets.length) { items.push({ header: 'Add to playlist' }); targets.forEach(function (p) { items.push({ label: p.name, fn: function () { addToPlaylist(p, ids); } }); }); }
    items.push({ label: 'New Playlist from Selection', fn: function () { createPlaylist(ids); } });
    if (pl && pl.editable) { items.push('-'); items.push({ label: 'Remove from Playlist', danger: true, fn: removeSelected }); }
    showMenu(x, y, items);
  }

  /* ================================================================ selection + drag */
  function selectedIds() { return S.rows.filter(function (r) { return S.sel.has(r.key); }).map(function (r) { return r.id; }); }
  function selectedPositions() { return S.rows.filter(function (r) { return S.sel.has(r.key); }).map(function (r) { return r.pos; }); }

  var drag = null;
  function onRowDown(e) {
    if (e.button !== 0) return;
    var row = e.target.closest('.row'); if (!row) return;
    hideMenu();
    els.list.focus({ preventScroll: true });
    var key = row.dataset.key, idx = +row.dataset.i, add = e.ctrlKey || e.metaKey, range = e.shiftKey, collapse = false;
    if (range && S.anchor >= 0) {
      S.sel = new Set(S.rows.slice(Math.min(S.anchor, idx), Math.max(S.anchor, idx) + 1).map(function (r) { return r.key; }));
    } else if (add) {
      if (S.sel.has(key)) S.sel.delete(key); else S.sel.add(key);
      S.anchor = idx;
    } else if (!S.sel.has(key)) { S.sel = new Set([key]); S.anchor = idx; }
    else { collapse = S.sel.size > 1; S.anchor = idx; }
    refreshSelection();
    if (S.sel.has(key)) drag = { kind: 'tracks', key: key, collapse: collapse, x: e.clientX, y: e.clientY, active: false };
  }
  function onNavDown(e) {
    if (e.button !== 0 || e.target.closest('input')) return;
    var item = e.target.closest('.nav-item[data-pl]');
    if (!item || item.dataset.editable !== '1') return;
    drag = { kind: 'playlist', pid: item.dataset.pl, x: e.clientX, y: e.clientY, active: false };
  }

  function beginDrag() {
    drag.active = true;
    document.body.classList.add('is-dragging');
    var label, count;
    if (drag.kind === 'tracks') {
      var rows = S.rows.filter(function (r) { return S.sel.has(r.key); });
      count = rows.length; label = rows[0] ? rows[0].t.title : '';
      rows.forEach(function (r) { var el = els.rows.querySelector('[data-key="' + r.key + '"]'); if (el) el.classList.add('dragging'); });
    } else { count = 0; label = (playlistById(drag.pid) || {}).name || ''; }
    drag.ghost = h('div', { class: 'ghost' }, count > 1 ? h('span', { class: 'badge', text: count }) : null, h('span', { text: label }));
    document.body.append(drag.ghost);
  }

  function dropTarget(x, y) {
    var el = document.elementFromPoint(x, y);
    if (!el) return null;
    if (drag.kind === 'tracks') {
      var nav = el.closest('.nav-item[data-pl]');
      if (nav && nav.dataset.editable === '1' && nav.dataset.pl !== S.view) return { type: 'playlist', pid: nav.dataset.pl, el: nav };
      if (el.closest('#new-playlist-btn')) return { type: 'new', el: el.closest('#new-playlist-btn') };
      if (canReorder() && el.closest('#listwrap')) {
        var r = els.rows.getBoundingClientRect();
        var idx = Math.max(0, Math.min(S.rows.length, Math.round((y - r.top) / ROW_H)));
        return { type: 'reorder', index: idx };
      }
      return null;
    }
    var items = Array.prototype.slice.call(els.nav.querySelectorAll('.nav-item[data-pl]'));
    if (!el.closest('#nav') || !items.length) return null;
    var at = items.length;
    for (var i = 0; i < items.length; i++) { var b = items[i].getBoundingClientRect(); if (y < b.top + b.height / 2) { at = i; break; } }
    return { type: 'move', index: at, items: items };
  }

  function showDropFeedback(t) {
    els.nav.querySelectorAll('.drop-hot').forEach(function (n) { n.classList.remove('drop-hot'); });
    document.getElementById('new-playlist-btn') && document.getElementById('new-playlist-btn').classList.remove('drop-hot');
    if (!els.dropLine) { els.dropLine = h('div', { class: 'drop-line' }); }
    els.dropLine.remove();
    if (!t) return;
    if (t.type === 'playlist' || t.type === 'new') t.el.classList.add('drop-hot');
    else if (t.type === 'reorder') { els.dropLine.style.top = (t.index * ROW_H - 1) + 'px'; els.dropLine.style.left = '12px'; els.dropLine.style.right = '12px'; els.rows.append(els.dropLine); }
    else if (t.type === 'move') {
      var nr = els.nav.getBoundingClientRect(), item = t.items[Math.min(t.index, t.items.length - 1)], b = item.getBoundingClientRect();
      var y = (t.index >= t.items.length ? b.bottom + 1 : b.top - 1) - nr.top + els.nav.scrollTop;
      els.dropLine.style.top = y + 'px'; els.nav.style.position = 'relative'; els.nav.append(els.dropLine);
    }
  }

  var autoscroll = 0;
  function onMove(e) {
    if (!drag) return;
    if (!drag.active) {
      if (Math.hypot(e.clientX - drag.x, e.clientY - drag.y) < 5) return;
      beginDrag();
    }
    drag.ghost.style.transform = 'translate(' + (e.clientX + 14) + 'px,' + (e.clientY + 10) + 'px)';
    drag.last = { x: e.clientX, y: e.clientY };
    drag.target = dropTarget(e.clientX, e.clientY);
    showDropFeedback(drag.target);
    var r = els.list.getBoundingClientRect();
    autoscroll = e.clientX > r.left && e.clientY < r.top + 36 ? -1 : e.clientX > r.left && e.clientY > r.bottom - 36 ? 1 : 0;
    if (autoscroll && !onMove.raf) onMove.raf = requestAnimationFrame(tick);
  }
  function tick() {
    onMove.raf = 0;
    if (!drag || !drag.active || !autoscroll) return;
    els.list.scrollTop += autoscroll * 14;
    if (drag.last) { drag.target = dropTarget(drag.last.x, drag.last.y); showDropFeedback(drag.target); }
    onMove.raf = requestAnimationFrame(tick);
  }
  function endDrag(perform) {
    var d = drag; drag = null; autoscroll = 0;
    if (!d) return;
    if (!d.active) { if (perform && d.collapse) { S.sel = new Set([d.key]); refreshSelection(); } return; }
    document.body.classList.remove('is-dragging');
    d.ghost.remove();
    showDropFeedback(null);
    els.rows.querySelectorAll('.dragging').forEach(function (n) { n.classList.remove('dragging'); });
    S.suppressClick = true; setTimeout(function () { S.suppressClick = false; }, 0);
    var t = d.target;
    if (!perform || !t) return;
    if (d.kind === 'tracks') {
      if (t.type === 'playlist') addToPlaylist(playlistById(t.pid), selectedIds());
      else if (t.type === 'new') createPlaylist(selectedIds());
      else if (t.type === 'reorder') reorderSelection(t.index);
    } else if (t.type === 'move') {
      var list = playlists(), from = list.findIndex(function (p) { return p.id === d.pid; });
      var to = t.index - (from < t.index ? 1 : 0);
      if (from >= 0 && to !== from) movePlaylist(list[from], to);
    }
  }

  /* ================================================================ playlist actions */
  function recount(p) {
    p.count = p.track_ids.length;
    p.ms = p.track_ids.reduce(function (a, id) { var t = S.byId.get(id); return a + (t ? t.ms : 0); }, 0);
  }

  function setPlaylistTracks(p, ids, message, silent) {
    var prev = p.track_ids.slice();
    p.track_ids = ids; recount(p);
    renderNav(); renderToolbar(); renderList();
    return api('POST', 'playlists/' + p.id + '/tracks', { track_ids: ids }).then(function () {
      if (!silent) toast(message, { action: { label: 'Undo', fn: function () { setPlaylistTracks(p, prev, 'Undone', true); } } });
    }, function (e) {
      p.track_ids = prev; recount(p); renderNav(); renderToolbar(); renderList(); toastError(e);
    });
  }

  function reorderSelection(index) {
    var p = curPl(); if (!p) return;
    var picked = new Set(selectedPositions()), base = p.track_ids;
    var moving = [], rest = [], before = 0;
    base.forEach(function (id, i) { if (picked.has(i)) { moving.push(id); if (i < index) before++; } else rest.push(id); });
    var at = index - before;
    var next = rest.slice(0, at).concat(moving, rest.slice(at));
    if (next.every(function (id, i) { return id === base[i]; })) return;
    S.sel = new Set(moving.map(function (_, k) { return 'p' + (at + k); }));
    S.anchor = at;
    setPlaylistTracks(p, next, moving.length === 1 ? 'Moved 1 song' : 'Moved ' + moving.length + ' songs');
  }

  function sortPlaylist(p, cmp, message) {
    var tracks = p.track_ids.map(function (id, i) { return { id: id, t: S.byId.get(id), i: i }; });
    tracks.sort(function (a, b) { return cmp(a.t, b.t) || a.i - b.i; });
    S.sel.clear();
    setPlaylistTracks(p, tracks.map(function (x) { return x.id; }), message);
  }

  function removeSelected() {
    var p = curPl(); if (!p || !p.editable) return;
    var picked = new Set(selectedPositions());
    if (!picked.size) return;
    var next = p.track_ids.filter(function (_, i) { return !picked.has(i); });
    S.sel.clear();
    setPlaylistTracks(p, next, picked.size === 1 ? 'Removed 1 song from “' + p.name + '”' : 'Removed ' + picked.size + ' songs from “' + p.name + '”');
  }

  function addToPlaylist(p, ids) {
    if (!p || !ids.length) return;
    api('POST', 'playlists/' + p.id + '/add', { track_ids: ids }).then(function (r) {
      return loadLibrary().then(function () {
        if (!r.added) toast('Already in “' + p.name + '”');
        else toast(plural(r.added, 'song') + ' added to “' + p.name + '”', {
          sub: r.added < ids.length ? (ids.length - r.added) + ' already there' : null,
          action: { label: 'Undo', fn: function () { var q = playlistById(p.id); if (q) setPlaylistTracks(q, q.track_ids.slice(0, q.track_ids.length - r.added), 'Undone', true); } }
        });
      });
    }).catch(toastError);
  }

  function uniqueName(base) {
    var names = new Set(playlists().map(function (p) { return p.name; })), n = 1, name = base;
    while (names.has(name)) name = base + ' ' + (++n);
    return name;
  }
  function createPlaylist(ids) {
    if (!ready()) return;
    api('POST', 'playlists', { name: uniqueName('untitled playlist'), track_ids: ids || [] }).then(function (r) {
      return loadLibrary().then(function () { S.view = r.id; S.renaming = r.id; S.sel.clear(); renderAll(); });
    }).catch(toastError);
  }
  function renamePlaylist(p, name) {
    api('POST', 'playlists/' + p.id + '/rename', { name: name }).then(loadLibrary).catch(function (e) { toastError(e); renderAll(); });
  }
  function movePlaylist(p, index) {
    api('POST', 'playlists/' + p.id + '/move', { index: index }).then(loadLibrary).catch(toastError);
  }
  function deletePlaylist(p) {
    dialog({
      title: 'Delete “' + p.name + '”?', text: 'The songs stay on your iPod — only the playlist is removed.',
      buttons: [{ label: 'Cancel', value: false }, { label: 'Delete', value: true, kind: 'danger' }]
    }).then(function (ok) {
      if (!ok) return;
      if (S.view === p.id) S.view = 'songs';
      return api('POST', 'playlists/' + p.id + '/delete').then(loadLibrary);
    }).catch(toastError);
  }

  /* ================================================================ library loading */
  function loadLibrary() {
    return api('GET', 'library').then(function (lib) {
      S.lib = lib;
      S.byId = new Map(lib.tracks.map(function (t) { return [t.id, t]; }));
      if (S.view !== 'songs' && !playlistById(S.view)) S.view = 'songs';
      var valid = new Set(); // drop selections that no longer exist
      S.sel.forEach(function (k) { valid.add(k); });
      S.sel = valid;
      renderAll();
    });
  }

  /* ================================================================ importing */
  var AUDIO = null;
  function isAudio(name) { var e = (name.match(/\.[^.]+$/) || [''])[0].toLowerCase(); return exts().indexOf(e) >= 0; }

  function readAll(reader) {
    return new Promise(function (resolve, reject) {
      var out = [];
      (function next() { reader.readEntries(function (b) { if (!b.length) resolve(out); else { out.push.apply(out, b); next(); } }, reject); })();
    });
  }
  function walk(entry, out) {
    if (entry.isFile) return new Promise(function (res) { entry.file(function (f) { out.push(f); res(); }, res); });
    if (!entry.isDirectory) return Promise.resolve();
    return readAll(entry.createReader()).then(function (kids) {
      return kids.reduce(function (p, k) { return p.then(function () { return walk(k, out); }); }, Promise.resolve());
    }, function () { });
  }
  /* Must run synchronously inside the drop event (the browser clears the data afterwards). */
  function takeDropped(dt) {
    var items = Array.prototype.slice.call(dt.items || []).filter(function (i) { return i.kind === 'file'; })
      .map(function (i) { return i.webkitGetAsEntry ? i.webkitGetAsEntry() : i.getAsFile(); });
    var plain = Array.prototype.slice.call(dt.files || []);
    return { items: items, plain: plain };
  }
  function collectDropped(taken) {
    var out = [], folder = null, tops = taken.items.filter(Boolean);
    if (!tops.length) return Promise.resolve({ files: taken.plain, folder: null });
    var dirs = tops.filter(function (e) { return e.isDirectory; });
    if (dirs.length === 1 && tops.length === 1) folder = dirs[0].name;
    return tops.reduce(function (p, e) {
      return p.then(function () { return e.isFile !== undefined ? walk(e, out) : (out.push(e), null); });
    }, Promise.resolve()).then(function () { return { files: out, folder: folder }; });
  }

  function pool(items, size, worker) {
    var i = 0;
    function run() { if (i >= items.length) return Promise.resolve(); var k = i++; return worker(items[k], k).then(run); }
    var runners = []; for (var n = 0; n < Math.min(size, items.length); n++) runners.push(run());
    return Promise.all(runners);
  }

  function sheet(o) {
    var s = els.sheet;
    if (!o) { s.classList.remove('on'); return; }
    s.textContent = '';
    var bar = h('div', { class: 'progress' + (o.indeterminate ? ' indeterminate' : '') }, h('i', { style: 'width:' + (o.pct || 0) + '%' }));
    s.append(
      h('div', { class: 'row1' }, h('div', { class: 'what', text: o.what }), h('div', { class: 'of', text: o.of || '' })),
      h('div', { class: 'label', text: o.label || '' }),
      o.detail ? h('div', { class: 'detail', text: o.detail }) : null,
      bar,
      o.warn ? h('div', { class: 'warn', text: o.warn }) : null,
      o.cancel ? h('div', { class: 'foot' }, h('button', { class: 'btn', text: 'Cancel', onclick: o.cancel })) : null);
    s.classList.add('on');
  }

  function importFiles(all, target, ignored) {
    if (!ready()) { toast('Connect your iPod first.', { kind: 'error' }); return Promise.resolve(); }
    if (S.importing) { toast('Songs are already being added — hold on a moment.'); return Promise.resolve(); }
    var files = all.filter(function (f) { return isAudio(f.name); });
    var skipped = all.length - files.length + (ignored || 0);
    if (!files.length) {
      toast('No songs to add.', { sub: all.length ? 'Supported: ' + exts().join(' ') : 'Copy song files (not folders) in File Explorer and press Ctrl+V, or drag them in.', kind: 'error' });
      return Promise.resolve();
    }
    S.importing = true; renderToolbar();
    var where = target.newPlaylist ? '“' + target.newPlaylist + '”' : target.playlist ? '“' + target.name + '”' : 'your iPod';
    var cancelled = false, uploadFails = [];
    var cancel = function () { cancelled = true; api('POST', 'job/cancel').catch(function () { }); };
    sheet({ what: 'Preparing ' + plural(files.length, 'song'), of: '0 of ' + files.length, pct: 0, label: 'for ' + where, cancel: cancel });

    var ids = [], done = 0;
    return pool(files, 3, function (f, idx) {
      if (cancelled) return Promise.resolve();
      return fetch('/api/upload?name=' + encodeURIComponent(f.name), { method: 'POST', headers: { 'X-Token': TOKEN }, body: f })
        .then(function (r) { return r.json().then(function (d) { if (!r.ok) throw new Error(d.error || r.statusText); return d; }); })
        .then(function (d) { ids[idx] = d.id; }, function (e) { uploadFails.push([f.name, e.message || 'upload failed']); })
        .then(function () { done++; sheet({ what: 'Preparing ' + plural(files.length, 'song'), of: done + ' of ' + files.length, pct: done / files.length * 100, label: 'for ' + where, cancel: cancel }); });
    }).then(function () {
      ids = ids.filter(Boolean);
      if (cancelled || !ids.length) { if (!cancelled) toastError({ message: 'Could not read those files.' }); return null; }
      var body = { ids: ids };
      if (target.playlist) body.playlist = target.playlist; else if (target.newPlaylist) body.new_playlist = target.newPlaylist;
      return api('POST', 'import', body).then(function () { return watchJob(where, cancel); });
    }).then(function (job) {
      sheet(null);
      S.importing = false;
      if (!job) { renderToolbar(); return; }
      return finishImport(job, target, skipped, uploadFails);
    }).catch(function (e) { sheet(null); S.importing = false; renderToolbar(); toastError(e); });
  }

  function watchJob(where, cancel) {
    return new Promise(function (resolve, reject) {
      (function poll() {
        api('GET', 'job').then(function (j) {
          if (j.state === 'running') {
            var frac = j.total ? Math.min(1, j.done / j.total) : 0;
            var detail = j.stage === 'Copying' && j.total
              ? 'Copying · ' + fmtBytes(j.done) + ' of ' + fmtBytes(j.total)
              : j.stage;
            sheet({
              what: 'Adding to ' + where, of: Math.min(j.i, j.n) + ' of ' + j.n,
              pct: j.n ? (Math.max(0, j.i - 1) + frac) / j.n * 100 : 0,
              label: j.label, detail: detail, cancel: cancel, indeterminate: !j.i,
              warn: j.idle > 20 ? 'The iPod has not answered for ' + Math.round(j.idle) + ' s. Old iPods can be slow; if this lasts more than a minute, unplug it, plug it back in and try again.' : null
            });
            setTimeout(poll, 300);
          } else resolve(j);
        }, reject);
      })();
    });
  }

  function finishImport(job, target, skipped, uploadFails) {
    renderToolbar();
    if (job.state === 'error') {
      return dialog({ title: 'Nothing was added', text: job.error, buttons: [{ label: 'OK', value: true, kind: 'primary' }] }).then(loadLibrary);
    }
    var r = job.result, fails = r.failed.map(function (f) { return [f.name, f.why]; }).concat(uploadFails);
    return loadLibrary().then(function () {
      if (r.playlist_id && (target.newPlaylist)) { S.view = r.playlist_id; S.sel.clear(); renderAll(); }
      else if (!curPl() && r.new_track_ids !== undefined) { /* stay on Songs */ }
      // highlight what arrived
      var ids = new Set(r.track_ids || []);
      if (ids.size && (!curPl() || curPl().id === r.playlist_id)) {
        S.sel = new Set(S.rows.filter(function (x) { return ids.has(x.id); }).map(function (x) { return x.key; }));
        refreshSelection();
        var first = S.rows.findIndex(function (x) { return S.sel.has(x.key); });
        if (first >= 0) els.list.scrollTop = Math.max(0, first * ROW_H - 120);
      }
      var bits = [];
      if (r.skipped) bits.push(plural(r.skipped, 'song') + ' already on your iPod');
      if (skipped) bits.push(plural(skipped, 'file') + ' skipped (not songs)');
      if (fails.length) bits.push(plural(fails.length, 'song') + ' couldn’t be added');
      if (r.added || r.playlist_added) bits.push('Eject the iPod in Windows before unplugging it');
      var title;
      if (r.cancelled) title = 'Stopped — ' + plural(r.added, 'song') + ' added';
      else if (r.added && (target.playlist || target.newPlaylist)) title = plural(r.added, 'new song') + ', ' + plural(r.playlist_added, 'song') + ' in the playlist';
      else if (r.added) title = plural(r.added, 'song') + ' added';
      else if (r.playlist_added) title = plural(r.playlist_added, 'song') + ' added to the playlist';
      else title = 'Nothing new to add';
      toast(title, {
        sub: bits.join(' · '), kind: fails.length && !r.added ? 'error' : null, timeout: fails.length ? 14000 : 9000,
        action: fails.length ? { label: 'Details', fn: function () { showFailures(fails, r.device_trouble); } } : null
      });
    });
  }
  function showFailures(fails, device) {
    dialog({
      title: 'Songs that couldn’t be added',
      text: device ? 'Windows had trouble talking to the iPod. Unplug it and plug it straight into the laptop (no hub, another port or cable), then try again.' : null,
      details: fails, buttons: [{ label: 'OK', value: true, kind: 'primary' }]
    });
  }

  /* ---- drop from File Explorer */
  var depth = 0;
  function hasFiles(e) { return e.dataTransfer && Array.prototype.indexOf.call(e.dataTransfer.types || [], 'Files') >= 0; }
  function fileTarget(e, folder) {
    var nav = e.target.closest && e.target.closest('.nav-item[data-pl]');
    if (nav && nav.dataset.editable === '1') return { playlist: nav.dataset.pl, name: (playlistById(nav.dataset.pl) || {}).name, el: nav };
    var nb = e.target.closest && e.target.closest('#new-playlist-btn');
    if (nb) return { newPlaylist: folder || 'New Playlist', el: nb, fresh: true };
    var t = addTarget();
    return { playlist: t.playlist, name: t.name };
  }
  function veil(on, e) {
    var v = els.veil;
    document.querySelectorAll('.drop-hot').forEach(function (n) { n.classList.remove('drop-hot'); });
    if (!on) { v.classList.remove('on'); return; }
    var t = e ? fileTarget(e) : addTarget();
    if (t.el) t.el.classList.add('drop-hot');
    var title = !ready() ? 'Connect your iPod first' : t.fresh ? 'Drop to make a new playlist' : t.playlist ? 'Add to “' + t.name + '”' : 'Add to your iPod';
    v.textContent = '';
    v.append(h('div', { class: 'card' }, h('div', { html: icon('tray') }), h('h2', { text: title }),
      h('p', { text: ready() ? 'Songs and folders are copied onto the iPod.' : 'This window will notice when it is plugged in.' })));
    v.classList.add('on');
  }

  function bindFileDrops() {
    window.addEventListener('dragenter', function (e) { if (!hasFiles(e)) return; e.preventDefault(); depth++; veil(true, e); });
    window.addEventListener('dragover', function (e) {
      if (!hasFiles(e)) return; e.preventDefault(); e.dataTransfer.dropEffect = 'copy'; veil(true, e);
    });
    window.addEventListener('dragleave', function (e) { if (!hasFiles(e)) return; depth = Math.max(0, depth - 1); if (!depth) veil(false); });
    window.addEventListener('drop', function (e) {
      if (!hasFiles(e)) return;
      e.preventDefault(); depth = 0; veil(false);
      var taken = takeDropped(e.dataTransfer), tgt = fileTarget(e);
      collectDropped(taken).then(function (got) {
        var t = tgt.fresh ? { newPlaylist: got.folder || 'New Playlist' } : tgt;
        return importFiles(got.files, t);
      });
    });
    els.pickFiles.addEventListener('change', function () {
      var files = Array.prototype.slice.call(els.pickFiles.files); els.pickFiles.value = '';
      importFiles(files, addTarget());
    });
    els.pickFolder.addEventListener('change', function () {
      var files = Array.prototype.slice.call(els.pickFolder.files), mode = els.pickFolder.dataset.mode; els.pickFolder.value = '';
      files.sort(function (a, b) { return collator.compare(a.webkitRelativePath || a.name, b.webkitRelativePath || b.name); });
      var folder = files[0] && files[0].webkitRelativePath ? files[0].webkitRelativePath.split('/')[0] : null;
      importFiles(files, mode === 'playlist' ? { newPlaylist: folder || 'New Playlist' } : addTarget());
    });
    document.addEventListener('paste', function (e) {
      var tag = e.target && e.target.tagName;
      if (tag === 'INPUT' || tag === 'TEXTAREA') return;
      var files = Array.prototype.slice.call((e.clipboardData && e.clipboardData.files) || []);
      if (!files.length) return;
      e.preventDefault();
      importFiles(files, addTarget());
    });
  }

  /* ================================================================ keyboard */
  function bindKeys() {
    document.addEventListener('keydown', function (e) {
      var tag = e.target && e.target.tagName, typing = tag === 'INPUT' || tag === 'TEXTAREA' || tag === 'SELECT';
      var mod = e.ctrlKey || e.metaKey;
      if (e.key === 'Escape') {
        if (drag && drag.active) { endDrag(false); return; }
        if (els.menu.classList.contains('on')) { hideMenu(); return; }
        if (!typing && S.sel.size) { S.sel.clear(); refreshSelection(); }
        return;
      }
      if (mod && (e.key === 'f' || e.key === 'F')) { e.preventDefault(); els.searchInput.focus(); els.searchInput.select(); return; }
      if (typing || !ready()) return;
      if (mod && (e.key === 'a' || e.key === 'A')) { e.preventDefault(); S.sel = new Set(S.rows.map(function (r) { return r.key; })); refreshSelection(); return; }
      if (e.key === 'Delete' || e.key === 'Backspace') { if (curPl() && S.sel.size) { e.preventDefault(); removeSelected(); } return; }
      if (e.key === 'ArrowDown' || e.key === 'ArrowUp') {
        if (!S.rows.length) return;
        e.preventDefault();
        var cur = S.anchor >= 0 ? S.anchor : (e.key === 'ArrowDown' ? -1 : S.rows.length);
        var next = Math.max(0, Math.min(S.rows.length - 1, cur + (e.key === 'ArrowDown' ? 1 : -1)));
        if (e.shiftKey && S.anchor >= 0) { S.sel.add(S.rows[next].key); } else S.sel = new Set([S.rows[next].key]);
        S.anchor = next; refreshSelection();
        var top = next * ROW_H, l = els.list;
        if (top < l.scrollTop) l.scrollTop = top; else if (top + ROW_H > l.scrollTop + l.clientHeight) l.scrollTop = top + ROW_H - l.clientHeight;
      }
    });
    document.addEventListener('pointerdown', function (e) { if (!e.target.closest('#menu')) hideMenu(); }, true);
    window.addEventListener('blur', hideMenu);
    window.addEventListener('resize', hideMenu);
  }

  /* ================================================================ status loop */
  function pollStatus() {
    api('GET', 'status').then(function (st) {
      S.lost = 0; els.lost.classList.remove('on');
      var json = JSON.stringify(st);
      var changed = json !== S.statusJson; S.statusJson = json;
      var first = !S.status;
      S.status = st;
      var p = Promise.resolve();
      if (st.state === 'ready') { if (!S.lib || S.lib.stamp !== st.stamp) p = loadLibrary(); else if (changed) { renderDevice(); renderToolbar(); } }
      else if (S.lib || changed || first) { S.lib = null; S.view = 'songs'; S.sel.clear(); renderAll(); }
      if (first && st.state === 'ready') document.querySelector('.device-art') && document.querySelector('.device-art').classList.add('pop');
      return p.then(function () { if (st.busy && !S.importing) attachToJob(); });
    }).catch(function (e) {
      if (e && e.network && ++S.lost >= 3) els.lost.classList.add('on');
    }).then(function () { setTimeout(pollStatus, 2000); });
  }
  function attachToJob() {   // the page was reloaded while songs were being copied
    S.importing = true; renderToolbar();
    watchJob('your iPod', function () { api('POST', 'job/cancel'); }).then(function (job) {
      sheet(null); S.importing = false; return finishImport(job, {}, 0, []);
    }).catch(function () { sheet(null); S.importing = false; renderToolbar(); });
  }

  /* ================================================================ boot */
  function boot() {
    els.device = $('#device'); els.nav = $('#nav'); els.veil = $('#veil'); els.sheet = $('#sheet');
    els.toasts = $('#toasts'); els.menu = $('#menu'); els.dialog = $('#dialog'); els.lost = $('#lost');
    els.pickFiles = $('#pick-files'); els.pickFolder = $('#pick-folder');
    ROW_H = parseFloat(getComputedStyle(document.documentElement).getPropertyValue('--row-h')) || 36;

    buildToolbar();
    els.colhead = h('div', { class: 'colhead' });
    els.rows = h('div', { id: 'rows' });
    els.list = h('div', { id: 'list', tabindex: '-1' }, els.rows);
    els.list.addEventListener('pointerdown', onRowDown);
    els.list.addEventListener('contextmenu', function (e) {
      var row = e.target.closest('.row'); if (!row) return;
      e.preventDefault();
      if (!S.sel.has(row.dataset.key)) { S.sel = new Set([row.dataset.key]); S.anchor = +row.dataset.i; refreshSelection(); }
      rowMenu(e.clientX, e.clientY);
    });
    els.nav.addEventListener('pointerdown', onNavDown);
    window.addEventListener('pointermove', onMove);
    window.addEventListener('pointerup', function () { endDrag(true); });
    window.addEventListener('pointercancel', function () { endDrag(false); });
    var wrap = h('div', { id: 'listwrap' }, els.colhead, els.list);
    $('#main').append(els.toolbar, wrap);

    bindFileDrops(); bindKeys();
    document.addEventListener('contextmenu', function (e) {          // this is an app: no "Back / Reload / Inspect" menu
      if (!e.target.closest || !e.target.closest('input, textarea')) e.preventDefault();
    });
    window.__ipodNotice = function (message) { toast(message); };    // used by the app window shell
    renderAll();
    pollStatus();
    var ping = function () { api('POST', 'ping').catch(function () { }); };
    ping(); setInterval(ping, 5000);
    window.addEventListener('pagehide', function () { if (navigator.sendBeacon) navigator.sendBeacon('/api/bye?t=' + encodeURIComponent(TOKEN)); });
  }

  // test hook (read-only access to state for the automated UI tests)
  window.__ipod = { state: S };
  boot();
})();
