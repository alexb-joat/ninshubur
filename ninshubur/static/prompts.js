// SPDX-License-Identifier: Apache-2.0
// SPDX-FileCopyrightText: 2026 Alex Bubnov
/* The Prompts page: edit a profile's qualify: block, see the change line by line, try it beside the saved question on companies
   you already decided, then apply it (preview → confirm) or undo the last change. Nothing is written until a dialog's button says
   so. Text from the server and the model goes in as text nodes, never as markup. */
'use strict';
(() => {
  const P = window.NinshuburPage, X = window.NinshuburPanels;
  const root = document.getElementById('pg-prompts');
  if (!P || !X || !root) return;
  const { h, put, st } = P;
  const plural = (n, one, many) => n + ' ' + (n === 1 ? one : many);

  const S = {
    loaded: false, loading: false, error: '', profiles: [], profile: '', defaults: ['yes', 'no', 'unsure'],
    saved: null, form: null, base: null, // the file's block, the form, and the block the form started from
    drafts: {}, // profile -> {form, base}, only where something was typed
    preview: null, previewing: false, previewSeq: 0,
    tried: null, info: null, rows: [], running: false, runningKey: null, tryError: '', filter: 'all', samples: 'decided',
  };

  /* ---- the block, as the form holds it and as the server reads it ---- */
  const lab = (v) => (v === true ? 'yes' : v === false ? 'no' : String(v));
  const fromBlock = (b) => ({
    question: (b && b.question) || '', subject: (b && b.subject) || 'company',
    labels: ((b && b.labels) || S.defaults).map(lab).join(', '),
    must: [...((b && b.must) || [])].map(String), must_not: [...((b && b.must_not) || [])].map(String),
  });
  const labelsOf = (f) => f.labels.split(',').map((x) => x.trim()).filter(Boolean);
  const rules = (xs) => xs.map((x) => x.trim()).filter(Boolean);
  function toBlock(f) {
    const had = (k) => !!S.saved && Object.prototype.hasOwnProperty.call(S.saved, k);
    const b = { question: f.question.trim() };
    if (had('subject') || f.subject.trim() !== 'company') b.subject = f.subject.trim();
    const labels = labelsOf(f);
    if (had('labels') || labels.join(',') !== S.defaults.join(',')) b.labels = labels;
    if (had('must') || rules(f.must).length) b.must = rules(f.must);
    if (had('must_not') || rules(f.must_not).length) b.must_not = rules(f.must_not);
    return b;
  }
  const norm = (b) => ({
    question: String((b && b.question) || '').trim(), subject: String((b && b.subject) || 'company').trim(),
    labels: ((b && b.labels) || S.defaults).map(lab), must: rules(((b && b.must) || []).map(String)), must_not: rules(((b && b.must_not) || []).map(String)),
  });
  const formOf = (f) => JSON.stringify(norm({ ...f, labels: labelsOf(f) }));
  const FIELDS = ['question', 'subject', 'labels', 'must', 'must_not'];
  function changed() {
    if (!S.form) return [];
    const a = norm(toBlock(S.form)), b = norm(S.saved);
    return FIELDS.filter((k) => JSON.stringify(a[k]) !== JSON.stringify(b[k]));
  }
  /* The question was saved elsewhere (another tab, an editor) after this edit was started: nothing is applied until the person
     has seen the edit against the question the file holds now. */
  const stale = () => changed().length > 0 && JSON.stringify(norm(S.base)) !== JSON.stringify(norm(S.saved));
  function rebase() {
    S.base = S.saved;
    if (changed().length) S.drafts[S.profile] = { form: S.form, base: S.base }; else delete S.drafts[S.profile];
  }
  /* An apply was written: that block is the saved question from now on, and words typed since the press are an edit of it. */
  function applied(name, block) {
    const kept = S.drafts[name];
    if (kept && formOf(kept.form) === JSON.stringify(norm(block))) delete S.drafts[name]; else if (kept) kept.base = block;
    if (name === S.profile) { S.saved = S.base = block; drawHead(); drawPreview(); }
    load(S.profile);
  }
  /* The server refused because the file holds another question than the edit started from, and sent that question along. */
  function savedElsewhere(name, res) {
    if (res.ok || !res.body || res.body.saved === undefined) return false;
    if (name !== S.profile) return true; // that profile is read again when it is picked
    S.saved = res.body.saved;
    if (!changed().length) rebase();
    S.preview = null;
    markChanged(); drawHead(); drawPreview(); drawTryHead();
    return true;
  }

  /* ---- loading ---- */
  let loadSeq = 0;
  async function load(profile) {
    const seq = ++loadSeq; // a newer pick asked again: the older answer belongs to a profile that is no longer shown
    S.loading = true;
    const list = await X.get('/api/qualify');
    if (seq !== loadSeq) return;
    if (!list.ok) { S.error = list.body.error || 'The prompt editor could not be read.'; S.loading = false; S.loaded = true; draw(); return; }
    S.profiles = list.body.profiles || [];
    S.defaults = list.body.labels_default || S.defaults;
    S.profile = S.profiles.includes(profile) ? profile : (S.profiles.includes(S.profile) ? S.profile : S.profiles[0] || '');
    S.error = S.profiles.length ? '' : 'No profile yet: add one to profiles.yaml, then reload this page.';
    if (S.profile) {
      const one = await X.get('/api/qualify?profile=' + encodeURIComponent(S.profile));
      if (seq !== loadSeq) return;
      if (!one.ok) S.error = one.body.error || 'The profile could not be read.';
      else {
        S.saved = one.body.block || null;
        const kept = S.drafts[S.profile];
        S.form = kept ? kept.form : fromBlock(S.saved);
        S.base = kept ? kept.base : S.saved;
        if (!changed().length || !stale()) rebase();
      }
    }
    S.loading = false;
    S.loaded = true;
    S.preview = null;
    draw();
    schedulePreview(0);
  }
  function pickProfile(name) {
    if (name === S.profile) return;
    S.profile = name;
    S.saved = null; S.form = null; S.tried = null; S.rows = []; S.info = null; S.tryError = '';
    S.preview = null; S.previewSeq++;
    draw();
    load(name);
  }

  /* ---- the diff preview, asked a moment after each edit ---- */
  let timer = null;
  function schedulePreview(ms) {
    clearTimeout(timer);
    timer = setTimeout(askPreview, ms === undefined ? 350 : ms);
  }
  async function askPreview() {
    if (!S.form || !S.profile) return;
    if (!changed().length || stale()) { S.preview = null; S.previewing = false; drawPreview(); drawHead(); return; }
    const seq = ++S.previewSeq;
    S.previewing = true;
    drawPreview();
    const name = S.profile;
    const res = await X.post('/api/qualify/preview', { profile: name, block: toBlock(S.form), saved: S.base });
    if (seq !== S.previewSeq) return;
    S.previewing = false;
    if (savedElsewhere(name, res)) return;
    S.preview = res;
    drawPreview();
  }
  const validEdit = () => !!(S.preview && S.preview.ok && !S.preview.body.nothing);
  const canTry = () => !S.running && !!S.form && (!changed().length ? !!S.saved : validEdit());

  /* ---- drawing ---- */
  const els = {};
  function draw() {
    if (!S.loaded) { put(root, h('p', { class: 'empty sec' }, 'Reading the profiles…')); return; }
    els.head = h('div', { class: 'head' });
    els.form = h('div', { id: 'p1-body' });
    els.preview = h('div', { id: 'p2-body' });
    els.tryH = h('span');
    els.tryBody = h('div', { id: 'p3-body' });
    els.guard = h('div', { id: 'p4-body' });
    const panel = (code, id, title, body) => h('section', { class: 'panel', 'aria-labelledby': id }, h('h2', { id }, h('span', { class: 'code' }, code), title), body);
    put(root,
      els.head,
      S.error ? h('div', { class: 'notice warn' }, h('p', null, st('warn', 'Not read'), ' ', S.error)) : null,
      h('div', { class: 'pp-lay' },
        h('div', { class: 'pp-col' }, panel('P1', 'p1-h', 'Qualify · what the model is asked about each company', els.form)),
        h('div', { class: 'pp-col' },
          panel('P2', 'p2-h', 'Preview · profiles.yaml · ' + (S.profile || '—') + '.qualify', els.preview),
          panel('P3', 'p3-h', els.tryH, els.tryBody))),
      h('section', { class: 'panel full', 'aria-labelledby': 'p4-h' }, h('h2', { id: 'p4-h' }, h('span', { class: 'code' }, 'P4'), 'Guardrails · read-only on this page'), els.guard));
    drawHead(); drawForm(); drawPreview(); drawTry(); drawGuard();
  }

  function drawHead() {
    if (!els.head) return;
    const n = changed().length, held = els.undo && document.activeElement === els.undo;
    const undo = els.undo = h('button', { class: 'btn sm', type: 'button', disabled: !S.profile }, 'Undo last change…');
    undo.addEventListener('click', undoFlow);
    put(els.head,
      h('h1', { class: 'title' }, 'Prompts'),
      S.profiles.length ? X.profileSelect(S.profiles, S.profile, pickProfile) : null,
      n ? h('span', { class: 'chip info' }, plural(n, 'change', 'changes') + ', not saved') : null,
      h('span', { class: 'dim small' }, 'preview → confirm → write, with a backup, an audit line and undo'),
      h('span', { class: 'sp' }), undo);
    if (held) undo.focus();
  }

  function input(key, props) {
    const tag = props && props.rows ? 'textarea' : 'input';
    const el = h(tag, { class: 'inp', ...(tag === 'input' ? { type: 'text' } : {}), ...props });
    el.value = S.form[key];
    el.addEventListener('input', () => { S.form[key] = el.value; edited(); });
    return el;
  }
  function list(key, label) {
    const box = h('div', { class: 'pp-list' });
    const fill = (focusAt) => {
      const rowsEl = S.form[key].map((v, i) => {
        const el = h('input', { class: 'inp', type: 'text', maxlength: 300, 'aria-label': label + ' rule ' + (i + 1) });
        el.value = v;
        el.addEventListener('input', () => { S.form[key][i] = el.value; edited(); });
        const x = h('button', { class: 'pp-x', type: 'button', 'aria-label': 'Remove ' + label.toLowerCase() + ' rule ' + (i + 1) }, '✕');
        x.addEventListener('click', () => { S.form[key].splice(i, 1); fill(-1); edited(); });
        return h('div', { class: 'row' }, el, x);
      });
      const add = h('button', { class: 'btn sm', type: 'button' }, '+ add');
      add.addEventListener('click', () => { S.form[key].push(''); fill(S.form[key].length - 1); });
      put(box, rowsEl, h('div', null, add));
      if (typeof focusAt === 'number' && focusAt >= 0) box.querySelectorAll('input')[focusAt].focus();
      else if (focusAt === -1) add.focus();
    };
    fill(null);
    return h('div', { class: 'f', role: 'group', 'aria-label': label }, label, box);
  }
  function drawForm() {
    if (!els.form) return;
    if (!S.form) { put(els.form, h('p', { class: 'empty' }, S.profile ? 'Reading the question…' : 'No profile to edit.')); return; }
    els.inputs = {
      subject: input('subject', { maxlength: 40, 'aria-describedby': 'p1-note' }),
      labels: input('labels', { maxlength: 140, 'aria-describedby': 'p1-note' }),
      question: input('question', { rows: 3, maxlength: 400 }),
    };
    put(els.form, h('div', { class: 'pp-form' },
      S.saved ? null : h('p', { class: 'dim' }, 'This profile has no question yet; the one you write here is checked like any other.'),
      h('div', { class: 'pp-two' },
        h('label', { class: 'f' }, 'Subject', els.inputs.subject),
        h('label', { class: 'f' }, 'Labels · the first is the yes answer', els.inputs.labels)),
      h('label', { class: 'f' }, 'Question', els.inputs.question),
      list('must', 'Must'), list('must_not', 'Must not'),
      h('p', { class: 'dim small', id: 'p1-note' }, 'Checked by the same loader as ', h('span', { class: 'mono' }, 'ninshubur qualify'),
        ': unknown keys are refused; labels list 2 to 5 answers (lower-case, commas between them), the first is the yes answer.')));
    markChanged();
  }
  function markChanged() {
    if (!els.inputs) return;
    const c = changed();
    for (const k of ['subject', 'labels', 'question']) els.inputs[k].classList.toggle('on', c.includes(k));
  }
  function edited() {
    if (changed().length) S.drafts[S.profile] = { form: S.form, base: S.base }; else rebase();
    markChanged();
    drawHead();
    S.previewing = true;
    drawPreview();
    schedulePreview();
    drawTryHead();
  }

  function diffLines(text) {
    const out = [];
    for (const line of String(text || '').split('\n')) {
      if (line.startsWith('---') || line.startsWith('+++') || line.startsWith('\\') || line === '') continue;
      if (line.startsWith('@@')) out.push(h('div', { class: 'hunk' }, line));
      else if (line[0] === '+') out.push(h('div', { class: 'add' }, line.slice(1)));
      else if (line[0] === '-') out.push(h('div', { class: 'del' }, line.slice(1)));
      else out.push(h('div', { class: 'ctx' }, line.slice(1)));
    }
    return out;
  }
  function drawPreview() {
    if (!els.preview) return;
    const n = changed().length, held = els.apply && document.activeElement === els.apply;
    let body;
    if (!S.form) body = h('p', { class: 'empty' }, '—');
    else if (!n) body = h('p', { class: 'empty' }, 'No change yet. Edit the question on the left; the change shows here line by line before anything is written.');
    else if (stale()) {
      const compare = h('button', { class: 'btn sm', type: 'button' }, 'Compare with the saved question');
      compare.addEventListener('click', () => { rebase(); S.previewing = true; drawPreview(); schedulePreview(0); });
      body = h('div', { role: 'status' }, h('p', null, st('warn', 'Saved elsewhere'), ' The saved question of ' + S.profile + ' changed after you started this edit. Your edit is still in the boxes.'),
        h('p', null, compare), h('p', { class: 'dim small' }, 'Discard loads the saved question instead.'));
    } else if (S.previewing || !S.preview) body = h('p', { class: 'empty' }, 'Reading the change…');
    else if (!S.preview.ok) {
      const b = S.preview.body || {};
      const why = b.refusals && b.refusals.length ? b.refusals : [b.error || 'The change could not be checked.'];
      body = h('div', null, h('p', null, st('stop', 'Not valid yet')), h('ul', { class: 'attempts' }, why.map((w) => h('li', null, w))));
    } else if (S.preview.body.nothing) body = h('p', { class: 'empty' }, 'The saved question already reads exactly like this; the file is left as it is.');
    else body = h('div', { class: 'pp-diff', role: 'region', 'aria-label': 'What changes in profiles.yaml', tabindex: 0 }, diffLines(S.preview.body.diff));
    const discard = h('button', { class: 'btn', type: 'button', disabled: !n }, 'Discard');
    discard.addEventListener('click', () => { S.form = fromBlock(S.saved); rebase(); S.preview = null; drawForm(); drawHead(); drawPreview(); drawTryHead(); });
    const tryB = h('button', { class: 'btn', type: 'button', disabled: !canTry() }, 'Try it');
    tryB.addEventListener('click', tryFlow);
    const apply = els.apply = h('button', { class: 'btn pri', type: 'button', disabled: !(n && validEdit()) }, 'Apply…');
    apply.addEventListener('click', applyFlow);
    put(els.preview, body, h('div', { class: 'bar' },
      h('span', { class: 'dim small' }, 'Nothing is written yet. Apply keeps a backup and can be undone.'), h('span', { class: 'sp' }), discard, tryB, apply));
    if (held && !apply.disabled) apply.focus();
  }

  /* ---- apply and undo, each preview → confirm ---- */
  function counts(diff) {
    let add = 0, del = 0;
    for (const l of String(diff || '').split('\n')) {
      if (l.startsWith('+') && !l.startsWith('+++')) add++;
      else if (l.startsWith('-') && !l.startsWith('---')) del++;
    }
    return h('p', { class: 'dim' }, plural(add, 'line', 'lines') + ' added, ' + plural(del, 'line', 'lines') + ' removed, all inside the qualify: block (the diff is on the page behind this).');
  }
  function applyFlow() {
    const name = S.profile, block = toBlock(S.form);
    X.ask({
      title: 'Change the question of ' + name + '?', path: '/api/qualify', payload: { profile: name, block, saved: S.base },
      confirm: (b) => ({ expect: b.before }), confirmText: 'Apply the change', extra: (b) => counts(b.diff), refused: (res) => savedElsewhere(name, res),
      reread: () => load(S.profile), back: () => (els.apply.disabled ? els.undo : els.apply),
      done: (res) => { if (savedElsewhere(name, res)) return; if (res.ok && res.body.written) applied(name, block); },
    });
  }
  function undoFlow() {
    const name = S.profile, typed = changed().length ? JSON.stringify(S.form) : null;
    X.ask({
      title: 'Undo the last change?', path: '/api/qualify/undo', payload: {}, confirm: (b) => ({ id: b.id }),
      confirmText: (b) => (b.id ? 'Undo change #' + b.id : 'Undo'),
      extra: (b) => (typed && b.profile === name ? h('p', null, st('warn', 'Your edit on this page'), ' is replaced by the question the file holds after the undo.')
        : S.drafts[b.profile] ? h('p', null, 'Your edit of ' + b.profile + ' stays, not saved.') : null),
      reread: () => load(S.profile), back: () => els.undo,
      done: (res) => {
        if (!res.ok || !res.body.written) return;
        const kept = S.drafts[name];
        if (res.body.profile === name && kept && JSON.stringify(kept.form) === typed) delete S.drafts[name]; // only the edit the dialog named
        load(S.profile);
      },
    });
  }

  /* ---- Try it ---- */
  function tryFlow() {
    if (!canTry()) return;
    const name = S.profile, block = toBlock(S.form);
    X.ask({
      title: 'Try this question?', path: '/api/tryit', payload: { profile: name, block, samples: S.samples, compare: true },
      confirmText: (b) => 'Try it on ' + plural((b.companies || []).length, 'company', 'companies'), closeOnDone: true,
      done: (res) => { if (res.ok && name === S.profile) start(res.body, block); },
    });
  }
  function start(info, block) {
    S.tried = { key: JSON.stringify(block), block, compare: !!info.compare, samples: info.samples };
    S.info = info;
    S.rows = (info.subjects || []).map((x) => ({ key: x.key, company: x.company, decided: x.decided || null, line: null }));
    S.tryError = '';
    S.filter = 'all';
    stream(info.stream, null);
  }
  async function stream(path, onlyKey) {
    S.running = true;
    S.runningKey = onlyKey;
    drawTry(); drawPreview();
    try {
      const r = await fetch(path, { cache: 'no-store', credentials: 'same-origin', headers: { 'X-Ninshubur-Token': P.TOKEN } });
      if (!r.ok) {
        let b = {};
        try { b = await r.json(); } catch (e) { b = {}; }
        S.tryError = b.error || 'The server answered ' + r.status + '.';
        return;
      }
      const reader = r.body.getReader();
      const dec = new TextDecoder();
      let buf = '';
      for (;;) {
        const { value, done } = await reader.read();
        if (done) break;
        buf += dec.decode(value, { stream: true });
        let i;
        while ((i = buf.indexOf('\n')) >= 0) { take(buf.slice(0, i), onlyKey); buf = buf.slice(i + 1); }
      }
      take(buf, onlyKey);
    } catch (e) {
      S.tryError = 'The answers stopped coming (the connection closed). Nothing was saved.';
    } finally {
      S.running = false;
      S.runningKey = null;
      drawTry(); drawPreview();
    }
  }
  function take(text, onlyKey) {
    if (!text.trim()) return;
    let line;
    try { line = JSON.parse(text); } catch (e) { return; }
    if (line.kind === 'result') {
      const row = S.rows.find((r) => r.key === line.key);
      if (!row) return;
      if (onlyKey && row.line && row.line.saved) {
        line.saved = row.line.saved;
        line.compared = true;
        line.changed = line.saved.label !== line.label;
      }
      row.line = line;
      row.decided = line.decided || row.decided;
    } else if (line.kind === 'error') S.tryError = line.message || 'The try stopped.';
    drawTry();
  }
  async function rerun(row) {
    if (S.running || !S.tried) return;
    S.running = true;
    S.runningKey = row.key;
    drawTry();
    const res = await X.post('/api/tryit', { profile: S.profile, block: S.tried.block, only: row.key, compare: false, samples: S.tried.samples, confirm: true });
    if (!res.ok || !res.body.stream) {
      S.running = false;
      S.runningKey = null;
      S.tryError = (res.body && res.body.error) || 'The row could not be asked again.';
      drawTry();
      return;
    }
    await stream(res.body.stream, row.key);
  }

  const labelClass = (label, positive) => (label === null || label === undefined ? 'none' : label === positive ? 'yes' : /unsure|maybe|unknown/.test(label) ? 'unsure' : 'no');
  const lbl = (label, positive) => h('span', { class: 'lbl ' + labelClass(label, positive) }, label === null || label === undefined ? 'no answer' : label);
  const cursor = () => h('span', { class: 'pp-cursor', role: 'img', 'aria-label': 'asking now' });
  const decidedCell = (d) => (d === 'accepted' ? h('span', { class: 'dec acc' }, '✓ accepted') : d === 'dismissed' ? h('span', { class: 'dec dis' }, '✕ dismissed') : h('span', { class: 'dim small' }, 'not decided'));
  const secs = (ms) => (typeof ms === 'number' ? (ms / 1000).toFixed(1) + ' s' : '—');
  const toks = (l) => plural((l.tokens_in || 0) + (l.tokens_out || 0), 'token', 'tokens');

  function drawTryHead() {
    if (!els.tryH) return;
    const info = S.info;
    const what = !info ? '' : info.samples === 'decided' && info.subjects && info.subjects.some((x) => x.decided)
      ? plural(info.subjects.length, 'company', 'companies') + ' you already decided · ' : plural((info.subjects || []).length, 'sample company', 'sample companies') + ' · ';
    const stale = S.tried && S.form && S.tried.key !== JSON.stringify(toBlock(S.form));
    put(els.tryH, 'Try it · ' + what + 'local model · nothing is saved', stale ? ' ' : null, stale ? h('span', { class: 'chip warn', title: 'Press Try it again to ask the wording you see now' }, 'answers are for an earlier wording') : null);
  }
  function drawTry() {
    if (!els.tryBody) return;
    drawTryHead();
    const samples = h('span', { class: 'pick' }, h('span', { class: 'dim small' }, 'Samples '),
      X.seg('Which companies Try it asks', [['decided', 'from your decisions'], ['any', 'any company with evidence']], S.samples, (v) => { S.samples = v; drawTry(); }));
    const answered = S.rows.filter((r) => r.line);
    const flips = answered.filter((r) => r.line.changed).length;
    const tools = h('div', { class: 'pp-tool' },
      S.rows.length ? X.seg('Which rows', [['all', 'All ' + S.rows.length], ['changed', 'Only changed ' + flips]], S.filter, (v) => { S.filter = v; drawTry(); }) : null,
      samples);
    if (!S.rows.length) {
      put(els.tryBody, tools, S.tryError ? h('p', { class: 'pp-err' }, st('stop', 'Stopped'), ' ', S.tryError) : null,
        h('p', { class: 'empty' }, S.running ? 'Starting…' : 'Press Try it to ask this wording about 5 companies, beside the saved question. By default they are companies you already accepted or dismissed, so you can see which version agrees with you. Answers stream in here; nothing is saved.'));
      return;
    }
    const firstOpen = S.running && !S.runningKey ? S.rows.find((r) => !r.line) : null;
    const shownRows = S.filter === 'changed' ? S.rows.filter((r) => r.line && r.line.changed) : S.rows;
    const body = shownRows.map((r) => {
      const l = r.line;
      const busy = S.runningKey === r.key || r === firstOpen;
      const saved = l && l.saved;
      const pos = l ? l.positive : null;
      let flip = null;
      if (l && l.changed) {
        const was = saved ? saved.agrees : null;  // both answers can disagree with you while differing (no → unsure)
        const now = l.agrees === null || l.agrees === undefined ? ''
          : ' · ' + (was === l.agrees ? 'still ' : 'now ') + (l.agrees ? 'agrees' : 'disagrees') + ' with you';
        flip = h('span', { class: 'meta' }, 'changed' + now);
      }
      const labels = !l
        ? (busy ? cursor() : h('span', { class: 'dim small' }, S.running ? 'waiting' : 'not asked'))
        : saved
          ? h('span', { class: 'nw' }, lbl(saved.label, saved.positive), h('span', { class: 'arrow', 'aria-label': 'then' }, '→'), busy ? cursor() : lbl(l.label, pos))
          : h('span', { class: 'nw' }, busy ? cursor() : lbl(l.label, pos), S.tried && !S.tried.compare ? h('span', { class: 'dim small' }, ' same as saved') : null);
      let why = null;
      if (l) {
        const said = l.status === 'ok' ? l.reason : (l.error || 'no usable answer');
        const from = saved && saved.from === 'stored' ? ' · saved answer read from the database, not asked again' : '';
        why = [l.status === 'ok' ? null : st('warn', 'no answer'), ' ', said || '—', h('br'), h('span', { class: 'meta' }, toks(l) + ' · ' + secs(l.ms) + from)];
      }
      const again = h('button', { class: 'btn sm', type: 'button', disabled: S.running || !S.tried, title: 'Ask this company again with the tried wording: at most two calls on the local model; nothing is saved', 'aria-label': 'Ask ' + r.company + ' again' }, '↻');
      again.addEventListener('click', () => rerun(r));
      return h('tr', { class: l && l.changed ? 'flip' : null },
        h('td', { class: 'w', 'data-label': 'Company' }, h('b', null, r.company), flip ? h('br') : null, flip),
        h('td', { 'data-label': 'You decided' }, decidedCell(r.decided)),
        h('td', { 'data-label': S.tried && S.tried.compare ? 'Saved → this edit' : 'Answer' }, labels),
        h('td', { class: 'why', 'data-label': 'Reason, this edit' }, why || (busy ? h('span', { class: 'dim small' }, 'asking…') : '')),
        h('td', { class: 'n', 'data-label': '' }, again));
    });
    const table = h('div', { class: 'tscroll' }, X.stack(h('table', { class: 't stack pp-res' },
      h('thead', null, h('tr', null, h('th', null, 'Company'), h('th', null, 'You decided'),
        h('th', null, S.tried && S.tried.compare ? 'Saved → this edit' : 'Answer'), h('th', null, 'Reason, this edit · tokens · time'), h('th', null, h('span', { class: 'dim' }, 'again')))),
      h('tbody', null, body.length ? body : h('tr', null, h('td', { colspan: 5, class: 'empty' }, 'No row changed its answer.'))))));
    put(els.tryBody, tools, table, summary(), S.tryError ? h('p', { class: 'pp-err' }, st('stop', 'Stopped'), ' ', S.tryError) : null);
  }
  function summary() {
    const done = S.rows.filter((r) => r.line);
    const pending = S.running ? S.rows.length - done.length : 0;
    const count = (pick) => { const xs = done.map(pick).filter((v) => v === true || v === false); return [xs.filter(Boolean).length, xs.length]; };
    const [ea, en] = count((r) => r.line.agrees);
    const [sa, sn] = count((r) => (r.line.saved ? r.line.saved.agrees : null));
    if (!S.rows.some((r) => r.decided)) {
      return h('p', { class: 'pp-sum dim' }, 'None of these companies has a decision of yours, so agreement can\'t be counted. Accept or dismiss companies on the ',
        h('a', { href: '#results' }, 'Results'), ' page, then try again with samples from your decisions.');
    }
    const parts = [];
    if (S.tried && S.tried.compare) parts.push('saved question ' + sa + ' of ' + sn);
    parts.push((S.tried && S.tried.compare ? 'this edit ' : 'this question ') + ea + ' of ' + en + (pending ? ' so far, ' + pending + ' running' : ''));
    return h('p', { class: 'pp-sum', title: 'Agrees: the yes answer (the first label) for a company you accepted, any other answer for one you dismissed' },
      'Agrees with your decisions: ', parts.join(' · '), '. ', h('span', { class: 'dim' }, 'n is the decided companies in this try; five companies is a quick check, not a measure.'));
  }

  /* ---- guardrails: read-only, from the page's own state ---- */
  function drawGuard() {
    if (!els.guard) return;
    const set = P.state && P.state.settings;
    if (!set) { put(els.guard, h('p', { class: 'empty' }, 'Reading the settings…')); return; }
    const groups = new Map();
    for (const g of set.guardrails || []) {
      const top = g.key.split('.')[0];
      if (!groups.has(top)) groups.set(top, []);
      groups.get(top).push(g);
    }
    const rowsEl = [...groups].map(([top, keys]) => {
      const from = {};
      for (const k of keys) from[k.source] = (from[k.source] || 0) + 1;
      return h('tr', null,
        h('td', { class: 'mono', 'data-label': 'Keys' }, top + (keys.length > 1 ? ' · ' + keys.length : '')),
        h('td', { 'data-label': 'Set by' }, Object.entries(from).map(([k, v]) => (keys.length > 1 ? k + ' (' + v + ')' : k)).join(', ')),
        h('td', { class: 'w keys', 'data-label': 'Names' }, keys.map((k) => k.key).join('  ')));
    });
    put(els.guard,
      h('p', null, 'These ', plural((set.guardrails || []).length, 'key', 'keys'), ' decide what is fetched, stored, sent or admitted, so a browser page shows them and never changes them. ',
        'Change them in config.yaml by hand (docs/settings.md), or a source with ', h('span', { class: 'mono' }, 'ninshubur sources add / enable / disable'), '; ',
        h('span', { class: 'mono' }, 'ninshubur settings list --all'), ' lists every key with its value.'),
      h('p', { class: 'dim' }, 'Learnable settings change with preview → confirm → undo in ', h('a', { href: '#s5' }, 'S5 Rules · settings'), ' on the overview.'),
      h('div', { class: 'tscroll' }, h('table', { class: 't stack pp-guard' },
        h('thead', null, h('tr', null, h('th', null, 'Keys'), h('th', null, 'Set by'), h('th', null, 'Names'))), h('tbody', null, rowsEl))));
  }

  /* ---- when the page shows ---- */
  function visible(page) {
    if (page !== 'prompts') return;
    if (!S.loaded && !S.loading) load(S.profile);
    else drawGuard();
  }
  document.addEventListener('ninshubur:page', (e) => visible(e.detail));
  document.addEventListener('ninshubur:state', () => { if (S.loaded) drawGuard(); });
  visible(X.current());
})();
