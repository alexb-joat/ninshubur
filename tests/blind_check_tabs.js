// SPDX-License-Identifier: Apache-2.0
// SPDX-FileCopyrightText: 2026 Alex Bubnov
// Runs a blind-check page's own script in two tabs that share one storage: node blind_check_tabs.js PAGE.html [events]
// A small stand-in for the page's elements; with "events" the other tab hears of each save, as browsers tell it.
"use strict";
const fs = require("fs"), vm = require("vm");
const html = fs.readFileSync(process.argv[2], "utf8"), events = process.argv[3] === "events";
const data = html.split('<script id="data" type="application/json">')[1].split("</script>")[0];
const code = html.split("<script>")[1].split("</script>")[0];
const store = {}, tabs = [];

class El {
  constructor(tag) { this.tag = tag; this.children = []; this.dataset = {}; this.on = {}; this.value = ""; this.text = ""; }
  get textContent() { return this.text; }
  set textContent(v) { this.text = v; this.children = []; }
  set innerHTML(v) { this.children = [1, 2, 3].map(() => new El("span")); }
  appendChild(c) { this.children.push(c); return c; }
  addEventListener(k, f) { this.on[k] = f; }
  setAttribute() {}
  removeAttribute() {}
  focus() {}
  click() { if (this.on.click) this.on.click(); }
  remove() {}
  all() { return this.children.flatMap(c => [c, ...c.all()]); }
  querySelectorAll() { return this.all().filter(e => e.tag === "input" && e.type === "text"); }  // the page asks for nothing else
}

function tab() {
  const ids = {}, heard = [], t = {csv: null};
  const document = {getElementById: id => ids[id] || (ids[id] = new El("div")), createElement: tag => new El(tag), createTextNode: () => new El("text"),
    querySelectorAll: () => [], addEventListener() {}, documentElement: new El("html"), body: new El("body")};
  document.getElementById("data").text = data;
  const localStorage = {getItem: k => (k in store ? store[k] : null), setItem: (k, v) => {
    if (store[k] === String(v)) return;
    store[k] = String(v);
    if (events) for (const o of tabs) if (o !== t) o.heard.forEach(f => f({key: k}));
  }};
  const win = {document, localStorage, HTMLInputElement: El, Event: class {}, Blob: class { constructor(p) { t.csv = p.join(""); } },
    URL: {createObjectURL: () => "", revokeObjectURL() {}}, addEventListener: (k, f) => { if (k === "storage") heard.push(f); }};
  win.window = win;
  t.heard = heard;
  t.input = i => ids.card.querySelectorAll()[i];
  t.type = (i, v) => { const x = t.input(i); x.value = v; x.on.input(); };
  t.open = i => ids.strip.children[i].click();
  t.flag = i => { const x = t.input(i); x._cb.checked = true; x._cb.on.change(); };
  t.exported = () => { ids.export.click(); return t.csv.trim().split("\n").slice(1).map(l => l.split(",")[5] || l.split(",")[6]); };
  t.count = () => ids.count.text;
  tabs.push(t);
  vm.runInContext(code, vm.createContext(win));
  return t;
}
const saved = () => Object.values(JSON.parse(store[Object.keys(store).find(k => !k.endsWith(":theme"))]).a).map(a => a.value || a.flag).sort();

const out = {}, one = tab(), two = tab();
one.type(0, "first"); one.open(1); one.type(0, "second");
two.open(2); two.type(0, "third");
out.saved = saved();
two.open(0);
out.shown = two.input(0).value;           // the other tab's answer, on the record opened now
one.open(0); two.flag(0);
out.live = one.input(0)._cb.checked;      // the record open in both tabs
two.type(0, "changed"); one.open(2);
out.last = saved();                       // the answer given last wins
one.open(1); two.open(2); two.type(0, "latest");
out.count = one.count();
out.exported = one.exported().sort();     // a tab exports the other's answers too
two.open(1);
out.line = JSON.parse(store[Object.keys(store).find(k => !k.endsWith(":theme"))]).exported !== null;
console.log(JSON.stringify(out));
