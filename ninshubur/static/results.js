// SPDX-License-Identifier: Apache-2.0
// SPDX-FileCopyrightText: 2026 Alex Bubnov
/* The Results page: one row per company with the items behind it and a decision on the row, and a scorecard per source in which
   every number carries its n, window and, for shares, its 95% interval. Crawled text goes in as text nodes only, and a link found
   in content is never made clickable or fetched. */
'use strict';
(() => {
  const P = window.NinshuburPage, X = window.NinshuburPanels;
  const root = document.getElementById('pg-results');
  if (!P || !X || !root) return;
  const { h, put, st } = P;
  const plural = (n, one, many) => n.toLocaleString('en') + ' ' + (n === 1 ? one : many);
  const n0 = (n) => (typeof n === 'number' ? n.toLocaleString('en') : '—');

  const S = { loaded: false, loading: false, error: '', data: null, profile: '', window: '30', show: 'suggested', open: new Set(), sort: null, method: null, readAt: 0,
    orders: [], order: '', otable: null, oError: '' };

  let loadSeq = 0;
  async function load() {
    const mine = ++loadSeq;
    S.loading = true;
    loadOrders();
    const q = '?window=' + encodeURIComponent(S.window) + (S.profile ? '&profile=' + encodeURIComponent(S.profile) : '');
    const res = await X.get('/api/results' + q);
    if (mine !== loadSeq) return; // another window or profile was picked since
    S.loading = false;
    S.loaded = true;
    if (!res.ok) { S.error = res.body.error || 'The results could not be read.'; S.data = res.body.profiles ? { profiles: res.body.profiles, rows: [] } : null; }
    else { S.error = ''; S.data = res.body; S.profile = res.body.profile; S.readAt = Date.now(); }
    draw();
  }

  /* ---- an order's records (D3: here under the order picker, and on the order's own page) ---- */
  async function loadOrders() {
    const res = await X.get('/api/orders?brief=1');
    if (res.ok) { S.orders = res.body.orders || []; if (S.orders.length && S.loaded && !S.order) draw(); }
  }
  async function loadOrder() {
    S.oError = '';
    S.otable = null;
    draw();
    const id = S.order;
    const res = await X.get('/api/order/results?id=' + encodeURIComponent(id));
    if (id !== S.order) return;
    if (!res.ok) S.oError = res.body.error || 'The order\'s records could not be read.'; else S.otable = res.body;
    draw();
  }
  function drawOrder(picker, refresh) {
    const t = S.otable;
    const csv = h('button', { class: 'btn sm', type: 'button' }, 'CSV'), json = h('button', { class: 'btn sm', type: 'button' }, 'JSON');
    csv.addEventListener('click', () => X.showOrderFile(S.order, 'csv'));
    json.addEventListener('click', () => X.showOrderFile(S.order, 'json'));
    put(root,
      h('div', { class: 'head' }, h('h1', { class: 'title' }, 'Results'), picker,
        h('span', { class: 'dim small' }, 'the same table as the order\'s own page and `ninshubur order results`'), h('span', { class: 'sp' }), refresh),
      S.oError ? h('div', { class: 'notice warn' }, h('p', null, st('warn', 'Not read'), ' ', S.oError)) : null,
      h('section', { class: 'panel full', 'aria-labelledby': 'ro-h' },
        h('h2', { id: 'ro-h' }, h('span', { class: 'code' }, 'R3'), t ? (t.order.title + ' · ' + n0(t.table.total) + ' records · held, Tier 3') : 'Reading the records…', h('span', { class: 'sp' }), csv, json),
        t ? (t.table.rows.length ? X.orderTable(t.table, t.types) : h('p', { class: 'empty' }, t.table.left_out_by_words && t.table.left_out_by_words.total ? 'Every record is left out by the order\'s words.' : 'No record yet for this order.')) : null,
        t && t.table.total > t.table.rows.length ? h('p', { class: 'dim small' }, 'The first ' + n0(t.table.rows.length) + ' of ' + n0(t.table.total) + ' are shown; CSV and JSON hold them all.') : null,
        t && t.table.left_out ? h('p', { class: 'dim small' }, n0(t.table.left_out) + ' records are left out because a detector flagged them.') : null,
        t ? X.leftOutRows(t.table, t.types) : null));
  }

  /* ---- which rows show ---- */
  const SHOW = [['suggested', 'suggested'], ['held', 'held'], ['decided', 'decided'], ['all', 'all']];
  const WINDOWS = [['7', '7 days'], ['30', '30 days'], ['all', 'all']];
  const kindOf = (r) => (!r.suggested ? 'not suggested' : r.status === 'open' ? (r.held_reason ? 'held' : 'suggested') : ['accepted', 'dismissed', 'done'].includes(r.status) ? 'decided' : r.status);
  function inWindow(r) {
    if (S.window === 'all' || !S.data) return true;
    const since = S.data.generated_at - Number(S.window) * 86400;
    const at = r.suggested_at || r.last_seen_at || 0;
    return at >= since;
  }

  /* ---- drawing ---- */
  const els = {};
  function draw() {
    if (!S.loaded) { put(root, h('p', { class: 'empty sec' }, 'Reading the results…')); return; }
    const d = S.data || { rows: [], profiles: [] };
    els.r1 = h('div');
    els.r2 = h('div');
    els.r1h = h('span');
    els.r2h = h('span');
    const refresh = h('button', { class: 'btn sm', type: 'button' }, 'Read again');
    refresh.addEventListener('click', () => (S.order ? loadOrder() : load()));
    /* the order picker: companies (the page as it was) or the records of one order, as the table its own page shows */
    const picker = S.orders.length ? h('span', { class: 'pick' }, h('span', { class: 'dim small' }, 'Records of '),
      X.seg('Records of', [['', 'Companies'], ...S.orders.map((o) => [o.id, o.id])], S.order, (v) => { S.order = v; if (v) loadOrder(); else draw(); })) : null;
    if (S.order) { drawOrder(picker, refresh); return; }
    put(root,
      h('div', { class: 'head' },
        h('h1', { class: 'title' }, 'Results'),
        picker,
        (d.profiles || []).length ? X.profileSelect(d.profiles, S.profile, (v) => { S.profile = v; S.open.clear(); load(); }) : null,
        h('span', { class: 'nw' }, h('span', { class: 'dim small' }, 'Window '), X.seg('Window', WINDOWS, S.window, (v) => { S.window = v; load(); })),
        h('span', { class: 'nw' }, h('span', { class: 'dim small' }, 'Show '), X.seg('Show', SHOW, S.show, (v) => { S.show = v; drawCompanies(); })),
        h('span', { class: 'dim small' }, 'every share: n, window, 95% Wilson interval · under 5 decisions it says so'),
        h('span', { class: 'sp' }),
        S.data && S.data.generated_at ? h('span', { class: 'dim small' }, 'read ' + P.hhmm(S.data.generated_at)) : null, refresh),
      S.error ? h('div', { class: 'notice warn' }, h('p', null, st('warn', 'Not read'), ' ', S.error)) : null,
      d.note ? h('div', { class: 'notice' }, h('p', null, d.note)) : null,
      h('section', { class: 'panel full', 'aria-labelledby': 'r1-h' }, h('h2', { id: 'r1-h' }, h('span', { class: 'code' }, 'R1'), els.r1h), els.r1),
      h('section', { class: 'panel full', 'aria-labelledby': 'r2-h' }, h('h2', { id: 'r2-h' }, h('span', { class: 'code' }, 'R2'), els.r2h), els.r2));
    drawCompanies();
    drawCards();
  }

  const winWord = () => (S.window === 'all' ? 'all time' : 'the last ' + S.window + ' days');
  const tierOf = () => {
    const m = {};
    for (const c of (S.data && S.data.scorecards && S.data.scorecards.sources) || []) m[c.source] = c.tier.value;
    return m;
  };
  const tierBadge = (t) => h('span', { class: 'badge tier', title: 'tier from config.yaml: 0 authoritative, 1 curated, 2 aggregator, 3 user-generated' }, t === null || t === undefined ? 'T?' : 'T' + t);
  const labelClass = (label, positive) => (label === positive ? 'yes' : /unsure|maybe|unknown/.test(label || '') ? 'unsure' : 'no');
  const money = (v) => (typeof v === 'number' ? '$' + (v >= 100 ? Math.round(v).toLocaleString('en') : v.toFixed(v % 1 ? 2 : 0)) : '—');

  function gradeEl(g) {
    if (!g) return h('span', { class: 'dim' }, '—');
    const title = (S.data && S.data.grade_method) || '';
    return h('span', { class: 'nw', title }, h('span', { class: 'grade' + (g.letter === 'F' ? ' f' : '') }, g.letter + g.number), h('span', { class: 'small' }, g.word));
  }

  function decideCell(r) {
    const k = kindOf(r);
    if (k === 'decided') {
      const word = r.status === 'accepted' ? '✓ accepted' : r.status === 'dismissed' ? '✕ dismissed' : '✓ done';
      return [r.held_reason ? h('span', { class: 'small' }, r.held_reason, h('br')) : null, h('span', { class: 'dec ' + (r.status === 'dismissed' ? 'dis' : 'acc') }, word)];
    }
    if (k !== 'suggested' && k !== 'held') return h('span', { class: 'dim small' }, k);
    const acc = h('button', { class: 'btn sm', type: 'button', 'aria-keyshortcuts': 'a' }, 'Accept', h('kbd', null, 'a'));
    const dis = h('button', { class: 'btn sm', type: 'button', 'aria-keyshortcuts': 'd' }, 'Dismiss', h('kbd', null, 'd'));
    acc.addEventListener('click', () => decide(r, 'accept'));
    dis.addEventListener('click', () => decide(r, 'dismiss'));
    return [r.held_reason ? h('span', { class: 'small' }, r.held_reason) : h('span', { class: 'small' }, 'needs your decision'),
      h('div', { class: 'rs-acts' }, acc, dis), h('span', { class: 'dim small' }, 'each press counts toward the scorecards below')];
  }

  function evidenceRow(r, cols) {
    const groups = new Map();
    for (const it of r.items || []) {
      if (!groups.has(it.source)) groups.set(it.source, []);
      groups.get(it.source).push(it);
    }
    const tiers = tierOf();
    const lines = [...groups].map(([src, items]) => h('div', null,
      tierBadge(items[0].tier !== null && items[0].tier !== undefined ? items[0].tier : tiers[src]), ' ', h('b', null, src), ' · ', plural(items.length, 'item', 'items'), ': ',
      items.map((it, i) => [i ? ' · ' : '', h('span', { class: 'q' }, '“' + (it.title || 'untitled') + '”'), it.place ? ' · ' + it.place : '', it.day ? ' · ' + it.day : '',
        it.copy ? h('span', { class: 'cp' }, ' (a copy of an earlier post, counted once)') : null])));
    const more = (r.items_total || 0) > (r.items || []).length ? h('p', { class: 'dim small' }, 'Newest ' + (r.items || []).length + ' of ' + r.items_total + ' shown.') : null;
    return h('tr', { class: 'ev', id: 'ev-' + r.key }, h('td', { colspan: cols, 'data-label': '' },
      h('p', { class: 'small dim' }, 'Evidence, as stored · declared fields only, no links'),
      h('p', { class: 'rs-desc' }, r.description),
      lines.length ? h('div', { class: 'rs-evl' }, lines) : h('p', { class: 'empty' }, 'No usable item is stored for this company.'),
      more,
      h('p', { class: 'small dim' }, plural(r.independent || 0, 'independent source', 'independent sources') + ' (different sites; copies of one post count once)' +
        (r.copies ? ' · ' + plural(r.copies, 'copy', 'copies') + ' set aside' : ''))));
  }

  function drawCompanies() {
    if (!els.r1) return;
    const d = S.data;
    const all = (d && d.rows) || [];
    const win = all.filter(inWindow);
    const shown = win.filter((r) => S.show === 'all' || kindOf(r) === S.show);
    const suggestedN = win.filter((r) => r.suggested).length;
    put(els.r1h, 'Companies · ' + shown.length + ' shown · ' + plural(suggestedN, 'suggestion', 'suggestions') + ' in ' + winWord());
    if (!all.length) { put(els.r1, h('p', { class: 'empty' }, d && d.note ? d.note : 'No company found yet for this profile: the crawler has stored nothing it can name.')); return; }
    if (!shown.length) {
      const by = {};
      for (const r of win) by[kindOf(r)] = (by[kindOf(r)] || 0) + 1;
      put(els.r1, h('p', { class: 'empty' }, 'Nothing ' + S.show + ' in ' + winWord() + '. ' + (Object.entries(by).map(([k, v]) => v + ' ' + k).join(' · ') || 'No company in this window.') + ' Pick another Show or Window above.'));
      return;
    }
    const labels = (d && d.labels) || [];
    const cols = 8;
    const body = [];
    for (const r of shown) {
      const open = S.open.has(r.key);
      const tog = h('button', { class: 'rs-more', type: 'button', 'aria-expanded': open ? 'true' : 'false', 'aria-controls': 'ev-' + r.key },
        (open ? '▾' : '▸') + ' evidence, ' + plural(r.items_total || 0, 'item', 'items'));
      tog.addEventListener('click', () => { if (S.open.has(r.key)) S.open.delete(r.key); else S.open.add(r.key); drawCompanies(); });
      const q = r.qualify;
      const tr = h('tr', { class: 'row' + (kindOf(r) === 'decided' ? ' muted' : ''), tabindex: 0, 'data-key': r.key, 'aria-label': r.name },
        h('td', { class: 'wrap', 'data-label': 'Company' }, h('span', { class: 'nm' }, r.name), h('br'), tog),
        h('td', { class: 'wrap', 'data-label': 'Why suggested' }, r.why ? (r.why.reasons[0] || r.why.title) : h('span', { class: 'dim' }, 'not suggested')),
        h('td', { class: 'n', 'data-label': 'Confidence', title: 'the suggestion\'s confidence, 0 to 1, as the suggester scored it: an estimate' }, typeof r.confidence === 'number' ? r.confidence.toFixed(2) : '—'),
        h('td', { 'data-label': 'Value · cost', title: 'value and cost of acting on it, as the suggestion recorded them: both estimates' },
          r.est_value_usd === null || r.est_value_usd === undefined ? '—' : money(r.est_value_usd) + ' est. · ' + money(r.est_cost_usd) + ' est.'),
        h('td', { class: 'wrap', 'data-label': 'Qualify' }, q
          ? [h('span', { class: 'lbl ' + labelClass(q.label, labels[0]) }, q.label || 'no answer'), ' ', h('span', { class: 'dim small' }, q.model), q.reason ? [h('br'), h('span', { class: 'small' }, q.reason)] : null]
          : h('span', { class: 'dim small' }, 'not asked yet')),
        h('td', { class: 'decide', 'data-label': 'Held · decide' }, decideCell(r)),
        h('td', { 'data-label': 'Grade' }, gradeEl(r.grade)),
        h('td', { class: 'wrap', 'data-label': 'Sources' }, h('span', { class: 'src' }, (r.sources || []).map((s) => h('span', { class: 'nw' }, tierBadge(tierOf()[s]), ' ', s))),
          h('span', { class: 'dim small' }, plural(r.independent || 0, 'independent source', 'independent sources'))));
      tr.addEventListener('keydown', (e) => {
        if (e.target !== tr || e.altKey || e.ctrlKey || e.metaKey) return;
        const k = kindOf(r);
        if ((e.key === 'a' || e.key === 'd') && (k === 'suggested' || k === 'held')) { e.preventDefault(); decide(r, e.key === 'a' ? 'accept' : 'dismiss'); }
        else if (e.key === 'Enter') { e.preventDefault(); tog.click(); }
      });
      body.push(tr);
      if (open) body.push(evidenceRow(r, cols));
    }
    put(els.r1, h('div', { class: 'tscroll' }, X.stack(h('table', { class: 't stack rs-co' },
      h('thead', null, h('tr', null, h('th', null, 'Company · from its evidence'), h('th', null, 'Why suggested'), h('th', { class: 'n' }, 'Confidence'),
        h('th', null, 'Value · cost'), h('th', null, 'Qualify'), h('th', null, 'Held · decide'), h('th', { title: (d && d.grade_method) || '' }, 'Grade'), h('th', null, 'Sources'))),
      h('tbody', null, body)))),
    h('p', { class: 'dim small' }, 'A row with focus: ', h('kbd', null, 'a'), ' accept, ', h('kbd', null, 'd'), ' dismiss, ', h('kbd', null, 'Enter'), ' opens its evidence. Each asks first.'));
  }

  function decide(r, decision) {
    if (r.suggestion_id === null || r.suggestion_id === undefined) return;
    const word = decision === 'accept' ? 'Accept' : 'Dismiss';
    X.ask({
      title: word + ' ' + r.name + '?', path: '/api/decide', payload: { suggestion: r.suggestion_id, decision },
      confirm: (b) => ({ expect: b.status }), confirmText: word + ' #' + r.suggestion_id,
      reread: load,
      done: (res) => { if (res.ok && res.body.written) load(); },
    });
  }

  /* ---- scorecards ---- */
  const HEALTH = { ok: 'ok', suspect: 'warn', broken: 'stop', quarantined: 'stop', disabled: 'unk' };
  const ORDER = { A: 0, B: 1, C: 2, D: 3, E: 4, F: 5 };
  const COLS = [
    { id: 'source', label: 'Source · tier · rep', keys: ['tier', 'reputation'], val: (c) => c.source, text: true },
    { id: 'grade', label: 'Grade', keys: ['grade'], val: (c) => ORDER[c.grade.value] },
    { id: 'health', label: 'Health', keys: ['health'], val: (c) => ['ok', 'suspect', 'broken', 'quarantined', 'disabled'].indexOf(c.health.value) },
    { id: 'fetch', label: 'Fetches ok', keys: ['fetch_success'], val: (c) => c.fetch_success.value },
    { id: 'parse', label: 'Parses ok · since added', keys: ['parse_success'], val: (c) => c.parse_success.value },
    { id: 'taint', label: 'Taint · quarantines', keys: ['taint_events', 'quarantines'], val: (c) => c.taint_events.value + c.quarantines.value },
    { id: 'fresh', label: 'Fresh', keys: ['freshness'], val: (c) => c.freshness.age_days },
    { id: 'yield', label: 'Items → suggested → accepted', keys: ['yield'], val: (c) => c.yield.value.items },
    { id: 'agree', label: 'Agrees with your decisions', keys: ['agreement'], val: (c) => c.agreement.low },
    { id: 'corr', label: 'Corroborated · independent', keys: ['corroboration'], val: (c) => c.corroboration.value },
  ];
  const share = (v) => (v.n ? [h('span', { class: 'nw' }, n0(v.k) + ' of ' + n0(v.n)), h('br'), h('span', { class: 'ci' }, X.pct(v.value) + ' ' + X.interval(v)), X.bar(v)] : h('span', { class: 'dim' }, '— none'));
  function age(f) {
    if (f.age_days === null || f.age_days === undefined) return h('span', { class: 'dim', title: 'no fetch that changed anything in the window' }, 'never');
    const t = f.age_days < 1 ? Math.max(1, Math.round(f.age_days * 24)) + ' h' : Math.round(f.age_days) + ' d';
    return h('span', { title: 'last fetch that changed something: ' + f.value + ' · ' + plural(f.n || 0, 'changed fetch', 'changed fetches') + ' in the window' }, t);
  }
  function cells(c) {
    const a = c.agreement;
    const ag = a.note
      ? h('span', { class: 'enough' }, plural(a.n, 'decision', 'decisions') + ': ' + a.note)
      : [h('span', { class: 'nw' }, a.k + ' of ' + a.n + ' · ' + X.pct(a.value)), h('br'), h('span', { class: 'ci' }, X.interval(a) + ' · n ' + a.n), X.bar(a)];
    const y = c.yield.value;
    return [
      h('td', { class: 'wrap', 'data-label': 'Source' }, h('b', null, c.source), c.most_reliable ? [' ', h('span', { class: 'badge best', title: (S.data.scorecards.flag_method || '') }, 'most reliable')] : null,
        h('br'), h('span', { class: 'dim small' }, 'T' + (c.tier.value === null ? '?' : c.tier.value) + ' · ' + (c.reputation.value === null ? '—' : c.reputation.value.toFixed(2)) + (c.in_config ? '' : ' · not in config'))),
      h('td', { 'data-label': 'Grade', title: 'n ' + c.grade.n + ' decisions, ' + c.grade.window }, h('span', { class: 'grade' + (c.grade.value === 'F' ? ' f' : '') }, c.grade.value), h('span', { class: 'ci' }, 'n ' + c.grade.n)),
      h('td', { class: 'wrap', 'data-label': 'Health' }, st(HEALTH[c.health.value] || 'unk', c.health.value || 'unknown'), c.health.reason ? [h('br'), h('span', { class: 'dim small' }, c.health.reason)] : null),
      h('td', { 'data-label': 'Fetches ok' }, share(c.fetch_success)),
      h('td', { 'data-label': 'Parses ok · since added' }, share(c.parse_success)),
      h('td', { class: 'n', 'data-label': 'Taint · quarantines' }, n0(c.taint_events.value) + ' · ' + n0(c.quarantines.value)),
      h('td', { 'data-label': 'Fresh' }, age(c.freshness)),
      h('td', { class: 'nw', 'data-label': 'Items → suggested → accepted' }, n0(y.items) + ' → ' + n0(y.suggestions) + ' → ' + n0(y.accepted)),
      h('td', { 'data-label': 'Agrees with your decisions' }, ag),
      h('td', { 'data-label': 'Corroborated · independent' }, share(c.corroboration)),
    ];
  }
  function drawCards() {
    if (!els.r2) return;
    const sc = S.data && S.data.scorecards;
    put(els.r2h, 'Sources · scorecards · ' + winWord() + (sc && sc.window && sc.window.from ? ' (' + sc.window.from + ' to ' + sc.window.to + ')' : ''));
    if (!sc) { put(els.r2, h('p', { class: 'empty' }, 'No scorecard yet: there is no database to count from.')); return; }
    const methods = {};
    for (const m of sc.columns || []) methods[m.key] = m.method;
    const methodOf = (col) => col.keys.map((k) => methods[k]).filter(Boolean).join(' ');
    const line = h('p', { class: 'rs-method small', 'aria-live': 'polite' });
    const say = (col) => put(line, col ? [h('b', null, col.label + ': '), methodOf(col)] : 'Point at or focus a column heading to read how it is counted. Press it to sort.');
    let cards = [...(sc.sources || [])];
    if (S.sort) {
      const col = COLS.find((x) => x.id === S.sort.id);
      const dir = S.sort.dir === 'ascending' ? 1 : -1;
      cards.sort((a, b) => {
        const va = col.val(a), vb = col.val(b);
        const na = va === null || va === undefined || Number.isNaN(va), nb = vb === null || vb === undefined || Number.isNaN(vb);
        if (na || nb) return na === nb ? a.source.localeCompare(b.source) : na ? 1 : -1;
        return (col.text ? String(va).localeCompare(String(vb)) : va - vb) * dir || a.source.localeCompare(b.source);
      });
    }
    const heads = COLS.map((col) => {
      const b = h('button', { type: 'button', title: methodOf(col) }, col.label);
      b.addEventListener('click', () => {
        const dir = S.sort && S.sort.id === col.id && S.sort.dir === 'descending' ? 'ascending' : (S.sort && S.sort.id === col.id ? 'descending' : (col.text ? 'ascending' : 'descending'));
        S.sort = { id: col.id, dir };
        S.method = col.id;
        drawCards();
        const again = els.r2.querySelector('th[data-col="' + col.id + '"] button');
        if (again) again.focus();
      });
      b.addEventListener('focus', () => say(col));
      b.addEventListener('mouseenter', () => say(col));
      return h('th', { 'data-col': col.id, 'aria-sort': S.sort && S.sort.id === col.id ? S.sort.dir : null }, b);
    });
    say(S.method ? COLS.find((x) => x.id === S.method) : null);
    const why = sc.most_reliable
      ? [h('b', null, sc.most_reliable + ' is marked most reliable. '), sc.most_reliable_why + '.']
      : [h('b', null, 'No “most reliable” badge yet. '), sc.most_reliable_why + '. '];
    put(els.r2,
      cards.length ? h('div', { class: 'tscroll' }, X.stack(h('table', { class: 't stack rs-sc' }, h('thead', null, h('tr', null, heads)), h('tbody', null, cards.map((c) => h('tr', null, cells(c)))))))
        : h('p', { class: 'empty' }, 'No source has fetched anything yet.'),
      line,
      h('p', { class: 'rs-note small' }, (S.data && S.data.grade_method) || ''),
      h('p', { class: 'rs-note small' }, why, ' ', sc.flag_method || '', ' Decisions are your accept and dismiss presses, joined from each suggestion back to its items\' sources.'));
  }

  /* ---- when the page shows ---- */
  function visible(page) {
    if (page !== 'results') return;
    if (!S.loading) load();
  }
  document.addEventListener('ninshubur:page', (e) => visible(e.detail));
  visible(X.current());
})();
