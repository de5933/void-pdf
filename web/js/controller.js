// Mouse, touch and pen interaction on the pages: tools, selection, text selection, form
// fields and in-place editing. Follows the desktop app's annotation_controller.py.
import { ask, h, hex, showMenu, toast } from "./ui.js";

const HANDLE_PX = 8, DRAG_PX = 4, MIN_PT = 3;
const MARKUP = ["highlight", "underline", "strikeout"];
const CURSORS = ["nwse-resize", "ns-resize", "nesw-resize", "ew-resize", "nwse-resize", "ns-resize", "nesw-resize", "ew-resize"];

const inside = ([x0, y0, x1, y1], [x, y], m = 0) => x >= x0 - m && x <= x1 + m && y >= y0 - m && y <= y1 + m;
const span = ([ax, ay], [bx, by]) => [Math.min(ax, bx), Math.min(ay, by), Math.max(ax, bx), Math.max(ay, by)];
const shift = ([x0, y0, x1, y1], dx, dy) => [x0 + dx, y0 + dy, x1 + dx, y1 + dy];
const area = ([x0, y0, x1, y1]) => Math.max(x1 - x0, 0) * Math.max(y1 - y0, 0);
const esc = (s) => String(s).replace(/[&<>"]/g, (c) => `&#${c.charCodeAt(0)};`);

/** Clockwise from the top left. */
function handles([x0, y0, x1, y1]) {
  const xm = (x0 + x1) / 2, ym = (y0 + y1) / 2;
  return [[x0, y0], [xm, y0], [x1, y0], [x1, ym], [x1, y1], [xm, y1], [x0, y1], [x0, ym]];
}

function resized([x0, y0, x1, y1], k, dx, dy, aspect) {
  if ([0, 6, 7].includes(k)) x0 += dx;
  if ([2, 3, 4].includes(k)) x1 += dx;
  if ([0, 1, 2].includes(k)) y0 += dy;
  if ([4, 5, 6].includes(k)) y1 += dy;
  [x0, y0, x1, y1] = span([x0, y0], [x1, y1]);
  x1 = Math.max(x1, x0 + MIN_PT);
  y1 = Math.max(y1, y0 + MIN_PT);
  if (aspect) {
    if (k === 1 || k === 5) x1 = x0 + (y1 - y0) * aspect;
    else if (k === 0 || k === 2) y0 = y1 - (x1 - x0) / aspect;
    else y1 = y0 + (x1 - x0) / aspect;
  }
  return [x0, y0, x1, y1];
}

function segmentDistance([x, y], [ax, ay], [bx, by]) {
  const vx = bx - ax, vy = by - ay, l2 = vx * vx + vy * vy;
  const t = l2 ? Math.max(0, Math.min(1, ((x - ax) * vx + (y - ay) * vy) / l2)) : 0;
  return Math.hypot(x - ax - t * vx, y - ay - t * vy);
}

// ---- text of a page (see core/annotations.py TextLayout) ----------------------------

class PageText {
  constructor(info) {
    this.chars = info.chars;
    const n = info.chars.length;
    this.boxes = n && info.boxes ? new Float32Array(info.boxes.slice().buffer) : new Float32Array();
    this.lines = n && info.lines ? new Int32Array(info.lines.slice().buffer) : new Int32Array();
    this.m = info.derotate;
  }

  raw([x, y]) {
    const [a, b, c, d, e, f] = this.m;
    return [a * x + c * y + e, b * x + d * y + f];
  }

  /** The character at a point, or with `nearest` the closest one; -1 if none. */
  at(p, nearest = false) {
    if (!this.chars.length) return -1;
    const [x, y] = this.raw(p);
    let best = -1, bestD = Infinity;
    for (let i = 0, k = 4; i < this.chars.length; i++, k += 8) {
      const b = this.boxes;
      const dx = Math.max(b[k] - x, 0, x - b[k + 2]), dy = Math.max(b[k + 1] - y, 0, y - b[k + 3]);
      if (!dx && !dy) return i;
      if (nearest && dy * 4 + dx < bestD) { best = i; bestD = dy * 4 + dx; }
    }
    return best;
  }

  range(p0, p1) {
    const a = this.at(p0, true), b = this.at(p1, true);
    return a < 0 || b < 0 ? null : [Math.min(a, b), Math.max(a, b)];
  }

  word(i) {
    const same = (j) => j >= 0 && j < this.chars.length && this.lines[j] === this.lines[i] && /[\p{L}\p{N}_'’-]/u.test(this.chars[j]);
    if (!same(i)) return [i, i];
    let a = i, b = i;
    while (same(a - 1)) a--;
    while (same(b + 1)) b++;
    return [a, b];
  }

  /** One rect per line. */
  rects([i0, i1]) {
    const out = [];
    let line = null;
    for (let i = i0; i <= i1; i++) {
      if (this.lines[i] !== line && !this.chars[i].trim()) continue;
      const r = this.boxes.subarray(i * 8, i * 8 + 4);
      if (this.lines[i] !== line) { out.push([...r]); line = this.lines[i]; } else {
        const o = out.at(-1);
        out[out.length - 1] = [Math.min(o[0], r[0]), Math.min(o[1], r[1]), Math.max(o[2], r[2]), Math.max(o[3], r[3])];
      }
    }
    return out;
  }

  text([i0, i1]) {
    let out = "";
    for (let i = i0; i <= i1; i++) out += (i > i0 && this.lines[i] !== this.lines[i - 1] ? "\n" : "") + this.chars[i];
    return out;
  }
}

export class Controller {
  /**
   * hooks: {tools, exec(method, ...args) -> state|null, query(method, ...args), menu(event, hit), changed()}
   */
  constructor(view, hooks) {
    Object.assign(this, { view, ...hooks });
    this.selected = null; // {page id, nm}: a comment
    this.picture = null; // {page id, name, occurrence}: a picture of the page (Edit Content)
    this.textSel = null; // {page id, range}
    this.hits = null; // search results: {byPage: Map id -> rects, current: {page, i}}
    this.drag = null;
    this.hover = null;
    this.editor = null;
    const el = view.inner;
    el.addEventListener("pointerdown", (e) => this.down(e));
    el.addEventListener("pointermove", (e) => this.move(e));
    el.addEventListener("pointerup", (e) => this.up(e));
    el.addEventListener("pointercancel", () => { this.drag = null; this.view.repaint(); });
    el.addEventListener("pointerleave", () => this.setHover(null));
    el.addEventListener("dblclick", (e) => this.double(e));
    view.el.addEventListener("contextmenu", (e) => {
      if (e.target.closest(".inline-editor")) return;
      e.preventDefault();
      const hit = view.hit(e);
      if (hit) this.menu(e, hit);
    });
  }

  // ---- what is on a page ----------------------------------------------------------

  async loadInfo(page) {
    const info = await this.query("page_info", page.id);
    info.text = new PageText(info);
    if (this.tools.tool === "edit") await this.loadContent(page);
    return info;
  }

  async loadContent(page) {
    page.content = await this.query("content_info", page.id);
  }

  /** The tool changed. */
  async toolChanged() {
    const { tool } = this.tools;
    this.commit();
    this.view.el.dataset.tool = tool;
    if (tool !== "select") this.selected = null;
    if (tool !== "edit") this.picture = null;
    this.hover = null;
    if (tool === "edit") {
      for (const p of this.view.visible(200)) if (p.content?.rev !== p.rev) await this.loadContent(p).catch(() => {});
    }
    this.view.repaint();
    this.changed();
  }

  /** After an edit: forget selections whose page or object has gone. */
  documentChanged() {
    const gone = (s) => s && !this.view.byId.has(s.page);
    if (gone(this.selected)) this.selected = null;
    if (gone(this.picture)) this.picture = null;
    if (gone(this.textSel) || (this.textSel && this.view.byId.get(this.textSel.page).info?.rev !== this.view.byId.get(this.textSel.page).rev)) this.textSel = null;
    this.hover = null;
  }

  text(page) { return page.info?.text ?? null; }
  annot(sel = this.selected) {
    return sel ? this.view.byId.get(sel.page)?.info?.annots.find((a) => a.nm === sel.nm) ?? null : null;
  }
  pictureUse(sel = this.picture) {
    return sel ? this.view.byId.get(sel.page)?.content?.images.find((u) => u.name === sel.name && u.occurrence === sel.occurrence) ?? null : null;
  }

  annotAt(page, p) {
    const tol = 4 / this.view.scale;
    return page.info?.annots.findLast((a) => ((a.subtype === "Line" || a.subtype === "Ink") && a.paths.length
      ? a.paths.some((path) => path.some((q, i) => i && segmentDistance(p, path[i - 1], q) <= tol + 2))
      : inside(a.rect, p, tol))) ?? null;
  }

  fieldAt(page, p) { return page.info?.fields.findLast((f) => f.fillable && inside(f.rect, p)) ?? null; }

  /** Edit Content: the picture or paragraph under a point. */
  contentAt(page, p) {
    const c = page.content?.rev === page.rev ? page.content : null;
    if (!c) return null;
    const block = c.blocks.find((b) => inside(b.rect, p, 1));
    const use = c.images.findLast((u) => inside(u.rect, p));
    // Text drawn over a background picture wins.
    if (use && !(block && area(block.rect) < area(use.rect) * 0.5)) return { use };
    return block ? { block } : null;
  }

  handleAt(page, p, rect) {
    if (!rect) return -1;
    const r = HANDLE_PX / this.view.scale;
    return handles(rect).findIndex((q) => Math.abs(p[0] - q[0]) <= r && Math.abs(p[1] - q[1]) <= r);
  }

  /** The rect whose resize handles are showing on this page. */
  handleRect(page) {
    if (this.selected?.page === page.id) { const a = this.annot(); return a?.resizable ? a.rect : null; }
    if (this.picture?.page === page.id) return this.pictureUse()?.rect ?? null;
    return null;
  }

  // ---- pointer --------------------------------------------------------------------

  down(e) {
    if (e.target.closest(".inline-editor")) return;
    if (e.button === 1) { // middle button pans
      e.preventDefault();
      this.drag = { mode: "pan", x: e.clientX, y: e.clientY, left: this.view.el.scrollLeft, top: this.view.el.scrollTop };
      this.view.inner.setPointerCapture(e.pointerId);
      return;
    }
    if (e.button !== 0 || !e.isPrimary) return;
    const hit = this.view.hit(e);
    if (this.editor) this.commit();
    this.view.el.focus({ preventScroll: true });
    if (!hit) { this.clear(); return; }
    const { page, p } = hit;
    const { tool } = this.tools;
    const touch = e.pointerType === "touch";
    const start = (drag) => {
      this.drag = { page, start: p, cur: p, ...drag };
      this.view.inner.setPointerCapture(e.pointerId);
      if (!touch) e.preventDefault();
    };
    if (tool === "select" || tool === "edit") {
      const rect = this.handleRect(page);
      const handle = this.handleAt(page, p, rect);
      if (handle >= 0) {
        const keep = this.picture || this.annot().keepAspect;
        return start({ mode: "resize", handle, orig: rect, rect, aspect: keep ? (rect[2] - rect[0]) / (rect[3] - rect[1]) : 0 });
      }
    }
    if (tool === "select") {
      const a = this.annotAt(page, p);
      this.textSel = null;
      this.selected = a ? { page: page.id, nm: a.nm } : null;
      this.changed();
      if (a) start({ mode: "move" });
      else {
        const f = this.fieldAt(page, p);
        if (f) { e.preventDefault(); this.view.repaint(); return this.fillField(page, f, e); }
        if (!touch && this.text(page)?.chars.length) start({ mode: "text" });
      }
    } else if (tool === "edit") {
      const item = this.contentAt(page, p);
      this.picture = item?.use ? { page: page.id, name: item.use.name, occurrence: item.use.occurrence } : null;
      this.changed();
      if (item?.use) start({ mode: "move" });
      else if (item?.block) { e.preventDefault(); this.editBlock(page, item.block); }
    } else if (MARKUP.includes(tool) || (tool === "redact" && this.text(page)?.at(p) >= 0)) {
      this.textSel = null;
      start({ mode: "text" });
    } else if (tool === "ink") start({ mode: "ink", points: [p] });
    else if (tool === "place") start({ mode: "place" });
    else start({ mode: "shape" });
    this.view.repaint();
  }

  move(e) {
    const d = this.drag;
    if (!d) {
      const hit = e.pointerType === "touch" ? null : this.view.hit(e);
      return this.setHover(hit);
    }
    if (d.mode === "pan") {
      this.view.el.scrollLeft = d.left - (e.clientX - d.x);
      this.view.el.scrollTop = d.top - (e.clientY - d.y);
      return;
    }
    const p = this.view.point(d.page, e);
    d.cur = p;
    d.moved ||= Math.hypot(p[0] - d.start[0], p[1] - d.start[1]) * this.view.scale >= DRAG_PX;
    if (d.mode === "text") {
      const range = d.moved ? this.text(d.page)?.range(d.start, p) : null;
      this.textSel = range ? { page: d.page.id, range } : null;
    } else if (d.mode === "ink") {
      for (const c of e.getCoalescedEvents?.() ?? [e]) {
        const q = this.view.point(d.page, c), last = d.points.at(-1);
        if (Math.hypot(q[0] - last[0], q[1] - last[1]) * this.view.scale >= 1.5) d.points.push(q);
      }
    } else if (d.mode === "resize") d.rect = resized(d.orig, d.handle, p[0] - d.start[0], p[1] - d.start[1], d.aspect);
    this.view.repaint(d.page);
  }

  async up(e) {
    const d = this.drag;
    if (!d) return;
    this.move(e);
    this.drag = null;
    if (d.mode === "pan") return;
    const { page, start, cur } = d;
    const { tool } = this.tools;
    const style = this.tools.style(tool);
    const big = Math.abs(cur[0] - start[0]) >= MIN_PT || Math.abs(cur[1] - start[1]) >= MIN_PT;
    if (d.mode === "text") {
      if (tool !== "select" && this.textSel) await this.markup(tool);
      this.changed();
    } else if (d.mode === "ink") {
      if (d.points.length > 1) await this.annotate(page, { kind: "ink", style, paths: [d.points] });
    } else if (d.mode === "place") {
      const image = this.tools.placing;
      const s = await this.annotate(page, { kind: image.kind, rect: this.placeRect(page, start, cur), image: image.data });
      if (s) { this.tools.set("select"); this.select(page.id, s.created); }
    } else if (d.mode === "move" && d.moved) {
      const dx = cur[0] - start[0], dy = cur[1] - start[1];
      if (this.picture) await this.transformPicture(shift(this.pictureUse().rect, dx, dy));
      else await this.exec("move_annot", page.id, this.selected.nm, dx, dy);
    } else if (d.mode === "resize" && d.moved) {
      if (this.picture) await this.transformPicture(d.rect);
      else await this.exec("resize_annot", page.id, this.selected.nm, d.orig, d.rect);
    } else if (d.mode === "shape") {
      if (tool === "note") await this.addNote(page, start);
      else if (tool === "textbox") {
        const [x, y] = start;
        this.editText(page, big ? span(start, cur) : [x, y, Math.min(x + 220, page.w), Math.min(y + 40, page.h)]);
      } else if (big && tool === "redact") await this.exec("mark_redactions", page.id, [span(start, cur)]);
      else if (big && (tool === "line" || tool === "arrow")) await this.annotate(page, { kind: tool, style, paths: [[start, cur]] });
      else if (big) await this.annotate(page, { kind: tool, style, rect: span(start, cur) });
    }
    this.view.repaint();
  }

  double(e) {
    const hit = this.view.hit(e);
    if (!hit || this.tools.tool !== "select" || e.target.closest(".inline-editor")) return;
    const { page, p } = hit;
    const a = this.annotAt(page, p);
    if (a) { if (a.textEditable) this.editAnnot(page, a); return; }
    const text = this.text(page);
    const i = text?.at(p) ?? -1;
    if (i >= 0) {
      this.textSel = { page: page.id, range: text.word(i) };
      this.changed();
      this.view.repaint(page);
    }
  }

  setHover(hit) {
    const { tool } = this.tools;
    const old = this.hover;
    this.hover = hit;
    if (!hit) { if (old) this.view.repaint(old.page); return; }
    const { page, p } = hit;
    let cursor = "crosshair";
    const k = tool === "select" || tool === "edit" ? this.handleAt(page, p, this.handleRect(page)) : -1;
    if (k >= 0) cursor = CURSORS[k];
    else if (tool === "select") {
      const f = this.annotAt(page, p) ? null : this.fieldAt(page, p);
      cursor = f ? (f.kind === "text" ? "text" : "pointer") : this.annotAt(page, p) ? "move" : this.text(page)?.at(p) >= 0 ? "text" : "default";
    } else if (tool === "edit") {
      const item = this.contentAt(page, p);
      hit.item = item;
      cursor = item?.use ? "move" : item?.block ? "text" : "default";
      if (old && old.page !== page) this.view.repaint(old.page);
      this.view.repaint(page);
    } else if (MARKUP.includes(tool) || (tool === "redact" && this.text(page)?.at(p) >= 0)) cursor = "text";
    else if (tool === "place") {
      if (old && old.page !== page) this.view.repaint(old.page);
      this.view.repaint(page);
    }
    page.el.style.cursor = cursor;
  }

  // ---- actions --------------------------------------------------------------------

  annotate(page, spec) { return this.exec("annotate", page.id, spec); }

  select(pageId, nm) {
    this.selected = { page: pageId, nm };
    this.picture = null;
    this.changed();
    this.view.repaint();
  }

  clear() {
    this.selected = this.picture = this.textSel = null;
    this.changed();
    this.view.repaint();
  }

  escape() {
    this.cancelEditor();
    this.drag = null;
    this.clear();
    this.tools.set("select");
  }

  selectedText() {
    const t = this.textSel && this.text(this.view.byId.get(this.textSel.page));
    return t ? t.text(this.textSel.range) : "";
  }

  /** Highlight, underline, strike out or mark for redaction the selected text. */
  async markup(kind) {
    if (!this.textSel) return false;
    const page = this.view.byId.get(this.textSel.page);
    const rects = this.text(page).rects(this.textSel.range);
    this.textSel = null;
    if (!rects.length) return false;
    if (kind === "redact") await this.exec("mark_redactions", page.id, rects);
    else await this.annotate(page, { kind, style: this.tools.style(kind), rects });
    return true;
  }

  async deleteSelected() {
    if (this.picture) {
      const { page, name, occurrence } = this.picture;
      this.picture = null;
      return this.exec("delete_picture", page, name, occurrence);
    }
    if (!this.selected) return null;
    const { page, nm } = this.selected;
    this.selected = null;
    return this.exec("delete_annotation", page, nm);
  }

  restyle(color, width) {
    return this.exec("restyle_annot", this.selected.page, this.selected.nm, color ?? null, width ?? null);
  }

  transformPicture(rect) {
    const { page, name, occurrence } = this.picture;
    return this.exec("transform_picture", page, name, occurrence, rect);
  }

  async addNote(page, [x, y]) {
    const text = await ask("Sticky note", "Note", "", { multiline: true, ok: "Add" });
    if (text !== null) await this.annotate(page, { kind: "note", style: this.tools.style("note"), rect: [x, y, x, y], text });
  }

  /** Click: the picture's own size, centred. Drag: as wide as dragged. */
  placeRect(page, start, cur) {
    const { aspect, width: own } = this.tools.placing;
    const dragged = Math.abs(cur[0] - start[0]);
    if (dragged * this.view.scale < DRAG_PX * 2) {
      const w = Math.min(own, page.w), ht = w / aspect;
      const x = Math.max(0, Math.min(start[0] - w / 2, page.w - w)), y = Math.max(0, Math.min(start[1] - ht / 2, page.h - ht));
      return [x, y, x + w, y + ht];
    }
    const x = Math.min(start[0], cur[0]), ht = dragged / aspect;
    const y = cur[1] >= start[1] ? start[1] : start[1] - ht;
    return [x, y, x + dragged, y + ht];
  }

  // ---- editing in place -----------------------------------------------------------

  /** Put a text input over a page area. `apply(text)` runs when it is committed. */
  openEditor(page, rect, { value = "", multiline = false, password = false, maxLen = 0, font = {}, grow = false, apply, tab, title }) {
    this.commit();
    const s = this.view.scale;
    const input = h(multiline ? "textarea" : "input", {
      class: "inline-editor", spellcheck: false, title,
      style: {
        left: `${rect[0] * s}px`, top: `${rect[1] * s}px`, width: `${Math.max((rect[2] - rect[0]) * s, 48)}px`,
        minHeight: `${(rect[3] - rect[1]) * s}px`, height: grow ? "auto" : `${(rect[3] - rect[1]) * s}px`,
        fontSize: `${(font.size || 12) * s}px`, fontFamily: font.family ?? "Helvetica, Arial, sans-serif", color: font.color ?? "#000",
        fontWeight: font.bold ? "bold" : "normal", fontStyle: font.italic ? "italic" : "normal",
      },
    });
    if (password) input.type = "password";
    if (maxLen) input.maxLength = maxLen;
    input.value = value;
    const fit = () => {
      if (!grow) return;
      input.style.height = "0";
      input.style.height = `${input.scrollHeight + 4}px`;
    };
    const editor = { input, page, commit: async () => {
      if (this.editor !== editor) return;
      this.close(editor);
      if (input.value !== value) await apply(input.value);
    } };
    input.addEventListener("input", fit);
    input.addEventListener("keydown", (e) => {
      e.stopPropagation();
      if (e.key === "Escape") { this.cancelEditor(); this.view.el.focus({ preventScroll: true }); } else if (e.key === "Enter" && (!multiline || e.ctrlKey || e.metaKey)) {
        e.preventDefault();
        editor.commit();
        this.view.el.focus({ preventScroll: true });
      } else if (e.key === "Tab" && tab) {
        e.preventDefault();
        editor.commit().then(() => tab(e.shiftKey ? -1 : 1));
      }
    });
    input.addEventListener("blur", () => { if (document.hasFocus()) editor.commit(); });
    this.editor = editor;
    page.el.append(input);
    fit();
    this.view.reveal(page, rect);
    input.focus({ preventScroll: true });
    if (!multiline) input.select();
    this.view.repaint(page);
  }

  close(editor) {
    this.editor = null;
    editor.input.remove();
    this.view.repaint(editor.page);
  }
  cancelEditor() { if (this.editor) this.close(this.editor); }
  /** Keep what is being typed. Await this before saving. */
  commit() { return this.editor?.commit() ?? Promise.resolve(); }

  editText(page, rect) {
    const style = this.tools.style("textbox");
    this.openEditor(page, rect, {
      multiline: true, grow: true, font: { size: style.fontsize, color: hex(style.color) }, title: "Ctrl+Enter or click elsewhere to finish, Esc to cancel",
      apply: (text) => text.trim() && this.annotate(page, { kind: "textbox", style, rect, text }),
    });
  }

  async editAnnot(page, a) {
    this.select(page.id, a.nm);
    const text = await ask(a.subtype === "FreeText" ? "Text box" : "Sticky note", "Text", a.contents, { multiline: true });
    if (text !== null && text !== a.contents) await this.exec("set_annot_text", page.id, a.nm, text);
  }

  editBlock(page, b) {
    let [x0, y0, x1, y1] = b.rect;
    if (b.sideways) { const w = x1 - x0, ht = y1 - y0; x1 = x0 + Math.max(w, ht); y1 = y0 + Math.min(w, ht); }
    const family = b.mono ? "'Courier New', monospace" : b.serif ? "'Times New Roman', serif" : "Arial, sans-serif";
    this.openEditor(page, [x0 - 2, y0 - 1, x1 + 6, y1 + 1], {
      value: b.text, multiline: true, grow: true, font: { size: b.size, family, color: hex(b.color), bold: b.bold, italic: b.italic },
      title: "Ctrl+Enter or click elsewhere to apply, Esc to cancel",
      apply: async (text) => {
        const s = await this.exec("replace_text", page.id, b.number, b.text, text);
        if (s?.substitute) toast(`Text set in ${s.substitute}: the original font lacks some of the characters.`);
      },
    });
  }

  // ---- form fields ----------------------------------------------------------------

  fillField(page, f, e) {
    const set = (value) => this.exec("set_field", page.id, f.ordinal, value);
    if (f.kind === "checkbox") return set(!f.checked);
    if (f.kind === "radio") return f.checked || set(true);
    if (f.kind === "text") {
      const height = f.rect[3] - f.rect[1];
      return this.openEditor(page, f.rect, {
        value: f.value, multiline: f.multiline, password: f.password, maxLen: f.maxLen,
        font: { size: f.fontsize || Math.min(12, height * 0.7) }, apply: set, tab: (step) => this.nextField(page, f, step),
      });
    }
    showMenu([
      ...f.options.map(([value, label]) => ({ label: label || "(blank)", checked: value === f.value, run: () => set(value) })),
      "-",
      f.editable && { label: "Type a value…", run: async () => {
        const v = await ask("Form field", f.name || "Value", f.value);
        if (v !== null) set(v);
      } },
      f.value && { label: "Clear", run: () => set("") },
    ], { x: e.clientX, y: e.clientY });
  }

  async nextField(page, f, step) {
    const texts = (p) => p.info.fields.filter((x) => x.kind === "text" && x.fillable);
    let list = page.info?.rev === page.rev ? texts(page) : null;
    if (!list) { page.info = await this.loadInfo(page); list = texts(page); }
    let next = list[list.findIndex((x) => x.ordinal === f.ordinal) + step];
    for (let i = page.index + step; !next && i >= 0 && i < this.view.pages.length; i += step) {
      page = this.view.pages[i];
      if (page.info?.rev !== page.rev) page.info = await this.loadInfo(page);
      next = texts(page).at(step > 0 ? 0 : -1);
    }
    if (next) this.fillField(page, next);
  }

  // ---- overlay --------------------------------------------------------------------

  paint(page, svg) {
    const px = 1 / this.view.scale;
    const out = [];
    const box = ([x0, y0, x1, y1], attrs, m = 0) => out.push(
      `<rect x="${x0 - m}" y="${y0 - m}" width="${Math.max(0, x1 - x0 + 2 * m)}" height="${Math.max(0, y1 - y0 + 2 * m)}" ${attrs}/>`);
    const { tool } = this.tools;
    const fresh = page.info?.rev === page.rev;
    if (fresh) for (const f of page.info.fields) if (f.fillable) box(f.rect, 'class="field"');
    const hits = this.hits?.byPage.get(page.id);
    hits?.forEach((r, i) => box(r, `class="hit${this.hits.current?.page === page.id && this.hits.current.i === i ? " current" : ""}"`, 1));
    if (this.textSel?.page === page.id && this.text(page)) {
      const markup = MARKUP.includes(tool) || tool === "redact";
      const fill = markup ? `fill="${hex(this.tools.style(tool).color)}" fill-opacity=".35"` : 'class="textsel"';
      for (const r of this.text(page).rects(this.textSel.range)) box(r, fill);
    }

    const d = this.drag?.page === page ? this.drag : null;
    if (tool === "edit" && this.hover?.page === page && this.hover.item && !d && !this.editor) {
      box((this.hover.item.use ?? this.hover.item.block).rect, 'class="outline faint"', 1);
    }
    const target = this.selected?.page === page.id ? this.annot() : this.picture?.page === page.id ? this.pictureUse() : null;
    if (target) {
      let { rect } = target;
      if (d?.mode === "move" && d.moved) rect = shift(rect, d.cur[0] - d.start[0], d.cur[1] - d.start[1]);
      else if (d?.mode === "resize") rect = d.rect;
      box(rect, `class="outline${rect !== target.rect ? " moving" : ""}"`, 2 * px);
      if (target.resizable ?? true) {
        const r = HANDLE_PX / 2 * px;
        for (const [x, y] of handles(rect)) box([x - r, y - r, x + r, y + r], 'class="handle"');
      }
    }

    if (d && ["ink", "shape"].includes(d.mode)) {
      const st = this.tools.style(tool);
      const pen = `fill="none" stroke="${hex(st.color)}" stroke-width="${st.width}" stroke-linecap="round" stroke-linejoin="round"`;
      const [s, c] = [d.start, d.cur];
      if (d.mode === "ink") out.push(`<polyline points="${d.points.map((q) => q.join()).join(" ")}" ${pen}/>`);
      else if (tool === "line" || tool === "arrow") {
        out.push(`<path d="M${s}L${c}" ${pen}/>`);
        if (tool === "arrow" && d.moved) {
          const a = Math.atan2(c[1] - s[1], c[0] - s[0]), l = Math.max(8, st.width * 4);
          const tip = (t) => [c[0] + l * Math.cos(a + t), c[1] + l * Math.sin(a + t)];
          out.push(`<path d="M${tip(2.618)}L${c}L${tip(-2.618)}" ${pen}/>`);
        }
      } else if (tool === "ellipse") {
        const [x0, y0, x1, y1] = span(s, c);
        out.push(`<ellipse cx="${(x0 + x1) / 2}" cy="${(y0 + y1) / 2}" rx="${(x1 - x0) / 2}" ry="${(y1 - y0) / 2}" ${pen}/>`);
      } else if (tool === "textbox") box(span(s, c), 'class="outline"');
      else if (tool !== "note") box(span(s, c), pen);
    }
    if (tool === "place" && this.tools.placing) {
      const at = d ? [d.start, d.cur] : this.hover?.page === page ? [this.hover.p, this.hover.p] : null;
      if (at) {
        const [x0, y0, x1, y1] = this.placeRect(page, ...at);
        out.push(`<image href="${esc(this.tools.placing.url)}" x="${x0}" y="${y0}" width="${x1 - x0}" height="${y1 - y0}" opacity=".6" preserveAspectRatio="none"/>`);
      }
    }
    svg.innerHTML = out.join("");
  }
}
