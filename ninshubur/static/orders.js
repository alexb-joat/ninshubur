// SPDX-License-Identifier: Apache-2.0
// SPDX-FileCopyrightText: 2026 Alex Bubnov
/* The Orders page (docs/design/orders/SPEC.md sections 2 and 4, screens A to D): the list, one form with its live preview and Try on a
   page, the apply sheet with an Undo toast, and the running order's trace, losses and records. Every write is preview → confirm
   → write through the page's own routes, with a backup, an audit line and undo. Text from the server (an order's words, a crawled
   value, a host) goes in as text nodes, never as markup, and no link is made from a crawled value. */
'use strict';
(() => {
  const P = window.NinshuburPage, X = window.NinshuburPanels;
  const root = document.getElementById('pg-orders');
  if (!P || !X || !root) return;
  const { h, put, st } = P;
  const $ = (id) => document.getElementById(id);
  const plural = (n, one, many) => n.toLocaleString('en') + ' ' + (n === 1 ? one : many);
  const n0 = (n) => (typeof n === 'number' ? n.toLocaleString('en') : '—');
  const pc = (x) => Math.round(x * 100) + '%';
  const split = (t) => String(t).split(',').map((x) => x.trim()).filter(Boolean);
  const lines = (t) => String(t).split('\n').map((x) => x.trim()).filter(Boolean);
  const num = (t) => (/^\d+(\.\d+)?$/.test(String(t).trim()) ? Number(t) : String(t).trim());
  const slug = (t) => { const s = String(t).toLowerCase().replace(/[^a-z0-9]+/g, '-').replace(/^[^a-z]+/, '').replace(/-+$/, '').slice(0, 40).replace(/-+$/, ''); return s; };
  const day = (s) => String(s || '').slice(0, 16).replace('T', ' ');

  const REC_SHOWN = 25;
  const S = {
    recAll: false,
    loaded: false, loading: false, error: '', list: null, readAt: 0,
    view: 'list', id: '', detail: null, detailError: '', loadingOne: false,
    form: null, isNew: false, hash: '', savedBody: '', idTouched: false, open: { what: true, where: true, how: false, much: false },
    preview: null, previewing: false, previewSeq: 0,
    tries: [], tryUrl: '', trying: false, lastTry: null, tryError: '', pathType: '',
    toast: null,
  };
  const els = {};

  /* ---- loading ---- */
  async function loadList() {
    S.loading = true;
    const res = await X.get('/api/orders');
    S.loading = false;
    S.loaded = true;
    if (!res.ok) { S.error = res.body.error || 'The orders could not be read.'; } else { S.error = ''; S.list = res.body; S.readAt = res.body.generated_at; }
    draw();
    focusUndo();
  }
  async function loadOne(id) {
    S.loadingOne = true;
    S.detailError = '';
    drawOrder();
    const res = await X.get('/api/order?id=' + encodeURIComponent(id));
    S.loadingOne = false;
    if (id !== S.id) return;
    if (!res.ok) { S.detail = null; S.detailError = res.body.error || 'The order could not be read.'; } else S.detail = res.body;
    drawOrder();
    focusUndo();
  }
  /* After a step the page is drawn again and the button that was pressed is gone: the focus goes to Undo, unless it is in use elsewhere. */
  let stepDone = false;
  function focusUndo() {
    if (!stepDone) return;
    stepDone = false;
    const undo = P.focusLost() && [...root.querySelectorAll('button')].find((b) => /^Undo last change/.test(b.textContent));
    if (undo) undo.focus();
  }
  function go(view, id) {
    S.view = view;
    S.id = id || '';
    if (view === 'list') { S.detail = null; loadList(); }
    if (view === 'order') { S.detail = null; loadOne(id); }
    draw();
    window.scrollTo(0, 0);
  }

  /* ---- small pieces ---- */
  const stateMark = (s) => h('span', { class: 'os os-' + s }, h('i', { 'aria-hidden': 'true' }), s);
  const barOf = (frac, label) => {
    const W = 56, f = Math.max(0, Math.min(1, frac || 0));
    return X.s('svg', { class: 'or-bar', width: W, height: 8, viewBox: '0 0 ' + W + ' 8', role: 'img', 'aria-label': label, focusable: 'false' },
      X.s('rect', { class: 'track', x: 0.5, y: 0.5, width: W - 1, height: 7, rx: 3.5 }),
      f > 0 ? X.s('rect', { class: 'fill', x: 0.5, y: 0.5, width: Math.max(4, (W - 1) * f), height: 7, rx: 3.5 }) : null);
  };
  const kbd = (k) => h('kbd', null, k);
  function diffBox(text) {
    const out = [];
    for (const line of String(text || '').split('\n')) {
      if (line.startsWith('---') || line.startsWith('+++') || line.startsWith('\\') || line === '') continue;
      if (line.startsWith('@@')) out.push(h('div', { class: 'hunk' }, line));
      else if (line[0] === '+') out.push(h('div', { class: 'add' }, line.slice(1)));
      else if (line[0] === '-') out.push(h('div', { class: 'del' }, line.slice(1)));
      else out.push(h('div', { class: 'ctx' }, line.slice(1)));
    }
    return h('div', { class: 'pp-diff', role: 'region', 'aria-label': 'What changes in the order file', tabindex: 0 }, out);
  }
  const nextAt = (run) => (run ? P.hhmm(run.at) : null);

  /* ---- the Undo toast: 30 seconds, then the change stays in the audit log ---- */
  let toastTimer = null;
  function toast(text, change) {
    const el = $('or-toast');
    if (!el) return;
    clearTimeout(toastTimer);
    stepDone = true;
    const undo = h('button', { class: 'or-tu', type: 'button' }, 'Undo');
    undo.addEventListener('click', () => { hideToast(); undoFlow(change); });
    put(el, h('span', null, text), change ? [' ', undo, h('span', { class: 'dim' }, ' 30 s, then in the audit log')] : null);
    el.hidden = false;
    toastTimer = setTimeout(hideToast, 30000);
  }
  function hideToast() { const el = $('or-toast'); if (el) el.hidden = true; clearTimeout(toastTimer); }

  /* ---- writes: pause, resume, undo; each is preview → confirm ---- */
  function afterWrite(res, message) {
    if (!res.ok || !res.body.written) return;
    toast(message || res.body.title, res.body.change);
    if (S.view === 'order') loadOne(S.id); else loadList();
  }
  /* No answer came: show the order or the list as the server holds it now. An edit form stays as it is. */
  function reread() { if (S.view === 'order') loadOne(S.id); else if (S.view !== 'edit') loadList(); }
  function moveFlow(id, verb) {
    X.ask({
      title: (verb === 'pause' ? 'Pause' : 'Resume') + ' this order?', path: '/api/order/' + verb, payload: { id },
      confirm: (b) => ({ expect: b.before }), confirmText: verb === 'pause' ? 'Pause the order' : 'Resume the order',
      extra: (b) => (b.diff ? diffBox(b.diff) : null), closeOnDone: true, reread, done: (res) => afterWrite(res),
    });
  }
  function undoFlow(change) {
    const now = () => (S.view === 'edit' ? JSON.stringify([S.id, toBody(S.form)]) : ''), form = now(), typed = !!form && dirty(); // a form opened or typed in after the press stays
    X.ask({
      title: 'Undo the last order change?', path: '/api/order/undo', payload: change ? { change } : {},
      confirm: (b) => ({ change: b.change }), confirmText: (b) => (b.change ? 'Undo change #' + b.change : 'Undo'),
      extra: (b) => [typed ? h('p', null, st('warn', 'Your edit on this page'), ' is dropped: the undo closes the form.') : null, b.diff ? diffBox(b.diff) : null],
      closeOnDone: true, reread, done: (res) => { if (res.ok && res.body.written) { if (form && now() === form) go('list'); else { unwrote(res.body); afterWrite(res); } } },
    });
  }
  function applyFlow(payload, after) {
    const note = h('input', { class: 'inp', type: 'text', maxlength: 150, 'aria-label': 'Note, optional', placeholder: 'for the audit line, for example: first order, test of the map' });
    const body = { ...payload };
    Object.defineProperty(body, 'note', { enumerable: true, get: () => note.value });
    X.ask({
      title: 'Apply this order?', path: '/api/order/apply', payload: body, cancelText: 'Back',
      confirm: (b) => ({ expect: b.before }), confirmText: 'Apply', closeOnDone: true, reread,
      lines: (b) => [h('p', { class: 'dim' }, b.counts && !b.counts.files ? 'This is what changes. The order runs already.' : 'This is what changes. Undo puts the file back.'), h('ol', { class: 'or-writes' }, (b.writes || b.lines || []).map((l) => h('li', null, l)))],
      extra: (b) => h('div', null,
        h('dl', { class: 'kv wide or-kv' },
          h('dt', null, 'First run'), h('dd', null, b.first_run ? 'due about ' + b.first_run + ' (the explorer\'s next timer run)' : 'at the explorer\'s next timer run'),
          h('dt', null, 'Forecast'), h('dd', null, (b.forecast_lines || []).filter((l) => !l.startsWith(' ')).join(' · '))),
        b.counts && !b.counts.files ? null : h('label', { class: 'f' }, 'Note · optional', note),
        h('p', { class: 'dim small' }, h('kbd', null, 'Esc'), ' goes back and keeps the draft')),
      done: (res) => {
        if (!res.ok || !res.body.written) return;
        const q = res.body.queued;   // with no change of the file (Apply again) there is no Undo, so the toast says what was queued
        toast((res.body.change || !q ? 'Applied' : q.urls ? 'Applied again · ' + q.urls + (q.urls === 1 ? ' URL' : ' URLs') + ' queued' : 'Applied again · no new URL to queue') + (res.body.first_run ? ' · first run ' + res.body.first_run : ''), res.body.change);
        if (res.body.warning) toast(res.body.warning, res.body.change);
        if (after) after(res.body);
      },
    });
  }
  /* The form was written. Words typed since the press stay, as an edit of what the file holds now, and so does a form opened since. */
  function wrote(form, sent, res) {
    if (S.view === 'edit' && S.form !== form) return;
    S.isNew = false; S.id = res.id;
    if (S.view !== 'edit' || JSON.stringify(toBody(form)) === JSON.stringify(sent)) { go('order', res.id); return; }
    S.hash = res.hash; S.savedBody = JSON.stringify(sent);
    drawEdit(); schedulePreview(0);
  }
  /* The form's order was undone while words were typed: they are an edit of what the undo put back. Only if the form stood on exactly
     the file that was undone; after any other change its Save must still be refused. */
  function unwrote(b) {
    if (S.view !== 'edit' || S.isNew || S.id !== b.id || !b.before || S.hash !== b.before) return;
    S.hash = b.hash; S.isNew = !b.hash; // no hash: the undo took the file away, so this is a new order again
    S.savedBody = S.detail && S.detail.hash === b.hash ? JSON.stringify(toBody(formFrom(S.detail.order))) : '';
    drawEdit(); schedulePreview(0);
  }
  function saveFlow() {
    const form = S.form, body = toBody(form);
    X.ask({
      title: S.isNew ? 'Save this draft?' : 'Save these changes?', path: '/api/order/save', payload: { order: body, new: S.isNew, expect: S.hash },
      confirm: (b) => ({ expect: b.before }), confirmText: 'Save', cancelText: 'Back', extra: (b) => (b.diff ? diffBox(b.diff) : null), closeOnDone: true, reread,
      done: (res) => { if (res.ok && res.body.written) { toast('Saved ' + (body.title || body.id), res.body.change); wrote(form, body, res.body); } },
    });
  }

  /* ---- the keys ---- */
  function help() {
    const dlg = $('dlg');
    $('dlg-h').textContent = 'Keys on the Orders page';
    const rows = [['n', 'new order (on the list)'], ['↑ ↓', 'move between orders (on the list)'], ['Enter', 'open the order that has focus'],
      ['p', 'pause or resume the order that has focus; it asks first'], ['?', 'this list'], ['Esc', 'closes a sheet and keeps your draft']];
    put($('dlg-body'), h('table', { class: 't or-keys' }, h('tbody', null, rows.map(([k, t]) => h('tr', null, h('td', null, kbd(k)), h('td', { class: 'w' }, t))))));
    const shut = h('button', { class: 'btn pri', type: 'button' }, 'Close');
    shut.addEventListener('click', () => dlg.close());
    put($('dlg-acts'), shut);
    if (!dlg.open) dlg.showModal();
    shut.focus();
  }
  document.addEventListener('keydown', (e) => {
    if (X.current() !== 'orders' || e.ctrlKey || e.metaKey || e.altKey || $('dlg').open) return;
    const t = e.target;
    if (t && (t.tagName === 'INPUT' || t.tagName === 'TEXTAREA' || t.isContentEditable)) return;
    if (e.key === '?') { e.preventDefault(); help(); return; }
    if (S.view === 'list') {
      const row = t && t.closest ? t.closest('tr[data-order]') : null;
      if (e.key === 'n') { e.preventDefault(); startNew(null); }
      else if (row && e.key === 'Enter' && t === row) { e.preventDefault(); go('order', row.dataset.order); }
      else if (row && e.key === 'p') { e.preventDefault(); const s = row.dataset.state; if (s === 'running') moveFlow(row.dataset.order, 'pause'); else if (s === 'paused' || s === 'done') moveFlow(row.dataset.order, 'resume'); }
      else if (row && (e.key === 'ArrowDown' || e.key === 'ArrowUp')) {
        const rows = [...root.querySelectorAll('tr[data-order]')], i = rows.indexOf(row), next = rows[i + (e.key === 'ArrowDown' ? 1 : -1)];
        if (next) { e.preventDefault(); next.focus(); }
      }
    } else if (S.view === 'order' && e.key === 'p' && S.detail) {
      const s = S.detail.order.state;
      if (s === 'running') { e.preventDefault(); moveFlow(S.id, 'pause'); } else if (s === 'paused' || s === 'done') { e.preventDefault(); moveFlow(S.id, 'resume'); }
    }
  });

  /* ---- drawing: the shell ---- */
  function draw() {
    if (!S.loaded && S.view === 'list') { put(root, h('p', { class: 'empty sec' }, 'Reading the orders…')); return; }
    if (S.view === 'list') drawList(); else if (S.view === 'edit') drawEdit(); else drawOrder();
  }

  /* ---- A: the list ---- */
  function startNew(example) {
    if (!S.list) return;
    S.isNew = true; S.hash = ''; S.id = ''; S.idTouched = !!example;
    S.form = formFrom(example || null);
    S.savedBody = '';
    S.open = { what: true, where: true, how: !!example, much: !!example };
    S.preview = null; S.tries = []; S.lastTry = null; S.tryError = ''; S.tryUrl = '';
    S.view = 'edit';
    draw();
    schedulePreview(0);
    window.scrollTo(0, 0);
  }
  function startEdit(detail) {
    S.isNew = false; S.hash = detail.hash; S.id = detail.order.id; S.idTouched = true;
    S.form = formFrom(detail.order);
    S.savedBody = JSON.stringify(toBody(S.form));
    S.open = { what: true, where: true, how: false, much: false };
    S.preview = null; S.tries = []; S.lastTry = null; S.tryError = ''; S.tryUrl = '';
    S.view = 'edit';
    draw();
    schedulePreview(0);
    window.scrollTo(0, 0);
  }

  const MIN = (l) => (l && l.min_pages) || 20;
  function yieldCell(r, l) {
    const y = r.records_per_100_pages;
    if (!y) return h('span', { class: 'dim' }, 'no history · ' + r.history_pages + ' of ' + MIN(l) + ' pages');
    return h('span', { class: 'nw' }, h('b', null, y.value.toFixed(0)), h('span', { class: 'dim small' }, ' [' + y.lo.toFixed(0) + '–' + y.hi.toFixed(0) + '] · n ' + n0(r.history_pages)));
  }
  const lossWords = (t) => (t.cause === 'no_structured_data' ? 'most pages carry no structured data' : 'most pages: ' + t.cause.replace(/_/g, ' '));
  function actionCell(r) {
    if (r.state === 'running' || r.state === 'paused' || r.state === 'done') {
      const verb = r.state === 'running' ? 'pause' : 'resume';
      const b = h('button', { class: 'btn sm', type: 'button', 'aria-label': (verb === 'pause' ? 'Pause ' : 'Resume ') + r.title }, verb === 'pause' ? 'Pause' : 'Resume', kbd('p'));
      b.addEventListener('click', (e) => { e.stopPropagation(); moveFlow(r.id, verb); });
      return b;
    }
    if (r.state === 'draft') {
      const b = h('button', { class: 'btn sm', type: 'button', 'aria-label': 'Preview ' + r.title }, 'Preview');
      b.addEventListener('click', async (e) => { e.stopPropagation(); const res = await X.get('/api/order?id=' + encodeURIComponent(r.id)); if (res.ok) startEdit(res.body); });
      return b;
    }
    return h('span', { class: 'dim small' }, 'waits for Alex');
  }
  /* The stored rows, in the table or not. "Records" beside it is another count: the hand-off files of the last 14 days. */
  const shownText = (r) => { const w = r.left_out_by_words || 0, k = r.left_out_by_keep || 0, all = r.in_table + w + k; return w + k ? [n0(all) + (all === 1 ? ' stored row: ' : ' stored rows: ') + n0(r.in_table) + ' in the table', w ? n0(w) + " left out by the order's words" : '', k ? n0(k) + " left out by the order's conditions" : ''].filter(Boolean).join(', ') : null; };
  function orderRow(r, l) {
    const open = h('button', { class: 'or-open', type: 'button' }, r.title);
    open.addEventListener('click', () => go('order', r.id));
    const tr = h('tr', { tabindex: 0, 'data-order': r.id, 'data-state': r.state, class: 'or-row' },
      h('td', { 'data-label': 'State' }, stateMark(r.state)),
      h('td', { class: 'w', 'data-label': 'Order' }, open, h('div', { class: 'dim small or-q' }, r.question)),
      h('td', { class: 'n', 'data-label': 'Records, total · today' }, n0(r.records) + ' · ' + n0(r.records_today), shownText(r) ? h('div', { class: 'dim small' }, shownText(r)) : null),
      h('td', { 'data-label': 'Pages today, of quota' }, r.pages_today + ' of ' + r.pages_quota, ' ', barOf(r.pages_today / r.pages_quota, r.pages_today + ' of ' + r.pages_quota + ' pages today')),
      h('td', { class: 'w', 'data-label': 'Yield · records per 100 pages' }, yieldCell(r, l), r.top_loss ? h('div', { class: 'or-warn' }, st('warn', lossWords(r.top_loss))) : null),
      h('td', { 'data-label': 'Last record' }, r.last_record ? P.when(r.last_record, l.generated_at) : '—'),
      h('td', { 'data-label': 'Next look', title: 'An estimate: the next full hour, when the explorer\'s timer fires; it may start up to ten minutes later' }, r.state === 'running' && l.next_run ? nextAt(l.next_run) : '—'),
      h('td', { class: 'n', 'data-label': '' }, actionCell(r)));
    tr.addEventListener('dblclick', () => go('order', r.id));
    return tr;
  }
  function bundledRow(b, l) {
    return h('tr', { class: 'or-code' },
      h('td', { 'data-label': 'State' }, h('span', { class: 'os os-code' }, h('i', { 'aria-hidden': 'true' }), 'in code')),
      h('td', { class: 'w', 'data-label': 'Order' }, h('b', null, b.title), h('div', { class: 'dim small or-q' }, b.what)),
      h('td', { class: 'n', 'data-label': 'Records, total · today' }, n0(b.records) + ' · ' + n0(b.records_today)),
      h('td', { 'data-label': 'Pages today, of quota' }, '—'), h('td', { 'data-label': 'Yield' }, '—'),
      h('td', { 'data-label': 'Last record' }, b.last_record ? P.when(b.last_record, l.generated_at) : '—'),
      h('td', { 'data-label': 'Next look' }, 'by source'), h('td', { 'data-label': '' }));
  }
  function drawList() {
    const l = S.list;
    if (!l) { put(root, h('div', { class: 'head' }, h('h1', { class: 'title' }, 'Orders')), S.error ? h('div', { class: 'notice warn' }, h('p', null, st('warn', 'Not read'), ' ', S.error)) : null); return; }
    const c = l.counts || {}, e = l.explorer || {};
    const words = ['running', 'paused', 'draft', 'done', 'stopped'].filter((k) => c[k]).map((k) => c[k] + ' ' + k).join(' · ');
    const fresh = h('button', { class: 'btn pri', type: 'button' }, 'New order', kbd('n'));
    fresh.addEventListener('click', () => startNew(null));
    const undo = h('button', { class: 'btn sm', type: 'button' }, 'Undo last change…');
    undo.addEventListener('click', () => undoFlow());
    const reread = h('button', { class: 'btn sm', type: 'button' }, 'Read again');
    reread.addEventListener('click', loadList);
    const RANK = { running: 0, paused: 1, done: 2, stopped: 3, draft: 4 };   // what is working first, drafts last, then by title
    const rows = (l.orders || []).slice().sort((a, b) => (RANK[a.state] - RANK[b.state]) || a.title.localeCompare(b.title)).map((r) => orderRow(r, l));
    const code = (l.bundled || []).map((b) => bundledRow(b, l));
    const table = h('div', { class: 'tscroll' }, X.stack(h('table', { class: 't stack or-tbl', 'aria-label': 'Orders' },
      h('thead', null, h('tr', null, h('th', null, 'State'), h('th', null, 'Order'), h('th', { class: 'n' }, 'Records, total · today'), h('th', null, 'Pages today, of quota'),
        h('th', null, 'Yield · records per 100 pages, 95% interval, n pages'), h('th', null, 'Last record'), h('th', null, 'Next look'), h('th', null, ''))),
      h('tbody', null, rows, code.length ? h('tr', { class: 'or-rule' }, h('td', { colspan: 8 }, 'Made in code · read-only · shown so every topic lives in one list')) : null, code))));
    const sample = h('button', { class: 'btn pri', type: 'button' }, 'Start from an example');
    sample.addEventListener('click', () => startNew(l.example));
    const blank = h('button', { class: 'btn', type: 'button' }, 'New order');
    blank.addEventListener('click', () => startNew(null));
    const refused = Object.entries(l.refused || {});
    put(root,
      h('div', { class: 'head' },
        h('h1', { class: 'title' }, 'Orders'),
        h('span', { class: 'dim small' }, words || 'no orders yet'),
        h('span', { class: 'dim small' }, 'explorer pages today ' + n0(e.pages_today) + ' of ' + n0(e.pages_cap) + (e.bytes_cap ? ' · bytes, 24 h ' + P.mb(e.bytes_24h || 0) + ' of ' + P.mb(e.bytes_cap) : '')),
        h('span', { class: 'sp' }), h('span', { class: 'or-hacts' }, undo, reread, fresh)),
      S.error ? h('div', { class: 'notice warn' }, h('p', null, st('warn', 'Not read'), ' ', S.error)) : null,
      refused.length ? h('div', { class: 'notice warn' }, refused.map(([f, why]) => h('p', { class: 'or-refused' }, st('warn', 'Refused'), ' ', h('span', { class: 'mono' }, f === 'orders' ? 'orders/' : 'orders/' + f), ': ' + why.replace(/[.\s]+$/, '') + (f === 'orders' ? '. No order in it is read until then.' : '. It is left out of the list until the file is fixed.')))) : null,
      h('section', { class: 'panel full', 'aria-label': 'Orders' },
        (l.orders || []).length ? null : h('div', { class: 'or-empty' }, h('p', null, h('b', null, 'No orders yet.')),
          h('p', { class: 'dim' }, 'An order says what to collect, where to look and how much to spend. Ninshubur does the rest on its timer.'), h('div', { class: 'acts' }, sample, blank)),
        table,
        h('p', { class: 'dim small or-hint' }, 'A row with focus: ', kbd('Enter'), ' opens it, ', kbd('p'), ' pauses or resumes it (asks first), ', kbd('n'), ' starts a new order, ', kbd('?'), ' lists the keys. "No history" until an order has read ' + MIN(l) + ' pages.')));
  }

  /* ---- the form model ---- */
  function formFrom(o) {
    if (!o) {
      return { id: '', title: '', question: '', fields: [{ name: 'name', type: 'str', required: true, max: '', max_items: '', values: '', leave: '' }, { name: 'url', type: 'url', required: true, max: '', max_items: '', values: '', leave: '' }],
        sites: '', search: '', sources: [], types: '', map: {}, labels: {}, parts: {}, ppd: '20', share: '10', stopRecords: '', stopDays: '', look: '7d' };
    }
    const sd = (o.how && o.how.structured) || null, stop = (o.much && o.much.stop) || {};
    return {
      id: o.id || '', title: o.title || '', question: o.question || '',
      fields: Object.entries(o.fields || {}).map(([name, s]) => ({ name, type: s.type, required: !!s.required, max: s.max === undefined ? '' : String(s.max),
        max_items: s.max_items === undefined ? '' : String(s.max_items), values: showList(s.values || []),
        own: Object.fromEntries(['means_yes', 'means_no'].filter((k) => s[k]).map((k) => [k, s[k]])),   // named in the file only, kept here as they are
        leave: ((o.leave_out || {})[name] || []).join(', '), keep: (o.keep || {})[name] })),   // keep: named in the file only, kept here as it is
      sites: ((o.where && o.where.sites) || []).join('\n'), search: ((o.where && o.where.search) || []).join('\n'), sources: [...((o.where && o.where.sources) || [])],
      types: sd ? sd.types.join(', ') : '', map: sd ? { ...sd.map } : {}, labels: sd ? { ...sd.labels } : {}, parts: sd ? { ...sd.parts } : {},   // labels, parts: named in the file only, kept here as they are
      ppd: String(o.much.pages_per_day), share: String(Math.round(o.much.budget_share * 10000) / 100),
      stopRecords: stop.records === undefined ? '' : String(stop.records), stopDays: stop.days === undefined ? '' : String(stop.days), look: o.much.look_again || '7d',
    };
  }
  const WORDY = ['str', 'list_str', 'enum'];   // the types whose rows a word can leave out (orderwords.FIELD_TYPES)
  /* A field's mappings stay under the key its row had when the form was built, so typing a name moves nothing and takes nothing
     from the field whose name it passes through. byName reads them under the names the rows have now. */
  const keyOf = (r) => r.key === undefined ? r.name : r.key;
  const byName = (f, m) => {
    const now = new Map(f.fields.map((r) => [keyOf(r), r.name.trim()]));
    return Object.fromEntries(Object.entries(m).filter(([k]) => now.get(k)).map(([k, v]) => [now.get(k), v]));
  };
  const twice = (f) => f.fields.map((r) => r.name.trim()).find((n, i, all) => n && all.indexOf(n) !== i);
  let added = 0;   // a row added by hand gets a key no field name can be
  /* An enum's choices stand in one box, commas between them. A choice that a plain list would change (a comma or a line break in
     it, a space at an end, a quote at its start) stands in double quotes and is read back as it was. */
  const showList = (a) => a.map((v) => (/[,\r\n]|^"|^\s|\s$/.test(v) ? JSON.stringify(v) : v)).join(', ');
  const unquote = (t) => { if (/^"(?:[^"\\]|\\.)*"$/.test(t)) { try { return JSON.parse(t); } catch (e) { /* kept as typed */ } } return t; };
  const readList = (t) => (String(t).match(/\s*"(?:[^"\\]|\\.)*"\s*(?=,|$)|[^,]+/g) || []).map((x) => unquote(x.trim())).filter(Boolean);
  function toBody(f) {
    const fields = {}, leave = {}, keep = {};
    for (const r of f.fields) {
      const name = r.name.trim();
      if (!name) continue;
      const s = { type: r.type };
      if (r.required) s.required = true;
      if (r.type === 'enum') s.values = readList(r.values);
      if ((r.type === 'str' || r.type === 'list_str') && String(r.max).trim() !== '') s.max = num(r.max);
      if (r.type === 'list_str' && String(r.max_items).trim() !== '') s.max_items = num(r.max_items);
      if (r.type === 'bool') Object.assign(s, r.own);
      fields[name] = s;
      if (WORDY.includes(r.type) && split(r.leave).length) leave[name] = split(r.leave);
      if (r.keep) keep[name] = r.keep;   // also after a change of type: the server then says what does not fit, and nothing is dropped unseen
    }
    const types = split(f.types);
    const how = { recipes: 'off', person_fields: 'off' };
    if (types.length) {
      const map = {};
      for (const [k, v] of Object.entries(byName(f, f.map))) if (String(v).trim()) map[k] = String(v).trim();
      how.structured = { types, map };
      const labels = byName(f, f.labels);
      if (Object.keys(labels).length) how.structured.labels = labels;
      const parts = Object.fromEntries(Object.entries(byName(f, f.parts)).filter(([k]) => labels[k]));   // the server drops the part of a field that shares no label any more
      if (Object.keys(parts).length) how.structured.parts = parts;
    }
    const much = { pages_per_day: num(f.ppd), budget_share: typeof num(f.share) === 'number' ? Math.round(num(f.share) * 100) / 10000 : num(f.share), look_again: f.look.trim() };
    const stop = {};
    if (String(f.stopRecords).trim() !== '') stop.records = num(f.stopRecords);
    if (String(f.stopDays).trim() !== '') stop.days = num(f.stopDays);
    if (Object.keys(stop).length) much.stop = stop;
    return { id: f.id.trim(), title: f.title.trim(), question: f.question.trim(), fields, ...(Object.keys(leave).length ? { leave_out: leave } : {}), ...(Object.keys(keep).length ? { keep } : {}), where: { sites: lines(f.sites), search: lines(f.search), sources: f.sources }, how, much };
  }
  const dirty = () => !!S.form && (S.isNew || JSON.stringify(toBody(S.form)) !== S.savedBody);

  /* ---- the live preview, asked a moment after each edit ---- */
  let timer = null;
  function schedulePreview(ms) { clearTimeout(timer); timer = setTimeout(askPreview, ms === undefined ? 350 : ms); }
  async function askPreview() {
    if (!S.form || S.view !== 'edit') return;
    const seq = ++S.previewSeq;
    S.previewing = true;
    drawPreview();
    const res = await X.post('/api/order/preview', { order: toBody(S.form), new: S.isNew, ...(S.isNew ? {} : { expect: S.hash }) });
    if (seq !== S.previewSeq) return;
    S.previewing = false;
    S.preview = res;
    drawPreview();
    drawChips();
  }
  function edited() {
    drawEditHead();
    S.previewing = true;
    drawPreview();
    schedulePreview();
  }

  /* ---- B: editor and preview ---- */
  const field = (label, node, note) => h('label', { class: 'f' }, label, node, note ? h('span', { class: 'dim small or-note' }, note) : null);
  function bind(obj, key, props, after) {
    const tag = props && props.rows ? 'textarea' : 'input';
    const el = h(tag, { class: 'inp', ...(tag === 'input' ? { type: 'text' } : {}), ...props });
    el.value = obj[key];
    el.addEventListener('input', () => { obj[key] = el.value; if (after) after(el.value); edited(); });
    return el;
  }
  function block(n, key, title, hint, summary, body) {
    const open = S.open[key];
    const btn = h('button', { class: 'or-bh', type: 'button', id: 'or-bh-' + key, 'aria-expanded': String(open), 'aria-controls': 'or-b-' + key },
      h('span', { class: 'code' }, String(n)), h('b', null, title), h('span', { class: 'or-sum dim small' }, open ? hint : summary), h('span', { class: 'or-caret', 'aria-hidden': 'true' }, open ? '▴' : '▾'));
    btn.addEventListener('click', () => { S.open[key] = !S.open[key]; drawEdit(); const b = $('or-bh-' + key); if (b) b.focus(); });
    return h('section', { class: 'panel or-block' + (open ? ' open' : ''), 'aria-labelledby': 'or-bh-' + key }, h('h2', null, btn), open ? h('div', { id: 'or-b-' + key, class: 'or-bb' }, body) : null);
  }
  function fieldsTable(types) {
    const f = S.form, mapOn = split(f.types).length > 0;
    const box = h('div', { class: 'or-fields', role: 'group', 'aria-label': 'Fields' });
    const fill = (focus) => {
      const head = h('div', { class: 'or-fh', 'aria-hidden': 'true' }, h('span', null, 'Field'), h('span', null, 'Type'), h('span', null, 'Req'), h('span', null, 'Read from'), h('span', null, ''));
      const rowsEl = f.fields.map((r, i) => {
        const nm = h('input', { class: 'inp mono', type: 'text', maxlength: 32, 'aria-label': 'Field ' + (i + 1) + ' name', placeholder: 'name' });
        nm.value = r.name;
        nm.addEventListener('input', () => { r.key = keyOf(r); r.name = nm.value; edited(); });
        const type = X.menu('Type of ' + (r.name || 'field ' + (i + 1)), types, r.type, (v) => { r.type = v; fill(i); edited(); });
        const req = h('input', { type: 'checkbox', 'aria-label': (r.name || 'field ' + (i + 1)) + ' is required' });
        req.checked = r.required;
        req.addEventListener('change', () => { r.required = req.checked; edited(); });
        const map = h('input', { class: 'inp mono', type: 'text', maxlength: 80, disabled: !mapOn, placeholder: mapOn ? 'for example provider.name' : 'set a type in How', 'aria-label': 'Read ' + (r.name || 'field ' + (i + 1)) + ' from' });
        map.value = f.map[keyOf(r)] || '';
        map.addEventListener('input', () => { f.map[keyOf(r)] = map.value; edited(); });
        const x = h('button', { class: 'pp-x', type: 'button', 'aria-label': 'Remove field ' + (r.name || i + 1) }, '✕');
        x.addEventListener('click', () => { f.fields.splice(i, 1); fill(-1); edited(); });
        const extra = [];
        if (r.type === 'enum') extra.push(h('label', { class: 'or-x' }, 'values ', bind(r, 'values', { maxlength: 2000, placeholder: 'a, b, c', title: 'Commas between values. A value with a comma in it goes in double quotes.', 'aria-label': r.name + ' values' })));
        if (r.type === 'str' || r.type === 'list_str') extra.push(h('label', { class: 'or-x' }, bind(r, 'max', { maxlength: 4, inputmode: 'numeric', placeholder: 'max 200', 'aria-label': r.name + ' longest text, default 200' })));
        if (r.type === 'list_str') extra.push(h('label', { class: 'or-x' }, bind(r, 'max_items', { maxlength: 3, inputmode: 'numeric', placeholder: 'max items 10', 'aria-label': r.name + ' most items, default 10' })));
        if (WORDY.includes(r.type)) extra.push(h('label', { class: 'or-x', title: 'A row with one of these words in this field stays out of the table. Commas between words.' },
          bind(r, 'leave', { maxlength: 1300, placeholder: 'leave out', 'aria-label': (r.name || 'field ' + (i + 1)) + ': leave out rows with these words, commas between them' })));
        if (r.keep) {
          const off = h('button', { class: 'btn sm', type: 'button', 'aria-label': 'Remove the condition on ' + (r.name || 'field ' + (i + 1)) }, 'Remove');
          off.addEventListener('click', () => { delete r.keep; fill(i); edited(); });
          extra.push(h('span', { class: 'or-x', title: 'Rows that fail this stay out of the table. Written in the order file, or with ninshubur order edit.' },
            'keeps only: ' + Object.entries(r.keep).map(([k, v]) => k.replace('_', ' ') + ' ' + [].concat(v).join(k === 'any_of' ? ', ' : ' or ')).join('; '), off));
        }
        return h('div', { class: 'or-fr' }, nm, h('span', { class: 'or-ft' }, type, extra), h('span', { class: 'or-fq' }, req), map, x);
      });
      const add = h('button', { class: 'btn sm', type: 'button' }, '+ field');
      add.addEventListener('click', () => { if (f.fields.length < 30) { f.fields.push({ key: '#' + ++added, name: '', type: 'str', required: false, max: '', max_items: '', values: '', leave: '' }); fill(f.fields.length - 1); edited(); } });
      put(box, head, rowsEl, h('div', null, add));
      if (typeof focus === 'number' && focus >= 0) { const e = box.querySelectorAll('.or-fr')[focus]; if (e) e.querySelector('button').focus(); } else if (focus === -1) add.focus();
    };
    fill(null);
    return box;
  }
  function whatBlock(types) {
    const f = S.form;
    return h('div', { class: 'pp-form' },
      h('div', { class: 'pp-two' },
        field('Title', bind(f, 'title', { maxlength: 120, 'aria-label': 'Title' }, (v) => { if (S.isNew && !S.idTouched) { f.id = slug(v); const i = $('or-id'); if (i) i.value = f.id; } })),
        field('Id · names the file', (() => { const i = bind(f, 'id', { id: 'or-id', maxlength: 40, disabled: !S.isNew, class: 'inp mono' }, () => { S.idTouched = true; }); return i; })(), S.isNew ? '3 to 40 characters: lower-case letters, digits, hyphens' : 'the id cannot change')),
      field('Question', bind(f, 'question', { rows: 2, maxlength: 500, 'aria-label': 'Question' }), 'free text, kept for people and for recipe writing later'),
      h('div', { class: 'f', role: 'group', 'aria-label': 'Fields' }, 'Fields · each has a type · required ✓', fieldsTable(types)));
  }
  function whereBlock() {
    const f = S.form;
    const names = ((P.state && P.state.sources) || []).map((s) => s.name);
    const all = [...new Set([...names, ...f.sources])];
    const chipsBox = h('div', { class: 'or-chips', id: 'or-sitechips' });
    els.chips = chipsBox;
    const src = all.length ? h('div', { class: 'or-chips', role: 'group', 'aria-label': 'Admitted sources' }, all.map((n) => {
      const on = f.sources.includes(n);
      const b = h('button', { class: 'or-chip', type: 'button', 'aria-pressed': String(on) }, (on ? '✓ ' : '') + n);
      b.addEventListener('click', () => { f.sources = on ? f.sources.filter((x) => x !== n) : [...f.sources, n]; drawEdit(); edited(); });
      return b;
    })) : h('span', { class: 'dim small' }, 'No source is admitted in config.yaml yet.');
    return h('div', { class: 'pp-form' },
      field('Sites or URLs · one per line', bind(f, 'sites', { rows: 3, maxlength: 3000, class: 'inp mono', 'aria-label': 'Sites or URLs' }), 'naming a site admits nothing: it starts on trial'),
      chipsBox,
      field('Search terms · HN, GitHub, Mastodon readers', bind(f, 'search', { rows: 2, maxlength: 1200, 'aria-label': 'Search terms' }), 'one per line'),
      h('div', { class: 'f', role: 'group', 'aria-label': 'Admitted sources' }, 'Admitted sources · already in config.yaml', src));
  }
  function howBlock() {
    const f = S.form;
    const found = S.lastTry && S.lastTry.types_other ? Object.keys(S.lastTry.types_other) : [];
    return h('div', { class: 'pp-form' },
      field('Structured data types · JSON-LD, then microdata', bind(f, 'types', { maxlength: 400, placeholder: 'for example Course, Product', 'aria-label': 'Structured data types' }),
        'typed, or picked from what Try on a page found; each field\'s "read from" path is in What'),
      found.length ? h('div', { class: 'or-chips' }, h('span', { class: 'dim small' }, 'Found by the last try: '), found.map((t) => {
        const b = h('button', { class: 'or-chip', type: 'button' }, 'use ' + t);
        b.addEventListener('click', () => { if (!split(f.types).includes(t)) { f.types = split(f.types).concat(t).join(', '); drawEdit(); edited(); } });
        return b;
      })) : null,
      h('div', { class: 'or-switches' },
        h('span', { class: 'or-sw' }, h('b', null, 'recipes'), ' off', h('span', { class: 'dim small' }, ' · not built yet')),
        h('span', { class: 'or-sw' }, h('b', null, 'person fields'), ' off', h('span', { class: 'dim small' }, ' · on only where the policy allows it, and not yet'))));
  }
  function muchBlock() {
    const f = S.form, l = S.list || {}, e = l.explorer || {};
    return h('div', { class: 'pp-form' },
      h('div', { class: 'pp-two' },
        field('Pages a day', bind(f, 'ppd', { maxlength: 4, inputmode: 'numeric', class: 'inp n' }), 'of ' + n0(e.pages_cap) + ' a day, the explorer\'s own ceiling'),
        field('Budget share · %', bind(f, 'share', { maxlength: 6, inputmode: 'decimal', class: 'inp n' }), e.bytes_cap ? 'of the daily byte budget, ' + P.mb(e.bytes_cap) : 'of the daily byte budget')),
      h('div', { class: 'pp-two' },
        field('Stop at records · optional', bind(f, 'stopRecords', { maxlength: 7, inputmode: 'numeric', class: 'inp n' }), 'different records, whichever comes first'),
        field('Stop after days · optional', bind(f, 'stopDays', { maxlength: 4, inputmode: 'numeric', class: 'inp n' }))),
      field('Look again · how often a page that gave records is read again', bind(f, 'look', { maxlength: 5, class: 'inp mono', placeholder: '7d' }), 'hours or days, for example 12h or 7d'));
  }
  function summaries() {
    const f = S.form, fields = f.fields.filter((r) => r.name.trim());
    return {
      what: (f.title || 'untitled') + ' · ' + plural(fields.length, 'field', 'fields'),
      where: lines(f.sites).length + ' sites' + (lines(f.search).length ? ' · ' + plural(lines(f.search).length, 'search term', 'search terms') : '') + (f.sources.length ? ' · ' + f.sources.length + ' sources' : ''),
      how: (split(f.types).length ? split(f.types).join(', ') + ' data (JSON-LD, then microdata)' : 'no structured types yet') + (Object.keys(byName(f, f.labels)).length ? ' · labels named for ' + Object.keys(byName(f, f.labels)).join(', ') : '')
        + (Object.keys(byName(f, f.parts)).length ? ' · parts: ' + Object.entries(byName(f, f.parts)).map(([n, p]) => `${n} ${p}`).join(', ') : '') + ' · recipes not built yet · person fields off',
      much: f.ppd + ' pages a day of ' + n0(((S.list || {}).explorer || {}).pages_cap) + ' · ' + f.share + '% of the byte budget' + (f.stopRecords !== '' || f.stopDays !== '' ? ' · stop at ' + [f.stopRecords !== '' ? f.stopRecords + ' records' : '', f.stopDays !== '' ? f.stopDays + ' days' : ''].filter(Boolean).join(' or ') : '') + ' · look again ' + f.look,
    };
  }
  function drawEditHead() {
    if (!els.head) return;
    const back = h('button', { class: 'btn sm', type: 'button' }, '‹ Orders');
    back.addEventListener('click', () => { if (!dirty() || S.isNew && !S.form.title && !S.form.sites || window.confirm('Leave this form? Nothing was saved.')) go('list'); });
    const state = S.isNew ? 'draft' : (S.detail && S.detail.order.state) || (S.list && (S.list.orders.find((o) => o.id === S.id) || {}).state) || 'draft';
    put(els.head, back, h('h1', { class: 'title' }, S.isNew ? 'New order' : 'Edit ' + (S.form.title || S.form.id)),
      h('span', { class: 'nw' }, stateMark(state)),
      dirty() ? h('span', { class: 'chip info' }, S.isNew ? 'not saved yet' : 'changes not saved') : h('span', { class: 'chip ok' }, 'saved'),
      h('span', { class: 'dim small' }, 'preview → confirm → apply, with a backup, an audit line and undo'));
  }
  function drawEdit() {
    if (!S.form) return;
    els.head = h('div', { class: 'head' });
    els.preview = h('div', { id: 'or-preview' });
    els.try = h('div', { id: 'or-try' });
    const types = (S.list && S.list.types) || ['str', 'int', 'float', 'money', 'bool', 'date', 'datetime', 'url', 'host', 'enum', 'list_str'];
    const sm = summaries();
    const p1 = h('section', { class: 'panel', 'aria-labelledby': 'or-p1' }, h('h2', { id: 'or-p1' }, h('span', { class: 'code' }, '01'), 'Preview · nothing is written yet'), els.preview);
    const p2 = h('section', { class: 'panel', 'aria-labelledby': 'or-p2' }, h('h2', { id: 'or-p2' }, h('span', { class: 'code' }, '02'), 'Try on a page · one URL, held in memory (decision D2)'), els.try);
    put(root, els.head,
      h('div', { class: 'or-lay' },
        h('div', { class: 'pp-col' }, block(1, 'what', 'What', 'question and fields', sm.what, whatBlock(types)), block(2, 'where', 'Where', 'sites, search terms, sources', sm.where, whereBlock()),
          block(3, 'how', 'How', 'structured data, recipes, person fields', sm.how, howBlock()), block(4, 'much', 'How much', 'pages, budget, stop rule, look again', sm.much, muchBlock())),
        h('div', { class: 'pp-col' }, p1, p2)));
    drawEditHead(); drawPreview(); drawChips(); drawTry();
  }
  const RUNG = { candidate: 'new · starts in trial', trial: 'on trial', admitted: 'admitted', stopped: 'stopped · waits for review' };
  function drawChips() {
    if (!els.chips) return;
    const chips = (S.preview && S.preview.ok && S.preview.body.chips) || [];
    put(els.chips, chips.map((c) => h('span', { class: 'or-chip static' + (c.rung === 'stopped' ? ' warn' : '') }, c.site + ': ' + (RUNG[c.rung] || c.rung))));
  }
  function drawPreview() {
    if (!els.preview) return;
    const dup = S.form && twice(S.form);   // one object cannot hold both, so the second would silently replace the first
    const res = dup ? { ok: false, body: { error: 'two fields are called ' + dup + '; give one another name' } } : S.preview, b = res && res.body;
    let body;
    if (!res) body = h('p', { class: 'empty' }, S.previewing ? 'Reading the preview…' : '—');
    else if (!res.ok) body = h('div', null, h('p', null, st('stop', 'Not valid yet')), h('p', { class: 'or-why' }, b.error || 'The order could not be checked.'));
    else {
      const sc = b.schema || {};
      const schemaText = sc.ok
        ? 'schema: ' + sc.id + '\nrequired: [' + (sc.required || []).join(', ') + ']\nfields: ' + Object.entries(sc.fields || {}).map(([n, s]) => n + ' ' + s.type).join(' · ')
        : 'schema refused: ' + (sc.error || '');
      body = h('div', null,
        h('pre', { class: 'or-schema', tabindex: 0, 'aria-label': 'The schema this order registers' }, schemaText),
        h('h3', { class: 'or-h3' }, 'Forecast, from measured rates'),
        h('ul', { class: 'or-fc' }, (b.forecast_lines || []).map((l) => h('li', { class: l.startsWith(' ') ? 'sub' : '' }, l.trim()))),
        h('dl', { class: 'kv wide or-kv' }, h('dt', null, 'First run'), h('dd', null, b.first_run ? 'due about ' + b.first_run : 'at the explorer\'s next timer run'),
          h('dt', null, 'Writes'), h('dd', null, b.writes || '—'), b.leave_out ? [h('dt', null, 'Words'), h('dd', null, b.leave_out.line)] : null,
          b.keep ? [h('dt', null, 'Conditions'), h('dd', null, b.keep.line)] : null),
        h('h3', { class: 'or-h3' }, 'What it can\'t do'), h('ul', { class: 'or-cannot' }, (b.cannot || []).map((c) => h('li', null, c))));
    }
    const discard = h('button', { class: 'btn', type: 'button', disabled: !dirty() }, 'Discard');
    discard.addEventListener('click', () => { S.form = S.isNew ? formFrom(null) : formFrom(S.detail ? S.detail.order : null); S.preview = null; drawEdit(); schedulePreview(0); });
    const valid = !!(res && res.ok && b.ok);
    const save = h('button', { class: 'btn', type: 'button', disabled: !valid || !dirty() }, S.isNew ? 'Save draft…' : 'Save changes…');
    save.addEventListener('click', saveFlow);
    const state = S.isNew ? 'draft' : ((S.detail && S.detail.order.state) || 'draft');
    const apply = h('button', { class: 'btn pri', type: 'button', disabled: !valid || state === 'stopped' }, state === 'running' ? 'Apply again…' : 'Apply…');
    apply.addEventListener('click', () => { const form = S.form, body = toBody(form); applyFlow({ order: body, new: S.isNew, expect: S.isNew ? '' : S.hash }, (r) => wrote(form, body, r)); });
    put(els.preview, body, h('div', { class: 'bar' }, h('span', { class: 'dim small' }, 'Apply writes the file, registers the schema and queues the sites.'), h('span', { class: 'sp' }), discard, save, apply));
  }

  /* ---- Try on a page ---- */
  async function tryFlow() {
    const url = S.tryUrl.trim();
    if (!url || S.trying) return;
    S.trying = true; S.tryError = '';
    const sig = readSig(S.form);
    drawTry();
    const res = await X.post('/api/order/try', { order: toBody(S.form), url, confirm: true });
    S.trying = false;
    if (!res.ok) { S.tryError = res.body.error || 'The try failed.'; }
    else {
      S.lastTry = { ...res.body, sig };
      const filled = res.body.records && res.body.records[0] ? res.body.records[0].fields.filter((x) => x.value !== null && x.value !== undefined && !x.left_out).length : 0;
      const total = res.body.records && res.body.records[0] ? res.body.records[0].fields.length : 0;
      S.tries = S.tries.filter((t) => t.url !== url).concat({ url, host: res.body.host, verdict: res.body.verdict, sig, filled, total,
        types: Object.keys(res.body.types_listed || {}).concat(Object.keys(res.body.types_other || {})) });
    }
    drawTry();
    if (S.open.how) { drawEdit(); }
  }
  /* What the page gives for a type: each path an order could read, with its values. "Add" puts it in the form: the field that has no path
     yet when one has that name, else a new field; the type goes into How. */
  function usedAs(type, p) {
    if (!split(S.form.types).includes(type)) return '';
    const hit = Object.entries(byName(S.form, S.form.map)).find(([name, path]) => String(path).trim() === p.path && S.form.fields.some((r) => r.name.trim() === name));
    return hit ? hit[0] : '';
  }
  function addPath(type, p) {
    const f = S.form;
    let row = f.fields.find((r) => r.name.trim() === p.field && !String(f.map[keyOf(r)] || '').trim());
    if (!row) {
      if (f.fields.length >= 30) return;
      let name = p.field;
      for (let n = 2; f.fields.some((r) => r.name.trim() === name); n++) name = p.field + '_' + n;
      row = { key: '#' + ++added, name, required: false, values: '', leave: '' };
      f.fields.push(row);
    }
    Object.assign(row, { type: p.type, max: p.max ? String(p.max) : '', max_items: p.max_items ? String(p.max_items) : '' });
    f.map[keyOf(row)] = p.path;
    if (!split(f.types).includes(type)) f.types = split(f.types).concat(type).join(', ');
    S.open.what = true;
    drawEdit();
    edited();
    const b = [...els.try.querySelectorAll('[data-path]')].find((e) => e.dataset.path === p.path);
    if (b) b.focus();
  }
  /* What decides how a page is read: a try answers for the form as it was then. */
  const readSig = (f) => { const b = toBody(f); return JSON.stringify([b.fields, b.how.structured || null]); };
  function sinceTry(t) {
    const types = split(S.form.types), has = new Set(types.flatMap((n) => ((t.paths || {})[n] || []).map((p) => p.path)));
    const names = S.form.fields.map((r) => r.name.trim()).filter(Boolean), map = byName(S.form, S.form.map), none = names.filter((n) => !has.has(String(map[n] || '').trim()));
    return h('p', { class: 'or-since' }, 'The order changed since this page was read. The page has a value for ', h('b', null, (names.length - none.length) + ' of ' + names.length + ' fields'),
      none.length ? '; it has none for ' + none.join(', ') : '', '.', t.next_try_at ? ' Try it again after ' + P.hhmm(t.next_try_at) + ' to see the whole record.' : '');
  }
  function pathsBox(t) {
    const all = t.paths || {}, names = Object.keys(all);
    if (!names.length) return null;
    const listed = names.filter((n) => split(S.form.types).includes(n));
    const type = names.includes(S.pathType) ? S.pathType : listed[0] || names.slice().sort((a, b) => all[b].length - all[a].length)[0];
    const rows = all[type].map((p) => {
      const as = usedAs(type, p);
      const add = h('button', { class: 'btn sm', type: 'button', 'data-path': p.path, 'aria-label': as ? p.path + ' is read as ' + as : 'Add ' + p.path + ' as the field ' + p.field, 'aria-disabled': as ? 'true' : null },
        as ? '✓ ' + as : 'Add');
      add.addEventListener('click', () => { if (!as) addPath(type, p); });
      return h('tr', null, h('td', { class: 'w', 'data-label': '' }, h('div', null, h('span', { class: 'mono' }, p.path), h('span', { class: 'dim small' }, ' on ' + p.records + ' of ' + p.of + ', reads as ' + p.type)),
        p.withheld ? h('span', { class: 'dim' }, 'not shown: a check flagged the text') : p.values.slice(0, 3).join(' · ')),
        h('td', { class: 'n', 'data-label': '' }, add));
    });
    return h('section', { class: 'or-paths', 'aria-labelledby': 'or-paths-h' },
      h('h3', { class: 'or-h3', id: 'or-paths-h' }, 'What this page gives · ' + plural(rows.length, 'path', 'paths')),
      names.length > 1 ? h('div', { class: 'or-chips', role: 'group', 'aria-label': 'Type of data' }, names.map((n) => {
        const b = h('button', { class: 'or-chip', type: 'button', 'aria-pressed': String(n === type) }, n + ' ' + n0(Math.max((t.types_listed || {})[n] || 0, (t.types_other || {})[n] || 0, all[n][0].of)));
        b.addEventListener('click', () => { S.pathType = n; drawTry(); const c = [...els.try.querySelectorAll('.or-paths .or-chip')].find((e) => e.getAttribute('aria-pressed') === 'true'); if (c) c.focus(); });
        return b;
      })) : null,
      h('div', { class: 'tscroll or-scroll', tabindex: 0, role: 'region', 'aria-label': 'What this page gives for ' + type + ', scrolls' }, X.stack(h('table', { class: 't stack or-try' },
        h('thead', null, h('tr', null, h('th', null, 'Path and what it gives'), h('th', null, ''))), h('tbody', null, rows)))),
      h('p', { class: 'dim small' }, 'Add makes a field that reads this path; its name, type and "required" can be changed in What.'));
  }
  const FAIL = { refused: 'Refused', failed: 'Failed' };
  function drawTry() {
    if (!els.try) return;
    const url = h('input', { class: 'inp mono', type: 'text', maxlength: 2048, placeholder: 'https://learn.alder.example/ml-basics', 'aria-label': 'The page to try' });
    url.value = S.tryUrl;
    url.addEventListener('input', () => { S.tryUrl = url.value; });
    url.addEventListener('keydown', (e) => { if (e.key === 'Enter') { e.preventDefault(); tryFlow(); } });
    const btn = h('button', { class: 'btn', type: 'button', disabled: S.trying, title: 'Fetches this one page through the explorer\'s fetcher (robots.txt, address checks, detectors). One try per host every 10 minutes. Nothing is stored.' }, S.trying ? 'Fetching…' : 'Try on this page');
    btn.classList.add('nw');
    btn.addEventListener('click', tryFlow);
    const t = S.lastTry;
    let result = null;
    if (S.tryError) result = h('p', { class: 'or-why' }, st('stop', 'Not tried'), ' ', S.tryError);
    else if (t && t.verdict !== 'read') {
      result = h('div', null, h('p', null, st('stop', FAIL[t.verdict] || t.verdict), ' ', t.host ? h('span', { class: 'mono' }, t.host) : null), h('p', { class: 'or-why' }, t.reason || t.code),
        (t.notes || []).map((n) => h('p', { class: 'dim small' }, n)), t.next_try_at ? h('p', { class: 'dim small' }, 'Next try on this host after ' + P.hhmm(t.next_try_at) + '.') : null);
    } else if (t) {
      const rec = (t.records || [])[0];
      const rows = rec ? rec.fields.map((f) => h('tr', null, h('td', { class: 'mono', 'data-label': 'Field' }, f.name),
        h('td', { class: 'w', 'data-label': 'This page gives' }, f.left_out ? h('span', { class: 'dim' }, 'left out · ' + f.left_why + (f.required ? ' · required, so the record would be refused' : ''))
          : f.value === null || f.value === undefined ? h('span', { class: 'dim' }, 'not on this page') : Array.isArray(f.value) ? f.value.join(' | ') : typeof f.value === 'boolean' ? String(f.value) : String(f.value),
          f.problem ? h('div', { class: 'or-warn small' }, st('warn', 'would be refused: ' + f.problem)) : null))) : [];
      const same = t.sig === readSig(S.form);
      const gates = (t.gates || []).map((g) => g.name + ' ' + g.verdict).join(' · ');
      result = h('div', null,
        h('p', { class: 'dim small' }, st('ok', 'Read'), ' ', h('span', { class: 'mono' }, t.host), same ? ' · ' + plural(t.record_count || 0, 'record', 'records') + ' of the listed types' + ((t.record_count || 0) > 1 ? ', the first is shown' : '') : null),
        !same ? sinceTry(t) : rows.length ? h('div', { class: 'tscroll' }, X.stack(h('table', { class: 't stack or-try' }, h('thead', null, h('tr', null, h('th', null, 'Field'), h('th', null, 'This page gives'))), h('tbody', null, rows)))) : null,
        !same || Object.keys(t.paths || {}).length ? null : Object.keys(t.types_other || {}).length ? h('p', { class: 'dim small' }, 'Also on this page: ', Object.keys(t.types_other).map((k) => h('span', { class: 'or-chip static' }, k)), ' use one in How as a type.') : null,
        same ? (t.notes || []).map((n) => h('p', { class: 'dim small' }, n)) : null,
        pathsBox(t),
        h('p', { class: 'dim small' }, plural(t.bytes || 0, 'byte', 'bytes') + ' counted in today\'s budget' + (t.budget_limit ? ' (' + P.mb(t.budget_used || 0) + ' of ' + P.mb(t.budget_limit) + ')' : '') + ' · ' + gates + ' · nothing stored'));
    }
    const verdicts = S.tries.filter((x) => x.verdict === 'read');
    let sum = null;
    if (verdicts.length) {
      const now = split(S.form.types), sig = readSig(S.form), listed = (x) => x.types.some((n) => now.includes(n));
      const none = verdicts.filter((x) => !listed(x)), types = split(S.form.types).join(', ') || 'the listed';
      if (!now.length && S.lastTry && Object.keys(S.lastTry.paths || {}).length) {
        sum = h('div', { class: 'or-find' }, h('b', null, 'The order reads no type of data yet. '), 'Add the values you want from the list above; the first one sets the type.');
      } else if (none.length === verdicts.length) sum = h('div', { class: 'or-find warn' }, h('b', null, (verdicts.length === 1 ? 'The page tried does not carry ' : 'None of the ' + verdicts.length + ' pages tried carries ') + types + ' data. '),
        'Until recipes exist (step 5), this order will likely find nothing on these sites. You can still apply it; its row will show the losses.');
      else sum = h('div', { class: 'or-find ok' }, h('b', null, (verdicts.length - none.length === verdicts.length ? 'Every page tried carries ' : (verdicts.length - none.length) + ' of ' + verdicts.length + ' pages tried carry ') + types + ' data. '), verdicts.filter((x) => listed(x) && x.sig === sig).map((x) => x.filled + ' of ' + x.total + ' fields filled').slice(0, 3).join(' · '));
    }
    put(els.try, h('div', { class: 'or-tryrow' }, url, btn), result || h('p', { class: 'empty' }, 'Paste one page of a site you named. Each field shows the value that page gives, or "not on this page". The value is shown here and never stored.'), sum);
  }

  /* ---- D: the running order ---- */
  /* Which columns have empty cells, why, and what to change; one line for the full ones. */
  function fillBox(o, f) {
    if (!f || !f.of) return null;
    const gaps = f.fields.filter((x) => x.filled < f.of), full = f.fields.filter((x) => x.filled === f.of).map((x) => x.name);
    const edit = h('button', { class: 'btn sm', type: 'button' }, 'Edit the fields');
    edit.addEventListener('click', () => startEdit(S.detail));
    const rows = gaps.map((x) => h('tr', null, h('td', { class: 'mono', 'data-label': 'Field' }, x.name),
      h('td', { class: 'nw', 'data-label': 'Rows with a value' }, barOf(x.filled / f.of, x.filled + ' of ' + f.of + ' rows have ' + x.name), ' ' + n0(x.filled) + ' of ' + n0(f.of)),
      h('td', { class: 'w', 'data-label': 'Why the rest are empty' },
        x.left_out.map((l) => h('div', null, 'left out of ' + plural(l.records, 'record', 'records') + ': ' + l.why, l.do ? h('span', { class: 'dim' }, ' · ' + l.do) : null)),
        x.others ? h('div', null, (x.left_out.length ? 'the others: ' : '') + x.others) : null)));
    return h('div', { class: 'or-fill' },
      gaps.length ? h('div', { class: 'tscroll' }, X.stack(h('table', { class: 't stack or-try', 'aria-label': 'Fields with empty cells' },
        h('thead', null, h('tr', null, h('th', null, 'Field'), h('th', null, 'Rows with a value'), h('th', null, 'Why the rest are empty'))), h('tbody', null, rows)))) : null,
      h('p', { class: 'dim small' }, gaps.length ? (full.length ? 'In every row: ' + full.join(', ') + '. ' : '') : 'Every field has a value in every row. ',
        f.refused.map((r) => plural(r.records, 'record is', 'records are') + ' not in the table: ' + r.why + '. ').join(''),
        f.left_out_rows ? 'Counted over all ' + n0(f.of) + ' stored rows, also the ' + n0(f.left_out_rows) + " the order's " + (f.left_out_how || 'words') + ' left out. ' : null,
        gaps.some((x) => x.left_out.some((l) => l.do)) ? edit : null));
  }
  const lossShare = (c, min) => (c.lo === null || c.lo === undefined ? pc(c.share) + ' · n under ' + min + ', no interval' : pc(c.share) + ' [' + pc(c.lo).replace('%', '') + '–' + pc(c.hi) + ']');
  function drawOrder() {
    if (S.view !== 'order') return;
    const back = h('button', { class: 'btn sm', type: 'button' }, 'Orders /');
    back.addEventListener('click', () => go('list'));
    const d = S.detail;
    if (!d) {
      put(root, h('div', { class: 'head' }, back, h('h1', { class: 'title' }, S.id)),
        S.detailError ? h('div', { class: 'notice warn' }, h('p', null, st('warn', 'Not read'), ' ', S.detailError)) : h('p', { class: 'empty sec' }, 'Reading the order…'));
      return;
    }
    const o = d.order, r = d.row, pr = r.progress;
    const edit = h('button', { class: 'btn', type: 'button' }, 'Edit');
    edit.addEventListener('click', () => startEdit(d));
    let act = null;
    if (o.state === 'running') { act = h('button', { class: 'btn', type: 'button' }, 'Pause', kbd('p')); act.addEventListener('click', () => moveFlow(o.id, 'pause')); }
    else if (o.state === 'paused' || o.state === 'done') { act = h('button', { class: 'btn pri', type: 'button' }, 'Resume', kbd('p')); act.addEventListener('click', () => moveFlow(o.id, 'resume')); }
    else if (o.state === 'draft') { act = h('button', { class: 'btn pri', type: 'button' }, 'Apply…'); act.addEventListener('click', () => applyFlow({ id: o.id, expect: d.hash }, () => loadOne(o.id))); }
    const frac = pr ? (pr.records_of ? pr.records / pr.records_of : pr.days_of ? (pr.day - 1) / pr.days_of : 0) : 0;
    const prog = [pr && pr.records_of ? n0(pr.records) + ' of ' + n0(pr.records_of) + ' records' : null,
      shownText(r), pr && pr.days_of ? 'day ' + pr.day + ' of ' + pr.days_of : null].filter(Boolean).join(' · ') || null;
    const undo = h('button', { class: 'btn sm', type: 'button' }, 'Undo last change…');
    undo.addEventListener('click', () => undoFlow());
    const losses = d.losses, tr = d.trace;
    const traceBody = tr.steps.map((x) => h('tr', null,
      h('td', { 'data-label': 'Time' }, P.when(x.at, d.generated_at)), h('td', { class: 'mono', 'data-label': 'Host' }, x.host), h('td', { 'data-label': 'Step' }, x.step),
      h('td', { class: 'w', 'data-label': 'Result' }, x.loss ? h('span', { class: 'or-loss' }, '✕ ' + x.loss.replace(/_/g, ' ')) : x.result,
        (x.why || []).map((w) => h('div', { class: 'dim small' }, w)))));
    const lossBody = losses.causes.map((c) => h('tr', null, h('td', { 'data-label': 'Cause' }, c.cause.replace(/_/g, ' '), ' ', h('span', { class: 'badge cls-' + c.class }, c.class)),
      h('td', { class: 'n', 'data-label': 'Pages' }, n0(c.pages)), h('td', { class: 'n', 'data-label': 'Share · 95%' }, lossShare(c, losses.min_n))));
    const more = h('button', { class: 'btn sm or-more', type: 'button', 'aria-expanded': String(S.recAll) }, S.recAll ? 'Show fewer' : 'Show all ' + n0(d.table.rows.length));
    more.addEventListener('click', () => { S.recAll = !S.recAll; drawOrder(); const b = root.querySelector('.or-more'); if (b) b.focus(); });
    const csv = h('button', { class: 'btn sm', type: 'button' }, 'CSV'), json = h('button', { class: 'btn sm', type: 'button' }, 'JSON');
    csv.addEventListener('click', () => X.showOrderFile(o.id, 'csv'));
    json.addEventListener('click', () => X.showOrderFile(o.id, 'json'));
    const t = d.table, types = Object.fromEntries(Object.entries(o.fields).map(([n, s]) => [n, s.type]));
    const audit = d.audit.slice().reverse().map((a) => h('tr', null, h('td', { class: 'n', 'data-label': '#' }, String(a.id)), h('td', { 'data-label': 'When' }, day(a.ts)),
      h('td', { 'data-label': 'What' }, a.event + (a.undoes ? ' of #' + a.undoes : '')), h('td', { 'data-label': 'State' }, a.state || '—'), h('td', { class: 'w', 'data-label': 'Note' }, a.note || '—')));
    put(root,
      h('div', { class: 'head or-ohead' }, back, h('h1', { class: 'title' }, o.title), stateMark(o.state),
        prog ? h('span', { class: 'dim small nw' }, prog, ' ', barOf(frac, prog)) : (o.state === 'draft' ? h('span', { class: 'dim small' }, 'not applied yet: nothing is queued') : null),
        h('span', { class: 'sp' }), h('span', { class: 'or-hacts' }, undo, edit, act)),
      S.detailError ? h('div', { class: 'notice warn' }, h('p', null, st('warn', 'Not read'), ' ', S.detailError)) : null,
      o.state === 'stopped' ? h('div', { class: 'notice stop' }, h('p', null, st('stop', 'Stopped'), ' A safety stop code ended this order\'s reading. It waits for Alex; this page does not start it again.')) : null,
      h('p', { class: 'dim sec or-q2' }, o.question, ' · ', d.forecast_lines[0] || ''),
      h('div', { class: 'or-od' },
        h('section', { class: 'panel', 'aria-labelledby': 'or-d1' }, h('h2', { id: 'or-d1' }, h('span', { class: 'code' }, '01'), 'Trace · last ' + tr.steps.length + ' steps' + (tr.last_read_at ? ' · last page read ' + P.when(tr.last_read_at, d.generated_at) : '')),
          tr.steps.length ? h('div', { class: 'tscroll or-scroll', tabindex: 0, role: 'region', 'aria-label': 'The order\'s last pages, scrolls' }, X.stack(h('table', { class: 't stack' }, h('thead', null, h('tr', null, ['Time', 'Host', 'Step', 'Result'].map((x) => h('th', null, x)))), h('tbody', null, traceBody))))
            : h('p', { class: 'empty' }, o.state === 'draft' ? 'Nothing to trace: apply the order and the explorer\'s next run reads its pages.' : 'The explorer has not read a page for this order yet.')),
        h('section', { class: 'panel', 'aria-labelledby': 'or-d2' }, h('h2', { id: 'or-d2' }, h('span', { class: 'code' }, '02'), 'Losses · this order · ' + losses.days + ' days'),
          losses.lost.lines.length ? h('div', { class: 'or-lost' }, losses.lost.records ? h('p', null, h('strong', null, plural(losses.lost.records, 'record', 'records') + ' lost to detectors, over all its pages')) : null,
            losses.lost.lines.map((l) => h('p', { class: 'small' }, l))) : null,
          losses.causes.length ? h('div', { class: 'tscroll' }, X.stack(h('table', { class: 't stack' }, h('thead', null, h('tr', null, h('th', null, 'Cause'), h('th', { class: 'n' }, 'Pages'), h('th', { class: 'n' }, 'Share · 95%'))), h('tbody', null, lossBody))))
            : h('p', { class: 'empty' }, losses.pages ? (losses.lost.lines.length ? 'No other cause in ' + n0(losses.pages) + ' pages.' : 'Nothing lost in ' + n0(losses.pages) + ' pages.') : 'No page read in this window (n=0).'),
          h('p', { class: 'dim small' }, 'n = ' + n0(losses.pages) + ' pages. A share of fewer than ' + losses.min_n + ' pages has no interval. Request causes are named as in ', h('span', { class: 'mono' }, 'ninshubur score --losses'), '.'))),
      h('section', { class: 'panel full', 'aria-labelledby': 'or-d3' },
        h('h2', { id: 'or-d3', class: 'or-h2' }, h('span', { class: 'code' }, '03'), 'Records · ' + n0(t.total) + ' · held, Tier 3 · fields as columns', h('span', { class: 'sp' }), csv, json),
        fillBox(o, d.fill),
        t.rows.length ? X.orderTable({ ...t, rows: S.recAll ? t.rows : t.rows.slice(0, REC_SHOWN) }, types) : h('p', { class: 'empty' }, X.allLeftOut(t) ? X.allLeftOut(t) : 'No record yet. Records from this order appear here and in Results, under the order picker.'),
        t.rows.length > REC_SHOWN ? more : null,
        t.total > t.rows.length ? h('p', { class: 'dim small' }, 'The first ' + n0(t.rows.length) + ' of ' + n0(t.total) + ' can be shown here; CSV and JSON hold them all.') : null,
        X.detectorNotes(t),
        X.leftOutRows(t, types)),
      h('section', { class: 'panel full', 'aria-labelledby': 'or-d4' }, h('h2', { id: 'or-d4' }, h('span', { class: 'code' }, '04'), 'Changes · from the audit log'),
        audit.length ? h('div', { class: 'tscroll' }, X.stack(h('table', { class: 't stack' }, h('thead', null, h('tr', null, ['#', 'When', 'What', 'State', 'Note'].map((x, i) => h('th', { class: i ? '' : 'n' }, x)))), h('tbody', null, audit))))
          : h('p', { class: 'empty' }, 'No change logged for this order.')));
  }

  /* ---- when the page shows ---- */
  function visible(page) {
    if (page !== 'orders') { hideToast(); return; }
    if (!S.loaded && !S.loading) loadList();
    else if (S.view === 'list') loadList();
    else if (S.view === 'order') loadOne(S.id);
  }
  const t = h('div', { class: 'or-toast', id: 'or-toast', role: 'status', 'aria-live': 'polite', hidden: true });
  document.body.append(t);
  document.addEventListener('ninshubur:page', (e) => visible(e.detail));
  visible(X.current());
})();
