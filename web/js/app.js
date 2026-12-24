// The application: open documents, menus, toolbar, keyboard and everything that ties the
// page view to the engine.
import { Engine } from "./engine.js";
import { PageView } from "./view.js";
import { Controller } from "./controller.js";
import { Bookmarks, Thumbnails } from "./sidebar.js";
import * as dialogs from "./dialogs.js";
import * as files from "./files.js";
import { recognizePages, recognizePicture } from "./ocr.js";
import { ask, closeMenu, confirmBox, dialog, h, hex, icon, plural, progressBox, showMenu, toast, unhex } from "./ui.js";

const $ = (id) => document.getElementById(id);
const MAC = /Mac|iPhone|iPad/.test(navigator.platform);
const { settings } = files;

const TOOLS = [
  ["select", "Select", "V"], ["edit", "Edit content", "D"], ["highlight", "Highlight", "H"], ["underline", "Underline", "U"],
  ["strikeout", "Strikethrough", "K"], ["ink", "Pen", "P"], ["rect", "Rectangle", "R"], ["ellipse", "Ellipse", "E"],
  ["line", "Line", "L"], ["arrow", "Arrow", "A"], ["textbox", "Text box", "T"], ["note", "Sticky note", "N"], ["redact", "Redact", "X"],
];
const COLORS = [["Red", [0.85, 0, 0]], ["Orange", [1, 0.55, 0]], ["Yellow", [1, 0.85, 0]], ["Green", [0, 0.55, 0]],
  ["Blue", [0, 0.2, 0.8]], ["Purple", [0.5, 0.1, 0.6]], ["Black", [0, 0, 0]], ["White", [1, 1, 1]]];
const WIDTHS = [0.5, 1, 2, 3, 4, 6, 8, 12];
const WIDTH_TOOLS = ["ink", "rect", "ellipse", "line", "arrow"];
const WIDTH_TYPES = ["Ink", "Square", "Circle", "Line", "Polygon", "PolyLine"];
const DEFAULTS = {
  highlight: { color: [1, 0.85, 0] }, underline: { color: [0, 0.55, 0] }, strikeout: { color: [0.85, 0, 0] },
  ink: { color: [0, 0.2, 0.8] }, rect: { color: [0.85, 0, 0] }, ellipse: { color: [0.85, 0, 0] }, line: { color: [0.85, 0, 0] },
  arrow: { color: [0.85, 0, 0] }, textbox: { color: [0, 0, 0] }, note: { color: [1, 0.8, 0] }, redact: { color: [0.85, 0, 0] },
};

const engine = new Engine();
const docs = []; // open documents, in tab order
let active = null;

const tools = {
  tool: "select",
  placing: null, // {data, kind, aspect, width, url}: the picture the "place" tool puts down
  styles: settings.get("styles", {}),
  style(tool) { return { width: 2, opacity: 1, fontsize: 12, ...DEFAULTS[tool], ...this.styles[tool] }; },
  setStyle(tool, change) {
    this.styles[tool] = { ...this.styles[tool], ...change };
    settings.set("styles", this.styles);
  },
  set(tool) {
    if (tool !== "place" && this.placing) { URL.revokeObjectURL(this.placing.url); this.placing = null; }
    if (tool === this.tool) return;
    this.tool = tool;
    for (const d of docs) if (d === active) d.ctl.toolChanged(); else d.view.el.dataset.tool = tool;
    refresh();
  },
};

// ---- errors ---------------------------------------------------------------------

function report(e) {
  if (e?.kind === "cancelled") return;
  if (e?.kind !== "user") console.error(e, e?.trace ?? "");
  toast(e?.kind === "internal" ? `Something went wrong: ${e.message.split("\n").at(-1)}` : e?.message ?? String(e), { error: true });
}
/** Run a command from a menu, button or key, reporting problems. */
const run = (fn) => async (...args) => { try { return await fn(...args); } catch (e) { report(e); return null; } };

// ---- documents ------------------------------------------------------------------

class Doc {
  constructor(state, handle) {
    this.id = state.doc;
    this.handle = handle; // the file it came from, when the browser lets us write to it
    this.query = (method, ...args) => engine.call(method, this.id, ...args);
    this.exec = async (method, ...args) => {
      try {
        const s = await engine.call(method, this.id, ...args);
        this.apply(s);
        return s;
      } catch (e) {
        report(e);
        this.view.repaint();
        return null;
      }
    };
    this.view = new PageView({ engine, doc: this.id, paint: (p, svg) => this.ctl.paint(p, svg), info: (p) => this.ctl.loadInfo(p),
      changed: () => { if (this === active) { refresh(); this.thumbs.mark(true); this.remember(); } } });
    this.ctl = new Controller(this.view, { tools, exec: this.exec, query: this.query, menu: (e, hit) => pageMenu(this, e, hit), changed: refresh });
    this.thumbs = new Thumbnails({ view: this.view, exec: this.exec, menu: () => pageItems(), insert: run((list, at) => insertFiles(this, list, at)) });
    this.bookmarks = new Bookmarks({ view: this.view, exec: this.exec, query: this.query, ask });
    this.view.extra = () => this.thumbs.job();
    this.search = new Search(this);
    const pane = (name, label) => h("button", { type: "button", role: "tab", onclick: () => this.showPane(name) }, label);
    this.paneTabs = { pages: pane("pages", "Pages"), bookmarks: pane("bookmarks", "Bookmarks") };
    this.sidebar = h("aside", { class: "sidebar" }, h("div", { class: "sidebar-tabs", role: "tablist" }, Object.values(this.paneTabs)), this.thumbs.el, this.bookmarks.el);
    this.el = h("div", { class: "doc" }, this.sidebar, this.view.el, this.search.el);
    this.view.el.dataset.tool = tools.tool;
    this.showPane(state.showBookmarks ? "bookmarks" : "pages");
    this.sidebar.hidden = !settings.get("sidebar", innerWidth > 720);
    $("main").append(this.el);
    this.apply(state);
  }

  apply(state) {
    this.state = state;
    this.view.setPages(state.pages);
    this.ctl.documentChanged();
    this.thumbs.update();
    if (!this.bookmarks.el.hidden) this.bookmarks.load().catch(report);
    this.search.stale();
    this.view.repaint();
    this.view.pump();
    refresh();
  }

  showPane(name) {
    this.thumbs.el.hidden = name !== "pages";
    this.bookmarks.el.hidden = name !== "bookmarks";
    for (const [k, b] of Object.entries(this.paneTabs)) b.setAttribute("aria-selected", String(k === name));
    if (name === "bookmarks" && this.state) this.bookmarks.load().catch(report);
    this.view.pump();
  }

  /** What the dialogs need. */
  get ctx() {
    return { view: this.view, selection: this.thumbs.selection(), query: this.query, exec: this.exec, engine, doc: this.id };
  }
  /** Pages a command applies to: the selected ones, else the current one. */
  get target() {
    const s = this.thumbs.selection();
    return s.length ? s : [this.view.pages[this.view.current].id];
  }
  get stem() { return this.state.name.replace(/\.[^.]+$/, ""); }

  get placeKey() { return `${this.state.name}:${this.state.pages.length}`; }
  /** Remember page and zoom per file. */
  remember() {
    clearTimeout(this.rememberTimer);
    this.rememberTimer = setTimeout(() => {
      const places = settings.get("places", []).filter((p) => p.key !== this.placeKey);
      places.unshift({ key: this.placeKey, page: this.view.current, zoom: this.view.fit ? null : this.view.zoom, fit: this.view.fit });
      settings.set("places", places.slice(0, 60));
    }, 600);
  }
  restore() {
    const place = settings.get("places", []).find((p) => p.key === this.placeKey);
    if (!place) return;
    if (place.fit) this.view.setFit(place.fit);
    else if (place.zoom) this.view.setZoom(place.zoom);
    const page = this.view.pages[place.page];
    if (page && place.page) this.view.goTo(page);
  }
}

function activate(doc) {
  if (active && active !== doc) { active.ctl.commit(); active.el.hidden = true; }
  active = doc;
  $("start").hidden = Boolean(doc);
  if (doc) {
    doc.el.hidden = false;
    doc.ctl.toolChanged();
    doc.view.refit();
    doc.view.el.focus({ preventScroll: true });
  }
  refresh();
}

/** Run an engine call on files, asking for passwords as needed; null if the user gives up. */
async function withPasswords(list, call) {
  for (;;) {
    try {
      return await call(list.map(({ name, data, password }) => ({ name, data, password })));
    } catch (e) {
      if (e.kind !== "password") throw e;
      const password = await ask("Password needed", `${e.wrong ? "That password didn't work. " : ""}Password for ${e.name}`, "", { password: true, ok: "Open" });
      if (password === null) return null;
      list[e.file].password = password;
    }
  }
}

async function openFiles(list) {
  const [good, problem] = dialogs.sortFiles(list);
  if (problem) toast(problem, { error: true });
  for (const f of good) {
    try {
      for (const d of docs) {
        if (f.handle && d.handle && await d.handle.isSameEntry(f.handle)) { activate(d); f.done = true; }
      }
      if (f.done) continue;
      const s = await withPasswords([f], ([x]) => engine.call("open_file", x.name, x.data, x.password ?? null));
      if (!s) continue;
      const doc = new Doc(s, /\.pdf$/i.test(f.name) ? f.handle : null);
      docs.push(doc);
      activate(doc);
      doc.restore();
      if (s.repaired) toast(`${s.name} was damaged and has been repaired; some content may be missing. Saving writes the repaired version.`, { ms: 12000 });
      else if (s.scanned) toast(`${s.name} looks like a scan with no text. Pages > Recognize text (OCR) makes it searchable.`, { ms: 9000 });
      else if (s.forms) toast("This PDF has a form: click a field to fill it in.");
    } catch (e) { report(e); }
  }
}

async function closeDoc(doc) {
  await doc.ctl.commit();
  if (doc.state.dirty) {
    activate(doc);
    if (!(await confirmBox("Close without saving?", `${doc.state.name} has unsaved changes.`, "Discard changes", true))) return;
  }
  const i = docs.indexOf(doc);
  if (i < 0) return;
  docs.splice(i, 1);
  doc.view.close();
  doc.el.remove();
  if (active === doc) { active = null; activate(docs[i] ?? docs[i - 1] ?? null); } else refresh();
  await engine.call("close", doc.id);
}

async function save(doc, as = false) {
  // Asking for write access or a file name must happen first, while the click still counts.
  const committing = doc.ctl.commit();
  let target = doc.handle;
  if (as || !target) {
    target = await files.pickSaveTarget(doc.state.name);
    if (!target) return;
  } else if (!(await files.canWrite(target))) return;
  await committing;
  const data = await engine.call("save", doc.id, settings.get("flatten", false));
  let { name } = doc.state;
  if (target === "download") files.download(name, data);
  else {
    await files.writeTo(target, data);
    doc.handle = target;
    ({ name } = target);
  }
  doc.apply(await engine.call("mark_saved", doc.id, name));
  toast(target === "download" ? `Downloaded ${name}` : `Saved ${name}`, { ms: 2500 });
}

async function insertFiles(doc, list, at) {
  const [good, problem] = dialogs.sortFiles(list);
  if (problem) toast(problem, { error: true });
  if (!good.length) return;
  const s = await withPasswords(good, (sources) => engine.call("insert_files", doc.id, at, sources));
  if (s) doc.apply(s);
}

async function merge() {
  const choice = await dialogs.mergeFiles();
  if (!choice) return;
  const s = await withPasswords(choice.files, (sources) => engine.call("merge", sources, choice.bookmarks));
  if (!s) return;
  docs.push(new Doc(s, null));
  activate(docs.at(-1));
}

/** Convert a snapshot of the document in a worker of its own, so Cancel can just end it. */
async function convert(doc, title, packs, method, pages, ...args) {
  await doc.ctl.commit();
  const indices = pages.map((id) => doc.view.byId.get(id).index);
  const snapshot = await doc.query("snapshot");
  const result = await progressBox(title, async (box) => {
    const worker = new Engine();
    box.onCancel(() => worker.terminate());
    worker.onprogress = (f) => box.update(f, "Working…");
    try {
      await worker.ready;
      return await worker.callWith(packs, method, snapshot, indices, doc.stem, ...args);
    } finally {
      worker.terminate();
    }
  });
  if (!result) return null;
  files.download(result.name, result.data);
  return result;
}

async function print(doc) {
  await doc.ctl.commit();
  const data = await engine.call("save", doc.id);
  document.querySelector("iframe.print")?.remove();
  const url = URL.createObjectURL(new Blob([data], { type: "application/pdf" }));
  const frame = h("iframe", { class: "print", src: url, title: "Print" });
  frame.addEventListener("load", () => setTimeout(() => {
    try { frame.contentWindow.focus(); frame.contentWindow.print(); } catch { window.open(url); }
  }, 300));
  document.body.append(frame);
}

// ---- search ---------------------------------------------------------------------

class Search {
  constructor(doc) {
    this.doc = doc;
    this.input = h("input", { type: "search", placeholder: "Find in document", "aria-label": "Find in document" });
    this.output = h("output");
    this.el = h("div", { class: "searchbar", role: "search", hidden: true }, this.input, this.output,
      h("button", { type: "button", class: "icon-button", title: "Previous (Shift+Enter)", "aria-label": "Previous", onclick: () => this.step(-1) }, icon("up")),
      h("button", { type: "button", class: "icon-button", title: "Next (Enter)", "aria-label": "Next", onclick: () => this.step(1) }, icon("down")),
      h("button", { type: "button", class: "icon-button", title: "Close (Esc)", "aria-label": "Close search", onclick: () => this.close() }, icon("close")));
    this.input.addEventListener("input", () => { clearTimeout(this.timer); this.timer = setTimeout(() => this.start(), 250); });
    this.input.addEventListener("keydown", (e) => {
      if (e.key === "Enter") { e.preventDefault(); this.step(e.shiftKey ? -1 : 1); } else if (e.key === "Escape") this.close();
    });
    this.list = [];
    this.token = 0;
  }

  show(text) {
    this.el.hidden = false;
    if (text) this.input.value = text;
    this.input.focus();
    this.input.select();
    if (this.input.value) this.start();
  }

  close() {
    this.el.hidden = true;
    this.token++;
    this.list = [];
    this.doc.ctl.hits = null;
    this.doc.view.repaint();
    this.doc.view.el.focus({ preventScroll: true });
  }

  /** The document changed: look again, without moving the view. */
  stale() {
    if (this.el.hidden || !this.input.value) return;
    clearTimeout(this.timer);
    this.timer = setTimeout(() => this.start(false), 400);
  }

  async start(jump = true) {
    clearTimeout(this.timer);
    const token = ++this.token;
    const text = this.input.value;
    const { view, ctl } = this.doc;
    const keep = jump ? -1 : this.index;
    this.list = [];
    this.index = -1;
    ctl.hits = { byPage: new Map(), current: null };
    this.output.textContent = "";
    if (!text.trim()) { view.repaint(); return; }
    this.output.textContent = "Searching…";
    const from = view.current;
    const order = view.pages.map((p) => p.id);
    // In chunks, so the pages stay responsive and a new search can take over.
    for (let i = 0; i < order.length; i += 15) {
      const found = await this.doc.query("search", text, order.slice(i, i + 15)).catch(() => []);
      if (token !== this.token) return;
      for (const [page, rects] of found) {
        ctl.hits.byPage.set(page, rects);
        rects.forEach((_, k) => this.list.push({ page, i: k }));
      }
      if (this.index < 0 && jump) {
        const at = this.list.findIndex((x) => (view.byId.get(x.page)?.index ?? 0) >= from);
        if (at >= 0) this.pick(at);
      }
      view.repaint();
    }
    if (this.index < 0 && this.list.length && jump) this.pick(0);
    else if (!jump && this.list.length) { this.index = Math.min(Math.max(keep, 0), this.list.length - 1); ctl.hits.current = this.list[this.index]; }
    this.count();
    view.repaint();
  }

  count() {
    this.output.textContent = this.list.length ? `${this.index + 1} of ${this.list.length}` : "Not found";
  }

  pick(i) {
    this.index = i;
    const hit = this.list[i];
    const { view, ctl } = this.doc;
    ctl.hits.current = hit;
    const page = view.byId.get(hit.page);
    if (page) view.reveal(page, ctl.hits.byPage.get(hit.page)[hit.i]);
    this.count();
    view.repaint();
  }

  step(d) {
    if (this.el.hidden) return this.show();
    if (this.list.length) this.pick((this.index + d + this.list.length) % this.list.length);
    else if (this.input.value) this.start();
    return null;
  }
}

// ---- commands -------------------------------------------------------------------

const D = (fn) => run(async () => { if (active) { const doc = active; await doc.ctl.commit(); return fn(doc); } return null; });

async function startPlacing(data, name, kind) {
  const image = await engine.call("prepare_image", name, data);
  if (kind === "signature") image.width = 160;
  else image.width = Math.max(24, Math.min(image.width, active.view.pages[active.view.current].w / 2));
  tools.set("select");
  tools.placing = { ...image, kind, url: URL.createObjectURL(new Blob([image.data])) };
  tools.set("place");
}

const placeHint = () => toast("Click to place it, or drag to size it. Esc cancels.");

async function placeImageAt(doc, data, name, hit) {
  await startPlacing(data, name, "image");
  if (!hit) return placeHint();
  const { kind, data: image } = tools.placing;
  const rect = doc.ctl.placeRect(hit.page, hit.p, hit.p);
  tools.set("select");
  const s = await doc.exec("annotate", hit.page.id, { kind, rect, image });
  if (s) doc.ctl.select(hit.page.id, s.created);
  return null;
}

const cmd = {
  open: run(async () => openFiles(await files.pickFiles(files.OPENABLE))),
  merge: run(merge),
  save: run(async () => active && save(active)),
  saveAs: run(async () => active && save(active, true)),
  saveFlat: D(async (d) => {
    files.download(`${d.stem}_flattened.pdf`, await engine.call("save", d.id, true, true));
    toast("Downloaded a copy with form fields, signatures and placed images fixed into the pages.");
  }),
  close: D(closeDoc),
  print: D(print),
  word: D(async (d) => {
    const c = await dialogs.exportWord(d.ctx);
    const r = c && await convert(d, "Export to Word", ["word"], "to_word", c.pages, c.annotations);
    if (r?.scans) toast(`${plural(r.scans, "page")} had no text and came out as pictures. Run Recognize text (OCR) first to get editable text.`, { ms: 9000 });
  }),
  excel: D(async (d) => {
    const c = await dialogs.exportExcel(d.ctx);
    const r = c && await convert(d, "Export tables to Excel", ["excel"], "to_excel", c.pages, c.unruled, c.oneSheet, c.numbers);
    if (r) toast(`Exported ${plural(r.count, "table")}.`);
  }),
  images: D(async (d) => {
    const c = await dialogs.exportImages(d.ctx);
    if (c) await convert(d, "Export pages as images", [], "to_images", c.pages, c.format, c.dpi);
  }),
  embedded: D(async (d) => {
    const c = await dialogs.exportEmbedded(d.ctx);
    const r = c && await convert(d, "Export embedded images", [], "to_embedded_images", c.pages, c.png, c.once, c.minSize);
    if (r) toast(`Exported ${plural(r.count, "picture")}.`);
  }),
  undo: D((d) => d.state.undo && d.exec("undo")),
  redo: D((d) => d.state.redo && d.exec("redo")),
  find: D((d) => d.search.show(d.ctl.selectedText().split("\n")[0])),
  findNext: D((d) => d.search.step(1)),
  findPrev: D((d) => d.search.step(-1)),
  copy: D(async (d) => { const t = d.ctl.selectedText(); if (t) await navigator.clipboard.writeText(t); }),
  remove: D((d) => d.ctl.deleteSelected()),
  zoomIn: D((d) => d.view.setZoom(d.view.zoom * 1.25)),
  zoomOut: D((d) => d.view.setZoom(d.view.zoom * 0.8)),
  actual: D((d) => d.view.setZoom(1)),
  fitWidth: D((d) => d.view.setFit("width")),
  fitPage: D((d) => d.view.setFit("page")),
  sidebar: D((d) => {
    const hide = !d.sidebar.hidden;
    settings.set("sidebar", !hide);
    for (const x of docs) x.sidebar.hidden = hide;
    d.view.pump();
    refresh();
  }),
  rotateLeft: D((d) => d.exec("rotate_pages", d.target, -90)),
  rotateRight: D((d) => d.exec("rotate_pages", d.target, 90)),
  insertBlank: D((d) => d.exec("insert_blank", d.view.byId.get(d.target.at(-1)).index + 1)),
  insertFile: D(async (d) => {
    const list = await files.pickFiles(files.OPENABLE);
    if (!list.length) return;
    const at = await dialogs.insertAt(d.ctx);
    if (at !== null) await insertFiles(d, list, at);
  }),
  deletePages: D(async (d) => {
    if (d.target.length === d.view.pages.length) return toast("A document needs at least one page.", { error: true });
    return d.exec("delete_pages", d.target);
  }),
  extract: D(async (d) => {
    const nums = d.target.map((id) => d.view.byId.get(id).index + 1);
    files.download(`${d.stem}_p${nums.length > 1 ? `${nums[0]}-${nums.at(-1)}` : nums[0]}.pdf`, await d.query("extract", d.target));
    toast(`Extracted ${plural(nums.length, "page")}.`);
  }),
  split: D(async (d) => { const r = await dialogs.splitDocument(d.ctx); if (r) { files.download(r.name, r.data); toast(`Split into ${plural(r.count, "file")}.`); } }),
  bookmark: D((d) => { d.sidebar.hidden = false; d.showPane("bookmarks"); return d.bookmarks.load().then(() => d.bookmarks.add()); }),
  labels: D(async (d) => { const r = await dialogs.pageLabels(d.ctx, await d.query("get_labels")); if (r) await d.exec("set_labels", r); }),
  ocr: D((d) => recognizePages(d.ctx)),
  sign: D(async (d) => {
    const png = await dialogs.signature((data) => engine.call("prepare_signature", data));
    if (png && d === active) { await startPlacing(png, "signature.png", "signature"); placeHint(); }
  }),
  image: D(async (d) => { const [f] = await files.pickFiles(files.IMAGES, false); if (f) await placeImageAt(d, f.data, f.name); }),
  watermark: D(async (d) => { const c = await dialogs.watermark(d.ctx); if (c) await d.exec("add_watermark", c.pages, c.spec); }),
  header: D(async (d) => { const c = await dialogs.headerFooter(d.ctx, false); if (c) await d.exec("add_header_footer", c.pages, c.spec); }),
  bates: D(async (d) => { const c = await dialogs.headerFooter(d.ctx, true); if (c) await d.exec("add_header_footer", c.pages, c.spec); }),
  removeStamps: D(async (d) => { const c = await dialogs.removeStamps(d.ctx); if (c) await d.exec("remove_stamps", c.pages, c.kinds); }),
  markText: D(async (d) => {
    const text = await ask("Mark text for redaction", "Mark every occurrence of", d.ctl.selectedText().split("\n")[0], { ok: "Mark", required: "Enter the text to mark." });
    if (text === null) return;
    const s = await d.exec("mark_text", text);
    if (s) toast(s.count ? `Marked ${plural(s.count, "place")}. Check the marks, then use Tools > Apply redactions.` : `“${text}” was not found.`);
  }),
  applyRedactions: D(async (d) => {
    const [marks, pages] = await d.query("count_redactions");
    if (!marks) return toast("There are no redaction marks. Mark text or areas with the Redact tool first.");
    if (await confirmBox("Apply redactions?", `Everything under ${plural(marks, "mark")} on ${plural(pages, "page")} will be removed and blacked out. `
      + "You can undo this until you close the document; it can't be recovered from the saved file.", "Apply", true)) await d.exec("apply_redactions");
    return null;
  }),
  flatten: () => settings.set("flatten", !settings.get("flatten", false)),
  shortcuts: () => dialog({ title: "Keyboard shortcuts", cancel: null, ok: "Close", body: h("div", { class: "shortcuts" },
    ...MENUS.flatMap(([, items]) => items()).flatMap((i) => i.items ?? [i]).filter((i) => i.key).flatMap((i) => [h("span", {}, i.label), h("kbd", {}, i.key)]),
    ...[["Pan", "Middle-button drag"], ["Zoom", key("Mod+wheel")], ["Paste a picture onto the page", key("Mod+V")], ["Apply edited text", key("Mod+Enter")], ["Back to Select", "Esc"]]
      .flatMap(([a, b]) => [h("span", {}, a), h("kbd", {}, b)])) }),
  about: () => dialog({ title: "Void PDF", cancel: null, ok: "Close", body: [
    h("p", {}, "Runs entirely in your browser: documents are never uploaded. After the first visit it also works offline, and you can install it from the browser's menu."),
    h("p", {}, h("a", { href: "licenses.html", target: "_blank" }, "Open-source components and source code"))] }),
};

const key = (k) => (MAC ? k.replace("Mod", "⌘").replace("Shift", "⇧").replaceAll("+", "") : k.replace("Mod", "Ctrl"));
const item = (label, fn, k, extra) => ({ label, run: fn, key: k && key(k), disabled: !active && ![cmd.open, cmd.merge, cmd.shortcuts, cmd.about].includes(fn), ...extra });

function pageItems() {
  return [
    item("Rotate left", cmd.rotateLeft, "Mod+Shift+-"), item("Rotate right", cmd.rotateRight, "Mod+Shift++"), "-",
    item("Insert blank page", cmd.insertBlank), item("Insert pages from file…", cmd.insertFile), "-",
    item("Delete pages", cmd.deletePages, "Del"), item("Extract pages", cmd.extract),
  ];
}

const MENUS = [
  ["File", () => [
    item("Open…", cmd.open, "Mod+O"), item("Merge PDFs…", cmd.merge), "-",
    item("Save", cmd.save, "Mod+S"), item("Save as…", cmd.saveAs, "Mod+Shift+S"), item("Save flattened copy", cmd.saveFlat), "-",
    { label: "Export", disabled: !active, items: [item("To Word…", cmd.word), item("Tables to Excel…", cmd.excel), item("Pages as images…", cmd.images), item("Embedded images…", cmd.embedded)] },
    item("Print…", cmd.print, "Mod+P"), "-",
    { label: "Flatten signatures and images on save", checked: settings.get("flatten", false), run: cmd.flatten }, "-",
    item("Close", cmd.close),
  ]],
  ["Edit", () => [
    item(active?.state.undo ? `Undo ${active.state.undo}` : "Undo", cmd.undo, "Mod+Z", { disabled: !active?.state.undo }),
    item(active?.state.redo ? `Redo ${active.state.redo}` : "Redo", cmd.redo, "Mod+Y", { disabled: !active?.state.redo }), "-",
    item("Delete", cmd.remove, "Del", { disabled: !active?.ctl.selected && !active?.ctl.picture }),
    item("Copy text", cmd.copy, "Mod+C", { disabled: !active?.ctl.textSel }), "-",
    item("Find…", cmd.find, "Mod+F"), item("Find next", cmd.findNext, "F3"), item("Find previous", cmd.findPrev, "Shift+F3"),
  ]],
  ["View", () => [
    item("Zoom in", cmd.zoomIn, "Mod+="), item("Zoom out", cmd.zoomOut, "Mod+-"), item("Actual size", cmd.actual, "Mod+0"), "-",
    item("Fit page", cmd.fitPage, "Shift+1", { checked: active?.view.fit === "page" }), item("Fit width", cmd.fitWidth, "Shift+2", { checked: active?.view.fit === "width" }), "-",
    item("Sidebar", cmd.sidebar, "F4", { checked: Boolean(active && !active.sidebar.hidden) }),
  ]],
  ["Pages", () => [...pageItems(), item("Split document…", cmd.split), "-", item("Add bookmark", cmd.bookmark, "Mod+B"), item("Page labels…", cmd.labels), "-", item("Recognize text (OCR)…", cmd.ocr)]],
  ["Comment", () => [...TOOLS.filter(([t]) => !["edit", "redact"].includes(t)).map(toolItem), "-", item("Sign…", cmd.sign), item("Insert image…", cmd.image)]],
  ["Tools", () => [
    toolItem(TOOLS[1]), "-", item("Add watermark…", cmd.watermark), item("Add header and footer…", cmd.header), item("Add Bates numbering…", cmd.bates),
    item("Remove headers, footers and watermarks…", cmd.removeStamps), "-", toolItem(TOOLS.at(-1)), item("Mark text for redaction…", cmd.markText), item("Apply redactions…", cmd.applyRedactions),
  ]],
  ["Help", () => [item("Keyboard shortcuts", cmd.shortcuts), item("About Void PDF", cmd.about)]],
];

function toolItem([tool, label, k]) {
  return { label, key: k, checked: tools.tool === tool, disabled: !active, run: () => pickTool(tool) };
}

/** Choosing a markup tool with text selected marks that text straight away. */
const pickTool = run(async (tool) => {
  if (["highlight", "underline", "strikeout", "redact"].includes(tool) && active?.ctl.textSel) { await active.ctl.markup(tool); return; }
  tools.set(tool);
});

// ---- right-click menu -----------------------------------------------------------

const pageMenu = run(async (doc, e, hit) => {
  const { page, p } = hit, { ctl } = doc;
  const at = { x: e.clientX, y: e.clientY };
  const items = [];
  const saveImage = (...args) => run(async () => { const r = await doc.query("picture_data", ...args); files.download(r.name, r.data); });
  const copyImage = (...args) => run(async () => {
    const png = doc.query("picture_data", ...args, true).then((r) => new Blob([r.data], { type: "image/png" }));
    await navigator.clipboard.write([new ClipboardItem({ "image/png": png })]);
    toast("Image copied.", { ms: 2500 });
  });
  const a = ctl.annotAt(page, p);
  const text = ctl.textSel?.page === page.id ? ctl.text(page) : null;
  const onText = text?.rects(ctl.textSel.range).some(([x0, y0, x1, y1]) => p[0] >= x0 - 2 && p[0] <= x1 + 2 && p[1] >= y0 - 2 && p[1] <= y1 + 2);
  if (a) {
    tools.set("select");
    ctl.select(page.id, a.nm);
    if (a.textEditable) items.push({ label: "Edit text…", run: () => ctl.editAnnot(page, a) });
    if (a.subtype === "Redact") items.push(item("Apply redactions…", cmd.applyRedactions));
    else if (a.subtype !== "Stamp") {
      items.push({ label: "Colour", items: COLORS.map(([label, c]) => ({ label, swatch: hex(c), run: () => ctl.restyle(c) })) });
      if (WIDTH_TYPES.includes(a.subtype)) items.push({ label: "Line width", items: WIDTHS.map((w) => ({ label: `${w} pt`, run: () => ctl.restyle(null, w) })) });
    }
    if (a.picture) {
      items.push({ label: "Copy image", run: copyImage(page.id, 0, 0, a.nm) }, { label: "Save image as…", run: saveImage(page.id, 0, 0, a.nm) });
      if (a.placedImage) items.push({ label: "Recognize text in image", run: run(() => recognizePicture(doc.ctx, page, a.rect, a.nm)) });
    }
    items.push(item("Delete", cmd.remove, "Del"), "-");
  } else if (onText) {
    const quote = ctl.selectedText().replace(/\s+/g, " ").trim().slice(0, 80);
    const top = text.rects(ctl.textSel.range)[0]?.[1] ?? p[1];
    items.push(item("Copy", cmd.copy, "Mod+C"),
      ...[["highlight", "Highlight"], ["underline", "Underline"], ["strikeout", "Strikethrough"], ["redact", "Mark for redaction"]].map(([k, label]) => ({ label, run: run(() => ctl.markup(k)) })),
      { label: "Bookmark selected text", run: run(() => doc.bookmarks.load().then(() => doc.bookmarks.add({ at: { page: page.id, y: Math.max(0, top - 6) }, title: quote }))) }, "-");
  } else {
    if (page.content?.rev !== page.rev) await ctl.loadContent(page);
    const c = ctl.contentAt(page, p);
    const rect = await doc.query("picture_at", page.id, ...p);
    if (rect) {
      items.push({ label: "Copy image", run: copyImage(page.id, ...p, null) }, { label: "Save image as…", run: saveImage(page.id, ...p) },
        { label: "Recognize text in image", run: run(() => recognizePicture(doc.ctx, page, rect)) });
    }
    if (c?.use) {
      const { name, occurrence } = c.use;
      const choose = () => { tools.set("edit"); ctl.picture = { page: page.id, name, occurrence }; doc.view.repaint(); refresh(); };
      items.push({ label: "Move or resize picture", run: choose },
        { label: "Replace picture…", run: run(async () => { const [f] = await files.pickFiles(files.IMAGES, false); if (f) await doc.exec("replace_picture", page.id, name, occurrence, f.name, f.data); }) },
        { label: "Delete picture", run: () => doc.exec("delete_picture", page.id, name, occurrence) });
    }
    if (c?.block) items.push({ label: "Edit text", run: () => { tools.set("edit"); ctl.editBlock(page, c.block); } });
    if (items.length) items.push("-");
    items.push(
      { label: "Paste image here", run: run(async () => {
        const blob = await clipboardImage();
        if (blob) await placeImageAt(doc, blob, "pasted.png", hit); else toast("There is no picture on the clipboard.");
      }) },
      { label: "Insert image here…", run: run(async () => { const [f] = await files.pickFiles(files.IMAGES, false); if (f) await placeImageAt(doc, f.data, f.name, hit); }) },
      { label: "Add sticky note here…", run: run(() => ctl.addNote(page, p)) },
      { label: "Add bookmark here…", run: run(() => doc.bookmarks.load().then(() => doc.bookmarks.add({ at: { page: page.id, y: Math.max(0, p[1] - 12) } }))) }, "-");
  }
  items.push({ label: "Rotate page left", run: () => doc.exec("rotate_pages", [page.id], -90) }, { label: "Rotate page right", run: () => doc.exec("rotate_pages", [page.id], 90) },
    { label: "Delete page", disabled: doc.view.pages.length < 2, run: () => doc.exec("delete_pages", [page.id]) });
  showMenu(items, at);
});

async function clipboardImage() {
  for (const it of await navigator.clipboard.read()) {
    const type = it.types.find((t) => t.startsWith("image/"));
    if (type) return new Uint8Array(await (await it.getType(type)).arrayBuffer());
  }
  return null;
}

// ---- menubar, toolbar, tabs -----------------------------------------------------

const menuButtons = MENUS.map(([label, items], i) => {
  const b = h("button", { type: "button", role: "menuitem", "aria-haspopup": "menu", "aria-expanded": "false" }, label);
  const show = () => {
    showMenu(items(), b, { onclose: () => b.setAttribute("aria-expanded", "false"), onside: (d) => menuButtons.at((i + d) % menuButtons.length).show() });
    b.setAttribute("aria-expanded", "true");
  };
  b.show = show;
  b.addEventListener("pointerdown", (e) => { b.wasOpen = b.getAttribute("aria-expanded") === "true"; e.preventDefault(); });
  b.addEventListener("click", () => { if (b.wasOpen) closeMenu(); else show(); b.wasOpen = false; });
  b.addEventListener("pointerenter", () => { if (menuButtons.some((x) => x !== b && x.getAttribute("aria-expanded") === "true")) show(); });
  return b;
});
$("menubar").append(...menuButtons);

const bar = {};
const button = (name, ic, title, fn, k, text) => (bar[name] = h("button", { type: "button", title: k ? `${title} (${key(k)})` : title, "aria-label": title, onclick: fn }, icon(ic), text));
const sep = () => h("span", { class: "sep" });
bar.page = h("input", { type: "text", "aria-label": "Page", title: "Go to page" });
bar.count = h("span", { class: "count" });
bar.zoom = h("button", { type: "button", class: "zoom", title: "Zoom", onclick: () => showMenu([
  ...[0.5, 0.75, 1, 1.25, 1.5, 2, 4].map((z) => ({ label: `${z * 100}%`, run: () => active.view.setZoom(z) })), "-", item("Fit page", cmd.fitPage), item("Fit width", cmd.fitWidth)], bar.zoom) });
bar.swatch = h("i", { class: "swatch" });
bar.colorInput = h("input", { type: "color", hidden: true });
bar.color = h("button", { type: "button", title: "Colour", "aria-label": "Colour", onclick: () => showMenu([
  ...COLORS.map(([label, c]) => ({ label, swatch: hex(c), run: () => applyStyle({ color: c }) })), "-",
  { label: "More colours…", run: () => { bar.colorInput.value = hex(tools.style(tools.tool).color ?? [0, 0, 0]); bar.colorInput.click(); } }], bar.color) }, bar.swatch);
bar.colorInput.addEventListener("change", () => applyStyle({ color: unhex(bar.colorInput.value) }));
bar.width = h("select", { title: "Line width", "aria-label": "Line width" }, WIDTHS.map((w) => h("option", { value: w }, `${w} pt`)));
bar.width.addEventListener("change", () => { applyStyle({ width: +bar.width.value }); active?.view.el.focus({ preventScroll: true }); });
bar.page.addEventListener("focus", () => bar.page.select());
bar.page.addEventListener("keydown", run(async (e) => {
  if (e.key !== "Enter" || !active) return;
  const id = await active.query("find_page", bar.page.value);
  if (id === null || id === undefined) toast(`There is no page ${bar.page.value}.`, { error: true });
  else { active.view.goTo(active.view.byId.get(id)); active.view.el.focus({ preventScroll: true }); }
}));
bar.page.addEventListener("blur", () => refresh());
$("toolbar").append(
  button("sidebar", "sidebar", "Sidebar", cmd.sidebar, "F4"), button("open", "open", "Open", cmd.open, "Mod+O"), button("save", "save", "Save", cmd.save, "Mod+S"),
  button("undo", "undo", "Undo", cmd.undo, "Mod+Z"), button("redo", "redo", "Redo", cmd.redo, "Mod+Y"), sep(),
  ...TOOLS.map(([t, label, k]) => button(`tool-${t}`, t, label, () => pickTool(t), k)), bar.color, bar.width, bar.colorInput, sep(),
  button("sign", "sign", "Sign", cmd.sign), button("image", "image", "Insert image", cmd.image), button("ocr", "ocr", "Recognize text (OCR)", cmd.ocr), button("find", "find", "Find", cmd.find, "Mod+F"),
  h("span", { class: "grow" }), bar.page, bar.count, sep(),
  button("zoomout", "zoomout", "Zoom out", cmd.zoomOut, "Mod+-"), bar.zoom, button("zoomin", "zoomin", "Zoom in", cmd.zoomIn, "Mod+="),
  button("fitwidth", "fitwidth", "Fit width", cmd.fitWidth, "Shift+2"), button("fitpage", "fitpage", "Fit page", cmd.fitPage, "Shift+1"));

/** Colour or width: of the selected comment, else of the current tool. */
function applyStyle(change) {
  if (active?.ctl.selected) active.ctl.restyle(change.color, change.width);
  else if (DEFAULTS[tools.tool]) tools.setStyle(tools.tool, change);
  refresh();
}

function refresh() {
  const doc = active, state = doc?.state;
  for (const el of $("toolbar").querySelectorAll("button, input, select")) el.disabled = !doc;
  bar.open.disabled = false;
  bar.undo.disabled = !state?.undo;
  bar.redo.disabled = !state?.redo;
  bar.undo.title = state?.undo ? `Undo ${state.undo}` : "Undo";
  bar.redo.title = state?.redo ? `Redo ${state.redo}` : "Redo";
  bar.sidebar.setAttribute("aria-pressed", String(Boolean(doc && !doc.sidebar.hidden)));
  for (const [t] of TOOLS) bar[`tool-${t}`].setAttribute("aria-pressed", String(tools.tool === t && Boolean(doc)));
  const a = doc?.ctl.selected ? doc.ctl.annot() : null;
  bar.color.disabled = !doc || !(a ? !["Stamp", "Redact"].includes(a.subtype) : DEFAULTS[tools.tool] && tools.tool !== "redact");
  bar.width.disabled = !doc || !(a ? WIDTH_TYPES.includes(a.subtype) : WIDTH_TOOLS.includes(tools.tool));
  if (DEFAULTS[tools.tool]) {
    bar.swatch.style.background = hex(tools.style(tools.tool).color);
    bar.width.value = tools.style(tools.tool).width;
  }
  const page = doc?.view.pages[doc.view.current];
  if (document.activeElement !== bar.page) bar.page.value = page?.label ?? "";
  bar.count.textContent = page ? (page.label === String(page.index + 1) ? `of ${doc.view.pages.length}` : `(${page.index + 1} of ${doc.view.pages.length})`) : "";
  bar.zoom.textContent = doc ? `${Math.round(doc.view.zoom * 100)}%` : "";
  $("tabs").replaceChildren(...docs.map((d) => h("div", { class: `tab${d === doc ? " active" : ""}`, title: d.state.name,
    onauxclick: (e) => { if (e.button === 1) run(closeDoc)(d); } },
  h("button", { type: "button", role: "tab", "aria-selected": String(d === doc), onclick: () => activate(d) }, `${d.state.dirty ? "• " : ""}${d.state.name}`),
  h("button", { type: "button", class: "icon-button", "aria-label": `Close ${d.state.name}`, onclick: () => run(closeDoc)(d) }, icon("close")))));
  document.title = doc ? `${state.dirty ? "• " : ""}${state.name} - Void PDF` : "Void PDF";
}

// ---- keyboard, clipboard, drag and drop -----------------------------------------

const KEYS = {
  "mod+o": cmd.open, "mod+s": cmd.save, "mod+shift+s": cmd.saveAs, "mod+p": cmd.print, "mod+z": cmd.undo, "mod+y": cmd.redo, "mod+shift+z": cmd.redo,
  "mod+f": cmd.find, f3: cmd.findNext, "shift+f3": cmd.findPrev, "mod+g": cmd.findNext, "mod+=": cmd.zoomIn, "mod++": cmd.zoomIn, "mod+-": cmd.zoomOut, "mod+0": cmd.actual,
  "mod+shift+-": cmd.rotateLeft, "mod+shift+_": cmd.rotateLeft, "mod+shift+=": cmd.rotateRight, "mod+shift++": cmd.rotateRight, "mod+b": cmd.bookmark, f4: cmd.sidebar,
  "mod+c": cmd.copy,
};
const PLAIN = {
  delete: cmd.remove, backspace: cmd.remove,
  home: D((d) => d.view.goTo(d.view.pages[0])), end: D((d) => d.view.goTo(d.view.pages.at(-1))),
  "shift+digit1": cmd.fitPage, "shift+digit2": cmd.fitWidth,
  ...Object.fromEntries(TOOLS.map(([t, , k]) => [k.toLowerCase(), () => active && pickTool(t)])),
};

addEventListener("keydown", (e) => {
  if (document.querySelector("dialog[open]") || e.altKey) return;
  const typing = e.target.closest?.("input, textarea, select");
  const mod = MAC ? e.metaKey : e.ctrlKey;
  const name = `${mod ? "mod+" : ""}${e.shiftKey ? "shift+" : ""}${e.key.toLowerCase()}`;
  let fn = KEYS[name];
  if (typing && ["mod+z", "mod+y", "mod+shift+z", "mod+c"].includes(name)) return;
  if (name === "mod+c" && !active?.ctl.textSel) return;
  if (!fn && !typing && !mod) {
    fn = PLAIN[`${e.shiftKey ? "shift+" : ""}${e.code.toLowerCase()}`] ?? PLAIN[name];
    if (e.key === "Escape" && active) fn = () => (active.ctl.selected || active.ctl.textSel || active.ctl.drag || tools.tool !== "select" ? active.ctl.escape() : active.search.close());
    if (e.key === "Delete" && active?.thumbs.el.contains(document.activeElement)) fn = cmd.deletePages;
  }
  if (!fn) return;
  e.preventDefault();
  if (!e.repeat || ["mod+z", "mod+y", "mod+=", "mod+-", "f3", "shift+f3"].includes(name)) fn();
});

addEventListener("paste", run(async (e) => {
  if (!active || e.target.closest?.("input, textarea") || document.querySelector("dialog[open]")) return;
  const file = [...e.clipboardData.files].find((f) => f.type.startsWith("image/"));
  if (!file) return;
  e.preventDefault();
  await placeImageAt(active, new Uint8Array(await file.arrayBuffer()), file.name || "pasted.png");
}));

addEventListener("dragover", (e) => {
  if (!e.dataTransfer.types.includes("Files")) return;
  e.preventDefault();
  document.body.classList.add("dropping");
});
addEventListener("dragleave", (e) => { if (!e.relatedTarget) document.body.classList.remove("dropping"); });
addEventListener("drop", run(async (e) => {
  document.body.classList.remove("dropping");
  if (!e.dataTransfer.types.includes("Files")) return;
  e.preventDefault();
  await openFiles(await files.droppedFiles(e.dataTransfer));
}));
addEventListener("beforeunload", (e) => { if (docs.some((d) => d.state.dirty) || active?.ctl.editor) e.preventDefault(); });

// ---- start ----------------------------------------------------------------------

$("start-open").addEventListener("click", cmd.open);
$("start-merge").addEventListener("click", cmd.merge);
refresh();
engine.ready.then(() => { $("engine-status").hidden = true; }, (e) => {
  $("engine-status").textContent = `The PDF engine could not start: ${e.message}. Check your connection and reload the page.`;
});
// Files opened from the system when installed as an app.
window.launchQueue?.setConsumer(run(async ({ files: handles }) => {
  if (handles?.length) await openFiles(await Promise.all(handles.map(async (x) => files.readFile(await x.getFile(), x))));
}));
// Not on localhost, where a cached copy would hide changes (add ?sw to test it).
if ("serviceWorker" in navigator && (location.hostname !== "localhost" || location.search === "?sw")) {
  navigator.serviceWorker.register("sw.js").catch(console.error);
}
