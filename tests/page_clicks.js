// SPDX-License-Identifier: Apache-2.0
// SPDX-FileCopyrightText: 2026 Alex Bubnov
/* What a person presses on the page, one scenario per name: `node page_clicks.js NAME PORT TOKEN` prints what the page said as
   one JSON object. tests/test_page_clicks.py starts the server, runs them and says what is right. */
'use strict';
const { $, api, boot, button, dialog, document, getj, hold, net, press, sleep, text, until } = require('./page_dom.js');

/* ---- the Prompts page ---- */
const prompts = () => $('pg-prompts');
const box = () => prompts().querySelector('textarea');
const chip = () => { const c = prompts().querySelector('.chip'); return c ? text(c) : ''; };
const questionOf = async (profile) => (await getj('/api/qualify?profile=' + profile)).block.question;
async function openPrompts() {
  boot({ hash: '#prompts' });
  await until('the first question', box);
}
async function pick(profile) {
  button(prompts(), new RegExp('^' + profile + '$')).click();
  await until(profile + ' on the page', () => box() && text($('p2-h')).includes(profile + '.qualify'));
}
async function otherTab(profile, question) {
  const { block } = await getj('/api/qualify?profile=' + profile);
  const asked = { profile, block: { ...block, question } };
  const { before } = await api('/api/qualify', asked);
  return api('/api/qualify', { ...asked, expect: before, confirm: true });
}

/* ---- the preview -> confirm dialog, and a confirmed step whose answer never comes ---- */
const answered = () => until('the answer', () => dialog() && button(dialog(), /^Close/) && text(dialog()));
const loseConfirmed = (path) => net.rules.push({ match: (p, body) => p === path && body.confirm === true, lose: true });

/* The confirmed step never reaches the server; the connection drops when release() is called. */
function dropConfirmed(path) {
  let release;
  const gate = new Promise((done) => { release = done; });
  net.rules.push({ match: (p, body) => p === path && body.confirm === true, answer: async () => { await gate; throw new TypeError('connection lost'); } });
  return release;
}
const sentConfirm = (path) => until('the press', () => net.log.find((x) => x.path === path && x.body && x.body.confirm));
/* what has the focus, or nothing when it was on something the page has replaced since */
const focused = () => (document.activeElement && document.body.contains(document.activeElement) ? text(document.activeElement) : '');
async function pauseOf(source) {
  const row = await until('the row of ' + source, () => $('s1-body').querySelectorAll('tr').find((r) => text(r).includes(source) && button(r, /^Pause/)));
  button(row, /^Pause/).click();
}
/* A setting is applied, something is pressed or typed, and the connection drops before the server has the apply. */
async function applyLost(act) {
  boot();
  const bar = () => $('s5-bar');
  const input = await until('the settings', () => $('s5').querySelector('input.v[data-key]'));
  const was = input.value;
  const drop = dropConfirmed('/api/settings');
  input.type(String(Number(was) + 1));
  await press(bar, /^Apply 1/);
  await sentConfirm('/api/settings');
  await act({ input, bar, was });
  drop();
  await sleep(700);
  return { bar: text(bar()), apply: !!button(bar(), /^Apply 1/) };
}

/* ---- the Orders page ---- */
const orders = () => $('pg-orders');
async function orderVerb(verb, id) {
  const { before } = await api('/api/order/' + verb, { id });
  return api('/api/order/' + verb, { id, expect: before, confirm: true });
}
/* The undo dialog names change #1; `meanwhile` makes change #2 before the press. */
async function undoOrder(meanwhile) {
  await orderVerb('pause', 'first-one');
  boot({ hash: '#orders' });
  await press(orders, /^Undo last change/);
  await until('the question', () => /Undo change #1/.test(text($('dlg-h'))) && button($('dlg-acts'), /^Undo change #1/));
  await meanwhile();
  await press(() => $('dlg-acts'), /^Undo change #1/);
  const sent = await sentConfirm('/api/order/undo');
  await sleep(400);
  const states = {};
  for (const o of (await getj('/api/orders')).orders) states[o.id] = o.state;
  return { sent: sent.body, states, said: text($('dlg')), open: $('dlg').open, page: text(orders()) + text($('or-toast')) };
}

async function undoTypedOn(more, elsewhere) {
  boot({ hash: '#orders' });
  const title = () => orders().querySelectorAll('input').find((x) => /machine-learning|My /.test(x.value));
  (await until('the order', () => orders().querySelectorAll('a, button').find((x) => /Free machine/.test(text(x))))).click();
  await press(orders, /^Edit$/);
  (await until('the title', title)).type('My first title');
  await press(orders, /^Save changes/);
  const release = hold((path, body) => path === '/api/order/save' && body.confirm);
  await press(() => $('dlg-acts'), /^Save$/);
  await sentConfirm('/api/order/save');
  $('dlg').close();
  title().type(more ? 'My first title' : 'My second title');
  if (more) title().type('My second title');
  release();
  await press(() => $('or-toast'), /^Undo$/);
  await until('the question', () => button($('dlg-acts'), /^Undo change #/) && !button($('dlg-acts'), /^Undo change #/).disabled);
  const asked = text($('dlg-body'));
  const undone = hold((path, body) => path === '/api/order/undo' && body.confirm);
  await press(() => $('dlg-acts'), /^Undo change #/);
  await sentConfirm('/api/order/undo');
  if (more) { $('dlg').close(); title().type('My third title'); }
  undone();
  await sleep(500);
  const got = { asked, title: title() ? title().value : '', titles: (await getj('/api/orders')).orders.map((o) => o.title) };
  if (!more) return got;
  if (elsewhere) await elsewhere();
  await press(orders, /^Save changes/);
  await sleep(500);
  got.said = text($('dlg-body'));
  const yes = button($('dlg-acts'), /^Save$/);
  if (yes && !yes.disabled) { yes.click(); await sleep(500); }
  return { ...got, saved: (await getj('/api/orders')).orders.map((o) => o.title), states: Object.fromEntries((await getj('/api/orders')).orders.map((o) => [o.id, o.state])) };
}

/* ---- the crawler screen ---- */
const line = (...events) => new Response(events.map((e) => JSON.stringify(e) + '\n').join(''));
const lookAt = async (source) => {
  $('cr-pick-look').click();
  (await until('the list of sources', () => button($('c3-body'), new RegExp('^' + source + '$')))).click();
  await until(source + ' picked', () => text($('cr-pick-look')).startsWith(source) && !$('cr-list-look'));
};
async function openCrawler() {
  boot({ hash: '#crawler' });
  await until('the sources', () => $('cr-pick-look'));
}
/* One look whose last step is `done`; the server is not asked, so nothing is fetched. */
async function lookThatEnds(done) {
  await openCrawler();
  await lookAt('acme-jobs');
  $('cr-look-open').click();
  await until('the preview', () => $('cr-look-go') && !$('cr-look-go').disabled);
  net.rules.push({ match: (p, body) => p === '/api/look' && body.confirm, answer: () => line({ written: true, started: true, timeout_s: 60, source: 'acme-jobs' }) });
  net.rules.push({ match: (p) => p.startsWith('/api/live'), answer: () => line({ step: 'done', seq: 1, ts: Date.now() / 1000, source: 'acme-jobs', look: true, ...done }) });
  $('cr-look-go').click();
  return { said: await until('the end of the look', () => /Nothing was stored/.test(text($('c3-body'))) && text($('c3-body'))) };
}

/* A setting is typed and applied, and another value is typed around the press. */
async function typedAround(act) {
  boot();
  const bar = () => $('s5-bar');
  const input = await until('the settings', () => $('s5').querySelector('input.v[data-key]'));
  const key = input.dataset.key, first = String(Number(input.value) + 1), second = String(Number(input.value) + 2);
  input.type(first);
  await act(input, bar, second);
  await until('the write', async () => String((await getj('/api/state')).settings.learnable.find((x) => x.key === key).value) !== String(Number(first) - 1));
  await sleep(900);
  const holds = String((await getj('/api/state')).settings.learnable.find((x) => x.key === key).value);
  const box = [...$('s5').querySelectorAll('input.v[data-key]')].find((x) => x.dataset.key === key);
  return { first, second, holds, box: box.value, bar: text(bar()), map: text($('mapsvg')) };
}

const scenarios = {
  async prompts_untouched_profile() {
    await openPrompts();
    await pick('beta');
    await otherTab('alpha', 'Second question of alpha?');
    await pick('alpha');
    return { box: box().value, chip: chip() };
  },

  async prompts_typed_then_saved_elsewhere() {
    await openPrompts();
    box().type('My own question of alpha?');
    await pick('beta');
    await otherTab('alpha', 'Second question of alpha?');
    await pick('alpha');
    const back = { box: box().value, page: text(prompts()), apply: !button(prompts(), /^Apply…/).disabled };
    await press(prompts, /^Compare/);
    const diff = await until('the diff', () => prompts().querySelector('.pp-diff'));
    const compared = { diff: text(diff), apply: !button(prompts(), /^Apply…/).disabled };
    button(prompts(), /^Discard/).click();
    return { back, compared, discarded: box().value, chip: chip(), file: await questionOf('alpha') };
  },

  async prompts_saved_elsewhere_while_open() {
    await openPrompts();
    await otherTab('alpha', 'Second question of alpha?');
    box().type('My own question of alpha?');
    const page = await until('the refusal', () => /changed/.test(text($('p2-body'))) && text($('p2-body')));
    button(prompts(), /^Discard/).click();
    await until('the saved question', () => box() && box().value.startsWith('Second'));
    return { page, chip: chip(), file: await questionOf('alpha') };
  },

  async prompts_saved_elsewhere_under_the_dialog() {
    await openPrompts();
    box().type('My own question of alpha?');
    await press(prompts, /^Apply…/);
    await until('the preview', () => dialog() && !button(dialog(), /^Apply the change/).disabled);
    await otherTab('alpha', 'Second question of alpha?');
    await press(dialog, /^Apply the change/);
    await until('the answer', () => button(dialog(), /^Close/));
    return { dialog: text(dialog()), file: await questionOf('alpha') };
  },

  async prompts_undo_after_another_change() {
    await openPrompts();
    await otherTab('beta', 'Second question of beta?');
    await press(prompts, /^Undo last change/);
    await until('the preview', () => button(dialog(), /^Undo change #1/));
    const asked = text(dialog());
    await otherTab('gamma', 'Second question of gamma?');
    await press(dialog, /^Undo change #1/);
    await until('the answer', () => button(dialog(), /^Close/));
    return { asked, said: text(dialog()), beta: await questionOf('beta'), gamma: await questionOf('gamma') };
  },

  async prompts_undo_of_another_profile() {
    await openPrompts();
    await otherTab('beta', 'Second question of beta?');
    box().type('My own question of alpha?');
    await press(prompts, /^Undo last change/);
    await until('the preview', () => button(dialog(), /^Undo change #1/));
    const asked = text(dialog());
    await press(dialog, /^Undo change #1/);
    await until('the answer', () => button(dialog(), /^Close/));
    await sleep(200);
    return { asked, said: text(dialog()), beta: await questionOf('beta'), box: box().value };
  },

  async prompts_two_quick_picks() {
    await openPrompts();
    const release = hold((path) => path.includes('profile=beta'));
    button(prompts(), /^beta$/).click();
    await until('the question about beta', () => net.log.some((x) => x.path.includes('profile=beta')));
    const between = { box: !!box(), title: text($('p2-h')) };
    await pick('gamma');
    release();
    await sleep(200);
    return { between, title: text($('p2-h')), box: box().value, chip: chip() };
  },

  async stop_without_an_answer() {
    boot();
    await until('the Stop button', () => $('stopwrap').querySelector('button'));
    loseConfirmed('/api/stop');
    $('stopwrap').querySelector('button').click();
    await press(dialog, /Stop all fetching/);
    const said = await answered();
    await until('the page read again', () => /Resume/.test(text($('stopwrap'))));
    return { said, stopped: (await getj('/api/state')).stop.active };
  },

  async stop_preview_without_an_answer() {
    boot();
    await until('the Stop button', () => $('stopwrap').querySelector('button'));
    net.rules.push({ match: (p) => p === '/api/stop', lose: true });
    $('stopwrap').querySelector('button').click();
    return { said: await until('the answer', () => /Not/.test(text(dialog())) && text(dialog())) };
  },

  async prompts_apply_without_an_answer() {
    await openPrompts();
    loseConfirmed('/api/qualify');
    box().type('My own question of alpha?');
    await press(prompts, /^Apply…/);
    await press(dialog, /^Apply the change/);
    const said = await answered();
    await until('the page read again', () => !chip());
    return { said, box: box().value, file: await questionOf('alpha') };
  },

  async settings_apply_without_an_answer() {
    boot();
    const input = await until('the settings', () => $('s5').querySelector('input.v[data-key]'));
    const key = input.dataset.key, value = String(Number(input.value) + 1);
    loseConfirmed('/api/settings');
    input.type(value);
    await press(() => $('s5-bar'), /^Apply 1/);
    const said = await until('the settings read again', () => /^Applied/.test(text($('s5-bar'))) && text($('s5-bar')));
    return { said, asked: value, holds: String((await getj('/api/state')).settings.learnable.find((x) => x.key === key).value), map: text($('mapsvg')) };
  },

  async look_at_two_sources() {
    await openCrawler();
    const release = hold((path, body) => path === '/api/look' && body.source === 'acme-jobs');
    net.rules.push({ match: (path, body) => path === '/api/look' && body.confirm, answer: () => new Response('{"error": "the test stops here"}', { status: 409 }) });
    await lookAt('acme-jobs');
    $('cr-look-open').click();
    await until('the first question', () => net.log.some((x) => x.path === '/api/look'));
    await lookAt('claude-status');
    await until('the second preview', () => /claude-status/.test(text($('cr-look-preview'))));
    release();
    await sleep(200);
    const asked = text($('cr-look-preview').querySelector('b'));
    await press(() => $('c3-body'), /^Look now$/);
    const sent = await until('the press', () => net.log.find((x) => x.path === '/api/look' && x.body.confirm));
    return { asked, sent: sent.body.source };
  },

  async crawler_gone_mid_fetch() {
    const idle = await (await fetch(net.base + '/api/live', { headers: { 'X-Ninshubur-Token': net.token } })).text();
    let asked = 0;
    net.rules.push({ match: (path) => path.startsWith('/api/live'), answer: () => (asked++
      ? new Response(idle)
      : line({ step: 'request', seq: 1, ts: Date.now() / 1000, source: 'acme-jobs', url: 'https://acme.example/jobs' })) });
    await openCrawler();
    const during = await until('the fetch', () => /^live/.test(text($('cr-chip'))) && text($('cr-chip')));
    await until('the line after it', () => asked > 1);
    await sleep(200);
    return { idle: JSON.parse(idle).reason, during, chip: text($('cr-chip')), steps: text($('c2-body')) };
  },

  look_that_failed: () => lookThatEnds({ verdict: 'failed', reason: 'the look took longer than 60 s and was stopped' }),
  look_that_worked: () => lookThatEnds({ verdict: 'ok' }),

  setting_typed_while_an_apply_is_on_its_way: () => typedAround(async (input, bar, second) => {
    const release = hold((path, body) => path === '/api/settings' && body.confirm);
    await press(bar, /^Apply 1/);
    await until('the apply', () => net.log.some((x) => x.path === '/api/settings' && x.body.confirm));
    input.type(second);
    release();
  }),
  setting_typed_just_before_the_press: () => typedAround(async (input, bar, second) => {
    await until('the preview', () => /would be/.test(text(bar())));
    input.type(second);
    await press(bar, /^Apply 1/);
  }),

  async settings_undone() {
    boot();
    const input = await until('the settings', () => $('s5').querySelector('input.v[data-key]'));
    input.type(String(Number(input.value) + 1));
    await press(() => $('s5-bar'), /^Apply 1/);
    const applied = await until('the apply', () => /^Applied/.test(text($('s5-bar'))) && text($('s5-bar')));
    await press(() => $('s5-bar'), /^Undo apply #/);
    await press(() => $('dlg-acts'), /^Undo apply #/);
    await until('the undo', () => /^Undid/.test(text($('dlg-h'))));
    await sleep(300);
    return { applied, bar: text($('s5-bar')) };
  },

  async stop_pressed_right_after_typing() {
    boot();
    await press(() => $('stopwrap'), /Stop all fetching/);
    const input = await until('the reason', () => $('dlg-body').querySelector('input'));
    await until('the preview', () => /Nothing is written yet/.test(text($('dlg-body'))));
    input.type('testing a source');
    await press(() => $('dlg-acts'), /Stop all fetching/);
    const first = await until('the answer', () => /is stopped|are stopped/.test(text($('dlg-h')) + text($('dlg-body'))) && text($('dlg-h')));
    await sleep(600);
    return { first, later: text($('dlg-h')) + ' ' + text($('dlg-body')), previews: net.log.filter((x) => x.path === '/api/stop').map((x) => x.body.confirm) };
  },

  async results_window_changed_twice() {
    boot({ hash: '#results' });
    const pane = () => $('pg-results');
    await press(pane, /^7 days/i);
    await until('the results', () => /Sources · scorecards · the last 7 days \(/.test(text(pane())));
    const before = text(pane());
    const release = hold((path) => path.startsWith('/api/results?window=all'));
    await press(pane, /^all/i);
    await press(pane, /^7 days/i);
    await sleep(300);
    release();
    await sleep(300);
    return { before, after: text(pane()) };
  },

  async stopped_yesterday() {
    let ahead = 0;
    const { refresh } = boot({ now: () => Date.now() + ahead * 1000 });
    await press(() => $('stopwrap'), /Stop all fetching/);
    await press(() => $('dlg-acts'), /Stop all fetching/);
    const during = await until('the notice', () => /today/.test(text($('notices'))) && text($('notices')));
    ahead = 26 * 3600;
    net.rules.push({ match: (path) => path === '/api/state', edit: (json) => ({ ...json, generated_at: json.generated_at + ahead }) });
    refresh();
    await sleep(500);
    return { during, after: text($('notices')) };
  },

  setting_discarded_and_lost: () => applyLost(async ({ bar }) => { button(bar(), /^Discard/).click(); }),
  setting_typed_back_and_lost: () => applyLost(async ({ input, was }) => { input.type(was); }),
  setting_discarded_and_server_gone: () => applyLost(async ({ bar }) => {
    button(bar(), /^Discard/).click();
    net.rules.push({ match: () => true, lose: true });
  }),
  setting_lost: () => applyLost(async () => {}),

  async prompts_undo_of_a_profile_not_on_screen() {
    await otherTab('beta', 'The question beta has now?');
    await openPrompts();
    await pick('beta');
    box().type('My long typed question of beta?');
    await pick('alpha');
    await press(prompts, /^Undo last change/);
    const asked = await until('the question', () => button($('dlg-acts'), /^Undo change #/) && text(dialog()));
    await press(() => $('dlg-acts'), /^Undo change #/);
    await answered();
    $('dlg').close();
    await pick('beta');
    return { asked, box: box().value, chip: chip(), page: text(prompts()), file: await questionOf('beta') };
  },

  undo_order_while_another_changes: () => undoOrder(() => orderVerb('pause', 'second-one')),
  undo_order_changed_again: () => undoOrder(() => orderVerb('resume', 'first-one')),

  async prompts_late_apply() {
    await openPrompts();
    await pick('beta');
    box().type('My typed question of beta?');
    await pick('alpha');
    box().type('My own question of alpha?');
    await press(prompts, /^Apply…/);
    const release = hold((path, body) => path === '/api/qualify' && body.confirm);
    await press(() => $('dlg-acts'), /^Apply the change/);
    await sentConfirm('/api/qualify');
    $('dlg').close();
    await pick('beta');
    release();
    await sleep(500);
    const beta = { box: box().value, chip: chip() };
    await pick('alpha');
    return { beta, alpha: { box: box().value, chip: chip(), file: await questionOf('alpha') } };
  },

  async late_preview_of_another_dialog() {
    boot();
    const release = hold((path, body) => path === '/api/source' && body.name === 'acme-jobs');
    await pauseOf('acme-jobs');
    $('dlg').close();
    await pauseOf('claude-status');
    await until('the second preview', () => !button($('dlg-acts'), /^Pause claude/).disabled);
    const before = text($('dlg'));
    release();
    await sleep(300);
    return { before, after: text($('dlg')) };
  },

  async late_answer_of_another_dialog() {
    boot();
    await press(() => $('stopwrap'), /Stop all fetching/);
    const release = hold((path, body) => path === '/api/stop' && body.confirm);
    await press(() => $('dlg-acts'), /Stop all fetching/);
    await sentConfirm('/api/stop');
    $('dlg').close();
    await pauseOf('claude-status');
    await until('the second preview', () => !button($('dlg-acts'), /^Pause claude/).disabled);
    const before = text($('dlg'));
    release();
    await until('the page read again', () => /Resume/.test(text($('stopwrap'))));
    return { before, after: text($('dlg')) };
  },

  async prompts_typed_on_after_the_own_apply() {
    await openPrompts();
    box().type('My own question of alpha?');
    await press(prompts, /^Apply…/);
    await until('the preview', () => button($('dlg-acts'), /^Apply the change/));
    const release = hold((path) => path === '/api/qualify');
    net.rules[0].match = ((was) => (path, body) => was(path) && !body.confirm)(net.rules[0].match);
    await press(() => $('dlg-acts'), /^Apply the change/);
    await answered();
    $('dlg').close();
    box().type('My own question of alpha, and more?');
    release();
    await sleep(900);
    return { box: box().value, page: text(prompts()), apply: !button(prompts(), /^Apply…/).disabled };
  },

  async focus_after_an_apply() {
    await openPrompts();
    box().type('My own question of alpha?');
    await press(prompts, /^Apply…/);
    await press(() => $('dlg-acts'), /^Apply the change/);
    await answered();
    await sleep(200);
    $('dlg').close();
    await sleep(100);
    const onPrompts = focused();
    const input = $('s5').querySelector('input.v[data-key]');
    input.type(String(Number(input.value) + 1));
    const go = await until('the preview', () => { const b = button($('s5-bar'), /^Apply 1/); return b && !b.disabled && b; });
    go.focus(); go.click();
    await until('the apply', () => /^Applied/.test(text($('s5-bar'))));
    await sleep(200);
    return { prompts: onPrompts, settings: focused() };
  },

  /* A save, words typed on, then the Undo of the 30-second note; with `more`, words typed while that undo is on its way. */
  order_undone_with_words_typed: () => undoTypedOn(false),
  order_undone_and_typed_on: () => undoTypedOn(true),
  order_undone_typed_on_and_changed_elsewhere: () => undoTypedOn(true, () => orderVerb('pause', 'first-one')),

  async order_typed_on_after_the_save() {
    boot({ hash: '#orders' });
    const title = () => orders().querySelectorAll('input').find((x) => /machine-learning|My /.test(x.value));
    (await until('the order', () => button(orders(), /^Free machine-learning courses/) || orders().querySelectorAll('a, button').find((x) => /Free machine/.test(text(x))))).click();
    await press(orders, /^Edit$/);
    (await until('the title', title)).type('My first title');
    await press(orders, /^Save changes/);
    const release = hold((path, body) => path === '/api/order/save' && body.confirm);
    await press(() => $('dlg-acts'), /^Save$/);
    await sentConfirm('/api/order/save');
    $('dlg').close();
    title().type('My second title');
    release();
    await sleep(700);
    const kept = title() ? title().value : text(orders());
    await press(orders, /^Save changes/);
    await press(() => $('dlg-acts'), /^Save$/);
    await sleep(500);
    return { kept, titles: (await getj('/api/orders')).orders.map((o) => o.title) };
  },

  /* Letters 6 wide, and the page opened on another tab, so the map is drawn while hidden and measures nothing. */
  async map_line_of_long_counts() {
    let line = '', hidden = true;
    net.rules.push({ match: (path) => path === '/api/state', edit: (json) => { json.stops[0].lens.state = line; return json; } });
    const { refresh } = boot({ hash: '#prompts' });
    Object.getPrototypeOf($('mapsvg')).getBBox = function () {
      const w = hidden ? 0 : text(this).length * 6, x = Number(this.getAttribute('x'));
      return { x: this.getAttribute('text-anchor') === 'start' ? x : x - w / 2, y: 0, width: w, height: w && 10 };
    };
    const at = () => { const t = $('mapsvg').querySelectorAll('text.s').find((x) => /^\d+ ok/.test(text(x))); return { text: text(t), left: Number(t.getAttribute('x')), anchor: t.getAttribute('text-anchor') }; };
    const got = {};
    for (const [name, words] of [['short', '5 ok · 0 paused'], ['long', '14 ok · 12 paused · 11 not admitted'], ['longest', '1999 ok · 1999 paused · 1999 not admitted']]) {
      line = words; hidden = true;
      refresh();
      await until('the map of ' + name, () => $('mapsvg').querySelectorAll('text.s').some((x) => text(x) === words));
      const drawn = at();
      hidden = false;
      document.dispatchEvent(new CustomEvent('ninshubur:page', { detail: 'overview' }));
      got[name] = { drawn, seen: at() };
    }
    return got;
  },

  async focus_after_order_steps() {
    boot({ hash: '#orders' });
    const got = {};
    (await until('the order', () => orders().querySelectorAll('a, button').find((x) => /Free machine/.test(text(x))))).click();
    for (const [name, open, yes] of [['pause', /^Pause/, /^Pause the order/], ['resume', /^Resume/, /^Resume the order/]]) {
      const b = await until(name, () => button(orders(), open));
      b.focus(); b.click();
      await press(() => $('dlg-acts'), yes);
      await until('the step', () => !$('dlg').open);
      await sleep(400);
      got[name] = focused();
    }
    return got;
  },
};

(async () => {
  const [name, port, token] = process.argv.slice(2);
  Object.assign(net, { base: 'http://127.0.0.1:' + port, token });
  process.stdout.write(JSON.stringify(await scenarios[name]()), () => process.exit(0));
})().catch((e) => { console.error(e); process.exit(1); });
