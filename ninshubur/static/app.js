// SPDX-License-Identifier: Apache-2.0
// SPDX-FileCopyrightText: 2026 Alex Bubnov
/* Ninshubur's page. One JSON (GET /api/state) holds every number; this file only draws it.
   Every string that came from a crawl goes in with textContent or a text node, never as markup: there is no innerHTML here.
   The page reads and, when asked, changes things through POSTs that carry the per-start token from the page's own <meta>. */
'use strict';
(() => {
  const $ = (id) => document.getElementById(id);
  const NS = 'http://www.w3.org/2000/svg';
  const meta = (name) => (document.querySelector('meta[name="' + name + '"]') || {}).content || '';
  const TOKEN = meta('ninshubur-token');
  const PARENT = meta('ninshubur-parent');
  const REFRESH_MS = 15000;
  const num = new Intl.NumberFormat('en');

  /* ---- tiny DOM helpers: text only ---- */
  function h(tag, props, ...kids) {
    const el = document.createElement(tag);
    fill(el, props, kids);
    return el;
  }
  function s(tag, props, ...kids) {
    const el = document.createElementNS(NS, tag);
    fill(el, props, kids);
    return el;
  }
  function fill(el, props, kids) {
    for (const [k, v] of Object.entries(props || {})) {
      if (v === null || v === undefined || v === false) continue;
      if (k === 'class') el.setAttribute('class', v);
      else if (k.startsWith('on') && typeof v === 'function') el.addEventListener(k.slice(2), v);
      else if (k === 'style' || k === 'innerHTML' || k === 'outerHTML') continue; // never from here
      else el.setAttribute(k, v === true ? '' : String(v));
    }
    for (const kid of kids.flat(Infinity)) {
      if (kid === null || kid === undefined || kid === false) continue;
      el.append(kid instanceof Node ? kid : document.createTextNode(String(kid)));
    }
  }
  function put(el, ...kids) {
    el.replaceChildren(...kids.flat(Infinity).filter((k) => k !== null && k !== undefined && k !== false)
      .map((k) => (k instanceof Node ? k : document.createTextNode(String(k)))));
  }
  const code = (c) => h('span', { class: 'code' }, c);
  const sentence = (x) => { const v = String(x).trim(); return /[.!?]$/.test(v) ? v : v + '.'; };
  const padlock = () => s('svg', { class: 'lk', viewBox: '0 0 12 14', width: 11, height: 13, 'aria-hidden': 'true', focusable: 'false' }, s('rect', { x: 1.5, y: 6, width: 9, height: 7, rx: 1.5 }), s('path', { d: 'M3.5 6V4.5a2.5 2.5 0 0 1 5 0V6' }));
  const st = (kind, text) => h('span', { class: 'st ' + kind }, text);

  /* ---- numbers and times, in the machine's own time zone ---- */
  let TZ = 'UTC';
  const parts = (epoch) => {
    const p = {};
    for (const x of new Intl.DateTimeFormat('en-GB', { timeZone: TZ, year: 'numeric', month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit', hour12: false }).formatToParts(new Date(epoch * 1000))) p[x.type] = x.value;
    return p;
  };
  const hhmm = (e) => { const p = parts(e); return p.hour + ':' + p.minute; };
  const dayOf = (e) => { const p = parts(e); return p.day + ' ' + p.month + ' ' + p.year; };
  function when(epoch, now) {
    if (!epoch) return '—';
    const a = parts(epoch), b = parts(now);
    if (a.day === b.day && a.month === b.month && a.year === b.year) return 'today ' + a.hour + ':' + a.minute;
    return a.day + ' ' + a.month + (a.year !== b.year ? ' ' + a.year : '') + ' ' + a.hour + ':' + a.minute;
  }
  const n0 = (n) => (n === null || n === undefined ? '—' : num.format(n));
  const mb = (n) => (n / 1e6).toLocaleString('en', { minimumFractionDigits: 1, maximumFractionDigits: 1 }) + ' MB';
  const mbNum = (n) => (n / 1e6).toLocaleString('en', { minimumFractionDigits: 1, maximumFractionDigits: 1 });
  const usd = (n) => '$' + Number(n).toFixed(2);

  /* ---- state ---- */
  let state = null;
  let lens = 'state';
  let pending = 0; // changes waiting in the settings preview (set by the settings section)
  const drawn = {}; // last JSON drawn per section: a section is redrawn only when its data changed

  function once(key, data, draw) {
    const sig = JSON.stringify(data);
    if (drawn[key] === sig) return;
    drawn[key] = sig;
    draw();
  }

  /* ---- the crumb: only when this page's frame is on the allowed list (the server decided) ---- */
  function frame() {
    let ok = false;
    if (PARENT) {
      try { const u = new URL(PARENT); ok = u.protocol === 'http:' || u.protocol === 'https:'; } catch (e) { ok = false; }
    }
    if (!ok) return;
    document.documentElement.setAttribute('data-framed', '1');
    $('crumb-parent').setAttribute('href', PARENT);
    $('crumb').hidden = false;
  }

  /* ---- pills and notices ---- */
  function pills(d) {
    const c = d.crawler;
    let kind = 'unk', text;
    if (c.state === 'on') { kind = 'ok'; text = 'crawler on' + (c.next_fetch_at ? ' · next fetch ' + hhmm(c.next_fetch_at) : ''); }
    else if (c.state === 'off') { kind = 'warn'; text = 'crawler not running · last seen ' + (c.last_tick_at ? when(c.last_tick_at, d.generated_at) : 'never'); }
    else if (c.state === 'stopped') { kind = 'stop'; text = 'all fetching stopped'; }
    else text = 'crawler: not known yet';
    const pc = $('pill-crawler');
    pc.className = 'st chip ' + kind + ' ' + kind;
    put(pc, text);
    const e = d.explorer;
    let ek = 'unk', et;
    if (!e.available) et = 'explorer: Linux only';
    else if (e.state === 'breaker_open') { ek = 'stop'; et = 'explorer stopped by tripwire'; }
    else if (e.state === 'stopped') { ek = 'stop'; et = 'explorer stopped'; }
    else if (e.state === 'stopped_all') { ek = 'stop'; et = 'explorer stopped with everything'; }
    else if (!e.present) et = 'explorer never run';
    else { ek = 'ok'; et = 'explorer on'; }
    const pe = $('pill-explorer');
    pe.className = 'st chip ' + ek + ' ' + ek;
    put(pe, et);
  }

  function notices(d) {
    const out = [];
    if (d.stop.active) {
      out.push(h('div', { class: 'notice stop' }, h('p', null, st('stop', 'All fetching is stopped.')),
        h('p', null, 'By ' + d.stop.by + (d.stop.at ? ' at ' + when(d.stop.at, d.generated_at) : '') + (d.stop.reason ? ': ' : '.'), d.stop.reason ? h('span', null, d.stop.reason) : null),
        h('p', { class: 'dim' }, 'Nothing is fetched by the crawler, a lookup, a run or the explorer until fetching is resumed.'),
        h('div', { id: 'resume-slot' })));
    }
    for (const g of d.gaps || []) out.push(h('div', { class: 'notice warn' }, h('p', null, st('warn', 'Cannot read'), ': ', g)));
    for (const w of d.warnings || []) out.push(h('div', { class: 'notice warn' }, h('p', null, st('warn', 'Config warning'), ': ', w)));
    put($('notices'), out);
  }

  /* ---- the health banner: GET /healthz says ok, degraded or stopped, with the reasons and since when ---- */
  function banner(j, now) {
    const el = $('healthbar');
    if (!j || (j.state !== 'degraded' && j.state !== 'stopped') || !Array.isArray(j.why)) { put(el); return; }
    const stopped = j.state === 'stopped';
    const rows = j.why.slice(0, 5).map((r) => h('li', null, code(String(r.code)), ' ', sentence(r.text), h('span', { class: 'dim' }, ' Since ' + when(r.since, now) + '.')));
    put(el, h('div', { class: 'notice ' + (stopped ? 'stop' : 'warn') },
      h('p', null, st(stopped ? 'stop' : 'warn', stopped ? 'Stopped' : 'Degraded'), ' ',
        stopped ? 'Ninshubur is standing still.' : 'Ninshubur is running, but something has stood still.'),
      h('ul', { class: 'hb-why' }, rows)));
  }

  async function health(now) {
    try {
      const r = await fetch('/healthz', { cache: 'no-store', credentials: 'same-origin' });
      banner(r.ok ? await r.json() : null, now);
    } catch (e) { /* the page's own notice already says when the server does not answer */ }
  }

  /* ---- the two lines ---- */
  const SX = [90, 294, 498, 702, 906, 1110], EX = [90, 294, 498, 702];
  const LINK = { S1: '#s1', S2: '#budgets', S3: '#s3', S4: '#s4', S5: '#s5', E1: '#e', E2: '#e', E3: '#e', E4: '#e' };
  const NAME_LENS = { state: 'state', bytes: 'bytes', taint: 'taint', settings: 'settings' };

  function mark(kind, x, y, r) {
    if (kind === 'warn') return s('path', { d: 'M' + (x - 11) + ',' + (y + 9) + ' L' + x + ',' + (y - 12) + ' L' + (x + 11) + ',' + (y + 9) + ' Z', class: 'ring-warn' });
    if (kind === 'stop') return s('rect', { x: x - 9, y: y - 9, width: 18, height: 18, class: 'ring-stop' });
    if (kind === 'acc') return s('g', null, s('circle', { cx: x, cy: y, r: 12, class: 'ring-acc' }), s('circle', { cx: x, cy: y, r: 4, class: 'dot-acc' }));
    return s('circle', { cx: x, cy: y, r: r || 9, class: 'ring-' + (kind === 'e' ? 'e' : kind === 'unk' ? 'unk' : 'ok') });
  }

  function overBudget(b) { return !!(b && Object.values(b).some((x) => x && typeof x.cap === 'number' && x.cap > 0 && x.used >= x.cap)); }

  function kindOf(code_, d) {
    const src = d.sources;
    if (code_ === 'S1') {
      if (!src) return 'unk';
      return src.some((x) => (!x.fetchable && !x.hand_off_only) || x.health !== 'ok') ? 'warn' : 'ok';
    }
    if (code_ === 'S2') return !d.budgets ? 'unk' : (d.stop.active || overBudget(d.budgets)) ? 'stop' : 'ok';
    if (code_ === 'S3') return src ? 'ok' : 'unk';
    if (code_ === 'S4') return d.totals ? 'ok' : 'unk';
    if (code_ === 'S5') return 'acc';
    if (code_ === 'S6') return 'ok';
    return 'e';
  }

  function stopNode(stop, i, d, y, x, ty, kind) {
    const text = (stop.lens && stop.lens[lens]) || '—';
    const link = LINK[stop.code];
    const g = s('g', { 'text-anchor': 'middle' });
    const label = stop.code + ' ' + stop.name + ': ' + text;
    const inner = [s('text', { class: 'cd', x, y: y - 50 }, stop.code), s('text', { class: 'nm', x, y: y - 30 }, stop.name),
      // S1's counts are drawn from the map's left edge, so that no number can lose its first digit there; keepInside() centres them if there is room
      s('text', stop.code === 'S1' ? { class: 's', x: 4, y: ty, 'text-anchor': 'start', 'data-mid': x, 'data-full': text } : { class: 's', x: stop.code === 'E3' ? 440 : x, y: ty }, text)];
    if (stop.code === 'S5' && pending) inner.push(s('text', { class: 'note', x, y: ty + 16 }, pending + (pending === 1 ? ' setting change waiting' : ' setting changes waiting')));
    if (link) {
      const ring = s('rect', { class: 'ring', rx: 6 });
      const a = s('a', { href: link, 'aria-label': label }, ring, ...inner);
      a.addEventListener('focus', () => { // a ring like every other control's, around the code and the name
        const bs = inner.slice(0, 2).map((t) => t.getBBox());
        const x0 = Math.min(...bs.map((r) => r.x)), y0 = Math.min(...bs.map((r) => r.y));
        const x1 = Math.max(...bs.map((r) => r.x + r.width)), y1 = Math.max(...bs.map((r) => r.y + r.height));
        Object.entries({ x: x0 - 6, y: y0 - 4, width: x1 - x0 + 12, height: y1 - y0 + 8 }).forEach(([k, v]) => ring.setAttribute(k, v));
      });
      g.append(a);
    } else {
      g.append(s('g', { role: 'img', 'aria-label': label }, ...inner));
    }
    return [g, mark(kind, x, y, stop.line === 'E' ? 8 : 9)];
  }

  function drawMap(d) {
    const e = d.explorer, lad = e.ladder || {};
    const open = e.available && ['breaker_open', 'stopped', 'stopped_all'].includes(e.state);
    const svg = $('mapsvg');
    const kids = [];
    kids.push(s('path', { d: 'M90,74 H1110', class: 'line', 'stroke-width': 6 }));
    // the explorer line, with the breaker drawn where it is
    if (open) kids.push(s('path', { d: 'M90,190 H158 M222,190 H786 Q806,190 806,170 V80', class: 'line2', 'stroke-width': 5 }));
    else kids.push(s('path', { d: 'M90,190 H786 Q806,190 806,170 V80', class: 'line2', 'stroke-width': 5, opacity: e.available ? 1 : 0.45 }));
    kids.push(s('path', { d: 'M702,190 H786 Q806,190 806,170 V80', class: 'dash', 'stroke-width': 2, 'stroke-dasharray': '7 7' }));
    if (lad.stopped !== undefined && lad.stopped !== null) {
      kids.push(s('path', { d: 'M498,190 V232 H560', class: 'line2', 'stroke-width': 4 }), s('rect', { x: 560, y: 226, width: 12, height: 12, class: 'brk' }),
        s('text', { class: 's', x: 580, y: 237 }, 'Stopped sites · ' + n0(lad.stopped)));
    }
    if (open) {
      kids.push(s('path', { d: 'M158,190 L214,164', class: 'brk-line', 'stroke-width': 5 }), s('rect', { x: 152, y: 184, width: 12, height: 12, class: 'brk' }), s('rect', { x: 216, y: 184, width: 12, height: 12, class: 'brk' }),
        s('text', { x: 190, y: 152, 'text-anchor': 'middle', class: 'alarmtx' }, e.state === 'breaker_open' ? 'breaker open' : e.state === 'stopped_all' ? 'all stopped' : 'stopped'));
    } else if (e.available) {
      kids.push(s('rect', { x: 152, y: 184, width: 12, height: 12, class: 'ring-e' }), s('rect', { x: 216, y: 184, width: 12, height: 12, class: 'ring-e' }),
        s('text', { x: 190, y: 172, 'text-anchor': 'middle', class: 's' }, 'breaker closed'));
    } else {
      kids.push(s('text', { x: 190, y: 172, 'text-anchor': 'middle', class: 's' }, 'Linux only'));
    }
    const ho = e.handoff;
    kids.push(s('text', { class: 's', x: 816, y: 140 }, ho ? 'hand-off · ' + ho.files + (ho.files === 1 ? ' file' : ' files') : e.available && !e.present ? 'hand-off · none yet' : 'hand-off · not read'),
      s('text', { class: 's', x: 816, y: 156 }, 'arrives held, as Tier 3'));
    d.stops.forEach((stop) => {
      const isS = stop.line === 'S';
      const i = Number(stop.code.slice(1)) - 1;
      const x = (isS ? SX : EX)[i], y = isS ? 74 : 190;
      kids.push(...stopNode(stop, i, d, y, x, isS ? 102 : 218, kindOf(stop.code, d)));
    });
    put(svg, kids);
    fitMap();
  }
  // a map drawn while another tab was open could not be measured then
  function fitMap() { const svg = $('mapsvg'); svg.querySelectorAll('text.s').forEach(keepInside); }
  document.addEventListener('ninshubur:page', (e) => { if (e.detail === 'overview') fitMap(); });

  /* A long line under the first or last stop would be cut at the map's edge (viewBox 0..1200): move it back inside. */
  function keepInside(t) {
    let b = t.getBBox();
    if (!b.width) return;
    if (t.dataset.mid) {
      const y = t.getAttribute('y'), next = [...$('mapsvg').querySelectorAll('text.s')].find((o) => o !== t && o.getAttribute('y') === y);
      const room = (next ? next.getBBox().x : 1200) - 12, counts = t.dataset.full.split(' · ');
      t.textContent = t.dataset.full;
      while ((b = t.getBBox()).width > room && counts.length > 1) { // too long: whole counts go from the end, so no number is cut or left without its words
        counts.pop();
        t.textContent = counts.join(' · ') + '…';
      }
      t.setAttribute('x', Math.max(4, Number(t.dataset.mid) - b.width / 2));
      return;
    }
    const shift = b.x < 4 ? 4 - b.x : b.x + b.width > 1196 ? 1196 - b.x - b.width : 0;
    if (shift) t.setAttribute('x', Number(t.getAttribute('x')) + shift);
  }

  /* ---- S1: the register ---- */
  function stateOf(r) {
    if (r.hand_off_only) return ['ok', 'ok'];
    if (r.fetchable && r.health === 'ok') return ['ok', r.label];
    if (r.label === 'not run yet') return ['unk', r.label];
    return ['warn', r.label];
  }
  const sourceNote = (r) => {
    if (/^quarantined/.test(r.health)) return 'Quarantined' + (r.reason ? ': ' + r.reason : '') + '.' + (r.review_due_at ? ' Review due ' + dayOf(r.review_due_at) + '.' : '');
    if (!r.enabled || r.health === 'disabled') return 'Paused: nothing is fetched from it.' + (r.reason ? ' ' + r.reason : '');
    if (r.health === 'suspect') return 'Suspect' + (r.reason ? ': ' + r.reason : '') + '.';
    return [r.reason, r.gone ? r.gone + '.' : ''].filter(Boolean).join(' ');
  };
  const open_ = new Set(); // sources whose "Why" is open: kept across refreshes

  function whyRow(r, d) {
    const row = (k, v) => [h('dt', null, k), h('dd', null, v)];
    return h('tr', { class: 'sub2 why', 'data-why': r.name }, h('td'), h('td', { colspan: 8 },
      h('dl', null, row('health', r.label), row('reason', r.reason || 'none recorded'), r.gone ? row('addresses', r.gone) : null, row('last run', r.last_run_at ? when(r.last_run_at, d.generated_at) : 'never'),
        row('review due', r.review_due_at ? dayOf(r.review_due_at) : 'not set'), row('in config.yaml', r.in_config ? 'yes' : 'no: it was removed from the config'),
        row('a quarantine', 'stays until `ninshubur review --clear`; resuming a source does not lift it'))));
  }

  function actionCell(r, d) {
    const kids = [];
    const why = h('button', { class: 'btn sm', type: 'button', 'aria-expanded': open_.has(r.name) ? 'true' : 'false', 'aria-controls': 'why-' + r.name }, 'Why');
    why.addEventListener('click', () => { open_.has(r.name) ? open_.delete(r.name) : open_.add(r.name); drawn.s1 = null; drawS1(d); });
    kids.push(why);
    for (const b of (window.NinshuburWrites ? window.NinshuburWrites.sourceButtons(r, d) : [])) kids.push(' ', b);
    return h('td', { class: 'act' }, kids);
  }

  function cell(label, text, cls) { return h('td', { class: cls || null, 'data-label': label }, text); }

  function drawS1(d) {
    const s1 = d.stops.find((x) => x.code === 'S1');
    put($('s1-title'), 'Admitted sources · ' + ((s1 && s1.lens.state) || '—'));
    if (!d.sources) { put($('s1-body'), h('p', { class: 'empty' }, 'The sources cannot be read: the main database could not be opened. See the notice above.')); return; }
    if (!d.sources.length) { put($('s1-body'), h('p', { class: 'empty' }, 'No source yet. Add one with ' , h('span', { class: 'mono' }, 'ninshubur sources add'), ' (see docs/USAGE.md); this page shows it when it exists.')); return; }
    const sorted = [...d.sources].sort((a, b) => (Number(a.fetchable) - Number(b.fetchable)) || a.name.localeCompare(b.name));
    const body = [];
    for (const r of sorted) {
      const [k, label] = stateOf(r);
      const note = sourceNote(r);
      const hot = k !== 'ok' && k !== 'unk';
      const next = r.hand_off_only ? 'hand-off only' : d.stop.active && r.fetchable ? 'stopped' : !r.fetchable ? '—' : r.next_due_at ? when(r.next_due_at, d.generated_at) : 'not scheduled yet';
      body.push(h('tr', { class: hot ? 'hot' : null },
        h('td', { class: 'stc', 'data-label': 'State' }, st(k, label)), h('td', { class: 'mono', 'data-label': 'Source' }, r.name), cell('Tier', 'T' + r.tier), cell('Rep', r.reputation === null ? '—' : Number(r.reputation).toFixed(2), 'n'),
        cell('Next fetch', next), cell('Bytes today', n0(r.bytes_today), 'n'), cell('Parse ok/fail', r.parse_ok + ' / ' + r.parse_fail, 'n'), cell('Taint', n0(r.taint_events), 'n'), actionCell(r, d)));
      const goneNote = !hot && r.gone ? r.gone + '.' : ''; // a source that is still ok but has an address gone
      if ((hot && note) || goneNote) body.push(h('tr', { class: 'hot sub2' }, h('td'), h('td', { colspan: 8, class: 'w dim' }, hot ? note : goneNote)));
      if (open_.has(r.name)) { const w = whyRow(r, d); w.id = 'why-' + r.name; body.push(w); }
    }
    const t = d.totals;
    const sg = (t && t.suggestions) || {};
    const sug = Object.keys(sg).length ? Object.entries(sg).map(([k, v]) => k + ' ' + n0(v)).join(', ') : 'none yet';
    const sweep = t && t.retention.last_sweep_at ? 'last sweep ' + when(t.retention.last_sweep_at, d.generated_at) : 'no sweep yet';
    const totals = t ? 'Items: held ' + n0(t.items_held) + ', tainted ' + n0(t.items_tainted) + ', new candidates ' + n0(t.candidates_new) + ' · Suggestions: ' + sug + ' · Retention: ' + sweep +
      ' · Forgotten: ' + n0(t.forgotten.person) + ' people, ' + n0(t.forgotten.company) + ' companies' : 'The totals cannot be read.';
    put($('s1-body'), h('div', { class: 'tscroll' }, h('table', { class: 't stack s1' }, h('thead', null, h('tr', null, h('th', null, 'State'), h('th', null, 'Source'), h('th', null, 'Tier'), h('th', { class: 'n' }, 'Rep'), h('th', null, 'Next fetch'),
      h('th', { class: 'n' }, 'Bytes today'), h('th', { class: 'n', id: 's3' }, code('S3'), 'Parse ok/fail'), h('th', { class: 'n', id: 's4' }, code('S4'), 'Taint'), h('th'))), h('tbody', null, body))),
      h('p', { class: 'dim' }, totals));
  }

  /* ---- budgets ---- */
  function drawBudgets(d) {
    const b = d.budgets;
    if (!b) { put($('bud-body'), h('p', { class: 'empty' }, 'The budgets cannot be read: the main database could not be opened.')); return; }
    const rows = [['bytes', 'bytes', mb, mb], ['your minutes', 'human_minutes', n0, n0], ['model spend', 'llm_usd', usd, usd], ['model tokens', 'llm_tokens', n0, n0]];
    put($('bud-body'), rows.map(([label, key, fu, fc]) => {
      const x = b[key] || {};
      const cap = typeof x.cap === 'number' ? x.cap : null;
      const over = cap !== null && cap > 0 && x.used >= cap;
      const bar = h('b');
      bar.style.width = (cap ? Math.min(100, (x.used / cap) * 100) : 0) + '%';
      const plain = cap === null ? fu(x.used || 0) + ' · no cap' : key === 'bytes' ? mbNum(x.used) + ' / ' + Math.round(cap / 1e6).toLocaleString('en') + ' MB' : fu(x.used) + ' / ' + fc(cap);
      const val = plain + (x.estimated > 0 ? ' · ' + (key === 'llm_usd' ? '$' + Number(x.estimated).toFixed(4) : fu(x.estimated)) + ' of it estimated' : '');
      return h('div', { class: 'meter' + (over ? ' over' : '') }, h('span', null, label),
        h('i', { role: 'img', 'aria-label': label + ': ' + val + (over ? ', over the cap' : '') }, bar), h('span', null, val, over ? [' · ', st('stop', 'over')] : null));
    }));
  }

  /* ---- explorer ---- */
  /* The attempts that tripped the breaker, oldest first, read back from the explorer's log (tripwire.tripped_by).
     Sites and URLs are crawled text, cleaned by the server; the URL is plain text, never a link. */
  function trippedBy(t, now) {
    if (t.error) return h('p', { class: 'tripped' }, 'The attempts that tripped it cannot be listed: ' + t.error);
    if (!t.attempts.length) return h('p', { class: 'tripped' }, 'The attempts that tripped it are ' + (t.missing || 'not in the explorer\'s log') + '.');
    const n = t.attempts.length;
    return h('div', { class: 'tripped' },
      h('p', null, (n === 1 ? 'This attempt' : 'These ' + n + ' attempts') + ' tripped it, oldest first' + (t.missing ? ' (any older ones are ' + t.missing + ')' : '') + ':'),
      h('ol', { class: 'attempts' }, t.attempts.map((a) => h('li', null,
        h('span', { class: 'when' }, when(a.at, now)), ' · ', h('b', null, a.site), ' · ', h('span', { class: 'via' }, 'by ' + a.via),
        a.url ? h('span', { class: 'url' }, a.url) : null))));
  }

  function drawExplorer(d) {
    const e = d.explorer;
    if (!e.available) { put($('e-body'), h('p', null, st('unk', 'Not on this system'), ' ', e.reason || 'The explorer is Linux only.')); $('e').classList.remove('alarm'); return; }
    const alarm = ['breaker_open', 'stopped', 'stopped_all'].includes(e.state);
    $('e').classList.toggle('alarm', alarm);
    const tw = e.tripwire;
    let head, detail = [];
    if (e.state === 'breaker_open') {
      head = st('stop', 'Breaker open: the explorer makes no requests');
      detail = ['Tripped by itself' + (e.stop.at ? ' ' + when(e.stop.at, d.generated_at) : '') + (e.stop.reason ? ': ' + sentence(e.stop.reason.replace(/^tripwire: /, '')) : '.')];
    } else if (e.state === 'stopped') {
      head = st('stop', 'Stopped: the explorer makes no requests');
      detail = ['Stopped by ' + e.stop.by + (e.stop.at ? ' ' + when(e.stop.at, d.generated_at) : '') + (e.stop.reason ? ': ' + sentence(e.stop.reason) : '.')];
    } else if (e.state === 'stopped_all') {
      head = st('stop', 'Stopped with everything: all fetching is stopped');
      detail = ['The explorer follows the global stop. Resume fetching to let it run.'];
    } else if (!e.present) {
      head = st('unk', 'Never run');
      detail = ['The explorer has not run on this machine; it keeps its own folder once it does.'];
    } else {
      head = st('ok', 'Breaker closed: the explorer may make requests');
    }
    if (tw && !tw.error) detail.push((detail.length ? ' ' : '') + (tw.since && tw.since - (d.generated_at - tw.window_s) > 1 ? 'Since ' + when(tw.since, d.generated_at) : 'In the last ' + Math.round(tw.window_s / 3600) + ' h') + ': ' + tw.count + ' of ' + tw.limit + (tw.count === 1 && tw.limit === 1 ? ' attempt.' : ' attempts.'));
    else if (tw && tw.error) detail.push(' The tripwire count cannot be read: ' + tw.error);
    const kv = [['sandbox', e.sandbox ? e.sandbox : 'bwrap present'],
      ['bytes 24 h', e.bytes_24h === null ? (e.present ? 'cannot be read' : 'none yet') : n0(e.bytes_24h) + ' of ' + n0(e.bytes_cap)],
      ['disk', e.disk_bytes === null ? 'not used yet' : mb(e.disk_bytes) + ' of ' + mb(e.disk_cap)],
      ['hand-off', e.handoff ? (e.handoff.files ? e.handoff.files + (e.handoff.files === 1 ? ' file' : ' files') + (e.handoff.lines_newest === null ? '' : ', ' + e.handoff.lines_newest + ' lines in the newest') : 'no file yet') : (e.present ? 'cannot be read' : 'none yet')]];
    const att = (tw && tw.attempts) || [];
    const buttons = [];
    if (att.length) {
      const label = (tw.count > att.length ? 'the last ' : 'the ') + att.length + (att.length === 1 ? ' attempt' : ' attempts');
      const b = h('button', { class: 'btn sm', type: 'button', 'aria-expanded': showAttempts ? 'true' : 'false' }, (showAttempts ? 'Hide ' : 'Show ') + label);
      b.addEventListener('click', () => { showAttempts = !showAttempts; drawn.e = null; render(); });
      buttons.push(b);
    }
    if (window.NinshuburWrites) buttons.push(...window.NinshuburWrites.explorerButtons(d));
    put($('e-body'), h('p', null, head, h('br'), detail), h('dl', { class: 'kv' }, kv.map(([k, v]) => [h('dt', null, k), h('dd', null, v)])),
      e.state === 'breaker_open' && tw && tw.tripped ? trippedBy(tw.tripped, d.generated_at) : null,
      showAttempts && att.length ? h('ul', { class: 'attempts' }, att.map((a) => h('li', null, when(a.at, d.generated_at) + ' · ' + a.site + ' · by ' + a.via))) : null,
      buttons.length ? h('p', { class: 'bar', id: 'e-actions' }, buttons) : null);
  }

  /* ---- S5: settings (read) ---- */
  /* What your own recorded decisions suggest for one setting (learn.py). The why line is counts, written by Ninshubur. */
  function suggestion(x) {
    const p = x.proposal;
    if (!p) return h('span', { class: 'dim' }, x.key === 'exploration_share' ? 'never proposed' : 'not learned from decisions');
    if (p.status === 'proposal') {
      return [h('span', { class: 'prop' }, '→ ', h('b', null, String(p.proposed))),
        window.NinshuburWrites ? window.NinshuburWrites.proposeButton(x) : null, h('span', { class: 'sugwhy' }, p.why)];
    }
    if (p.status === 'unreadable') return [st('warn', 'Cannot read'), ' ', h('span', { class: 'sugwhy' }, p.why)];
    if (p.status === 'steady') return [st('ok', 'Matches'), ' ', h('span', { class: 'sugwhy' }, p.why)];
    return h('span', { class: 'sugwhy' }, p.why);
  }

  /* The one line above the table: how many proposals, from how many decisions, and how much of today's list explores. */
  function learning(d) {
    const pr = d.settings.proposals;
    const ex = d.totals ? d.totals.exploring : null;
    const parts = [];
    if (!pr || !pr.available) parts.push(st('unk', 'Not read'), ' ', (pr && pr.problem) || 'Your decisions could not be read, so nothing is proposed.');
    else {
      const n = Object.values(pr.keys).filter((k) => k.status === 'proposal').length;
      parts.push(h('b', null, n ? 'Your decisions suggest ' + n + (n === 1 ? ' change' : ' changes') : 'No change suggested by your decisions yet'),
        ' · from ' + n0(pr.decisions) + (pr.decisions === 1 ? ' recorded decision' : ' recorded decisions') + ' (accept, dismiss, done); at most ' +
        Math.round(pr.step * 100) + '% a round, ' + pr.min_decisions + ' decisions per key.' +
        (n ? ' Preview fills the box below; nothing changes until you apply.' : ''));
      const un = Object.entries(pr.uncovered || {});
      if (un.length) {
        const total = un.reduce((a, [, c]) => a + c, 0);
        parts.push(' ' + total + (total === 1 ? ' suggestion' : ' suggestions') + ' decided on a kind no setting covers (' +
          un.map(([k, c]) => k + ' ' + c).join(', ') + '), so not counted.');
      }
    }
    if (ex) {
      parts.push(h('br'), ex.problem ? [st('warn', 'Exploring off'), ' ', ex.problem]
        : ex.listed < ex.top
          ? 'Exploring: every new suggestion is listed today (' + ex.listed + ' of up to ' + ex.top + '), so none comes from below the cut.'
          : 'Exploring: ' + ex.count + ' of the ' + ex.listed + ' suggestions listed today come from below the cut (' + Math.round(ex.share * 100) + '% of ' + ex.top + ', rounded down), marked exploring.');
    }
    return h('p', { class: 'learn' }, parts);
  }

  // a key may break after a dot on a phone (base_value_usd. / conference_prospecting), never inside a word
  const dotted = (key) => key.split('.').flatMap((part, i, all) => (i < all.length - 1 ? [part + '.', h('wbr')] : [part]));

  let allSettings = false;
  let showAttempts = false;
  function drawSettings(d) {
    const set = d.settings;
    const changed = set.learnable.filter((x) => x.source === 'overlay').length;
    put($('s5-title'), 'Rules · settings · ' + changed + (changed === 1 ? ' key changed' : ' keys changed') + ' by you · preview, then apply; every apply can be undone');
    const proposed = (x) => !!x.proposal && (x.proposal.status === 'proposal' || x.proposal.status === 'held');
    const rows = allSettings ? set.learnable : set.learnable.filter((x, i) => x.source !== 'default' || proposed(x) || i < 3);
    const bounds = (x) => x.min + ' to ' + x.max;
    const body = rows.map((x) => h('tr', null, h('td', { class: 'mono', 'data-label': 'Key' }, dotted(x.key)),
      h('td', { class: 'n', 'data-label': 'Value' }, window.NinshuburWrites ? window.NinshuburWrites.valueCell(x, d) : String(x.value)), h('td', { 'data-label': 'From' }, x.source),
      h('td', { class: 'sug', 'data-label': 'Your decisions' }, suggestion(x)),
      h('td', { 'data-label': 'Bounds' }, bounds(x)), h('td', { class: 'w', 'data-label': 'Meaning' }, x.meaning)));
    const g = set.guardrails;
    body.push(h('tr', null, h('td', { class: 'mono', 'data-label': 'Key' }, padlock(), 'policy · tiers, admission, person data (' + g.length + ' keys)'), h('td', { class: 'n', 'data-label': 'Value' }, '—'),
      h('td', { 'data-label': 'From' }, 'guardrail'), h('td', { class: 'sug', 'data-label': 'Your decisions' }, h('span', { class: 'dim' }, 'never proposed')),
      h('td', { 'data-label': 'Bounds' }, 'read-only'), h('td', { class: 'w', 'data-label': 'Meaning' }, set.lock_reason)));
    const toggle = h('button', { class: 'btn sm', type: 'button', 'aria-expanded': allSettings ? 'true' : 'false' }, allSettings ? 'Fewer settings' : 'All settings (' + set.learnable.length + ')');
    toggle.addEventListener('click', () => { allSettings = !allSettings; drawn.s5 = null; drawSettings(d); });
    const last = set.log.length ? set.log[set.log.length - 1] : null;
    const lastTx = last ? 'Last ' + last.event + ' ' + last.ts + (last.note ? ': ' + last.note : '') : 'No setting has been changed from here or from the command line yet.';
    put($('s5-body'), learning(d),
      h('table', { class: 't stack' }, h('thead', null, h('tr', null, h('th', null, 'Key'), h('th', { class: 'n' }, 'Value'), h('th', null, 'From'), h('th', null, 'Your decisions suggest'), h('th', null, 'Bounds'), h('th', null, 'Meaning'))), h('tbody', null, body)),
      h('div', { class: 'bar' }, toggle, h('span', { class: 'sp' }), window.NinshuburWrites ? window.NinshuburWrites.settingsBar(d) : null),
      h('p', { class: 'dim' }, lastTx), set.overlay_problems.length ? h('p', null, st('warn', 'Settings file'), ': ', set.overlay_problems.join(' · ')) : null);
  }

  /* ---- lens, footer, refresh ---- */
  function drawLens() {
    const buttons = Object.keys(NAME_LENS).map((k) => {
      const b = h('button', { type: 'button', 'aria-pressed': lens === k ? 'true' : 'false' }, k);
      b.addEventListener('click', () => {
        lens = k;
        buttons.forEach((x) => x.setAttribute('aria-pressed', x.textContent === k ? 'true' : 'false'));
        if (state) render();
      });
      return b;
    });
    put($('lens'), buttons);
  }

  function render() {
    const d = state;
    TZ = d.timezone || 'UTC';
    const day = dayOf(d.generated_at); // a time drawn as "today" is drawn again the next day
    once('pills', [d.crawler, d.explorer, d.stop, TZ, day], () => pills(d));
    once('notices', [d.stop, d.gaps, d.warnings, day], () => notices(d));
    once('map', [d.stops, lens, pending, d.explorer, d.sources && d.sources.length, d.stop, d.budgets], () => drawMap(d));
    once('s1', [d.sources, d.totals, d.stop, d.stops[0], [...open_], day], () => drawS1(d));
    once('bud', [d.budgets], () => drawBudgets(d));
    once('e', [d.explorer, d.stop, showAttempts, day], () => drawExplorer(d));
    once('s5', [d.settings, allSettings], () => drawSettings(d));
    put($('foot'), 'Read ' + hhmm(d.generated_at) + ' (' + TZ + ') · refreshes every ' + REFRESH_MS / 1000 + ' s while this tab is open · Ninshubur v' + d.version +
      ' · this machine only. Numbers come from this data folder; where one cannot be read the page says so.');
    if (window.NinshuburWrites) window.NinshuburWrites.after(d);
    if (window.NinshuburScreen) window.NinshuburScreen.after(d); // the Crawler screen: sources, next fetch, time zone
    document.dispatchEvent(new CustomEvent('ninshubur:state'));  // the Prompts page redraws its read-only guardrails
  }

  function failed(text) {
    drawn.fail = text;
    if (!state) {
      const no = (what) => h('p', { class: 'empty' }, st('unk', 'Not read'), ' ' + what + ' could not be read; see the notice above. The page tries again in ' + REFRESH_MS / 1000 + ' s.');
      put($('s1-body'), no('The sources')); put($('bud-body'), no('The budgets')); put($('e-body'), no('The explorer')); put($('s5-body'), no('The settings'));
      put($('mapsvg'), s('text', { x: 20, y: 60, class: 'maptx' }, 'The two lines cannot be drawn: the state could not be read.'));
      put($('pill-crawler'), 'crawler: unknown'); put($('pill-explorer'), 'explorer: unknown');
    }
    put($('notices'), h('div', { class: 'notice stop' }, h('p', null, st('stop', 'The page cannot read the state.')), h('p', null, text),
      state ? h('p', { class: 'dim' }, 'What is shown below was read at ' + hhmm(state.generated_at) + ' and may be out of date.') : null));
    drawn.notices = null;
  }

  async function load() {
    try {
      const r = await fetch('/api/state', { cache: 'no-store', credentials: 'same-origin' });
      const j = await r.json();
      if (!r.ok) { failed((j.error || 'The server answered an error') + (j.detail ? ': ' + j.detail : '') + '.'); return; }
      state = j;
      render();
      health(j.generated_at);
    } catch (e) {
      failed('Ninshubur\'s server did not answer. Is `ninshubur serve` still running? The page tries again in ' + REFRESH_MS / 1000 + ' s.');
    }
  }

  /* The answer to show when none came. A preview writes nothing, so that can be said; a confirmed step may have been done before
     the connection was lost, so it is not known, and the caller reads the page again. */
  const noAnswer = (payload, nothing) => ({ ok: false, status: 0, body: payload && payload.confirm === true
    ? { unknown: true, error: 'No answer came from Ninshubur\'s server, so this may or may not have been done. Look at the page before you press again; is `ninshubur serve` still running?' }
    : { error: nothing } });
  const verdict = (b, no) => (b.unknown ? st('warn', 'Not known') : st('stop', no || 'Not done'));

  /* One dialog serves every question on the page. claim() makes it the caller's and returns the check to make before an answer is
     drawn: is the dialog still open on this question? What the answer changed on the page is read again either way.
     back() names a button for the focus when the one that opened the dialog has been replaced or switched off by then. */
  let asking = 0, goBack = null;
  const focusLost = () => { const a = document.activeElement; return !a || a === document.body || !document.body.contains(a) || !!a.closest('dialog:not([open])'); };
  document.getElementById('dlg').addEventListener('close', () => { const el = goBack && focusLost() && goBack(); if (el) el.focus(); });
  const claim = (back) => { const me = ++asking; goBack = back || null; return () => me === asking && document.getElementById('dlg').open; };

  window.NinshuburPage = { TOKEN, load, noAnswer, verdict, claim, focusLost, render: () => { if (state) render(); }, h, put, st, when, n0, mb, hhmm, dayOf, get state() { return state; }, setPending(n) { pending = n; drawn.map = null; if (state) render(); }, redraw(key) { drawn[key] = null; } };

  frame();
  drawLens();
  load();
  setInterval(() => { if (!document.hidden) load(); }, REFRESH_MS);
  document.addEventListener('visibilitychange', () => { if (!document.hidden) load(); });
})();
