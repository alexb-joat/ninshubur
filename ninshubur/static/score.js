// SPDX-License-Identifier: Apache-2.0
// SPDX-FileCopyrightText: 2026 Alex Bubnov
/* The Performance page: the daily table and the ranked loss list from `ninshubur score`. Every count carries its n; a share of
   fewer than `min_n` requests says that it has no interval. Counts and stop codes only: there is no page text and no URL in what
   this draws, and it draws it as text nodes. */
'use strict';
(() => {
  const P = window.NinshuburPage, X = window.NinshuburPanels;
  const root = document.getElementById('pg-performance');
  if (!P || !X || !root) return;
  const { h, put, st } = P;
  const n0 = (n) => (typeof n === 'number' ? n.toLocaleString('en') : '—');
  const pc = (x) => (typeof x === 'number' ? (x * 100).toFixed(1) + '%' : '—');
  const WINDOWS = [['7', '7 days'], ['14', '14 days'], ['30', '30 days']];
  const S = { loaded: false, loading: false, error: '', data: null, days: '7', readAt: 0, seq: 0 };

  async function load() {
    const mine = ++S.seq;  // a window switched while a read is out: only the newest answer is drawn
    S.loading = true;
    const res = await X.get('/api/score?days=' + encodeURIComponent(S.days));
    if (mine !== S.seq) return;
    S.loading = false;
    S.loaded = true;
    if (!res.ok) { S.error = res.body.error || 'The score could not be read.'; S.data = null; }
    else { S.error = ''; S.data = res.body; S.readAt = Date.now(); }
    draw();
  }

  /* "84 of 464 (18.1%) [14.9–21.9]" or, under min_n requests, "9 of 12 (75.0%), n too small for an interval". */
  function share(i, minN) {
    if (!i || !i.n) return h('span', { class: 'dim' }, 'no requests (n=0)');
    const base = n0(i.k) + ' of ' + n0(i.n) + ' (' + pc(i.share) + ')';
    return h('span', { class: 'nw' }, base, i.lo === null || i.lo === undefined
      ? h('span', { class: 'dim small' }, ' n under ' + minN + ', no interval')
      : h('span', { class: 'dim small' }, ' [' + (i.lo * 100).toFixed(1) + '–' + (i.hi * 100).toFixed(1) + ']'));
  }

  const age = (s) => (s === null || s === undefined ? '—' : s >= 86400 ? (s / 86400).toFixed(1) + ' days' : (s / 3600).toFixed(1) + ' hours');

  function tell(sum) {
    const w = sum.waiting || {};
    const up = (sum.uptime || {}).explorer;
    const lines = [
      h('b', null, n0(sum.pages)), ' pages read in ' + sum.days + ' days; the explorer worked on ', h('b', null, sum.days_worked + ' of ' + sum.days), ' days · ',
      h('b', null, n0(w.urls)), ' URLs waiting on ' + n0(w.sites) + ' sites, the oldest ' + age(w.oldest_age_s) + ' · ',
      sum.records_per_100_pages === null ? 'no records rate (no pages, n=0)' : h('span', null, h('b', null, sum.records_per_100_pages.toFixed(1)), ' records per 100 pages (n=' + n0(sum.records_pages) + ' pages'
        + (sum.records_from && sum.records_from !== sum.from ? ', since ' + sum.records_from + '; older hand-off files are pruned' : '') + ')'),
      ' · explorer uptime ', up && up.share !== null ? h('span', null, h('b', null, pc(up.share)), ' (n=' + n0(up.n) + ' due cycles)') : 'not counted yet (n=0)',
    ];
    return h('p', { class: 'pf-sum' }, lines);
  }

  function dailyTable(d) {
    const minN = d.losses.min_n;
    const rows = d.summary.rows.slice().reverse();
    const body = rows.map((r) => {
      const up = (r.uptime || {}).explorer;
      return h('tr', null,
        h('td', { 'data-label': 'Day' }, r.day, r.partial ? h('span', { class: 'dim small' }, ' · so far') : null),
        h('td', { class: 'n', 'data-label': 'Pages' }, n0(r.pages)),
        h('td', { class: 'n', 'data-label': 'Requests lost (explorer)' }, share(r.requests.explorer, minN)),
        h('td', { class: 'n', 'data-label': 'Records' }, r.records === null ? h('span', { class: 'dim', title: 'hand-off files older than 14 days are pruned' }, 'pruned') : n0(r.records)),
        h('td', { class: 'n', 'data-label': 'Uptime' }, up && up.share !== null
          ? h('span', null, pc(up.share) + ' of ' + n0(up.n), up.since ? h('span', { class: 'dim small' }, ' from ' + P.hhmm(up.since)) : null)
          : h('span', { class: 'dim', title: 'no cycle counted: no heartbeat yet, or the machine was off or asleep' }, '—')),
        h('td', { class: 'n', 'data-label': 'URLs waiting' }, r.waiting ? n0(r.waiting.urls) : h('span', { class: 'dim', title: 'only known for a day this command ran' }, 'n/a')));
    });
    const head = ['Day', 'Pages', 'Requests lost (explorer)', 'Records', 'Uptime', 'URLs waiting'];
    return h('div', { class: 'tscroll' }, X.stack(h('table', { class: 't stack pf-t' },
      h('thead', null, h('tr', null, head.map((t, i) => h('th', { class: i ? 'n' : '' }, t)))), h('tbody', null, body))));
  }

  /* The soft-404 probes, on their own line: not requests, no pages lost. */
  function probeNote(p) {
    if (!p || !p.n) return h('p', { class: 'small dim pf-probes' }, 'Soft-404 probes: none asked in this window (n=0).');
    const other = Object.keys(p.other || {}).map((c) => c + ' ' + n0(p.other[c])).join(', ');
    return h('p', { class: 'small dim pf-probes' }, 'Soft-404 probes (not requests, cost no pages): ' + n0(p.n) + ' asked, ' + n0(p.not_found)
      + ' answered 404 (the answer a site with real 404s gives), ' + n0(p.answered) + ' answered 2xx or 3xx (the site is stopped; counted as soft_404)'
      + (other ? ', the rest by cause: ' + other : '') + '.');
  }

  /* Requests that failed as a run found this machine offline, on their own line: no site was charged for them. */
  function offlineNote(n) {
    if (!n) return null;
    return h('p', { class: 'small dim pf-probes' }, 'Offline: ' + n0(n) + (n === 1 ? ' request' : ' requests')
      + ' made while this machine was offline (not counted as requests, not in the ranking).');
  }

  function lossTable(d) {
    const l = d.losses;
    if (!l.causes.length) return h('p', { class: 'empty' }, 'Nothing lost in this window (n=' + n0(l.requests.explorer) + ' explorer requests, ' + n0(l.requests.daemon) + ' daemon requests).');
    const body = l.causes.map((e, i) => {
      const parts = [];
      if (e.requests_lost) parts.push(h('div', null, 'requests ', share({ k: e.requests_lost, n: e.requests, share: e.share, lo: e.lo, hi: e.hi }, l.min_n)));
      if (e.cycles_lost) {
        const after = e.cycles_lost - (e.cycles_lost_before_a_request ?? e.cycles_lost);
        parts.push(h('div', null, 'runs lost ' + n0(e.cycles_lost) + ' of ' + n0(e.cycles),
          after ? h('span', { class: 'dim small' }, ' (' + n0(after) + ' after requests, counted as requests)') : null));
      }
      if (e.urls_held) parts.push(h('div', null, n0(e.urls_held) + (e.urls_held === 1 ? ' URL' : ' URLs') + ' dropped on ' + n0(e.sites_held) + (e.sites_held === 1 ? ' site' : ' sites'),
        e.urls_return ? h('span', { class: 'dim small' }, ' (they return when the site reopens; not in the cost)')
          : e.urls_back ? h('span', { class: 'dim small' }, ` (${e.urls_back.toLocaleString('en-US')} of them return when their site reopens; those are not in the cost)`) : null));
      return h('tr', null,
        h('td', { class: 'n', 'data-label': 'Rank' }, String(i + 1)),
        h('td', { 'data-label': 'Cause' }, h('span', { class: 'code-name' }, e.cause), ' ', h('span', { class: 'dim small' }, e.stream)),
        h('td', { 'data-label': 'Class', title: e.where || '' }, h('span', { class: 'badge cls-' + e.class }, e.class)),
        h('td', { class: 'n', 'data-label': 'Cost (pages)' }, h('b', null, n0(e.cost))),
        h('td', { class: 'wrap', 'data-label': 'What it is made of' }, parts));
    });
    const head = ['#', 'Cause', 'Class', 'Cost (pages)', 'What it is made of'];
    return h('div', { class: 'tscroll' }, X.stack(h('table', { class: 't stack pf-t' },
      h('thead', null, h('tr', null, head.map((t, i) => h('th', { class: i === 0 || i === 3 ? 'n' : '' }, t)))), h('tbody', null, body))));
  }

  function draw() {
    if (!S.loaded) { put(root, h('p', { class: 'empty sec' }, 'Reading the score…')); return; }
    const d = S.data;
    const refresh = h('button', { class: 'btn sm', type: 'button' }, 'Read again');
    refresh.addEventListener('click', load);
    put(root,
      h('div', { class: 'head' },
        h('h1', { class: 'title' }, 'Performance'),
        h('span', { class: 'nw' }, h('span', { class: 'dim small' }, 'Window '), X.seg('Window', WINDOWS, S.days, (v) => { S.days = v; load(); })),
        h('span', { class: 'dim small' }, 'every count: its n · shares of 20 or more: 95% Wilson interval in brackets'),
        h('span', { class: 'sp' }),
        S.readAt ? h('span', { class: 'dim small' }, 'read ' + P.hhmm(S.readAt / 1000)) : null, refresh),
      S.error ? h('div', { class: 'notice warn' }, h('p', null, st('warn', 'Not read'), ' ', S.error)) : null,
      d ? h('section', { class: 'panel full', 'aria-labelledby': 'pf1-h' },
        h('h2', { id: 'pf1-h' }, h('span', { class: 'code' }, 'P1'), 'Day by day · UTC days, newest first'), tell(d.summary), dailyTable(d)) : null,
      d ? h('section', { class: 'panel full', 'aria-labelledby': 'pf2-h' },
        h('h2', { id: 'pf2-h' }, h('span', { class: 'code' }, 'P2'), 'What it costs · causes ranked'),
        h('p', { class: 'small dim pf-cost' }, 'Cost is ' + d.losses.cost + '. Cause names come from the stop table; “no_heartbeat” is not a stop code.'),
        lossTable(d), probeNote(d.losses.probes), offlineNote(d.losses.offline_requests)) : null);
  }

  function visible(page) {
    if (page !== 'performance') return;
    if (!S.loading) load();
  }
  document.addEventListener('ninshubur:page', (e) => visible(e.detail));
  visible(X.current());
})();
