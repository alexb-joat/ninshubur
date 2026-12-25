// SPDX-License-Identifier: Apache-2.0
// SPDX-FileCopyrightText: 2026 Alex Bubnov
/* The Crawler screen: every step of a fetch as it happens, and the page text the crawler parsed, read from GET /api/live.
   Crawled text goes in as text nodes only, never as markup. URLs found in it stay plain text: nothing here links to them or
   fetches them. Invisible and direction-changing characters are drawn as visible codes, so text can't hide or reorder itself.
   Nothing here stores anything: the text lives in this tab's memory and is gone when the tab closes. */
'use strict';
(() => {
  const P = window.NinshuburPage;
  const root = document.getElementById('pg-crawler');
  if (!P || !root) return;
  const { h, put, st } = P;
  const $ = (id) => document.getElementById(id);

  const KEEP_FETCHES = 12; // fetches kept in memory for "newer fetches"; older ones are forgotten
  const MAX_LINE = 4 * 1024 * 1024; // a line longer than this ends the stream (the server never sends one)
  const RETRY_IDLE_MS = 5000; // nothing to watch: ask again this often
  const RETRY_DOWN_MS = 15000; // the server did not answer, or refused
  const RETRY_HIDDEN_MS = 30000; // nothing to watch and the tab is hidden
  const STR_SHOW = 240; // characters of a long string shown before "show all"
  const HTML_LINES = 6000; // lines of an HTML text tree drawn
  const SEEN_MAX = 50000;
  const num = new Intl.NumberFormat('en');

  /* ---- small formatting helpers ---- */
  const tz = () => (P.state && P.state.timezone) || undefined;
  const clock = (ts) => { try { return new Intl.DateTimeFormat('en-GB', { timeZone: tz(), hour: '2-digit', minute: '2-digit', second: '2-digit', hour12: false }).format(new Date(ts * 1000)); } catch (e) { return ''; } };
  const hm = (ts) => { try { return new Intl.DateTimeFormat('en-GB', { timeZone: tz(), hour: '2-digit', minute: '2-digit', hour12: false }).format(new Date(ts * 1000)); } catch (e) { return ''; } };
  function size(b) {
    if (b === null || b === undefined) return '';
    if (b < 1024) return num.format(b) + ' B';
    if (b < 1024 * 1024) return (b < 10240 ? (b / 1024).toFixed(1) : num.format(Math.round(b / 1024))) + ' KB';
    return (b / 1048576).toFixed(1) + ' MB';
  }
  function dur(s) {
    if (s < 60) return 'under a minute';
    const m = Math.round(s / 60);
    if (m < 60) return m + ' min';
    return Math.floor(m / 60) + ' h' + (m % 60 ? ' ' + (m % 60) + ' min' : '');
  }
  const ms = (n) => num.format(Math.round(n));
  const plural = (n, one, many) => num.format(n) + ' ' + (n === 1 ? one : (many || one + 's'));
  const kbd = (k) => h('kbd', null, k);
  /* a choice from a short list, as buttons: the button opens the list and a second click closes it */
  function picker(id, label, value, options, onPick) {
    const open = S.pick === id;
    const shown = (options.find((o) => o[0] === value) || options[0] || ['', ''])[1];
    const btn = h('button', { class: 'btn sm', type: 'button', id: 'cr-pick-' + id, 'data-f': 'pick:' + id, 'aria-expanded': open ? 'true' : 'false', 'aria-controls': 'cr-list-' + id, 'aria-label': label + ': ' + shown }, shown, ' ▾');
    btn.addEventListener('click', () => { S.pick = open ? null : id; schedule(); });
    const list = open ? h('div', { class: 'pick-list', id: 'cr-list-' + id, role: 'group', 'aria-label': label }, options.map(([v, text]) => {
      const b = h('button', { class: 'btn sm', type: 'button', 'data-f': 'pick:' + id + ':' + v, 'aria-pressed': v === value ? 'true' : 'false' }, text);
      b.addEventListener('click', () => { S.pick = null; onPick(v); schedule(); });
      return b;
    })) : null;
    return h('span', { class: 'pick' }, btn, list);
  }
  document.addEventListener('click', (e) => { if (S.pick && !(e.target.closest && e.target.closest('.pick'))) { S.pick = null; schedule(); } });

  /* invisible, control and direction characters, drawn as visible codes so crawled text can't hide or reorder itself */
  const INVISIBLE = /[\u0000-\u0008\u000B\u000C\u000E-\u001F\u007F-\u009F­؜᠎​-‏‪-‮⁠-⁤⁦-⁯︀-️﻿￹-￻]|[\uDB40][\uDC00-\uDC7F]|[\n\r\t]/g;
  function visible(text, out) {
    let last = 0;
    INVISIBLE.lastIndex = 0;
    for (let m = INVISIBLE.exec(text); m; m = INVISIBLE.exec(text)) {
      if (m.index > last) out.push(text.slice(last, m.index));
      const c = m[0];
      if (c === '\n') out.push(h('span', { class: 'esc' }, '\\n'));
      else if (c === '\r') out.push(h('span', { class: 'esc' }, '\\r'));
      else if (c === '\t') out.push(h('span', { class: 'esc' }, '\\t'));
      else out.push(h('span', { class: 'inv', title: 'an invisible or direction-changing character, shown as its code' }, 'U+' + c.codePointAt(0).toString(16).toUpperCase().padStart(4, '0')));
      last = m.index + c.length;
    }
    if (last < text.length) out.push(text.slice(last));
    return out;
  }
  /* text with the spans a detector matched marked; everything else visible() */
  function marked(text, marks) {
    const out = [];
    const spans = [];
    for (const m of marks || []) {
      if (typeof m !== 'string' || !m) continue;
      let i = text.indexOf(m);
      while (i >= 0 && spans.length < 20) { spans.push([i, i + m.length]); i = text.indexOf(m, i + m.length); }
    }
    spans.sort((a, b) => a[0] - b[0]);
    let at = 0;
    for (const [a, b] of spans) {
      if (a < at) continue;
      visible(text.slice(at, a), out);
      out.push(h('mark', { class: 'taint', title: 'what set a taint detector off' }, visible(text.slice(a, b), [])));
      at = b;
    }
    visible(text.slice(at), out);
    return out;
  }

  /* ---- state ---- */
  const S = {
    fetches: [], // newest last
    open: new Map(), // source -> its current fetch
    shown: null, // the fetch on screen
    follow: true, // show each new fetch as it starts
    only: '', // follow this source only ('' = every source)
    newer: 0, // fetches that started while following was paused
    want: null, // a source just sent to Look now: its next fetch is shown even while paused
    sel: null, // the chosen step's key
    filter: 'all', // all | kept | dropped
    keys: false, // the key list is open
    pick: null, // the open picker
    idle: null, // the last idle event
    conn: 'connecting', // connecting | open | refused | down
    connMsg: '',
    lastTs: 0,
    tick: null, // the daemon's last suggestion event
    look: { open: false, busy: false, res: null, source: '', running: null, end: null },
    view: { opened: new Set(), closed: new Set(), ranges: new Set(), longs: new Set() },
  };
  const seen = new Set();
  const seenQ = [];
  let fid = 0;

  /* ---- events into fetches ---- */
  const ORDER = { checks: 1000, parse: 1001, taint: 1002, items: 1003, suggestion: 1004, done: 1005 };

  function newFetch(source, ts) {
    const old = S.open.get(source);
    if (old && !old.closed) old.closed = true; // the same source started another fetch: this one is over
    const f = { id: ++fid, source, t0: ts, t1: ts, last: null, chain: 0, rows: new Map(), page: null, fields: new Map(), recs: new Map(),
      look: false, done: null, ver: 0, closed: false, flist: [], capped: null };
    S.fetches.push(f);
    S.open.set(source, f);
    while (S.fetches.length > KEEP_FETCHES) {
      const i = S.fetches.findIndex((x) => x !== S.shown);
      S.fetches.splice(i, 1);
    }
    const mine = !S.only || source === S.only;
    if (S.want && source === S.want) { S.want = null; S.follow = true; showFetch(f); } else if (mine && (S.follow || !S.shown)) showFetch(f);
    else if (mine) S.newer++;
    return f;
  }

  function showFetch(f) {
    S.shown = f;
    S.sel = null;
    S.newer = 0;
    S.view = { opened: new Set(), closed: new Set(), ranges: new Set(), longs: new Set() };
    drawn.tree = null;
  }

  function fetchFor(ev) {
    const src = ev.source || '';
    let f = S.open.get(src);
    const cur = f && !f.closed ? f : null;
    const redirected = cur && cur.last && cur.last.step === 'response' && cur.last.verdict === 'redirect';
    if (!cur) return newFetch(src, ev.ts);
    if (ev.step === 'robots' && !redirected && cur.rows.size) return newFetch(src, ev.ts);
    if (ev.step === 'request' && !(ev.hop > 0) && [...cur.rows.keys()].some((k) => k.startsWith('request:'))) return newFetch(src, ev.ts);
    return cur;
  }

  function row(f, key, kind, order) {
    let r = f.rows.get(key);
    if (!r) { r = { key, kind, order, events: [], start: null, end: null }; f.rows.set(key, r); }
    return r;
  }

  function recOf(f, path) {
    let r = f.recs.get(path);
    if (!r) { r = { path, fields: [], taint: null, drop: null, marks: [] }; f.recs.set(path, r); }
    return r;
  }

  function add(ev) {
    if (ev.step === 'idle') {
      S.idle = ev;
      // the crawler is gone, or sends nothing any more: the end of a fetch it had started will not come. A look runs without it.
      if (ev.reason === 'daemon not running' || ev.reason === 'no viewer socket') for (const f of S.fetches) if (!f.look) f.closed = true;
      return 'idle';
    }
    if (ev.step === 'hello') return 'idle';
    if (ev.step === 'suggestion' && !ev.source) { S.tick = ev; return 'tick'; }
    const f = fetchFor(ev);
    const prev = f.last ? f.last.ts : ev.ts;
    f.t1 = Math.max(f.t1, ev.ts || f.t1);
    if (ev.look) f.look = true;
    let r = null;
    switch (ev.step) {
      case 'robots': r = row(f, 'robots:' + f.chain, 'robots', f.chain * 3); break;
      case 'request': r = row(f, 'request:' + f.chain, 'request', f.chain * 3 + 1); break;
      case 'response':
        r = row(f, 'response:' + f.chain, 'response', f.chain * 3 + 2);
        if (ev.verdict === 'redirect') f.chain++;
        break;
      case 'transport_check': case 'byte_check': r = row(f, 'checks', 'checks', ORDER.checks); break;
      case 'page': f.page = ev; f.ver++; break;
      case 'field':
        if (ev.verdict === 'capped') { f.capped = ev.reason || 'not every field was sent'; break; }
        f.flist.push(ev);
        if (ev.where) f.fields.set(ev.where, ev);
        if (ev.record) recOf(f, ev.record).fields.push(ev);
        f.ver++;
        break;
      case 'taint':
        r = row(f, 'taint', 'taint', ORDER.taint);
        if (ev.where) recOf(f, ev.where).taint = ev;
        f.ver++;
        break;
      case 'item':
        r = row(f, 'items', 'items', ORDER.items);
        if (ev.where) { recOf(f, ev.where).drop = ev; f.ver++; }
        break;
      case 'parse': r = row(f, 'parse', 'parse', ORDER.parse); break;
      case 'suggestion': r = row(f, 'suggestion', 'suggestion', ORDER.suggestion); break;
      case 'done':
        r = row(f, 'done', 'done', ORDER.done);
        f.done = ev;
        f.closed = true;
        if (S.look.running && ev.look && ev.source === S.look.running) { S.look.running = null; S.look.end = ev; }
        break;
      default: break;
    }
    if (r) {
      r.events.push(ev);
      const start = ev.step === 'response' && typeof ev.ms === 'number' ? Math.max(f.t0, ev.ts - ev.ms / 1000) : prev;
      r.start = r.start === null ? start : Math.min(r.start, start);
      r.end = r.end === null ? ev.ts : Math.max(r.end, ev.ts);
    }
    f.last = ev;
    return f;
  }

  function onLine(line) {
    let ev;
    try { ev = JSON.parse(line); } catch (e) { return null; }
    if (!ev || typeof ev !== 'object' || typeof ev.step !== 'string') return null;
    // the daemon's socket gave this page's place to a newer viewer (or, an older daemon, refused it): no fetch event,
    // and no quick reconnect, so more open tabs than places take turns slowly instead of pushing each other out
    if (ev.step === 'closed' || ev.step === 'refused') { S.conn = 'refused'; S.connMsg = String(ev.reason || ev.step); schedule(); return 'closed'; }
    const key = ev.seq + '|' + ev.ts + '|' + ev.step;
    if (ev.seq !== undefined && seen.has(key)) return 'dup';
    if (ev.seq !== undefined) {
      seen.add(key); seenQ.push(key);
      if (seenQ.length > SEEN_MAX) seen.delete(seenQ.shift());
    }
    if (typeof ev.ts === 'number' && ev.ts > S.lastTs) S.lastTs = ev.ts;
    const got = add(ev);
    schedule();
    return got === 'idle' ? 'idle' : 'event';
  }

  /* ---- the stream: fetch() with a reader, so the token can travel in a header ---- */
  let ctrl = null, timer = null, gen = 0, streaming = false;
  function reconnect(delay) { clearTimeout(timer); timer = setTimeout(connect, delay); }
  async function connect() {
    clearTimeout(timer);
    if (ctrl) ctrl.abort();
    const my = ++gen;
    ctrl = new AbortController();
    let onlyIdle = true, closed = false;
    try {
      const r = await fetch('/api/live' + (S.lastTs ? '?since=' + S.lastTs : ''), { headers: { 'X-Ninshubur-Token': P.TOKEN }, cache: 'no-store', credentials: 'same-origin', signal: ctrl.signal });
      if (!r.ok || !r.body) {
        let msg = '';
        try { msg = (await r.json()).error || ''; } catch (e) { msg = ''; }
        S.conn = 'refused'; S.connMsg = msg || 'HTTP ' + r.status; schedule();
        reconnect(RETRY_DOWN_MS);
        return;
      }
      S.conn = 'open'; streaming = true; schedule();
      const reader = r.body.getReader();
      const dec = new TextDecoder();
      let buf = '';
      for (;;) {
        const { value, done } = await reader.read();
        if (done) break;
        buf += dec.decode(value, { stream: true });
        let i;
        while ((i = buf.indexOf('\n')) >= 0) {
          const line = buf.slice(0, i);
          buf = buf.slice(i + 1);
          const got = line.trim() ? onLine(line) : null;
          if (got === 'event') onlyIdle = false;
          if (got === 'closed') closed = true;
        }
        if (buf.length > MAX_LINE) { ctrl.abort(); break; }
      }
    } catch (e) {
      if (my !== gen) return; // a newer connection took over
      streaming = false;
      S.conn = 'down'; schedule();
      reconnect(RETRY_DOWN_MS);
      return;
    }
    if (my !== gen) return;
    streaming = false;
    reconnect(closed ? (document.hidden ? RETRY_HIDDEN_MS : RETRY_DOWN_MS) : onlyIdle ? (document.hidden ? RETRY_HIDDEN_MS : RETRY_IDLE_MS) : 300);
  }
  document.addEventListener('visibilitychange', () => { if (!document.hidden && !streaming) reconnect(0); });

  /* ---- drawing, at most once a frame ---- */
  const drawn = {};
  let pending = false;
  function schedule() {
    if (pending) return;
    pending = true;
    requestAnimationFrame(() => { pending = false; draw(); });
  }
  function draw() {
    const a = document.activeElement;
    const had = a && a !== root && root.contains(a) ? (a.dataset && a.dataset.f) || '' : null;
    drawHead();
    drawSteps();
    drawText();
    drawLook();
    drawSuggestions();
    if (had !== null && !a.isConnected) {
      const back = had ? [...root.querySelectorAll('[data-f]')].find((n) => n.dataset.f === had) : null;
      (back || root).focus({ preventScroll: true });
    }
  }

  const running = () => S.fetches.some((f) => !f.closed && S.lastTs - f.t1 < 90);

  /* ---- head: what the screen is doing, and following ---- */
  function drawHead() {
    let kind = 'unk', text;
    const idleWhy = S.idle && S.idle.reason;
    if (S.conn === 'refused') { kind = 'stop'; text = 'the live feed refused this page: ' + S.connMsg; }
    else if (S.conn === 'down') { kind = 'warn'; text = 'Ninshubur\'s server did not answer · trying again'; }
    else if (S.conn === 'connecting') text = 'connecting to the live feed…';
    else if (running()) {
      kind = 'info';
      text = 'live · ' + (S.follow ? (S.only ? 'following ' + S.only + ' only' : 'following each fetch') : 'following paused while you read');
    } else if (idleWhy === 'daemon not running') { kind = 'warn'; text = 'idle · the crawler is not running'; }
    else if (idleWhy === 'no viewer socket') { kind = 'warn'; text = 'idle · the crawler runs without a live feed'; }
    else if (S.idle && S.idle.verdict === 'stopped') { kind = 'stop'; text = 'idle · all fetching is stopped'; }
    else text = 'idle · nothing fetching';
    const chip = $('cr-chip');
    chip.className = 'st chip ' + kind + ' ' + kind;
    put(chip, text);

    const sig = JSON.stringify([S.follow, S.only, S.newer, sources(), S.pick === 'only']);
    if (drawn.follow !== sig) {
      drawn.follow = sig;
      const btn = h('button', { class: 'btn sm', type: 'button', 'data-f': 'follow', 'aria-pressed': S.follow ? 'true' : 'false', title: S.follow ? 'Pause following, to read this fetch while others arrive' : 'Show the newest fetch and follow each new one' },
        S.follow ? '❚❚ Pause following' : '▶ Resume following', kbd('Space'));
      btn.addEventListener('click', toggleFollow);
      const sel = picker('only', 'Follow', S.only, [['', 'every source'], ...sources().map((n) => [n, n])], (v) => { S.only = v; resume(); });
      put($('cr-follow'), h('span', { class: 'dim small' }, 'Follow:'), btn, sel, !S.follow && S.newer ? h('span', { class: 'small' }, plural(S.newer, 'newer fetch', 'newer fetches')) : null);
    }
    put($('cr-next'), nextLine(true));
  }

  function sources() {
    const d = P.state;
    if (!d || !d.sources) return [];
    return d.sources.filter((r) => r.fetchable && !r.hand_off_only).map((r) => r.name).sort();
  }

  function nextDue() {
    const d = P.state;
    if (S.idle && S.idle.next_source && S.idle.next_due_at) return { name: S.idle.next_source, at: S.idle.next_due_at, now: S.lastTs || Date.now() / 1000 };
    if (!d || !d.sources) return null;
    const due = d.sources.filter((r) => r.fetchable && !r.hand_off_only && r.next_due_at).sort((a, b) => a.next_due_at - b.next_due_at);
    return due.length ? { name: due[0].name, at: due[0].next_due_at, now: d.generated_at } : null;
  }

  function nextLine(short) {
    const d = P.state;
    if (d && d.stop && d.stop.active) return short ? 'all fetching is stopped' : 'All fetching is stopped, so nothing fetches by itself; Look now is refused too until fetching is resumed.';
    const n = nextDue();
    if (!n) return short ? '' : 'No source is due: none is admitted and enabled yet.';
    const left = n.at - Date.now() / 1000;
    const when = left <= 0 ? 'due now' : 'in ' + dur(left);
    return short ? 'next fetch: ' + n.name + ' ' + when + ' (' + hm(n.at) + ')' : [h('span', null, 'Next: '), h('b', null, n.name), ' ' + when + ' ', h('span', { class: 'dim' }, '(' + hm(n.at) + ')'), '.'];
  }

  function toggleFollow() { if (S.follow) pause(); else resume(); }
  function pause() { if (!S.follow) return; S.follow = false; schedule(); }
  function resume() {
    S.follow = true;
    const mine = S.fetches.filter((f) => !S.only || f.source === S.only);
    const latest = mine[mine.length - 1];
    if (latest && latest !== S.shown) showFetch(latest);
    S.newer = 0;
    schedule();
  }

  /* ---- C2: the steps, with where each one's time went ---- */
  function rowsOf(f) { return [...f.rows.values()].sort((a, b) => a.order - b.order); }
  const STEP_NAMES = { robots: 'robots.txt', request: 'request', response: 'response', checks: 'checks', parse: 'parse', taint: 'taint', items: 'items', suggestion: 'suggestions', done: 'done' };

  function describe(f, r) {
    const ev = r.events[r.events.length - 1];
    const v = ev.verdict;
    switch (r.kind) {
      case 'robots':
        return v === 'refused' ? ['stop', 'robots.txt · refused', ev.reason || 'robots.txt does not allow this path']
          : ['ok', 'robots.txt', 'allowed: ' + pathOf(ev.url) + (ev.reason ? ' · ' + ev.reason : '')];
      case 'request':
        if (v === 'refused') return ['stop', 'request · refused', ev.reason || 'refused by policy'];
        return ['ok', 'request' + (ev.hop ? ' · after redirect ' + ev.hop : ''), (ev.method || 'GET') + ' ' + hostOf(ev.url) + ' · ' +
          (ev.conditional ? 'asks only for what changed' : 'no conditional headers, so a page always comes back')];
      case 'response': {
        if (v === 'error') return ['stop', 'no answer', ev.reason || 'the request failed'];
        const t2 = [];
        if (typeof ev.wait_ms === 'number') t2.push('waited ' + ms(ev.wait_ms) + ' ms for the server', 'received ' + ms(ev.recv_ms) + ' ms');
        if (ev.pause_ms) t2.push('polite pause ' + ms(ev.pause_ms) + ' ms first');
        if (v === 'redirect') t2.unshift('a redirect, followed under the same rules');
        const kind = v === 'redirect' ? 'info' : ev.status >= 400 ? 'stop' : 'ok';
        return [kind, [ev.status, size(ev.bytes), ev.ms !== null && ev.ms !== undefined ? ms(ev.ms) + ' ms' : ''].filter((x) => x !== '' && x !== null && x !== undefined).join(' · '), t2.join(' · ')];
      }
      case 'checks': {
        const parts = r.events.map((e) => (e.step === 'transport_check' ? 'transport' : 'bytes') + (e.verdict === 'pass' ? ' pass' : ' flagged' + (e.reason ? ': ' + e.reason : '')));
        const bad = r.events.some((e) => e.verdict !== 'pass');
        const pg = f.page;
        if (pg && !bad) parts.push('page text sent to this screen' + (pg.truncated ? ', cut at 256 KB' : ''));
        if (bad) parts.push('a flagged page is not parsed or shown');
        return [bad ? 'stop' : 'ok', 'checks', parts.join(' · ')];
      }
      case 'parse': {
        const passed = (ev.checked || 0) - (ev.violations || 0);
        const t2 = [num.format(passed) + ' of ' + num.format(ev.checked || 0) + ' field checks passed', plural(ev.dropped_rows || 0, 'row') + ' dropped'];
        if (ev.reason) t2.push(ev.reason);
        return [v === 'flagged' ? 'warn' : 'ok', 'parse · ' + plural(ev.items || 0, 'item'), t2.join(' · ')];
      }
      case 'taint': {
        const sev = {};
        for (const e of r.events) sev[e.verdict] = (sev[e.verdict] || 0) + 1;
        const t1 = 'taint · ' + Object.entries(sev).map(([k, n]) => n + ' ' + k).join(', ');
        const where = r.events.map((e) => idxOf(e.where)).filter((x) => x !== null);
        const codes = [...new Set(r.events.flatMap((e) => e.codes || []))].join(', ');
        const what = r.events.every((e) => e.verdict === 'high') ? (r.events.length === 1 ? 'that row is dropped' : 'those rows are dropped')
          : r.events.every((e) => e.verdict === 'medium') ? (r.events.length === 1 ? 'that row is held for review' : 'those rows are held for review') : 'high rows are dropped, medium ones held';
        return ['warn', t1, codes + (where.length ? ' in item ' + where.slice(0, 4).join(', ') + (where.length > 4 ? '…' : '') : '') + ' · ' + what];
      }
      case 'items': {
        // rows dropped while parsing (they carry where) never became items; the rest are the items the run counted
        const c = { kept: 0, held: 0, dropped: 0 };
        const why = {}, early = {};
        let rows = 0;
        for (const e of r.events) {
          if (e.where) { rows++; const k = (e.reason || 'dropped').split(':')[0]; early[k] = (early[k] || 0) + 1; continue; }
          c[e.verdict] = (c[e.verdict] || 0) + 1;
          if (e.reason) { const k = e.reason.split(':')[0]; why[k] = (why[k] || 0) + 1; }
        }
        const n = c.kept + c.held + c.dropped;
        const t1 = n ? plural(n, 'item') + ': ' + (f.look ? 'would keep ' : 'kept ') + num.format(c.kept) + (c.held ? ' · held ' + num.format(c.held) : '') + (c.dropped ? ' · dropped ' + num.format(c.dropped) : '')
          : plural(rows, 'row') + ' dropped while parsing';
        const t2 = [];
        if (Object.keys(why).length) t2.push(Object.entries(why).map(([k, m]) => m + ' ' + k).join(' · '));
        if (rows && n) t2.push(plural(rows, 'more row') + ' never became items (' + Object.keys(early).join(', ') + ')');
        t2.push(f.look ? 'nothing stored: this is a look' : 'stored in the database, page text not');
        return ['ok', t1, t2.join(' · ')];
      }
      case 'suggestion':
        return ['ok', v === 'skipped' ? 'suggestions · none from a look' : plural(ev.count || 0, 'suggestion') + ' rebuilt', ev.reason || ''];
      case 'done': {
        const kind = v === 'ok' ? 'ok' : v === 'refused' || v === 'stopped' || v === 'failed' ? 'stop' : 'warn';
        const t2 = [ev.reason || ''];
        if (ev.next_due_at) t2.push('next run ' + hm(ev.next_due_at));
        return [kind, 'done · ' + (v === 'ok' ? (f.look ? 'look finished' : 'fetched') : v), t2.filter(Boolean).join(' · ')];
      }
      default:
        return ['unk', r.kind, ''];
    }
  }
  function hostOf(u) { try { return new URL(u).host; } catch (e) { return u || ''; } }
  function pathOf(u) { try { const x = new URL(u); return x.pathname + x.search; } catch (e) { return u || ''; } }
  function idxOf(where) { const m = /\[(\d+)\][^[]*$/.exec(where || ''); return m ? Number(m[1]) : null; }

  /* where the fetch's time went: the polite pause, waiting for the server, receiving bytes, and Ninshubur's own work */
  function timeParts(f) {
    const total = Math.max(1, (f.t1 - f.t0) * 1000);
    let pause = 0, wait = 0, recv = 0;
    for (const r of f.rows.values()) {
      if (r.kind !== 'response') continue;
      for (const e of r.events) { pause += e.pause_ms || 0; wait += e.wait_ms || 0; recv += e.recv_ms || 0; }
    }
    return { total, pause, wait, recv, own: Math.max(0, total - pause - wait - recv) };
  }

  function timeSentence(f) {
    const t = timeParts(f);
    if (t.total < 2) return 'Every step took under a millisecond.';
    const parts = [['pause', 'the polite pause before sending: this host is asked one request at a time, at its own pace'], ['wait', 'waiting for the server'],
      ['recv', 'receiving the page'], ['own', 'Ninshubur\'s own checks and parsing']];
    const [k, words] = parts.reduce((a, b) => (t[b[0]] > t[a[0]] ? b : a));
    return 'Most of the time went to ' + words + ' (' + ms(t[k]) + ' of ' + ms(t.total) + ' ms).';
  }

  function bar(f, r) {
    const total = Math.max(0.001, f.t1 - f.t0);
    const pct = (x) => Math.max(0, Math.min(100, (x / total) * 100));
    const wf = h('span', { class: 'wf', 'aria-hidden': 'true' });
    const seg = (cls, a, b) => {
      const i = h('i', { class: cls || null });
      i.style.left = pct(a - f.t0) + '%';
      i.style.width = Math.max(0.6, pct(b - a)) + '%';
      wf.append(i);
    };
    const ev = r.kind === 'response' ? r.events[r.events.length - 1] : null;
    if (ev && typeof ev.wait_ms === 'number') {
      const end = ev.ts, recvAt = end - ev.recv_ms / 1000, sent = recvAt - ev.wait_ms / 1000, from = sent - (ev.pause_ms || 0) / 1000;
      if (ev.pause_ms) seg('pause', from, sent);
      seg('wait', sent, recvAt);
      seg('dl', recvAt, end);
    } else seg(null, r.start, r.end);
    return wf;
  }

  function outlineOf(f, r) {
    const paths = new Set();
    let all = false, words = '';
    if (!r) return { paths, all, words };
    const n = r.kind;
    if (n === 'robots' || n === 'request') words = 'touched no part of this page text: it happens before the page arrives';
    else if (n === 'response' || n === 'checks') { all = true; words = 'read every byte of this page'; }
    else if (n === 'parse') {
      for (const rec of f.recs.keys()) { const p = parentOf(rec); if (p) paths.add(p); }
      words = paths.size ? 'read the list of records outlined below' : 'read the page';
    } else if (n === 'taint') {
      for (const rec of f.recs.values()) if (rec.taint) { paths.add(rec.path); for (const fe of rec.fields) if (fe.taint) paths.add(fe.where); }
      words = 'found what is outlined';
    } else if (n === 'items') {
      for (const rec of f.recs.values()) if (rec.drop || (rec.taint && rec.taint.verdict)) paths.add(rec.path);
      words = paths.size ? 'dropped or held the outlined rows; every other row was kept' : 'kept every row';
    } else words = 'touched no part of this page text: it comes after the page was read';
    return { paths, all, words };
  }

  function drawSteps() {
    const f = S.shown;
    if (!f) {
      put($('c2-title'), 'Coming up');
      const sig = JSON.stringify(['idle', P.state && P.state.generated_at, S.keys]);
      if (drawn.steps !== sig) { drawn.steps = sig; put($('c2-body'), upcoming(), h('div', { class: 'keys' }, keysButton()), S.keys ? keyList() : null); }
      return;
    }
    const rows = rowsOf(f);
    const sig = JSON.stringify([f.id, f.t1, rows.length, rows.map((r) => r.events.length), S.sel, !!f.page, f.closed, S.keys]);
    if (drawn.steps === sig) return;
    drawn.steps = sig;
    put($('c2-title'), (f.look ? 'Steps · a look at ' : 'Steps · ') + (f.source || 'unknown source') + ' · ' + clock(f.t0) + ' · ' + ms((f.t1 - f.t0) * 1000) + ' ms');
    const items = rows.map((r, i) => {
      const [kind, t1, t2] = describe(f, r);
      const selected = S.sel === r.key;
      const out = selected ? outlineOf(f, r) : null;
      const showsText = selected && out && (out.all || out.paths.size);
      const li = h('li', { class: selected ? 'sel' : null, 'data-key': r.key, 'aria-current': selected ? 'true' : null },
        h('span', { class: 'dot ' + kind, 'aria-hidden': 'true' }, kind === 'warn' ? h('b', null, '!') : kind === 'stop' ? '' : kind === 'ok' ? '✓' : '•'),
        h('div', null, h('div', { class: 't1' }, (i + 1) + ' · ' + t1, h('span', { class: 'sr' }, ' (' + ({ ok: 'done', warn: 'needs a look', stop: 'refused or failed', info: 'note' }[kind] || '') + ')')),
          t2 ? h('div', { class: 't2' }, t2, showsText ? h('b', null, ' · outlined in the page text') : null) : null),
        h('span', { class: 'tm' }, bar(f, r), '+' + ms((r.end - f.t0) * 1000) + (i === 0 ? ' ms' : '')));
      li.addEventListener('click', () => choose(r.key, false));
      return li;
    });
    if (!f.closed) items.push(h('li', { class: 'wait' }, h('span', { class: 'dot run', 'aria-hidden': 'true' }), h('div', null, h('div', { class: 't2' }, 'working… the next step appears here as it happens')), h('span')));
    const list = h('ol', { class: 'steps', 'aria-label': 'The steps of this fetch; choose one to outline what it touched' }, items);
    const t = timeParts(f);
    const legend = h('div', { class: 'bars' }, h('span', null, h('span', { class: 'wf' }, h('i', { class: 'wait' })), 'waiting for the server'),
      h('span', null, h('span', { class: 'wf' }, h('i', { class: 'dl' })), 'receiving bytes'), t.pause ? h('span', null, h('span', { class: 'wf' }, h('i', { class: 'pause' })), 'polite pause') : null,
      h('span', null, h('span', { class: 'wf' }, h('i')), 'Ninshubur\'s own work'));
    const keys = h('div', { class: 'keys' }, h('span', null, kbd('j'), kbd('k'), ' step'), h('span', null, kbd('Enter'), ' show in page'), h('span', null, kbd('Space'), ' pause or follow'), keysButton());
    put($('c2-body'), h('p', { class: 'dim small' }, timeSentence(f)), legend, list, keys, S.keys ? keyList() : null);
  }

  function keysButton() {
    const b = h('button', { class: 'btn sm', type: 'button', 'data-f': 'keys', 'aria-expanded': S.keys ? 'true' : 'false', 'aria-controls': 'cr-keylist' }, kbd('?'), ' all keys');
    b.addEventListener('click', () => { S.keys = !S.keys; drawn.steps = null; schedule(); });
    return b;
  }

  function keyList() {
    const k = (keys, what) => [h('dt', null, keys.map(kbd)), h('dd', null, what)];
    return h('dl', { class: 'keylist', id: 'cr-keylist' },
      k(['j', '↓'], 'next step (↓ while the steps have focus)'), k(['k', '↑'], 'previous step'), k(['Enter'], 'show in the page text what the chosen step touched, opening what hides it'),
      k(['Esc'], 'clear the outline, or close this list'), k(['Space'], 'pause following, or resume and show the newest fetch'), k(['l'], 'Look now: preview a look at the chosen source'),
      k(['?'], 'open or close this list'), h('dt'), h('dd', { class: 'dim' }, 'The keys work while the Crawler screen has focus: click it, or Tab into it.'));
  }

  function upcoming() {
    const d = P.state;
    if (!d || !d.sources) return h('p', { class: 'empty' }, 'Reading the sources…');
    const due = d.sources.filter((r) => r.fetchable && !r.hand_off_only && r.next_due_at).sort((a, b) => a.next_due_at - b.next_due_at).slice(0, 4);
    const last = d.sources.filter((r) => r.last_run_at).sort((a, b) => b.last_run_at - a.last_run_at)[0];
    const kids = [];
    if (last) kids.push(h('p', { class: 'small' }, 'Last run: ', h('span', { class: 'mono' }, last.name), ' at ' + hm(last.last_run_at) + ' · ' + last.label + '. Its page was never written to disk, so it can\'t be shown again; a new fetch or Look now shows one.'));
    if (due.length) {
      kids.push(h('table', { class: 't upcoming' }, h('tbody', null, due.map((r) => h('tr', null, h('td', { class: 'mono' }, r.name), h('td', null, 'T' + r.tier),
        h('td', { class: 'n' }, hm(r.next_due_at) + ' · ' + (r.next_due_at - d.generated_at <= 0 ? 'due now' : 'in ' + dur(r.next_due_at - d.generated_at))))))));
    } else kids.push(h('p', { class: 'empty' }, 'No source is due.'));
    return kids;
  }

  function choose(key, show) {
    S.sel = S.sel === key && !show ? null : key;
    pause();
    drawn.steps = null;
    schedule();
    if (show) requestAnimationFrame(() => { reveal(); });
  }

  function step(dir) {
    const f = S.shown;
    if (!f) return;
    const rows = rowsOf(f);
    if (!rows.length) return;
    let i = rows.findIndex((r) => r.key === S.sel);
    i = i < 0 ? (dir > 0 ? 0 : rows.length - 1) : Math.max(0, Math.min(rows.length - 1, i + dir));
    S.sel = rows[i].key;
    pause();
    drawn.steps = null;
    schedule();
  }

  /* ---- C1: the page text, as the crawler saw it ---- */
  let nodes = new Map(); // tree path -> its line, for outlines
  let ranges = []; // folded runs of ordinary records: {from, to, el, list}

  function parentOf(p) {
    const m = /^(.*)(\.[^.[\]]+|\[\d+\])$/.exec(p || '');
    return m ? m[1] : null;
  }

  function drawText() {
    const f = S.shown;
    const newer = !S.follow && S.newer ? h('button', { class: 'pill', type: 'button', 'data-f': 'newer', title: 'Resume following and show the newest fetch' }, plural(S.newer, 'newer fetch', 'newer fetches') + ' · Show latest', kbd('Space')) : null;
    if (newer) newer.addEventListener('click', resume);
    put($('c1-newer'), newer);
    if (!f) {
      put($('c1-title'), 'What the crawler saw');
      const sig = JSON.stringify(['idle', S.idle, P.state && P.state.generated_at, S.conn, Math.floor(Date.now() / 60000)]);
      if (drawn.tree === sig) return;
      const fresh = !String(drawn.tree || '').startsWith('["idle"');
      drawn.tree = sig;
      const why = S.idle && S.idle.reason === 'daemon not running' ? h('p', null, 'The crawler is not running, so nothing fetches by itself (', h('span', { class: 'mono' }, 'ninshubur run --daemon'), ' starts it). Look now works without it.')
        : S.idle && S.idle.reason === 'no viewer socket' ? h('p', null, 'The crawler is running but serves no live feed on this system, so its fetches can\'t be watched here. Look now works.')
          : h('p', null, nextLine(false), ' This screen wakes up by itself when a fetch starts.');
      if (fresh || !$('cr-idle-why')) {
        const look = h('button', { class: 'btn pri', type: 'button', 'data-f': 'idle-look' }, 'Look now…');
        look.addEventListener('click', openLook);
        put($('c1-body'), h('div', { class: 'cr-empty' }, h('h3', null, 'Nothing fetching right now.'), h('div', { id: 'cr-idle-why' }),
          h('p', { class: 'dim' }, 'Raw pages are never written to disk: a page fetched before you opened this screen is gone for good.'),
          h('p', { class: 'acts' }, look, ' ', h('span', { class: 'dim small' }, 'fetch one source once, to see it here; nothing is stored'))));
      }
      put($('cr-idle-why'), why);
      return;
    }
    const sig = JSON.stringify([f.id, f.ver, f.closed, S.filter, S.view.opened.size, S.view.closed.size, S.view.ranges.size, S.view.longs.size, drawn.treeKick || 0]);
    if (drawn.tree !== sig) {
      drawn.tree = sig;
      const keep = $('cr-tree') ? $('cr-tree').scrollTop : 0;
      buildText(f);
      if ($('cr-tree')) $('cr-tree').scrollTop = keep;
    }
    applyOutline();
  }

  function buildText(f) {
    const pg = f.page;
    let data, asText = false;
    if (pg && pg.kind === 'json') { try { data = JSON.parse(pg.text); } catch (e) { asText = true; } }
    const kindWord = pg ? (asText ? 'plain text' : pg.kind === 'json' ? 'JSON tree' : 'HTML text tree') : '';
    put($('c1-title'), 'What the crawler saw · ' + (f.source || 'unknown source') + (pg ? ' · ' + size(pg.bytes) + ' · ' + kindWord + (pg.truncated ? ' · cut at 256 KB' : '') : ''));
    nodes = new Map();
    ranges = [];
    if (!pg) { put($('c1-body'), h('div', { class: 'cr-empty' }, noPage(f))); return; }
    const legend = h('div', { class: 'legend' }, asText ? null : h('span', null, h('span', { class: 'kept mono' }, 'kept'), 'declared field, kept'),
      asText ? null : h('span', null, h('span', { class: 'cut mono' }, 'struck'), 'not declared or not valid, never stored'),
      h('span', null, h('mark', { class: 'taint mono' }, 'marked'), 'what a taint detector found'),
      h('span', null, h('span', { class: 'mono out-sample' }, 'outlined'), 'what the chosen step touched'),
      h('span', null, 'links are plain text: nothing here is clickable or fetched'));
    const box = h('div', { class: 'tree', id: 'cr-tree', tabindex: '0', role: 'region', 'aria-label': 'The page text as the crawler saw it' });
    let tool = null, summary = null;
    if (pg.kind === 'json') {
      if (!asText) {
        const t = jsonTree(f, data, box);
        tool = t.tool; summary = t.summary;
      } else {
        box.append(h('div', { class: 'ln' }, h('span', { class: 'dim' }, pg.truncated ? 'The page was cut at 256 KB, so it is shown as plain text, not as a tree.' : 'This text is not valid JSON, so it is shown as plain text.')));
        textLines(f, pg.text.split('\n'), box, false);
      }
    } else textLines(f, pg.text.split('\n'), box, true);
    box.addEventListener('wheel', pause, { passive: true });
    box.addEventListener('touchstart', pause, { passive: true });
    const note = h('p', { class: 'outnote', id: 'cr-outnote' });
    put($('c1-body'), legend, tool, note, box, summary,
      h('p', { class: 'dim small cr-memo' }, 'This text exists only in this tab\'s memory while you watch. It is never written to disk, and it is gone when you leave this page.'));
  }

  function noPage(f) {
    const rows = rowsOf(f);
    const resp = rows.filter((r) => r.kind === 'response').map((r) => r.events[r.events.length - 1]).pop();
    const checks = f.rows.get('checks');
    const refused = rows.find((r) => r.events.some((e) => e.verdict === 'refused'));
    if (refused) return [h('h3', null, 'Refused, so nothing was fetched.'), h('p', null, refused.events.find((e) => e.verdict === 'refused').reason || '')];
    if (resp && resp.status === 304) return [h('h3', null, 'Not changed since the last fetch.'), h('p', null, 'The server answered 304: the crawler asked only for what changed, and nothing had. Look now always asks for the whole page.')];
    if (resp && resp.verdict === 'error') return [h('h3', null, 'No page came back.'), h('p', null, resp.reason || '')];
    if (checks && checks.events.some((e) => e.verdict !== 'pass')) return [h('h3', null, 'The page failed a check, so its text is not shown.'), h('p', null, 'A page is shown only after both the transport and byte checks pass. ' + checks.events.filter((e) => e.verdict !== 'pass').map((e) => e.reason || e.step).join(' · '))];
    if (resp && resp.status && resp.status !== 200) return [h('h3', null, 'HTTP ' + resp.status + ': no page to show.')];
    if (!f.closed && !checks) return [h('h3', null, 'Waiting for the page…'), h('p', null, 'Its text arrives here after the transport and byte checks pass.')];
    return [h('h3', null, 'This screen joined after the page arrived.'), h('p', null, 'The next fetch shows its text from the start.')];
  }

  /* -- JSON as a tree, with the crawler's verdicts on it -- */
  function jsonTree(f, data, box) {
    const recPaths = new Set(f.recs.keys());
    const listPath = (() => { for (const p of recPaths) { const q = parentOf(p); if (q !== null && /\[\d+\]$/.test(p)) return q; } return null; })();
    const declared = new Set(); // every path that holds a declared field, and the field paths themselves
    for (const w of f.fields.keys()) { let p = w; while (p && !recPaths.has(p)) { declared.add(p); p = parentOf(p); } }
    const recOfPath = (p) => { let q = p; while (q) { if (recPaths.has(q)) return f.recs.get(q); q = parentOf(q); } return null; };
    const recState = (rec) => {
      if (!rec) return null;
      if (rec.drop) return ['x', 'droprow', 'row dropped · ' + (rec.drop.reason || '')];
      if (rec.taint && rec.taint.verdict === 'high') return ['x', 'droprow', 'row dropped · taint ' + (rec.taint.codes || []).join(', ') + ', high'];
      if (rec.taint) return ['w', 'heldrow', 'row held · taint ' + (rec.taint.codes || []).join(', ') + ', ' + rec.taint.verdict];
      return null;
    };
    const keptIn = (rec) => rec ? rec.fields.filter((x) => x.verdict === 'kept').length : 0;
    const records = listPath !== null ? walk(data, listPath) : null;
    const nRec = Array.isArray(records) ? records.length : recPaths.size;
    const special = [...f.recs.values()].filter((r) => recState(r));
    const nDrop = special.filter((r) => recState(r)[0] === 'x').length, nHeld = special.length - nDrop;

    // which keys of the records were read, and which were never declared
    const read = new Set(), never = new Set();
    if (Array.isArray(records)) records.forEach((rec, i) => {
      if (!rec || typeof rec !== 'object' || Array.isArray(rec)) return;
      for (const k of Object.keys(rec)) (declared.has(listPath + '[' + i + '].' + k) ? read : never).add(k);
    });
    for (const k of read) never.delete(k);

    const line = (depth, cls, path, ...kids) => {
      const el = h('div', { class: 'ln' + (cls ? ' ' + cls : '') }, h('span', { class: 'body' }, kids));
      el.style.paddingLeft = depth * 14 + 'px';
      if (path !== null && path !== undefined && !nodes.has(path)) nodes.set(path, el);
      return el;
    };
    const why = (el, cls, text) => { el.append(h('span', { class: 'why' + (cls ? ' ' + cls : '') }, text)); return el; };
    const keyNode = (k) => (k === null ? [] : [h('span', { class: 'k' }, typeof k === 'number' ? '[' + k + ']' : JSON.stringify(k)), h('span', { class: 'p' }, typeof k === 'number' ? ' ' : ': ')]);

    const prim = (v, path, marks) => {
      if (typeof v === 'string') {
        let shown = v, rest = 0;
        if (v.length > STR_SHOW && !S.view.longs.has(path)) {
          let cut = STR_SHOW;
          for (const m of marks || []) { const i = v.indexOf(m); if (i >= 0) cut = Math.max(cut, i + m.length + 20); }
          if (cut < v.length) { shown = v.slice(0, cut); rest = v.length - cut; }
        }
        const out = [h('span', { class: 'v' }, '"', marked(shown, marks), rest ? '…' : '', '"')];
        if (rest || S.view.longs.has(path)) {
          const b = h('button', { class: 'more', type: 'button', 'data-f': 'more:' + path, 'aria-expanded': rest ? 'false' : 'true' }, rest ? 'show ' + num.format(rest) + ' more characters' : 'show less');
          b.addEventListener('click', () => { S.view.longs.has(path) ? S.view.longs.delete(path) : S.view.longs.add(path); pause(); schedule(); });
          out.push(b);
        }
        return out;
      }
      if (v === null || typeof v === 'boolean') return [h('span', { class: 'lit' }, String(v))];
      return [h('span', { class: 'num' }, String(v))];
    };

    const isOpen = (path, byDefault) => (byDefault ? !S.view.closed.has(path) : S.view.opened.has(path));
    const toggle = (path, open) => {
      const b = h('button', { class: 'tg', type: 'button', 'data-f': 'tg:' + path, 'aria-expanded': open ? 'true' : 'false', 'aria-label': (open ? 'Fold ' : 'Open ') + path }, open ? '▾' : '▸');
      b.addEventListener('click', () => {
        if (open) { S.view.opened.delete(path); S.view.closed.add(path); } else { S.view.closed.delete(path); S.view.opened.add(path); }
        pause(); schedule();
      });
      return b;
    };
    const summaryOf = (v) => (Array.isArray(v) ? '[ ' + plural(v.length, 'item') + ' ]' : '{ ' + plural(Object.keys(v).length, 'key') + ' }');

    // the verdict of one key inside a record
    const fieldState = (path, rec) => {
      const fe = f.fields.get(path);
      if (fe) return fe.verdict === 'kept' ? ['kept', 'k', 'kept' + (fe.name && !path.endsWith('.' + fe.name) ? ' as ' + fe.name : '') + (fe.taint ? ' · taint ' + fe.taint.join(', ') : ''), fe]
        : ['cut bad', 'x', 'dropped · ' + (fe.reason || 'not valid'), fe];
      if (declared.has(path)) return ['', '', '', null];
      if (rec) return ['cut', '', 'not declared · never stored', null];
      return ['', '', '', null];
    };

    const out = [];
    const emit = (el) => { out.push(el); };
    const preview = (rec, v) => {
      if (!v || typeof v !== 'object' || Array.isArray(v)) return [];
      const fe = (rec && (rec.fields.find((x) => x.taint && typeof walk(v, rel(rec.path, x.where)) === 'string') ||
        rec.fields.find((x) => /title|name/i.test(x.name || '') && typeof walk(v, rel(rec.path, x.where)) === 'string'))) || null;
      const k = fe ? rel(rec.path, fe.where) : Object.keys(v).find((x) => typeof v[x] === 'string');
      const s = !k ? undefined : fe ? walk(v, k) : v[k];
      if (typeof s !== 'string') return [];
      const short = s.length > 90 && !(fe && fe.marks) ? s.slice(0, 90) + '…' : s;
      return [h('span', { class: 'k' }, JSON.stringify(k)), h('span', { class: 'p' }, ': '), h('span', { class: 'v' }, '"', marked(short, fe && fe.marks), '"'), h('span', { class: 'p' }, ' … ')];
    };

    const node = (k, v, path, depth, rec) => {
      const inRec = rec || (recPaths.has(path) ? f.recs.get(path) : null);
      const isRec = recPaths.has(path);
      if (v !== null && typeof v === 'object') {
        const kids = Array.isArray(v) ? v.map((x, i) => [i, x, path + '[' + i + ']']) : Object.keys(v).map((x) => [x, v[x], path + '.' + x]);
        const [fcls, wcls, wtext] = isRec ? ['', '', ''] : fieldState(path, rec);
        const rs = isRec ? recState(inRec) : null;
        const byDefault = depth < 2 && !rec || (isRec && idxOf(path) === 0 && !rs && S.filter !== 'dropped') || path === listPath || (!isRec && declared.has(path));
        const open = isOpen(path, byDefault);
        const head = line(depth, rs ? rs[1] : null, path, toggle(path, open), keyNode(k),
          h('span', { class: fcls || 'p' }, open ? (Array.isArray(v) ? '[' : '{') : (isRec ? '{ ' : summaryOf(v))), !open && isRec ? preview(inRec, v) : null, !open && isRec ? h('span', { class: 'p' }, '}') : null);
        if (rs) why(head, rs[0], rs[2]);
        else if (isRec && inRec && inRec.fields.length) why(head, 'k', plural(keptIn(inRec), 'field') + ' kept');
        else if (isRec) why(head, '', 'no field verdicts sent for this row');
        else if (path === listPath) why(head, '', 'the records · ' + plural(nRec, 'item'));
        else if (wtext) why(head, wcls, wtext);
        emit(head);
        if (!open) return;
        if (path === listPath && Array.isArray(v)) listKids(v, path, depth + 1);
        else for (const [ck, cv, cp] of kids) node(ck, cv, cp, depth + 1, isRec ? inRec : rec);
        emit(line(depth, null, null, h('span', { class: 'p' }, Array.isArray(v) ? ']' : '}')));
        return;
      }
      const [fcls, wcls, wtext, fe] = fieldState(path, rec);
      const el = line(depth, null, path, keyNode(k), h('span', { class: fcls || null }, prim(v, path, fe && fe.marks)));
      if (wtext) why(el, wcls, wtext);
      emit(el);
    };

    // the records: special ones one by one, runs of ordinary ones folded into one line each
    const listKids = (arr, path, depth) => {
      const ordinary = (i) => { const rec = f.recs.get(path + '[' + i + ']'); return !recState(rec) && !(rec && rec.fields.some((x) => x.taint)); };
      let i = 0;
      while (i < arr.length) {
        const p = path + '[' + i + ']';
        if (S.filter === 'dropped' && ordinary(i)) { i++; continue; }
        if (S.filter === 'dropped' || !ordinary(i) || i === 0 || S.view.opened.has(p) || S.view.closed.has(p)) { node(i, arr[i], p, depth, null); i++; continue; }
        let j = i;
        while (j + 1 < arr.length && ordinary(j + 1) && !S.view.opened.has(path + '[' + (j + 1) + ']') && !S.view.closed.has(path + '[' + (j + 1) + ']')) j++;
        if (j === i) { node(i, arr[i], p, depth, null); i++; continue; }
        const key = path + '[' + i + '-' + j + ']';
        const open = S.view.ranges.has(key);
        const counts = [];
        for (let x = i; x <= j; x++) { const rc = f.recs.get(path + '[' + x + ']'); if (rc && rc.fields.length) counts.push(keptIn(rc)); }
        const lo = Math.min(...counts), hi = Math.max(...counts);
        const each = !counts.length ? 'no field verdicts sent' : lo === hi ? lo + ' fields kept each' : lo + '–' + hi + ' fields kept';
        const b = h('button', { class: 'tg', type: 'button', 'data-f': 'rg:' + key, 'aria-expanded': open ? 'true' : 'false', 'aria-label': (open ? 'Fold' : 'Open') + ' items ' + i + ' to ' + j }, open ? '▾' : '▸');
        b.addEventListener('click', () => { S.view.ranges.has(key) ? S.view.ranges.delete(key) : S.view.ranges.add(key); pause(); schedule(); });
        const el = line(depth, null, null, b, h('span', { class: 'p' }, '[' + i + '] … [' + j + '] · ' + plural(j - i + 1, 'item') + ', ' + each));
        ranges.push({ from: i, to: j, el, list: path, key });
        emit(el);
        if (open) for (let x = i; x <= j; x++) node(x, arr[x], path + '[' + x + ']', depth + 1, null);
        i = j + 1;
      }
    };

    node(null, data, '$', 0, null);
    if (S.filter === 'kept') box.classList.add('only-kept');
    box.append(...out);
    if (S.filter === 'kept') for (const el of out) if (el.querySelector('.cut')) el.hidden = true;

    let tool = null, summary = null;
    if (listPath !== null) {
      const lens = (key, label) => {
        const b = h('button', { class: 'btn sm', type: 'button', 'data-f': 'lens:' + key, 'aria-pressed': S.filter === key ? 'true' : 'false' }, label);
        b.addEventListener('click', () => { S.filter = key; pause(); schedule(); });
        return b;
      };
      tool = h('div', { class: 'tool', role: 'group', 'aria-label': 'What the page text shows' }, lens('all', 'All ' + plural(nRec, 'item')), lens('kept', 'Kept fields only'),
        lens('dropped', (nHeld ? 'Dropped or held ' : 'Dropped ') + (nDrop + nHeld)), h('span', { class: 'sp' }),
        h('span', { class: 'dim small' }, read.size + ' of ' + (read.size + never.size) + ' keys read · ' + never.size + ' never stored'));
    }
    if (f.fields.size === 0 && f.closed) summary = h('p', { class: 'dim small' }, 'No field verdicts came with this fetch, so nothing is highlighted.');
    else if (f.capped) summary = h('p', { class: 'dim small' }, 'Field verdicts stop partway: ' + f.capped + '. Rows after that are shown without them.');
    return { tool, summary };
  }

  function rel(recPath, where) { return where.startsWith(recPath + '.') ? where.slice(recPath.length + 1) : where; }
  function walk(v, path) {
    if (path === '$') return v;
    const parts = path.replace(/^\$\.?/, '').match(/[^.[\]]+|\[\d+\]/g) || [];
    for (const p of parts) {
      if (v === null || typeof v !== 'object') return undefined;
      v = p[0] === '[' ? v[Number(p.slice(1, -1))] : v[p];
    }
    return v;
  }

  /* -- an HTML text tree, or text that is not a tree -- */
  function textLines(f, lines, box, html) {
    const kept = new Map(); // line index -> field names kept from it
    const marks = []; // [mark, codes]
    for (const fe of f.flist) if (fe.marks) for (const m of fe.marks) if (typeof m === 'string' && m) marks.push([m, (fe.taint || []).join(', ')]);
    if (html) {
      const values = f.flist.filter((x) => x.verdict === 'kept' && typeof x.value === 'string' && x.value.length >= 3).slice(0, 400);
      for (const fe of values) {
        const i = lines.findIndex((l) => l.includes(fe.value));
        if (i >= 0) { if (!kept.has(i)) kept.set(i, new Set()); kept.get(i).add(fe.name); }
      }
    }
    const n = Math.min(lines.length, HTML_LINES);
    for (let i = 0; i < n; i++) {
      const raw = lines[i];
      const depth = html ? Math.min(40, Math.floor((raw.length - raw.trimStart().length) / 2)) : 0;
      let rest = html ? raw.trimStart() : raw;
      const kids = [];
      if (html) {
        const m = /^([a-z][a-z0-9-]*): ?/i.exec(rest);
        if (m) { kids.push(h('span', { class: 'tag' }, m[1] + ' ')); rest = rest.slice(m[0].length); }
      }
      let link = null;
      const li = html ? rest.lastIndexOf('  [link: ') : -1;
      if (li >= 0 && rest.endsWith(']')) { link = rest.slice(li + 9, -1); rest = rest.slice(0, li); }
      const lineMarks = marks.filter(([m]) => raw.includes(m)).map(([m]) => m);
      kids.push(h('span', { class: 'v' + (kept.has(i) ? ' kept' : '') }, marked(rest, lineMarks)));
      if (link !== null) kids.push(h('span', { class: 'lnk' }, ' link, as text: ', h('span', { class: 'v' }, visible(link, []))));
      const el = h('div', { class: 'ln' }, h('span', { class: 'body' }, kids));
      el.style.paddingLeft = depth * 12 + 'px';
      if (kept.has(i)) el.append(h('span', { class: 'why k' }, 'kept · ' + [...kept.get(i)].join(', ')));
      else if (lineMarks.length) el.append(h('span', { class: 'why x' }, 'taint · ' + marks.filter(([m]) => lineMarks.includes(m)).map(([, c]) => c).join(', ')));
      if (lineMarks.length) nodes.set('line:' + i, el);
      box.append(el);
    }
    if (lines.length > n) box.append(h('div', { class: 'ln' }, h('span', { class: 'dim' }, '… ' + num.format(lines.length - n) + ' more lines; the screen draws the first ' + num.format(HTML_LINES) + '.')));
  }

  /* -- what the chosen step touched -- */
  function targets(f, r) {
    const o = outlineOf(f, r);
    const els = [];
    let hidden = 0;
    if (f.page && f.page.kind !== 'json' && r && r.kind === 'taint') { for (const [k, el] of nodes) if (k.startsWith('line:')) els.push(el); return { o, els, hidden }; }
    for (const p of o.paths) {
      let q = p, el = nodes.get(q);
      while (!el && q) {
        const rg = ranges.find((x) => q.startsWith(x.list + '[') && (() => { const i = Number(q.slice(x.list.length + 1).split(']')[0]); return i >= x.from && i <= x.to; })());
        if (rg) { el = rg.el; break; }
        q = parentOf(q);
        el = q ? nodes.get(q) : null;
      }
      if (el && el !== nodes.get(p)) hidden++;
      if (el && !els.includes(el)) els.push(el);
    }
    return { o, els, hidden };
  }

  function applyOutline() {
    const box = $('cr-tree');
    const note = $('cr-outnote');
    if (!box || !note) return;
    for (const el of box.querySelectorAll('.ln.out')) el.classList.remove('out');
    box.classList.remove('all-out');
    const f = S.shown;
    const r = f && S.sel ? f.rows.get(S.sel) : null;
    if (!r) { put(note); note.hidden = true; return; }
    note.hidden = false;
    const { o, els, hidden } = targets(f, r);
    const i = rowsOf(f).indexOf(r) + 1;
    const name = 'Step ' + i + ' · ' + STEP_NAMES[r.kind];
    if (o.all) box.classList.add('all-out');
    for (const el of els) el.classList.add('out');
    put(note, h('b', null, name), ' ' + o.words + (els.length || o.all ? '.' : '.'), hidden ? ' Some of it is folded: ' : els.length ? ' ' : '', els.length ? [kbd('Enter'), ' shows it.'] : '');
  }

  function reveal() {
    const f = S.shown;
    const r = f && S.sel ? f.rows.get(S.sel) : null;
    if (!r) return;
    const o = outlineOf(f, r);
    // open whatever hides the targets: their parents, and the folded run they sit in
    for (const p of o.paths) {
      let q = parentOf(p);
      while (q) { S.view.closed.delete(q); S.view.opened.add(q); q = parentOf(q); }
      for (const rg of ranges) {
        const m = p.startsWith(rg.list + '[') ? Number(p.slice(rg.list.length + 1).split(']')[0]) : NaN;
        if (m >= rg.from && m <= rg.to) S.view.ranges.add(rg.key);
      }
    }
    drawn.treeKick = (drawn.treeKick || 0) + 1;
    draw();
    const { els } = targets(f, r);
    const box = $('cr-tree');
    const first = els[0] || (o.all ? box : null);
    if (first) {
      const reduce = window.matchMedia && window.matchMedia('(prefers-reduced-motion: reduce)').matches;
      first.scrollIntoView({ block: 'center', behavior: reduce ? 'auto' : 'smooth' });
    }
  }

  /* ---- C3: Look now, preview first ---- */
  async function post(payload) {
    try {
      const r = await fetch('/api/look', { method: 'POST', credentials: 'same-origin', headers: { 'Content-Type': 'application/json', 'X-Ninshubur-Token': P.TOKEN }, body: JSON.stringify(payload) });
      let body = {};
      try { body = await r.json(); } catch (e) { if (r.ok) throw e; body = {}; }
      return { ok: r.ok, status: r.status, body };
    } catch (e) {
      return P.noAnswer(payload, 'Ninshubur\'s server did not answer; nothing was fetched.');
    }
  }

  function lookSource() {
    const all = sources();
    if (!S.look.source || !all.includes(S.look.source)) S.look.source = (S.shown && all.includes(S.shown.source) && S.shown.source) || (nextDue() && all.includes(nextDue().name) && nextDue().name) || all[0] || '';
    return S.look.source;
  }

  let lookSeq = 0; // the newest question asked about a look: an answer to an older one is dropped
  async function preview() {
    const src = lookSource();
    if (!src) return;
    const seq = ++lookSeq;
    S.look.busy = true; S.look.res = null; schedule();
    const res = await post({ source: src, confirm: false });
    if (seq !== lookSeq) return;
    S.look.res = res;
    S.look.busy = false;
    schedule();
  }
  function closeLook() { lookSeq++; Object.assign(S.look, { open: false, busy: false, res: null }); schedule(); }

  function openLook() {
    S.look.open = true;
    preview();
    schedule();
    requestAnimationFrame(() => { const b = $('cr-look-go') || $('cr-look-open'); if (b) b.focus(); $('c3').scrollIntoView({ block: 'nearest' }); });
  }

  async function confirmLook() {
    const src = S.look.res && S.look.res.ok && S.look.res.body.source; // the source the question on screen names
    if (!src) return;
    const seq = ++lookSeq;
    S.look.busy = true; schedule();
    const res = await post({ source: src, confirm: true });
    if (seq !== lookSeq && !(res.ok && res.body.started)) return;
    lookSeq++;
    S.look.busy = false;
    S.look.res = res;
    if (res.ok && res.body.started) {
      S.look.running = src;
      S.look.end = null;
      setTimeout(() => { if (S.look.running === src) { S.look.running = null; schedule(); } }, ((res.body.timeout_s || 60) + 10) * 1000);
      S.look.open = false;
      S.want = src;
      connect(); // a fresh stream: the server sends the look from its first line
    } else if (res.body.unknown) { S.want = src; connect(); } // it may have started: then its steps come
    schedule();
  }

  /* how the last look ended, from its last step */
  function lookEnd(src, end) {
    if (!end) return [st('unk', 'Not known'), ': the last step of the look at ' + src + ' did not reach this page.'];
    if (end.verdict === 'ok') return [st('ok', 'Done'), ': the look at ' + src + ' is on the screen.'];
    const why = (end.reason || 'no reason was given').replace(/\.$/, '') + '.';
    if (end.verdict === 'refused') return [st('stop', 'Refused'), ': ' + src + ' was not fetched to the end: ' + why];
    return [st('stop', end.verdict === 'stopped' ? 'Stopped' : 'Failed'), ': the look at ' + src + ' did not finish: ' + why];
  }

  function drawLook() {
    const all = sources();
    const src = lookSource();
    const res = S.look.res;
    const sig = JSON.stringify([all, src, S.look.open, S.look.busy, res && res.body, res && res.status, S.look.running, S.look.end, S.pick === 'look']);
    if (drawn.look === sig) return;
    drawn.look = sig;
    if (!all.length) { put($('c3-body'), h('p', { class: 'empty' }, P.state ? 'No source can be looked at: none is admitted, enabled and fetchable.' : 'Reading the sources…')); return; }
    const sel = picker('look', 'Source to look at', src, all.map((n) => [n, n]), (v) => { S.look.source = v; S.look.res = null; if (S.look.open) preview(); });
    const openBtn = h('button', { class: 'btn', type: 'button', id: 'cr-look-open', 'data-f': 'look-open', 'aria-expanded': S.look.open ? 'true' : 'false', 'aria-controls': 'cr-look-preview', disabled: S.look.running ? true : null }, S.look.running ? 'Looking…' : 'Look now…');
    openBtn.addEventListener('click', () => { if (S.look.open) closeLook(); else openLook(); });
    const kids = [h('div', { class: 'row' }, sel, openBtn)];
    if (S.look.running) {
      kids.push(h('p', { class: 'small' }, st('info', 'Looking at ' + S.look.running), ': the steps stream in as they happen. A look is stopped after 60 s.'));
    } else if (res && res.ok && res.body.started) {
      kids.push(h('p', { class: 'small' }, lookEnd(res.body.source, S.look.end), ' Nothing was stored.'));
    }
    if (S.look.open) {
      const b = (res && res.body) || {};
      const box = h('div', { class: 'preview', id: 'cr-look-preview' });
      if (S.look.busy && !res) box.append(h('p', { class: 'dim' }, 'Asking what a look would do…'));
      else if (b.error) {
        box.append(h('p', null, P.verdict(b, 'Not now'), ' ', b.error));
        if (b.next_allowed) box.append(h('p', { class: 'dim small' }, 'Allowed again at ' + hm(b.next_allowed) + '.'));
        const close = h('button', { class: 'btn sm', type: 'button', 'data-f': 'look-close' }, 'Close');
        close.addEventListener('click', closeLook);
        box.append(h('div', { class: 'acts' }, h('span', { class: 'sp' }), close));
      } else {
        box.append(h('p', null, h('b', null, b.title || 'Look at ' + src + ' now?')));
        for (const l of b.lines || []) box.append(h('p', { class: 'small' }, l.charAt(0).toUpperCase() + l.slice(1) + '.'));
        const cancel = h('button', { class: 'btn sm', type: 'button', 'data-f': 'look-cancel' }, 'Cancel');
        cancel.addEventListener('click', closeLook);
        const go = h('button', { class: 'btn pri sm', type: 'button', id: 'cr-look-go', 'data-f': 'look-go', disabled: S.look.busy || !res || !res.ok ? true : null }, 'Look now');
        go.addEventListener('click', confirmLook);
        box.append(h('p', { class: 'dim small' }, 'Nothing is fetched until you press Look now.'), h('div', { class: 'acts' }, h('span', { class: 'sp' }), cancel, go));
      }
      kids.push(box);
    } else if (!S.look.running && !(res && res.ok)) {
      kids.push(h('p', { class: 'dim small' }, 'One fetch of one source, now: robots.txt honoured, every detector run, nothing stored. Once per source per 10 min.'));
    }
    put($('c3-body'), kids);
  }

  /* ---- C4: suggestions ---- */
  function drawSuggestions() {
    const f = S.shown;
    const own = f && f.rows.get('suggestion');
    const ev = own ? own.events[own.events.length - 1] : S.tick;
    const sec = $('c4');
    if (!ev) { sec.hidden = true; return; }
    sec.hidden = false;
    put($('c4-title'), own ? 'Suggestions · from this fetch' : 'Suggestions · after the last tick');
    put($('c4-body'), h('p', { class: 'small' }, ev.verdict === 'skipped' ? 'None: ' + (ev.reason || 'a look stores nothing') + '.'
      : plural(ev.count || 0, 'suggestion') + ' rebuilt' + (ev.ts ? ' at ' + hm(ev.ts) : '') + ' from everything stored so far, not from this page alone. ', ev.verdict !== 'skipped' ? h('span', { class: 'dim' }, 'They are listed by `ninshubur suggest`.') : null));
  }

  /* ---- keys, while the screen has focus ---- */
  root.addEventListener('keydown', (e) => {
    if (e.ctrlKey || e.metaKey || e.altKey) return;
    const t = e.target;
    const tag = t && t.tagName;
    if (tag === 'INPUT' || tag === 'SELECT' || tag === 'TEXTAREA' || (t && t.isContentEditable)) return;
    const onControl = tag === 'BUTTON' || tag === 'A' || tag === 'SUMMARY';
    const inSteps = t && t.closest && t.closest('.steps');
    if (e.key === 'j' || (e.key === 'ArrowDown' && inSteps)) { step(1); e.preventDefault(); }
    else if (e.key === 'k' || (e.key === 'ArrowUp' && inSteps)) { step(-1); e.preventDefault(); }
    else if (e.key === 'Enter' && !onControl) { if (S.sel) { choose(S.sel, true); e.preventDefault(); } }
    else if (e.key === ' ' && !onControl) { toggleFollow(); e.preventDefault(); }
    else if (e.key === '?') { S.keys = !S.keys; drawn.steps = null; schedule(); e.preventDefault(); }
    else if (e.key === 'Escape') { if (S.pick) S.pick = null; else if (S.keys) S.keys = false; else if (S.look.open) closeLook(); else S.sel = null; drawn.steps = null; schedule(); }
    else if (e.key === 'l') { openLook(); e.preventDefault(); }
  });
  document.addEventListener('selectionchange', () => {
    const sel = document.getSelection();
    const box = $('cr-tree');
    if (box && sel && !sel.isCollapsed && sel.anchorNode && box.contains(sel.anchorNode)) pause();
  });

  window.NinshuburScreen = {
    after() { schedule(); }, // every part compares what it would draw with what it drew
  };
  schedule();
  connect();
})();
