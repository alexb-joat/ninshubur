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
  async function call(path, init) {
    try {
      const r = await fetch(path, { cache: 'no-store', credentials: 'same-origin', ...init, headers: { 'X-Ninshubur-Token': P.TOKEN, ...(init && init.headers) } });
      let body = {};
      try { body = await r.json(); } catch (e) { body = {}; }
      return { ok: r.ok, status: r.status, body };
    } catch (e) {
      return { ok: false, status: 0, body: { error: 'Ninshubur\'s server did not answer. Is `ninshubur serve` still running? Nothing was written.' } };
    }
  }
  const get = (path) => call(path, { method: 'GET' });
  const post = (path, payload) => call(path, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(payload) });

  /* ---- preview, then the one button that says what it does ----
     o: title, path, payload, confirmText (string, or a function of the preview's answer), danger, confirm(previewBody) -> extra
     fields for the confirming POST, extra(previewBody) -> nodes shown under the lines, closeOnDone, done(res). */
  let owner = 0;
  function ask(o) {
    const dlg = $('dlg'), title = $('dlg-h'), body = $('dlg-body'), acts = $('dlg-acts');
    const me = ++owner;
    const mine = () => me === owner && dlg.open;
    const lines = h('div');
    const close = () => { if (dlg.open) dlg.close(); };
    const cancel = h('button', { class: 'btn', type: 'button' }, 'Cancel');
    cancel.addEventListener('click', close);
    const go = h('button', { class: 'btn ' + (o.danger ? 'kill' : 'pri'), type: 'button', disabled: true }, typeof o.confirmText === 'string' ? o.confirmText : '…');
    let preview = null, busy = false;
    const draw = (res, extra) => {
      const b = res.body || {};
      title.textContent = b.title || o.title;
      put(lines, b.error ? h('p', null, st('stop', 'Not done'), ' ', b.error) : null, (b.lines || []).map((l) => h('p', null, l)), extra || null);
    };
    go.addEventListener('click', async () => {
      if (busy || !preview) return;
      busy = true;
      go.disabled = true;
      const res = await post(o.path, { ...o.payload, ...(o.confirm ? o.confirm(preview.body) : {}), confirm: true });
      busy = false;
      if (me !== owner) return;
      if (res.ok && o.closeOnDone) { close(); if (o.done) o.done(res); return; }
      draw(res);
      const shut = h('button', { class: 'btn pri', type: 'button' }, 'Close');
      shut.addEventListener('click', close);
      put(acts, shut);
      shut.focus();
      if (o.done) o.done(res);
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

  window.NinshuburPanels = { s, get, post, ask, current, pct, interval, bar, seg, profileSelect, stack };
  nav();
  show();
  window.addEventListener('hashchange', show);
})();
