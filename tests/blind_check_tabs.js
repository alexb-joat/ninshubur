// SPDX-License-Identifier: Apache-2.0
// SPDX-FileCopyrightText: 2026 Alex Bubnov
// Runs a blind-check page's own script in two tabs that share one storage: node blind_check_tabs.js PAGE.html [events|full|blocked] [events]
// A small stand-in for the page's elements; with "events" the other tab hears of each save, as browsers tell it.
// With "full" or "blocked" the storage fails after the page has opened: no save works, or no reading either.
"use strict";
const fs = require("fs"), vm = require("vm");
const html = fs.readFileSync(process.argv[2], "utf8"), events = process.argv.includes("events");
const data = html.split('<script id="data" type="application/json">')[1].split("</script>")[0];
const code = html.split("<script>")[1].split("</script>")[0];
const store = {}, tabs = [];
let fault = "";

class El {
  constructor(tag) { this.tag = tag; this.children = []; this.dataset = {}; this.on = {}; this.value = ""; this.text = ""; this.said = []; }
  get textContent() { return this.text; }
  set textContent(v) { this.text = v; this.said.push(v); this.children = []; }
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
  const localStorage = {getItem: k => {
    if (fault === "blocked") throw new Error("SecurityError");
    return k in store ? store[k] : null;
  }, setItem: (k, v) => {
    if (fault) throw new Error(fault === "full" ? "QuotaExceededError" : "SecurityError");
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
  t.saved = () => ids.saved;
  tabs.push(t);
  vm.runInContext(code, vm.createContext(win));
  return t;
}
const saved = () => Object.values(JSON.parse(store[Object.keys(store).find(k => !k.endsWith(":theme"))]).a).map(a => a.value || a.flag).sort();

function failing(kind) {
  const out = {}, t = tab(), told = () => t.saved().said.filter(x => x.includes("can't be saved")).length;
  t.type(0, "old");
  fault = kind;
  t.type(0, "corrected"); t.open(1); t.type(0, "second"); t.open(0);
  out.shown = t.input(0).value;
  out.exported = t.exported().sort();
  out.again = t.exported().sort();        // the first export's own save failed too
  out.count = t.count(); out.told = told(); out.line = t.saved().text;
  const late = tab();                     // a page opened while nothing can be saved
  late.type(0, "late"); out.late = late.exported().includes("late");
  fault = "";
  t.open(2); out.after = t.saved().text; out.saved = saved();
  return out;
}

const tick = () => { const t = Date.now(); while (Date.now() <= t); };   // the next answer gets a later time

function bothAnswer(kind, unsavedFirst) {   // the same field: one tab can't save its answer, the other tab can
  for (const k in store) delete store[k];
  tabs.length = 0;
  const a = tab(), b = tab();
  const fails = () => { fault = kind; a.type(0, "unsaved"); fault = ""; tick(); };
  const saves = () => { b.type(0, "saved"); tick(); };
  if (unsavedFirst) { fails(); saves(); } else { saves(); fails(); }
  const got = [a.exported(), b.exported()].flat();
  return [...got, ...saved()];
}

if (process.argv[3] === "full" || process.argv[3] === "blocked") {
  const kind = process.argv[3];
  console.log(JSON.stringify({...failing(kind), savedLast: bothAnswer(kind, true), unsavedLast: bothAnswer(kind, false)}));
  process.exit(0);
}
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
