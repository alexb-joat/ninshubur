// SPDX-License-Identifier: Apache-2.0
// SPDX-FileCopyrightText: 2026 Alex Bubnov
/* The page's writes. Every one is two steps, and the first writes nothing: the server is asked "what would this change?" (confirm: false),
   the answer is shown, and only the button that says what it does sends confirm: true. Esc or Cancel leaves everything as it was.
   Text from the server goes in as text nodes, never as markup. */
'use strict';
(() => {
  const P = window.NinshuburPage;
  if (!P) return;
  const { h, put, st } = P;
  const $ = (id) => document.getElementById(id);

  async function post(path, payload) {
    try {
      const r = await fetch(path, { method: 'POST', credentials: 'same-origin', headers: { 'Content-Type': 'application/json', 'X-Ninshubur-Token': P.TOKEN }, body: JSON.stringify(payload) });
      let body = {};
      try { body = await r.json(); } catch (e) { if (r.ok) throw e; body = {}; }
      return { ok: r.ok, status: r.status, body };
    } catch (e) {
      return P.noAnswer(payload, 'Ninshubur\'s server did not answer; nothing was written.');
    }
  }

  /* ---- the confirm dialog: preview first, then the one button that does it ---- */
  function flow(opts) {
    const dlg = $('dlg'), mine = P.claim();
    const title = $('dlg-h'), body = $('dlg-body'), acts = $('dlg-acts');
    let input = null, wrap = null, timer = null, busy = false, asked = 0;
    const linesEl = h('div');
    const close = () => { if (dlg.open) dlg.close(); };
    const cancel = h('button', { class: 'btn', type: 'button' }, 'Cancel');
    cancel.addEventListener('click', close);
    const go = h('button', { class: 'btn ' + (opts.danger ? 'kill' : 'pri'), type: 'button', disabled: true }, opts.confirmText);
    const payload = (confirm) => ({ ...opts.payload(input ? input.value : ''), confirm });
    const show = (res) => {
      const b = res.body || {};
      title.textContent = b.title || opts.title;
      const kids = [];
      if (b.error) kids.push(h('p', null, P.verdict(b), ' ', b.error));
      for (const line of b.lines || []) kids.push(h('p', null, line));
      if (b.written === false && !b.error && !b.nothing) kids.push(h('p', { class: 'dim' }, 'Nothing is written yet.'));
      put(linesEl, kids);
    };
    const preview = async () => {
      const seq = ++asked;
      go.disabled = true;
      const res = await post(opts.path, payload(false));
      if (seq !== asked || !mine()) return; // typed on, pressed, or another dialog since then
      show(res);
      go.disabled = !(res.ok && res.body && res.body.written === false && !res.body.nothing);
    };
    go.addEventListener('click', async () => {
      if (busy) return;
      busy = true;
      go.disabled = true;
      clearTimeout(timer); // no preview may replace what the press answers
      asked++;
      if (input) input.disabled = true;
      const res = await post(opts.path, payload(true));
      busy = false;
      if (mine()) {
        show(res);
        const closeBtn = h('button', { class: 'btn pri', type: 'button' }, 'Close');
        closeBtn.addEventListener('click', close);
        put(acts, closeBtn);
        closeBtn.focus();
      }
      if ((res.ok && res.body.written) || res.body.unknown) {
        if (opts.done) opts.done();
        P.load();
      }
    });
    if (opts.field) {
      input = h('input', { class: 'v', type: 'text', maxlength: 300, 'aria-label': opts.field, placeholder: opts.placeholder || '' });
      input.style.width = '100%';
      wrap = h('p', null, h('label', null, opts.field, h('br'), input));
      input.addEventListener('input', () => { clearTimeout(timer); timer = setTimeout(preview, 250); });
    }
    title.textContent = opts.title;
    put(linesEl, h('p', { class: 'dim' }, 'Reading what would change…'));
    put(body, wrap ? [wrap, linesEl] : [linesEl]);
    put(acts, cancel, go);
    if (!dlg.open) dlg.showModal();
    preview();
  }

  /* ---- stop and resume all fetching ---- */
  function stopFlow() {
    flow({ title: 'Stop all fetching?', path: '/api/stop', payload: (v) => ({ reason: v }), confirmText: '■ Stop all fetching', danger: true,
      field: 'Why (kept in the file and the policy log)', placeholder: 'for example: going away, or testing a source' });
  }
  function resumeFlow() {
    flow({ title: 'Resume fetching?', path: '/api/resume', payload: () => ({}), confirmText: 'Resume fetching' });
  }
  let stopShown = null;
  function stopButton(d) {
    const key = d.stop.active ? 'resume' : 'stop';
    if (stopShown !== key) {
      stopShown = key;
      const b = d.stop.active ? h('button', { class: 'btn pri', type: 'button' }, 'Resume fetching') : h('button', { class: 'btn kill', type: 'button' }, '■ Stop all fetching');
      b.addEventListener('click', d.stop.active ? resumeFlow : stopFlow);
      put($('stopwrap'), b);
    }
    const slot = $('resume-slot');
    if (slot && !slot.firstChild) {
      const r = h('button', { class: 'btn pri', type: 'button' }, 'Resume fetching');
      r.addEventListener('click', resumeFlow);
      slot.append(r);
    }
  }

  /* ---- one source ---- */
  function sourceButtons(r) {
    const act = (action, label) => {
      const b = h('button', { class: 'btn sm', type: 'button' }, label);
      b.addEventListener('click', () => flow({ title: (action === 'pause' ? 'Pause ' : 'Resume ') + r.name + '?', path: '/api/source', payload: () => ({ name: r.name, action }),
        confirmText: action === 'pause' ? 'Pause ' + r.name : 'Resume ' + r.name }));
      return b;
    };
    if (!r.enabled) return [act('resume', 'Resume…')];
    if ((r.fetchable || r.admitted === false) && !r.hand_off_only) return [act('pause', 'Pause…')];
    return [];
  }

  /* ---- the explorer's breaker ---- */
  function explorerButtons(d) {
    const e = d.explorer;
    if (!e.available || !['breaker_open', 'stopped'].includes(e.state)) return [];
    const b = h('button', { class: 'btn sm', type: 'button' }, 'Close the breaker…');
    b.addEventListener('click', () => flow({ title: 'Close the breaker?', path: '/api/breaker', payload: () => ({}), confirmText: 'Close the breaker' }));
    return [b];
  }

  /* ---- settings: type a value, see what it would change, apply, undo ---- */
  const edits = {}; // key -> the text typed, only where it differs from the value now
  let preview = null; // the server's answer for the edits: {ok, body, sent}, sent being the edits it was asked about
  let sending = null; // the edits of an apply that is on its way
  let result = null; // what the last apply said, or that its answer is not known
  let barEl = null, timer = null, seq = 0;

  const fmt = (v) => (v === null || v === undefined ? '—' : String(v));
  const count = () => Object.keys(edits).length;
  /* The saved value typed back is no edit, except while an apply is about to replace it. */
  function edit(key, v, cur) {
    if (v === cur && !(sending && Object.prototype.hasOwnProperty.call(sending, key))) delete edits[key]; else edits[key] = v;
  }

  function valueCell(x) {
    const cur = fmt(x.value);
    const input = h('input', { class: 'v', type: 'text', inputmode: 'decimal', value: Object.prototype.hasOwnProperty.call(edits, x.key) ? edits[x.key] : cur,
      'aria-label': 'new value for ' + x.key, 'data-key': x.key, spellcheck: 'false', autocomplete: 'off' });
    input.addEventListener('input', () => {
      const v = input.value.trim();
      edit(x.key, v, cur);
      result = null;
      schedule();
    });
    return input;
  }

  /* A proposal's Preview button puts the proposed value in the box and asks the server what it would change, the same as
     typing it. A second press takes it back out (and says so on the button). */
  function proposeButton(x) {
    const value = String(x.proposal.proposed);
    const b = h('button', { class: 'btn sm', type: 'button', 'data-propose': x.key, 'data-value': value, 'aria-pressed': 'false' }, 'Preview');
    b.addEventListener('click', () => {
      const on = edits[x.key] === value;
      edit(x.key, on ? fmt(x.value) : value, fmt(x.value));
      document.querySelectorAll('input.v[data-key]').forEach((el) => {
        if (el.dataset.key === x.key) el.value = on ? fmt(x.value) : value;
      });
      result = null;
      schedule();
      if (!on && barEl) barEl.scrollIntoView({ block: 'nearest' });
    });
    syncOne(b);
    return b;
  }

  function syncOne(b) {
    const on = edits[b.dataset.propose] === b.dataset.value;
    b.setAttribute('aria-pressed', on ? 'true' : 'false');
    b.textContent = on ? 'In preview · remove' : 'Preview';
    b.setAttribute('aria-label', (on ? 'Remove from the preview: ' : 'Preview ') + b.dataset.propose + ' = ' + b.dataset.value);
  }

  function syncProposals() {
    document.querySelectorAll('button[data-propose]').forEach(syncOne);
  }

  function schedule() {
    clearTimeout(timer);
    syncProposals();
    P.setPending(count());
    if (!count()) { preview = null; renderBar(); return; }
    renderBar();
    const mine = ++seq;
    timer = setTimeout(async () => {
      const sent = { ...edits };
      const res = await post('/api/settings', { changes: sent, confirm: false });
      if (mine !== seq) return;
      preview = { ...res, sent };
      const real = res.ok && res.body.changes ? res.body.changes.filter((c) => !c.unchanged).length : 0;
      P.setPending(res.ok ? real : count());
      marks();
      renderBar();
    }, 250);
  }

  function marks() {
    const refused = preview && !preview.ok ? ((preview.body && preview.body.refusals) || [preview.body && preview.body.error || '']).join(' ') : '';
    document.querySelectorAll('input.v[data-key]').forEach((el) => {
      const bad = !!refused && Object.prototype.hasOwnProperty.call(edits, el.dataset.key) && refused.includes(el.dataset.key);
      if (bad) el.setAttribute('aria-invalid', 'true'); else el.removeAttribute('aria-invalid');
    });
  }

  function discard() {
    for (const k of Object.keys(edits)) delete edits[k];
    preview = null;
    result = null;
    seq++;
    syncProposals();
    P.setPending(0);
    P.redraw('s5');
    P.render();
  }

  async function apply() {
    const rows = preview && preview.ok && preview.body.changes ? preview.body.changes.filter((c) => !c.unchanged) : [];
    if (!rows.length || sending) return;
    const expect = {};
    for (const c of rows) expect[c.key] = c.old;
    const sent = sending = preview.sent; // what the preview shows, not a value typed since
    renderBar();
    const res = await post('/api/settings', { changes: sent, expect, confirm: true });
    clearTimeout(timer);
    seq++;
    if (res.ok && res.body.written) {
      for (const k of Object.keys(sent)) if (edits[k] === sent[k]) delete edits[k];
      preview = null;
      result = res.body;
      const at = document.activeElement && document.activeElement.dataset && document.activeElement.dataset.key; // the box being typed in
      P.setPending(count());
      P.redraw('s5');
      await P.load();
      sending = null;
      P.render();
      if (count()) schedule(); // a value typed since the press waits for its own apply
      if (P.focusLost()) {
        const el = [...document.querySelectorAll('input.v[data-key]')].find((x) => x.dataset.key === at) || barEl && barEl.querySelector('button');
        if (el) el.focus();
      }
    } else {
      if (!res.body.unknown) { sending = null; preview = res; marks(); renderBar(); return; }
      const before = P.state;
      await P.load();
      sending = null;
      // "Applied" only when the settings were read again and every value asked for is there
      const now = P.state === before ? [] : P.state.settings.learnable;
      const held = rows.every((c) => now.some((x) => x.key === c.key && fmt(x.value) === fmt(c.new)));
      if (held) for (const k of Object.keys(sent)) if (edits[k] === sent[k]) delete edits[k];
      preview = null;
      result = held ? { title: 'Applied', lines: ['No answer came, but the settings were read again and hold these values.'] }
        : { unknown: true, title: 'Not known', lines: [res.body.error] };
      schedule(); // the edits that are left get a new preview, and with it Apply
    }
  }

  function undo(id) {
    flow({ title: 'Undo apply #' + id + '?', path: '/api/settings/undo', payload: () => ({ id }), confirmText: 'Undo apply #' + id,
      done: () => { result = null; renderBar(); } }); // the bar's "Applied as #…" is over
  }

  function renderBar() {
    const el = barEl && document.body.contains(barEl) ? barEl : $('s5-bar');
    if (!el) return;
    const was = el.contains(document.activeElement) && document.activeElement.textContent; // a redraw keeps the focus on its button
    barEl = el; fillBar(el);
    const same = was && [...el.querySelectorAll('button')].find((b) => b.textContent === was);
    if (same) same.focus();
  }

  function fillBar(el) {
    const d = P.state;
    const kids = [];
    if (result) {
      kids.push(h('p', { class: 'preview', role: result.unknown ? 'alert' : 'status' }, st(result.unknown ? 'warn' : 'ok', result.title), h('span', { class: 'dim' }, (result.lines || []).slice(-1)[0] || '')));
    }
    if (count()) {
      if (!preview) kids.push(h('div', { class: 'preview' }, h('span', { class: 'dim' }, 'Checking what would change…')));
      else if (preview.ok && preview.body.changes) {
        const rows = preview.body.changes.filter((c) => !c.unchanged);
        const disc = h('button', { class: 'btn sm', type: 'button' }, 'Discard');
        disc.addEventListener('click', discard);
        const go = h('button', { class: 'btn pri sm', type: 'button', disabled: rows.length && !sending ? null : true }, sending ? 'Applying…' : rows.length ? 'Apply ' + rows.length + (rows.length === 1 ? ' change' : ' changes') : 'Nothing to apply');
        go.addEventListener('click', apply);
        kids.push(h('div', { class: 'preview', role: 'group', 'aria-label': 'Preview of the settings changes' },
          rows.map((c) => [h('span', { class: 'mono' }, c.key), h('span', null, 'now ', h('b', null, fmt(c.old)), ' (' + c.old_source + ') → would be ', h('b', null, fmt(c.new)))]),
          h('span', { class: 'dim' }, 'nothing is written yet'), disc, go));
      } else {
        const disc = h('button', { class: 'btn sm', type: 'button' }, 'Discard');
        disc.addEventListener('click', discard);
        kids.push(h('div', { class: 'preview', role: 'alert' }, st('warn', 'Cannot apply'), h('span', null, (preview.body && preview.body.error) || 'The server refused the preview.'), disc));
      }
    }
    if (d && d.settings.undo_id && !count()) {
      const u = h('button', { class: 'btn sm', type: 'button' }, 'Undo apply #' + d.settings.undo_id + '…');
      u.addEventListener('click', () => undo(d.settings.undo_id));
      kids.push(u);
    }
    put(el, kids);
  }

  function settingsBar() {
    barEl = h('div', { id: 's5-bar', class: 'bar', 'aria-live': 'polite' });
    fillBar(barEl);
    return barEl;
  }

  window.NinshuburWrites = {
    sourceButtons, explorerButtons, valueCell, settingsBar, proposeButton,
    after(d) {
      stopButton(d);
      // A value someone else changed (the command line, another tab) is no longer an edit of ours.
      const same = d.settings.learnable.filter((x) => Object.prototype.hasOwnProperty.call(edits, x.key) && edits[x.key] === fmt(x.value) && !(sending && x.key in sending));
      for (const x of same) delete edits[x.key];
      if (same.length) schedule(); // the count on the map, and the preview of what is left
      renderBar();
    },
  };
  if (P.state) P.render();
})();
