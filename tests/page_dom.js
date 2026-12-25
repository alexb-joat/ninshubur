// SPDX-License-Identifier: Apache-2.0
// SPDX-FileCopyrightText: 2026 Alex Bubnov
/* Just enough of a browser's page to run ninshubur/static/*.js in Node and press its buttons (tests/test_page_clicks.py).
   It is not a browser: no layout, no focus rules, no CSP, and events don't bubble. The requests go to a real `ninshubur serve`
   site on this machine; a rule in `net.rules` can hold an answer back, lose it, change it or stand in for it. */
'use strict';
const fs = require('fs'), path = require('path'), vm = require('vm');

const STATIC = path.join(__dirname, '..', 'ninshubur', 'static');
const FILES = ['app.js', 'writes.js', 'panels.js', 'prompts.js', 'results.js', 'orders.js', 'screen.js'];
const VOID = new Set(['meta', 'link', 'br', 'path', 'rect', 'input']);

class PageNode extends EventTarget {
  constructor() { super(); this.childNodes = []; this.parentNode = null; }
  get children() { return this.childNodes.filter((n) => n instanceof El); }
  get firstChild() { return this.childNodes[0] || null; }
  get isConnected() { return root.contains(this); }
  contains(other) {
    for (let n = other; n; n = n.parentNode) if (n === this) return true;
    return false;
  }
  remove() {
    if (this.parentNode) this.parentNode.childNodes = this.parentNode.childNodes.filter((n) => n !== this);
    this.parentNode = null;
  }
  append(...kids) {
    for (const k of kids) {
      const kid = k instanceof PageNode ? k : new Text(String(k));
      kid.remove();
      kid.parentNode = this;
      this.childNodes.push(kid);
    }
  }
  replaceChildren(...kids) {
    for (const k of [...this.childNodes]) k.remove();
    this.append(...kids);
  }
}

class Text extends PageNode {
  constructor(data) { super(); this.data = data; }
  get textContent() { return this.data; }
}

class El extends PageNode {
  constructor(tag) {
    super();
    Object.assign(this, { tagName: tag.toUpperCase(), attrs: {}, style: {}, typed: null, open: false, disabled: false, hidden: false });
    const attrs = this.attrs;
    this.dataset = new Proxy({}, { get: (_, k) => attrs['data-' + String(k)], set: (_, k, v) => { attrs['data-' + String(k)] = String(v); return true; } });
    const names = () => new Set((attrs.class || '').split(/\s+/).filter(Boolean));
    const toggle = (c, on) => {
      const s = names();
      if (on === undefined ? !s.has(c) : on) s.add(c); else s.delete(c);
      attrs.class = [...s].join(' ');
    };
    this.classList = { toggle, add: (c) => toggle(c, true), remove: (c) => toggle(c, false), contains: (c) => names().has(c) };
  }
  setAttribute(k, v) {
    this.attrs[k] = String(v);
    if (k === 'disabled' || k === 'hidden') this[k] = true;
  }
  getAttribute(k) { return k in this.attrs ? this.attrs[k] : null; }
  removeAttribute(k) { delete this.attrs[k]; }
  get id() { return this.attrs.id || ''; }
  set id(v) { this.attrs.id = v; }
  get className() { return this.attrs.class || ''; }
  set className(v) { this.attrs.class = v; }
  get content() { return this.attrs.content; }
  get value() { return this.typed === null ? this.attrs.value || '' : this.typed; }
  set value(v) { this.typed = String(v); }
  get textContent() { return this.childNodes.map((c) => c.textContent).join(''); }
  set textContent(t) { this.replaceChildren(String(t)); }
  focus() { document.activeElement = this; }
  select() {}
  scrollIntoView() {}
  getBBox() { return { x: 10, y: 10, width: 10, height: 10 }; }
  showModal() { this.open = true; }
  close() { // as Chromium does it: at the event a button in the closed dialog still counts as focused, a frame later nothing does
    this.open = false;
    setTimeout(() => this.dispatchEvent(new Event('close')), 0);
    setTimeout(() => { if (document.activeElement && document.activeElement.closest('dialog') === this) document.activeElement = null; }, 16);
  }
  click() { if (!this.disabled) this.dispatchEvent(new Event('click')); }
  type(v) { this.value = v; this.dispatchEvent(new Event('input')); }
  querySelectorAll(selector) {
    const wanted = selector.split(',').map((x) => x.trim()), out = [];
    const walk = (n) => { for (const c of n.children) { if (wanted.some((x) => matches(c, x))) out.push(c); walk(c); } };
    walk(this);
    return out;
  }
  querySelector(selector) { return this.querySelectorAll(selector)[0] || null; }
  closest(selector) {
    for (let n = this; n instanceof El; n = n.parentNode) if (matches(n, selector)) return n;
    return null;
  }
}

/* tag, #id, .class, [attr=value] and :not(...), joined by a space or by ">": what the page's scripts ask for */
function simple(el, selector) {
  return (selector.match(/^[a-z0-9*]+|#[\w-]+|\.[\w-]+|\[[^\]]+\]|:not\([^)]*\)/gi) || []).every((t) => {
    if (t[0] === '#') return el.id === t.slice(1);
    if (t[0] === '.') return el.classList.contains(t.slice(1));
    if (t.startsWith(':not(')) return !simple(el, t.slice(5, -1));
    if (t[0] === '[') {
      const m = /^\[([\w-]+)(?:=["']?([^"'\]]*)["']?)?\]$/.exec(t);
      return m[1] in el.attrs && (m[2] === undefined || el.attrs[m[1]] === m[2]);
    }
    return t === '*' || el.tagName === t.toUpperCase();
  });
}
function matches(el, selector) {
  const parts = selector.replace(/\s*>\s*/g, ' > ').split(/\s+/);
  if (!simple(el, parts.pop())) return false;
  let n = el.parentNode;
  while (parts.length) {
    const direct = parts[parts.length - 1] === '>';
    if (direct) parts.pop();
    const want = parts.pop();
    while (!direct && n instanceof El && !simple(n, want)) n = n.parentNode;
    if (!(n instanceof El) || !simple(n, want)) return false;
    n = n.parentNode;
  }
  return true;
}

const root = new El('html');
const document = Object.assign(new EventTarget(), {
  documentElement: root, body: root, hidden: false, activeElement: null, getSelection: () => null,
  createElement: (tag) => new El(tag), createElementNS: (_, tag) => new El(tag), createTextNode: (t) => new Text(t),
  querySelector: (x) => root.querySelector(x), querySelectorAll: (x) => root.querySelectorAll(x),
  getElementById: (id) => root.querySelectorAll('*').find((e) => e.id === id) || null,
});

function parse(html) { // index.html is simple and well formed
  const stack = [root];
  const token = /<!--[\s\S]*?-->|<!doctype[^>]*>|<\/([a-z0-9]+)>|<([a-z0-9]+)((?:\s+[\w:-]+(?:="[^"]*")?)*)\s*(\/?)>|([^<]+)/gi;
  for (const [, end, tag, attrs, closed, text] of html.matchAll(token)) {
    const top = stack[stack.length - 1];
    if (end) { if (stack.length > 1 && top.tagName === end.toUpperCase()) stack.pop(); }
    else if (tag && tag !== 'html') {
      const el = new El(tag);
      for (const a of attrs.matchAll(/([\w:-]+)(?:="([^"]*)")?/g)) el.setAttribute(a[1], a[2] || '');
      top.append(el);
      if (!closed && !VOID.has(tag.toLowerCase())) stack.push(el);
    } else if (text && text.trim()) top.append(text);
  }
}

const sleep = (ms) => new Promise((done) => setTimeout(done, ms));
async function until(what, check) {
  for (let i = 0; i < 400; i++) {
    const got = await check();
    if (got) return got;
    await sleep(20);
  }
  throw new Error('waited 8 s for: ' + what);
}

/* The page's requests. A rule: { match(path, body), and one of
     gate: a promise its answer waits for (the server has done the work by then), lose: true (done, but no answer comes),
     edit(json): changes the answer, answer(init, path): stands in for the server }. */
const net = { base: '', token: '', rules: [], log: [] };
const raw = (url, init) => fetch(net.base + url, { ...init, headers: { 'X-Ninshubur-Token': net.token, ...(init && init.headers), Origin: net.base } });
const getj = async (url) => (await raw(url)).json();
const api = async (url, body) => (await raw(url, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) })).json();
async function pageFetch(url, init) {
  const body = init && init.body ? JSON.parse(init.body) : null;
  net.log.push({ path: url, body });
  const rule = net.rules.find((r) => r.match(url, body || {}));
  if (rule && rule.answer) return rule.answer(init, url);
  if (url.startsWith('/api/live')) return new Promise(() => {});
  const res = await raw(url, init);
  if (!rule) return res;
  if (rule.gate) await rule.gate;
  if (rule.lose) throw new TypeError('connection lost');
  return rule.edit ? new Response(JSON.stringify(rule.edit(await res.json())), { status: res.status }) : res;
}
/* Hold back the answers `match` names until release() is called. */
function hold(match) {
  let release;
  const rule = { match, gate: new Promise((done) => { release = done; }) };
  net.rules.unshift(rule);
  return () => { net.rules = net.rules.filter((r) => r !== rule); release(); };
}

function boot({ hash = '', now = () => Date.now() } = {}) {
  parse(fs.readFileSync(path.join(STATIC, 'index.html'), 'utf8').replace('{{token}}', net.token).replace('{{parent}}', ''));
  const window = Object.assign(new EventTarget(), { scrollTo() {} }), every = [];
  class PageDate extends Date {
    constructor(...a) { super(...(a.length ? a : [now()])); }
    static now() { return now(); }
  }
  const context = vm.createContext({ window, document, location: { hash }, fetch: pageFetch, Node: PageNode, CustomEvent, Event, Intl, console, URL,
    setTimeout, clearTimeout, AbortController, TextDecoder, Date: PageDate, navigator: {},
    setInterval: (f) => { every.push(f); return 0; }, requestAnimationFrame: (f) => setTimeout(f, 0) });
  for (const f of FILES) vm.runInContext(fs.readFileSync(path.join(STATIC, f), 'utf8'), context, { filename: f });
  return { window, refresh: () => every.forEach((f) => f()) };
}

const $ = (id) => document.getElementById(id);
const button = (el, words) => el.querySelectorAll('button').find((b) => words.test(b.textContent));
async function press(el, words) {
  const b = await until('a button ' + words, () => { const x = button(el(), words); return x && !x.disabled && x; });
  b.click();
}
const text = (el) => el.textContent.replace(/\s+/g, ' ').trim();
const dialog = () => document.querySelectorAll('dialog').find((d) => d.open);

module.exports = { $, api, boot, button, dialog, document, getj, hold, net, press, sleep, text, until };
