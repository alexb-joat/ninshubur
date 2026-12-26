// SPDX-License-Identifier: Apache-2.0
// SPDX-FileCopyrightText: 2026 Alex Bubnov
/* What the Prompts and Results pages share: the page switch, GET and POST with the page's token, and the preview → confirm dialog.
   Pages are the <main> children that carry data-page; the address's #name picks one, anything else shows the overview, so the
   overview's own anchors (#s1, #s5, ...) keep working. Text from the server goes in as text nodes, never as markup. */
'use strict';
(() => {
  const P = window.NinshuburPage;
  if (!P) return;
  const { h, put, st } = P;
  const $ = (id) => document.getElementById(id);
  const NS = 'http://www.w3.org/2000/svg';

  /* SVG with the same rule as h(): attributes and text nodes only. */
  function s(tag, props, ...kids) {
    const el = document.createElementNS(NS, tag);
    for (const [k, v] of Object.entries(props || {})) {
      if (v === null || v === undefined || v === false || k === 'style' || k.startsWith('on')) continue;
      el.setAttribute(k, String(v));
    }
    for (const kid of kids.flat(Infinity)) if (kid !== null && kid !== undefined && kid !== false) el.append(kid instanceof Node ? kid : document.createTextNode(String(kid)));
    return el;
  }

  /* ---- the page switch ---- */
  const pages = () => [...document.querySelectorAll('#main > [data-page]')];
  // the address's #part, decoded; a malformed one (such as #%) would throw, so it reads as the overview
  const hashId = () => { try { return decodeURIComponent(location.hash.slice(1)); } catch (e) { return 'overview'; } };
  const current = () => { const id = hashId(); return pages().some((p) => p.dataset.page === id) ? id : 'overview'; };
  let shown = null;
  function nav() {
    const el = $('pages');
    if (!el) return;
    const list = [['overview', 'Overview'], ...pages().map((p) => [p.dataset.page, p.dataset.label || p.dataset.page])];
    put(el, list.map(([id, label]) => h('a', { href: '#' + id, 'data-to': id }, label)));
  }
  function show() {
    const page = current();
    document.documentElement.dataset.page = page;
    for (const a of document.querySelectorAll('#pages a')) {
      if (a.dataset.to === page) a.setAttribute('aria-current', 'page'); else a.removeAttribute('aria-current');
    }
    for (const p of pages()) p.hidden = p.dataset.page !== page;
    if (page !== shown) {
      const first = shown === null;
      shown = page;
      if (!first && page !== 'overview') window.scrollTo(0, 0);
      const target = page === 'overview' && location.hash.length > 1 ? document.getElementById(hashId()) : null;
      if (!first && target) target.scrollIntoView();  // the browser tried while the overview was hidden
      document.dispatchEvent(new CustomEvent('ninshubur:page', { detail: page }));
    }
  }

  /* ---- talking to the server ---- */
  async function call(path, init, payload) {
    try {
      const r = await fetch(path, { cache: 'no-store', credentials: 'same-origin', ...init, headers: { 'X-Ninshubur-Token': P.TOKEN, ...(init && init.headers) } });
      let body = {};
      try { body = await r.json(); } catch (e) { if (r.ok) throw e; body = {}; }
      return { ok: r.ok, status: r.status, body };
    } catch (e) {
      return P.noAnswer(payload, 'Ninshubur\'s server did not answer. Is `ninshubur serve` still running? Nothing was written.');
    }
  }
  const get = (path) => call(path, { method: 'GET' });
  const post = (path, payload) => call(path, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(payload) }, payload);

  /* ---- preview, then the one button that says what it does ----
     o: title, path, payload, confirmText (string, or a function of the preview's answer), danger, confirm(previewBody) -> extra
     fields for the confirming POST, extra(previewBody) -> nodes shown under the lines, closeOnDone, done(res), refused(res) when
     the preview itself is refused (done and reread run also when the
     dialog was closed meanwhile, so they name what they were asked for), reread() when no answer came to the confirming POST: show what the server holds now; back(): see claim in app.js. */
  function ask(o) {
    const dlg = $('dlg'), title = $('dlg-h'), body = $('dlg-body'), acts = $('dlg-acts');
    const mine = P.claim(o.back);
    const lines = h('div');
    const close = () => { if (dlg.open) dlg.close(); };
    const cancel = h('button', { class: 'btn', type: 'button' }, o.cancelText || 'Cancel');
    cancel.addEventListener('click', close);
    const go = h('button', { class: 'btn ' + (o.danger ? 'kill' : 'pri'), type: 'button', disabled: true }, typeof o.confirmText === 'string' ? o.confirmText : '…');
    let preview = null, busy = false;
    const draw = (res, extra) => {
      const b = res.body || {};
      title.textContent = b.title || o.title;
      put(lines, b.error ? h('p', null, P.verdict(b), ' ', b.error) : null,
        o.lines && !b.error && b.written === false ? o.lines(b) : (b.lines || []).map((l) => h('p', null, l)), extra || null);
    };
    go.addEventListener('click', async () => {
      if (busy || !preview) return;
      busy = true;
      go.disabled = true;
      const res = await post(o.path, { ...o.payload, ...(o.confirm ? o.confirm(preview.body) : {}), confirm: true });
      busy = false;
      if (mine() && res.ok && o.closeOnDone) close();
      else if (mine()) {
        draw(res);
        const shut = h('button', { class: 'btn pri', type: 'button' }, 'Close');
        shut.addEventListener('click', close);
        put(acts, shut);
        shut.focus();
      }
      if (res.body.unknown) { P.load(); if (o.reread) o.reread(); } else if (o.done) o.done(res);
    });
    title.textContent = o.title;
    put(lines, h('p', { class: 'dim' }, 'Reading what would change…'));
    put(body, lines);
    put(acts, cancel, go);
    if (!dlg.open) dlg.showModal();
    post(o.path, { ...o.payload, confirm: false }).then((res) => {
      if (!mine()) return;
      preview = res;
      draw(res, res.ok && o.extra ? o.extra(res.body) : null);
      if (!res.ok && o.refused) o.refused(res);
      if (typeof o.confirmText === 'function') go.textContent = o.confirmText(res.body);
      go.disabled = !(res.ok && res.body && res.body.written === false && !res.body.nothing);
      if (!go.disabled) go.focus();
    });
  }

  /* ---- small drawing helpers both pages use ---- */
  const pct = (x) => (x === null || x === undefined ? '—' : Math.round(x * 100) + '%');
  const interval = (v) => (v && v.low !== null && v.low !== undefined ? '[' + Math.round(v.low * 100) + '–' + Math.round(v.high * 100) + ']' : '');
  /* A 95% interval drawn as a band with a mark at the share; the numbers stay beside it as text. */
  function bar(v) {
    if (!v || v.value === null || v.value === undefined || v.low === null) return null;
    const W = 80, x = (f) => (1 + f * (W - 2)).toFixed(1);
    return s('svg', { class: 'rs-iv', width: W, height: 10, viewBox: '0 0 ' + W + ' 10', 'aria-hidden': 'true', focusable: 'false' },
      s('rect', { class: 'track', x: 0.5, y: 2.5, width: W - 1, height: 5, rx: 2.5 }),
      s('rect', { class: 'span', x: x(v.low), y: 2.5, width: Math.max(1, x(v.high) - x(v.low)), height: 5, rx: 2.5 }),
      s('rect', { class: 'mark', x: (x(v.value) - 1).toFixed(1), y: 0, width: 2, height: 10 }));
  }
  /* A segmented control: buttons with aria-pressed; onPick(value). */
  function seg(label, options, value, onPick) {
    const g = h('span', { class: 'seg', role: 'group', 'aria-label': label });
    for (const [v, text] of options) {
      const b = h('button', { type: 'button', 'aria-pressed': v === value ? 'true' : 'false' }, text);
      b.addEventListener('click', () => {  // mark the pick here too: a caller may redraw only what the pick changes
        for (const o of g.children) o.setAttribute('aria-pressed', o === b ? 'true' : 'false');
        onPick(v);
      });
      g.append(b);
    }
    return g;
  }
  /* The profile picker is a segmented control too: a <select> would log a CSP refusal in WebKit (its built-in shadow styles). */
  function profileSelect(names, value, onPick) {
    return h('span', { class: 'pick' }, h('span', { class: 'dim small' }, 'Profile '), seg('Profile', names.map((n) => [n, n]), value, onPick));
  }

  /* A stacked table (phone width) lays a cell out as label | content; a cell with several parts gets them in one wrapper so
     they stay together beside the label instead of squeezing into thin columns. The wrapper is display:contents on wide screens. */
  function stack(table) {
    for (const td of table.querySelectorAll('tbody td:not([colspan])')) {
      if (td.childNodes.length < 2) continue;
      const cv = h('div', { class: 'cv' });
      cv.append(...td.childNodes);
      td.append(cv);
    }
    return table;
  }

  /* ---- an order's records: one column per field, then source, stage · grade and when found (the table `ninshubur order results`
     prints). `types` says which fields are numbers or money (right-aligned; an amount has its currency in the cell). Values are crawled text: text nodes only. ---- */
  const cellText = (v) => (v === null || v === undefined ? null : Array.isArray(v) ? v.join(' | ') : typeof v === 'boolean' ? (v ? 'true' : 'false') : String(v));
  function orderTable(table, types) {
    const cols = table.columns || [], numeric = (c) => ['int', 'float', 'money'].includes((types || {})[c]), dated = (c) => ['date', 'datetime'].includes((types || {})[c]);
    const marked = !!table.left_out_by_keep;   // an order with conditions: why a row that stays could not be judged
    const head = h('tr', null, cols.map((c) => h('th', { class: numeric(c) ? 'n' : '' }, c)),
      h('th', null, 'source'), h('th', null, 'stage · grade'), h('th', null, 'found'), marked ? h('th', null, 'unclear') : null);
    const body = (table.rows || []).map((r) => h('tr', null,
      cols.map((c) => { const t = cellText(r.fields[c]); return h('td', { class: numeric(c) ? 'n' : dated(c) ? 'nw' : '', 'data-label': c }, t === null ? h('span', { class: 'dim', title: 'not on the page' }, '—') : t); }),
      h('td', { 'data-label': 'source', class: 'mono' }, r.source || '—'),
      h('td', { 'data-label': 'stage · grade' }, (r.stage || '—') + ' · ', h('span', { class: 'grade' + (/^F/.test(r.grade) ? ' f' : '') }, r.grade || '—')),
      h('td', { 'data-label': 'found' }, r.found_at || '—'), marked ? h('td', { 'data-label': 'unclear' }, r.unclear || '') : null));
    return h('div', { class: 'tscroll' }, stack(h('table', { class: 't stack or-rec' }, h('thead', null, head), h('tbody', null, body))));
  }
  /* what the detectors keep out of an order's table: flagged records by site, and sites stopped for what a page sent */
  function detectorNotes(table) {
    const by = Object.entries(table.left_out_sites || {}).map(([site, n]) => site + ': ' + n).join(', ');
    const lines = [table.left_out ? table.left_out + ' records are left out because a detector flagged them' + (by ? ' or the page they were read on (' + by + ')' : '') + '.' : null,
      ...(table.stopped_sites || []).map((x) => x.line + '.')].filter(Boolean);
    return lines.length ? h('div', null, lines.map((x) => h('p', { class: 'dim small' }, x))) : null;
  }

  /* The rows an order's words and its conditions keep out of its table: how many, by which of them, and the rows themselves behind a button. */
  const LEFT_OUT = [['left_out_by_words', (x) => x.field + ': ' + x.word], ['left_out_by_keep', (x) => x.field + ' ' + x.rule]];
  function leftOutRows(table, types) {
    const said = LEFT_OUT.filter(([key]) => table[key]).map(([key, named]) => leftOutBox(table, table[key], named, types));
    return said.length ? said : null;
  }
  function leftOutBox(table, l, named, types) {
    const by = 'left out by', rows = l.rows.map((r) => ({ ...r, fields: { [by]: r.by.map(named).join(', '), ...r.fields } }));
    const box = h('div', { hidden: true }, rows.length ? orderTable({ columns: [by, ...table.columns], rows }, types) : null,
      l.total > rows.length ? h('p', { class: 'dim small' }, 'The first ' + rows.length + ' of ' + l.total + ' are shown.') : null);
    const btn = h('button', { class: 'btn sm', type: 'button', 'aria-expanded': 'false' }, 'Show them');
    btn.addEventListener('click', () => { box.hidden = !box.hidden; btn.textContent = box.hidden ? 'Show them' : 'Hide them'; btn.setAttribute('aria-expanded', String(!box.hidden)); });
    return h('div', null, h('p', { class: 'dim small' }, l.line + '. ', rows.length ? btn : null), box);
  }
  /* Why a table with stored rows is empty, or null when nothing was left out. */
  function allLeftOut(table) {
    const did = [['left_out_by_words', 'words'], ['left_out_by_keep', 'conditions']].filter(([key]) => table[key] && table[key].total).map(([, what]) => what);
    return did.length ? "Every record is left out by the order's " + did.join(' and ') + '.' : null;
  }
  /* An order's records as CSV or JSON, the very text `ninshubur order results` prints (the CSV through the export's formula guard),
     shown in a sheet as read-only text with a Copy button. The page makes no link and no download from it: no script here sets a URL. */
  async function showOrderFile(id, format) {
    const dlg = $('dlg'), mine = P.claim();
    $('dlg-h').textContent = id + ' · ' + format.toUpperCase();
    put($('dlg-body'), h('p', { class: 'dim' }, 'Reading the records…'));
    const shut = h('button', { class: 'btn', type: 'button' }, 'Close');
    shut.addEventListener('click', () => dlg.close());
    put($('dlg-acts'), shut);
    if (!dlg.open) dlg.showModal();
    const res = await get('/api/order/results?id=' + encodeURIComponent(id) + '&format=' + format);
    if (!mine()) return res;
    if (!res.ok) { put($('dlg-body'), h('p', null, st('stop', 'Not read'), ' ', res.body.error || 'The records could not be read.')); return res; }
    const box = h('textarea', { class: 'inp mono or-file', readonly: true, rows: 12, 'aria-label': id + ' as ' + format.toUpperCase() });
    box.value = res.body.text;
    box.addEventListener('focus', () => box.select());
    const copy = h('button', { class: 'btn pri', type: 'button' }, 'Copy');
    copy.addEventListener('click', async () => {
      try { await navigator.clipboard.writeText(res.body.text); copy.textContent = 'Copied'; } catch (e) { box.focus(); box.select(); copy.textContent = 'Press Ctrl+C'; }
    });
    put($('dlg-body'), h('p', { class: 'dim' }, 'The same text as `ninshubur order results` ' + (format === 'csv' ? '--csv' : '--json') + '. Copy it, or save it with the command.'), box);
    put($('dlg-acts'), shut, copy);
    return res;
  }

  /* A menu button: shows the chosen value, opens a list, closes on a second press, Esc, a pick or a press elsewhere (never on the
     press that opens it). Arrow keys move; the page uses it where a <select> would log a CSP refusal in WebKit. */
  let openMenu = null;
  function menu(label, options, value, onPick) {
    const btn = h('button', { class: 'btn sm or-menu', type: 'button', 'aria-haspopup': 'listbox', 'aria-expanded': 'false', 'aria-label': label + ': ' + value }, value, ' ▾');
    const wrap = h('span', { class: 'or-menuwrap' }, btn);
    let list = null;
    const close = (back) => {
      if (!list) return;
      list.remove(); list = null; btn.setAttribute('aria-expanded', 'false'); openMenu = null;
      document.removeEventListener('pointerdown', outside, true);
      if (back) btn.focus();
    };
    const outside = (e) => { if (!wrap.contains(e.target)) close(false); };
    const open = () => {
      if (openMenu && openMenu !== close) openMenu(false);
      list = h('div', { class: 'or-pop', role: 'listbox', 'aria-label': label });
      for (const o of options) {
        const b = h('button', { type: 'button', role: 'option', 'aria-selected': o === value ? 'true' : 'false' }, o);
        b.addEventListener('click', () => { close(true); if (o !== value) onPick(o); });
        list.append(b);
      }
      list.addEventListener('keydown', (e) => {
        const items = [...list.children], i = items.indexOf(document.activeElement);
        if (e.key === 'ArrowDown') { items[Math.min(i + 1, items.length - 1)].focus(); e.preventDefault(); }
        else if (e.key === 'ArrowUp') { items[Math.max(i - 1, 0)].focus(); e.preventDefault(); }
        else if (e.key === 'Escape') { close(true); e.preventDefault(); e.stopPropagation(); }
        else if (e.key === 'Tab') close(false);
      });
      wrap.append(list);
      btn.setAttribute('aria-expanded', 'true');
      openMenu = close;
      document.addEventListener('pointerdown', outside, true);
      (list.querySelector('[aria-selected=true]') || list.firstChild).focus();
    };
    btn.addEventListener('click', () => (list ? close(true) : open()));
    return wrap;
  }

  window.NinshuburPanels = { s, get, post, ask, current, pct, interval, bar, seg, profileSelect, stack, orderTable, leftOutRows, detectorNotes, allLeftOut, showOrderFile, menu };
  nav();
  show();
  window.addEventListener('hashchange', show);
})();
