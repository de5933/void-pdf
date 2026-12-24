// The scrolling page view: layout, zoom, rendering. Coordinates handed out are PDF points
// on the page as displayed (origin top-left), the same as pdfeditor/core uses.
import { h } from "./ui.js";

const PX_PER_PT = 96 / 72;
const GAP = 14;
const MAX_PIXELS = 6e6; // per page picture; sharper detail is drawn for the visible part only
const KEEP = 14; // page pictures kept in memory
const SVG = "http://www.w3.org/2000/svg";

export class PageView {
  /** hooks: {engine, doc, paint(page, svg), info(page), changed()} */
  constructor(hooks) {
    this.hooks = hooks;
    this.pages = []; // in page order
    this.byId = new Map();
    this.zoom = 1;
    this.fit = "width";
    this.current = 0;
    this.busy = false;
    this.extra = null; // another source of render jobs (thumbnails)
    this.inner = h("div", { class: "pages" });
    this.el = h("div", { class: "view", tabIndex: 0, "aria-label": "Pages" }, this.inner);
    this.el.addEventListener("scroll", () => this.scrolled(), { passive: true });
    this.el.addEventListener("wheel", (e) => {
      if (!e.ctrlKey && !e.metaKey) return;
      e.preventDefault();
      this.setZoom(this.zoom * Math.exp(-Math.max(-60, Math.min(60, e.deltaY)) / 250), [e.clientX, e.clientY]);
    }, { passive: false });
    new ResizeObserver(() => { if (this.el.clientWidth) this.refit(); }).observe(this.el);
  }

  get scale() { return this.zoom * PX_PER_PT; } // CSS pixels per point

  /** Take the page list from an engine state: [[id, rev, width, height, label], ...] */
  setPages(list) {
    const anchor = this.pages[this.current];
    // Hold the current page still, or the nearest survivor if it goes (positions are read
    // now: they belong to the old order).
    const keep = this.topAnchor();
    const old = this.byId;
    this.byId = new Map();
    this.pages = list.map(([id, rev, w, ht, label], index) => {
      const p = old.get(id) ?? this.createPage(id);
      Object.assign(p, { index, rev, w, h: ht, label });
      p.el.setAttribute("aria-label", `Page ${label}`);
      this.byId.set(id, p);
      return p;
    });
    for (const [id, p] of old) if (!this.byId.has(id)) p.el.remove();
    this.pages.forEach((p, i) => { if (this.inner.children[i] !== p.el) this.inner.insertBefore(p.el, this.inner.children[i] ?? null); });
    if (anchor && this.byId.has(anchor.id)) this.current = anchor.index;
    this.current = Math.min(this.current, this.pages.length - 1);
    this.refit(keep && !this.byId.has(keep.page.id) ? { page: this.pages[this.current], y: 0, offset: GAP / 2 } : keep);
  }

  createPage(id) {
    const svg = document.createElementNS(SVG, "svg");
    svg.setAttribute("class", "overlay");
    const p = { id, svg, canvas: h("canvas"), detail: h("canvas", { class: "detail", hidden: true }), info: null, content: null };
    p.el = h("div", { class: "page", role: "img" }, p.canvas, p.detail, svg);
    p.el.dataset.page = id;
    return p;
  }

  // ---- layout and zoom -----------------------------------------------------------

  refit(anchor) {
    if (!this.pages.length || !this.el.clientWidth) return;
    if (this.fit) {
      const page = this.pages[this.current];
      const w = Math.max(...this.pages.map((p) => p.w));
      const cw = this.el.clientWidth - 2 * GAP;
      this.zoom = this.fit === "width" ? cw / w / PX_PER_PT
        : Math.min(cw / page.w, (this.el.clientHeight - 2 * GAP) / page.h) / PX_PER_PT;
      this.zoom = clampZoom(this.zoom);
    }
    this.layout(anchor);
  }

  layout(anchor = this.topAnchor()) {
    const s = this.scale;
    let y = GAP;
    for (const p of this.pages) {
      p.top = y;
      p.el.style.width = `${p.w * s}px`;
      p.el.style.height = `${p.h * s}px`;
      p.svg.setAttribute("viewBox", `0 0 ${p.w} ${p.h}`);
      p.detail.hidden = true;
      p.detailKey = null;
      y += p.h * s + GAP;
    }
    if (anchor) this.el.scrollTop = anchor.page.top + anchor.y * s - anchor.offset;
    this.scrolled();
    this.repaint();
  }

  /** The page point at a height in the view (default: its top), to hold still while zooming. */
  topAnchor(offset = 0) {
    const page = this.pages.findLast((p) => p.top !== undefined && p.top <= this.el.scrollTop + offset + 1)
      ?? this.pages.find((p) => p.top !== undefined);
    if (!page) return null;
    const s = page.el.offsetHeight / page.h || this.scale;
    return { page, y: (this.el.scrollTop + offset - page.top) / s, offset };
  }

  setZoom(zoom, at) {
    zoom = clampZoom(zoom);
    const box = this.el.getBoundingClientRect();
    const [x, y] = at ? [at[0] - box.left, at[1] - box.top] : [box.width / 2, box.height / 2];
    const anchor = this.topAnchor(y);
    const left = (this.el.scrollLeft + x) / this.zoom;
    this.fit = null;
    this.zoom = zoom;
    this.layout(anchor);
    this.el.scrollLeft = left * zoom - x;
    this.hooks.changed();
  }

  setFit(fit) {
    this.fit = fit;
    const page = this.pages[this.current];
    this.refit();
    if (fit === "page") this.goTo(page);
    this.hooks.changed();
  }

  goTo(page, y = 0) {
    this.el.scrollTop = page.top + y * this.scale - (y ? 0 : GAP / 2);
    this.current = page.index;
    this.scrolled(false);
    this.hooks.changed();
  }

  /** Bring a displayed rect into view, scrolling only if needed. */
  reveal(page, [x0, y0, x1, y1]) {
    const s = this.scale;
    const top = page.top + y0 * s, bottom = page.top + y1 * s;
    const { scrollTop, clientHeight, scrollLeft, clientWidth } = this.el;
    if (top < scrollTop + 20 || bottom > scrollTop + clientHeight - 20) this.el.scrollTop = top - clientHeight / 3;
    const left = page.el.offsetLeft + x0 * s, right = page.el.offsetLeft + x1 * s;
    if (left < scrollLeft || right > scrollLeft + clientWidth) this.el.scrollLeft = left - 40;
  }

  visible(margin = 0) {
    const a = this.el.scrollTop - margin, b = this.el.scrollTop + this.el.clientHeight + margin;
    return this.pages.filter((p) => p.top < b && p.top + p.h * this.scale > a);
  }

  scrolled(track = true) {
    if (track && this.pages.length) {
      const mid = this.el.scrollTop + this.el.clientHeight / 2;
      const max = this.el.scrollHeight - this.el.clientHeight;
      let now = this.pages.findLast((p) => p.top <= mid) ?? this.pages[0];
      if (this.el.scrollTop <= 0) now = this.pages[0];
      else if (this.el.scrollTop >= max - 1) now = this.pages.at(-1);
      if (now.index !== this.current) {
        this.current = now.index;
        this.hooks.changed();
      }
    }
    clearTimeout(this.detailTimer);
    this.detailTimer = setTimeout(() => this.pump(), 120);
    this.pump();
  }

  // ---- rendering -----------------------------------------------------------------

  /** Overlays of the given page, or of every page on screen. */
  repaint(page) {
    for (const p of page ? [page] : this.visible(200)) this.hooks.paint(p, p.svg);
  }

  nextJob() {
    const dpr = window.devicePixelRatio || 1;
    const want = this.scale * dpr;
    const shown = this.visible();
    const near = this.visible(this.el.clientHeight).filter((p) => !shown.includes(p));
    const base = (p) => Math.min(want, Math.sqrt(MAX_PIXELS / (p.w * p.h)));
    const stale = (p) => p.key !== `${p.rev}:${base(p).toFixed(3)}`;
    const page = shown.find(stale);
    if (page) return { page, scale: base(page) };
    const needInfo = shown.find((p) => p.info?.rev !== p.rev);
    if (needInfo) return { info: needInfo };
    for (const p of shown) {
      if (base(p) > want * 0.99) continue;
      const clip = this.visibleClip(p);
      const key = `${p.rev}:${want.toFixed(3)}`;
      if (p.detailKey === key && contains(p.detailClip, clip)) continue;
      const pad = 60 / this.scale;
      return { page: p, scale: want, detail: key,
        clip: [Math.max(0, clip[0] - pad), Math.max(0, clip[1] - pad), Math.min(p.w, clip[2] + pad), Math.min(p.h, clip[3] + pad)] };
    }
    const ahead = near.find(stale);
    if (ahead) return { page: ahead, scale: base(ahead) };
    return this.extra?.() ?? null;
  }

  visibleClip(p) {
    const s = this.scale, v = this.el;
    const x = v.scrollLeft - p.el.offsetLeft, y = v.scrollTop - p.top;
    return [Math.max(0, x / s), Math.max(0, y / s), Math.min(p.w, (x + v.clientWidth) / s), Math.min(p.h, (y + v.clientHeight) / s)];
  }

  /** One request at a time, always the most useful one, so scrolling never builds a backlog. */
  async pump() {
    if (this.busy || !this.el.clientWidth || this.closed) return;
    const job = this.nextJob();
    if (!job) return;
    this.busy = true;
    const { engine, doc } = this.hooks;
    try {
      if (job.info) {
        const p = job.info;
        p.info = await this.hooks.info(p);
        this.repaint(p);
      } else {
        const { page: p, scale, clip } = job;
        const rev = p.rev;
        const { image } = await engine.call("render", doc, p.id, scale, clip ?? null);
        if (job.done) job.done(image, rev);
        else if (job.detail) {
          draw(p.detail, image);
          const s = this.scale;
          Object.assign(p.detail.style, { left: `${clip[0] * s}px`, top: `${clip[1] * s}px`,
            width: `${(clip[2] - clip[0]) * s}px`, height: `${(clip[3] - clip[1]) * s}px` });
          Object.assign(p, { detailKey: job.detail, detailClip: clip });
          p.detail.hidden = `${p.rev}:${(s * (devicePixelRatio || 1)).toFixed(3)}` !== job.detail;
        } else {
          draw(p.canvas, image);
          p.key = `${rev}:${scale.toFixed(3)}`;
          if (p.detailKey?.split(":")[0] !== String(rev)) p.detail.hidden = true;
          p.used = performance.now();
          this.trim();
        }
      }
    } catch (e) {
      // The page may be gone (deleted, or the document closed) by the time this ran.
      if (this.closed || e.kind === "cancelled") return;
      const p = job.page ?? job.info;
      if (this.byId.get(p.id) === p) {
        console.error(e);
        if (job.info) p.info = { rev: p.rev, annots: [], fields: [], chars: [], failed: true };
        else if (job.done) job.done(null, p.rev);
        else if (job.detail) Object.assign(p, { detailKey: job.detail, detailClip: job.clip });
        else p.key = `${p.rev}:${job.scale.toFixed(3)}`;
      }
    } finally {
      this.busy = false;
    }
    this.pump();
  }

  trim() {
    const drawn = this.pages.filter((p) => p.key).sort((a, b) => b.used - a.used);
    const keep = new Set(this.visible(this.el.clientHeight));
    for (const p of drawn.slice(KEEP)) {
      if (keep.has(p)) continue;
      p.canvas.width = p.canvas.height = p.detail.width = p.detail.height = 0;
      p.key = p.detailKey = null;
      p.detail.hidden = true;
    }
  }

  // ---- coordinates ---------------------------------------------------------------

  /** The page under a mouse event and the point on it, or null between pages. */
  hit(e) {
    const el = document.elementsFromPoint(e.clientX, e.clientY).find((x) => x.classList?.contains("page"));
    const page = el && this.byId.get(Number(el.dataset.page));
    return page ? { page, p: this.point(page, e) } : null;
  }

  point(page, e) {
    const r = page.el.getBoundingClientRect();
    return [(e.clientX - r.left) / this.scale, (e.clientY - r.top) / this.scale];
  }

  close() {
    this.closed = true;
    this.el.remove();
  }
}

const clampZoom = (z) => Math.max(0.1, Math.min(16, z));
const contains = (a, b) => a && a[0] <= b[0] + 1e-3 && a[1] <= b[1] + 1e-3 && a[2] >= b[2] - 1e-3 && a[3] >= b[3] - 1e-3;

export function draw(canvas, image) {
  canvas.width = image.width;
  canvas.height = image.height;
  canvas.getContext("2d").putImageData(image, 0, 0);
}
