// The sidebar: page thumbnails and bookmarks.
import { h, icon, showMenu } from "./ui.js";
import { draw } from "./view.js";
import { droppedFiles } from "./files.js";

const THUMB = 132; // CSS pixels, longest side

export class Thumbnails {
  /** hooks: {view, exec, menu() -> items, insert(files, at)} */
  constructor(hooks) {
    Object.assign(this, hooks);
    this.selected = new Set();
    this.anchor = null;
    this.items = new Map(); // page id -> {el, canvas, key}
    this.el = h("div", { class: "thumbs", role: "listbox", "aria-label": "Pages", "aria-multiselectable": "true", tabIndex: 0 });
    this.el.addEventListener("scroll", () => this.view.pump(), { passive: true });
    this.el.addEventListener("click", (e) => this.click(e));
    this.el.addEventListener("contextmenu", (e) => {
      e.preventDefault();
      const id = this.idAt(e);
      if (id && !this.selected.has(id)) this.setSelection([id]);
      showMenu(this.menu(), { x: e.clientX, y: e.clientY });
    });
    this.el.addEventListener("keydown", (e) => this.key(e));
    this.el.addEventListener("dragstart", (e) => {
      const id = this.idAt(e);
      if (!id) return;
      if (!this.selected.has(id)) this.setSelection([id]);
      e.dataTransfer.effectAllowed = "move";
      e.dataTransfer.setData("application/x-void-pages", "pages");
    });
    this.el.addEventListener("dragover", (e) => {
      const pages = e.dataTransfer.types.includes("application/x-void-pages");
      if (!pages && !e.dataTransfer.types.includes("Files")) return;
      e.preventDefault();
      e.stopPropagation();
      e.dataTransfer.dropEffect = pages ? "move" : "copy";
      this.showDrop(this.dropIndex(e));
    });
    this.el.addEventListener("dragleave", () => this.showDrop(null));
    this.el.addEventListener("drop", async (e) => {
      e.preventDefault();
      e.stopPropagation();
      const at = this.dropIndex(e);
      this.showDrop(null);
      if (e.dataTransfer.types.includes("application/x-void-pages")) {
        const moving = this.selection();
        const order = moving.map((id) => this.view.byId.get(id).index);
        const still = order.every((v, i) => !i || v === order[i - 1] + 1) && at >= order[0] && at <= order.at(-1) + 1;
        if (!still) await this.exec("move_pages", moving, at);
      } else this.insert(await droppedFiles(e.dataTransfer), at);
    });
  }

  idAt(e) { return Number(e.target.closest?.(".thumb")?.dataset.page) || null; }

  dropIndex(e) {
    const list = [...this.el.querySelectorAll(".thumb")];
    const i = list.findIndex((t) => { const r = t.getBoundingClientRect(); return e.clientY < r.top + r.height / 2; });
    return i < 0 ? list.length : i;
  }

  showDrop(at) {
    for (const t of this.el.querySelectorAll(".drop-before, .drop-after")) t.classList.remove("drop-before", "drop-after");
    if (at === null) return;
    const list = this.el.querySelectorAll(".thumb");
    if (at < list.length) list[at].classList.add("drop-before");
    else list[at - 1]?.classList.add("drop-after");
  }

  update() {
    const old = this.items;
    this.items = new Map();
    const els = this.view.pages.map((p) => {
      let t = old.get(p.id);
      if (!t) {
        const canvas = h("canvas");
        const label = h("span");
        t = { canvas, label, el: h("div", { class: "thumb", role: "option", draggable: true }, canvas, label) };
        t.el.dataset.page = p.id;
      }
      const k = THUMB / Math.max(p.w, p.h);
      t.canvas.style.width = `${p.w * k}px`;
      t.canvas.style.height = `${p.h * k}px`;
      t.label.textContent = p.label === String(p.index + 1) ? p.label : `${p.label} (${p.index + 1})`;
      this.items.set(p.id, t);
      return t.el;
    });
    if (els.some((el, i) => this.el.children[i] !== el) || this.el.children.length !== els.length) {
      const top = this.el.scrollTop;
      this.el.replaceChildren(...els);
      this.el.scrollTop = top;
    }
    this.selected = new Set([...this.selected].filter((id) => this.items.has(id)));
    this.mark();
  }

  mark(reveal = false) {
    const current = this.view.pages[this.view.current]?.id;
    for (const [id, t] of this.items) {
      t.el.classList.toggle("selected", this.selected.has(id));
      t.el.setAttribute("aria-selected", this.selected.has(id));
      t.el.classList.toggle("current", id === current);
    }
    if (reveal) this.items.get(current)?.el.scrollIntoView({ block: "nearest" });
  }

  /** Selected page ids in page order. */
  selection() { return this.view.pages.filter((p) => this.selected.has(p.id)).map((p) => p.id); }

  setSelection(ids) {
    this.selected = new Set(ids);
    this.anchor = ids.at(-1) ?? null;
    this.mark();
  }

  click(e) {
    const id = this.idAt(e);
    if (!id) return;
    if (e.shiftKey && this.view.byId.has(this.anchor)) {
      const [a, b] = [this.view.byId.get(this.anchor).index, this.view.byId.get(id).index].sort((x, y) => x - y);
      this.selected = new Set(this.view.pages.slice(a, b + 1).map((p) => p.id));
      this.mark();
    } else if (e.ctrlKey || e.metaKey) {
      if (!this.selected.delete(id)) this.selected.add(id);
      this.anchor = id;
      this.mark();
    } else {
      this.setSelection([id]);
      this.view.goTo(this.view.byId.get(id));
    }
  }

  key(e) {
    const step = { ArrowDown: 1, ArrowUp: -1 }[e.key];
    if (step) {
      const from = this.view.byId.get(this.anchor)?.index ?? this.view.current;
      const page = this.view.pages[from + step];
      if (page) { this.setSelection([page.id]); this.view.goTo(page); this.mark(true); }
    } else if (e.key.toLowerCase() === "a" && (e.ctrlKey || e.metaKey)) this.setSelection(this.view.pages.map((p) => p.id));
    else return;
    e.preventDefault();
    e.stopPropagation();
  }

  /** The next thumbnail that needs drawing (called by the view when it has nothing better to do). */
  job() {
    if (!this.el.clientHeight) return null;
    const a = this.el.scrollTop - 200, b = this.el.scrollTop + this.el.clientHeight + 200;
    for (const p of this.view.pages) {
      const t = this.items.get(p.id);
      if (!t || t.key === p.rev || t.el.offsetTop > b || t.el.offsetTop + t.el.offsetHeight < a) continue;
      return { page: p, scale: (THUMB / Math.max(p.w, p.h)) * Math.min(devicePixelRatio || 1, 2),
        done: (image, rev) => { t.key = rev; if (image) draw(t.canvas, image); } };
    }
    return null;
  }
}

export class Bookmarks {
  /** hooks: {view, exec, query, ask} */
  constructor(hooks) {
    Object.assign(this, hooks);
    this.tree = [];
    this.open = new Set(); // titles paths that are expanded
    this.selected = null;
    this.list = h("div", { class: "bookmarks", role: "tree", "aria-label": "Bookmarks", tabIndex: 0 });
    this.el = h("div", { class: "bookmark-pane" },
      h("div", { class: "pane-bar" }, h("button", { type: "button", onclick: () => this.add() }, icon("plus"), "Add bookmark")), this.list);
    this.list.addEventListener("keydown", (e) => {
      if (!this.selected) return;
      if (e.key === "F2") this.rename();
      else if (e.key === "Delete") this.remove();
      else return;
      e.preventDefault();
      e.stopPropagation();
    });
    this.list.addEventListener("dragover", (e) => {
      if (!this.dragging) return;
      e.preventDefault();
      e.stopPropagation();
      this.clearDrop();
      const t = this.dropTarget(e);
      if (t) t.row.classList.add(`drop-${t.where}`);
    });
    this.list.addEventListener("drop", (e) => this.drop(e));
    this.list.addEventListener("dragend", () => { this.dragging = null; this.clearDrop(); });
  }

  async load() {
    const path = this.selected && this.where(this.selected)?.path.join();
    this.tree = await this.query("get_bookmarks");
    this.selected = path ? path.split(",").reduce((n, i) => n && (n.children ?? n)[i], { children: this.tree }) ?? null : null;
    this.render();
  }

  /** {list, index, path, parent} of a bookmark in the tree. */
  where(node, list = this.tree, path = [], parent = null) {
    for (const [index, n] of list.entries()) {
      if (n === node) return { list, index, path: [...path, index], parent };
      const found = this.where(node, n.children, [...path, index], n);
      if (found) return found;
    }
    return null;
  }

  render() {
    const rows = [];
    this.nodes = new Map();
    const walk = (list, depth, trail) => list.forEach((n) => {
      const key = `${trail}/${n.title}`;
      const open = !this.open.has(key); // expanded unless closed by hand
      const row = h("div", { class: `bookmark${n === this.selected ? " selected" : ""}`, role: "treeitem", draggable: true,
        "aria-level": depth + 1, "aria-expanded": n.children.length ? String(open) : undefined, style: { paddingLeft: `${8 + depth * 14}px` } },
      h("button", { type: "button", class: "twist", tabIndex: -1, "aria-label": open ? "Collapse" : "Expand", style: { visibility: n.children.length ? "visible" : "hidden" },
        onclick: (e) => { e.stopPropagation(); if (open) this.open.add(key); else this.open.delete(key); this.render(); } }, open ? "▾" : "▸"),
      h("span", { title: n.title }, n.title || "(untitled)"));
      row.addEventListener("click", () => { this.selected = n; this.render(); this.go(n); });
      row.addEventListener("dblclick", () => this.rename());
      row.addEventListener("dragstart", (e) => { this.dragging = n; e.dataTransfer.effectAllowed = "move"; e.dataTransfer.setData("text/plain", n.title); });
      row.addEventListener("contextmenu", (e) => {
        e.preventDefault();
        this.selected = n;
        this.render();
        showMenu([
          { label: "Go to", run: () => this.go(n), disabled: n.page === null },
          { label: "Add sub-bookmark", run: () => this.add({ parent: n }) },
          { label: "Rename", key: "F2", run: () => this.rename() },
          { label: "Set to current view", run: () => { Object.assign(n, this.here(), { moved: true }); this.apply("Move Bookmark"); } },
          "-",
          { label: "Delete", key: "Del", run: () => this.remove() },
        ], { x: e.clientX, y: e.clientY });
      });
      this.nodes.set(row, n);
      rows.push(row);
      if (open) walk(n.children, depth + 1, key);
    });
    walk(this.tree, 0, "");
    this.list.replaceChildren(...(rows.length ? rows : [h("p", { class: "empty" }, "No bookmarks. Add one to mark the page you're on.")]));
  }

  go(n) {
    const page = this.view.byId.get(n.page);
    if (page) this.view.goTo(page, Math.max(0, n.y));
  }

  here() {
    const a = this.view.topAnchor(20);
    return { page: a.page.id, y: Math.max(0, Math.round(a.y)) };
  }

  apply(label) { return this.exec("set_bookmarks", this.tree, label); }

  /** `at`: {page, y}; default the top of the current view. */
  async add({ parent = null, at = this.here(), title } = {}) {
    const page = this.view.byId.get(at.page);
    title = await this.ask("Add bookmark", "Name", title ?? `Page ${page.label}`, { ok: "Add", required: "Enter a name." });
    if (title === null) return;
    const node = { title, ...at, children: [] };
    if (parent) parent.children.push(node);
    else {
      const w = this.selected && this.where(this.selected);
      if (w) w.list.splice(w.index + 1, 0, node);
      else this.tree.push(node);
    }
    this.selected = node;
    await this.apply("Add Bookmark");
  }

  async rename() {
    const n = this.selected;
    const title = await this.ask("Rename bookmark", "Name", n.title, { ok: "Rename", required: "Enter a name." });
    if (title !== null && title !== n.title) { n.title = title; await this.apply("Rename Bookmark"); }
  }

  async remove() {
    const w = this.where(this.selected);
    w.list.splice(w.index, 1);
    this.selected = null;
    await this.apply("Delete Bookmark");
  }

  clearDrop() {
    for (const r of this.list.children) r.classList.remove("drop-before", "drop-after", "drop-into");
  }

  dropTarget(e) {
    const row = e.target.closest?.(".bookmark") ?? this.list.lastElementChild;
    const node = this.nodes.get(row);
    if (!node || node === this.dragging || this.where(node, this.dragging.children)) return null;
    const r = row.getBoundingClientRect(), f = (e.clientY - r.top) / r.height;
    return { row, node, where: f < 0.3 ? "before" : f > 0.7 ? "after" : "into" };
  }

  drop(e) {
    if (!this.dragging) return;
    e.preventDefault();
    e.stopPropagation();
    const t = this.dropTarget(e), node = this.dragging;
    this.dragging = null;
    this.clearDrop();
    if (!t) return;
    const from = this.where(node);
    from.list.splice(from.index, 1);
    if (t.where === "into") t.node.children.push(node);
    else {
      const to = this.where(t.node);
      to.list.splice(to.index + (t.where === "after" ? 1 : 0), 0, node);
    }
    this.selected = node;
    this.apply("Move Bookmark");
  }
}
