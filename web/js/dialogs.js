// The larger dialogs. Each resolves to the user's choices, or null when cancelled.
import { dialog, h, hex, icon, unhex } from "./ui.js";
import { IMAGES, OPENABLE, isOffice, isOpenable, pickFiles, store } from "./files.js";

const field = (label, ...input) => h("label", { class: "field" }, h("span", {}, label), ...input);
const check = (label, checked = false) => {
  const input = h("input", { type: "checkbox", checked });
  return { input, el: h("label", { class: "check" }, input, label) };
};
const select = (options, value) => h("select", {}, options.map(([v, label]) => h("option", { value: v, selected: v === value }, label)));
const number = (value, min, max, step = 1) => h("input", { type: "number", value, min, max, step, required: true });
const group = (legend, ...body) => h("fieldset", {}, h("legend", {}, legend), ...body);

/** "Which pages": current, selected, all or a typed range. `read()` gives page ids. */
function pageScope(ctx, initial = "all") {
  const { view, selection, query } = ctx;
  const range = h("input", { type: "text", placeholder: "1-3, 7, 10-", "aria-label": "Page range" });
  const name = `scope${Math.random()}`;
  const radio = (value, label, extra) => h("label", { class: "check" },
    h("input", { type: "radio", name, value, checked: value === initial }), label, extra);
  const current = view.pages[view.current];
  const el = group("Pages",
    radio("all", `All pages (${view.pages.length})`),
    radio("current", `Current page (${current.index + 1})`),
    selection.length > 1 && radio("selected", `Selected pages (${selection.length})`),
    radio("range", "Pages:", range));
  range.addEventListener("focus", () => { el.querySelector("[value=range]").checked = true; });
  return {
    el,
    async read() {
      const value = el.querySelector("input:checked").value;
      if (value === "current") return [current.id];
      if (value === "selected") return selection;
      if (value === "range") return query("parse_pages", range.value);
      return view.pages.map((p) => p.id);
    },
  };
}

/** Show a dialog with a page scope; `values()` is merged with {pages}. */
async function scoped(ctx, { title, ok, body, values, problem, scope: initial, wide, after }) {
  const scope = pageScope(ctx, initial);
  let pages;
  const yes = await dialog({ title, ok, wide, body: [...body, scope.el, after],
    check: async () => { const p = problem?.(); if (p) return p; pages = await scope.read(); return null; } });
  return yes ? { pages, ...values() } : null;
}

// ---- watermark, header and footer ---------------------------------------------------

function textStyle({ size, bold = false, color = [0, 0, 0], opacity = 1, auto = false }) {
  const family = select([["Helvetica", "Helvetica"], ["Times", "Times"], ["Courier", "Courier"]]);
  const b = check("Bold", bold);
  const s = number(size, auto ? 0 : 4, 400, 0.5);
  const c = h("input", { type: "color", value: hex(color) });
  const o = number(Math.round(opacity * 100), 5, 100);
  return {
    el: h("div", { class: "row" }, field("Font", family), field(auto ? "Size (0 fits the page)" : "Size", s),
      field("Colour", c), field("Opacity %", o), b.el),
    read: () => ({ family: family.value, bold: b.input.checked, size: +s.value, color: unhex(c.value), opacity: o.value / 100 }),
  };
}

export function watermark(ctx) {
  const text = h("input", { type: "text", value: "CONFIDENTIAL" });
  const style = textStyle({ size: 0, bold: true, color: [0.75, 0.1, 0.1], opacity: 0.25, auto: true });
  const angle = select([["45", "Diagonal up"], ["0", "Horizontal"], ["-45", "Diagonal down"], ["90", "Vertical"]], "45");
  const behind = check("Behind the page content (hidden by scanned pages)");
  return scoped(ctx, {
    title: "Add watermark", ok: "Add", wide: true,
    body: [h("div", { class: "row" }, field("Text", text), field("Direction", angle)), style.el, behind.el],
    problem: () => (text.value.trim() ? null : "Enter the watermark text."),
    values: () => ({ spec: { text: text.value, style: style.read(), angle: +angle.value, behind: behind.input.checked } }),
  });
}

export function headerFooter(ctx, bates) {
  const boxes = {};
  const cell = (pos, label) => (boxes[pos] = h("input", { type: "text", "aria-label": label }));
  const grid = h("div", { class: "hf-grid" },
    h("span"), h("span", {}, "Left"), h("span", {}, "Centre"), h("span", {}, "Right"),
    h("span", {}, "Header"), cell("tl", "Header left"), cell("tc", "Header centre"), cell("tr", "Header right"),
    h("span", {}, "Footer"), cell("bl", "Footer left"), cell("bc", "Footer centre"), cell("br", "Footer right"));
  let last = bates ? boxes.br : boxes.bc;
  last.value = bates ? "{bates}" : "Page {page} of {pages}";
  last.autofocus = true;
  grid.addEventListener("focusin", (e) => { last = e.target; });
  const FIELDS = [["page", "Page number"], ["pages", "Number of pages"], ["label", "Page label"], ["date", "Date"],
    ["file", "File name"], ["bates", "Bates number"]];
  const insert = h("div", { class: "chips" }, "Insert:", FIELDS.map(([f, label]) => h("button", { type: "button", onclick: () => {
    last.setRangeText(`{${f}}`, last.selectionStart, last.selectionEnd, "end");
    last.focus();
    update();
  } }, label)));
  const prefix = h("input", { type: "text" }), suffix = h("input", { type: "text" });
  const start = number(1, 0, 999999999), digits = number(6, 1, 12);
  const example = h("output");
  const batesBox = group("Bates number", h("div", { class: "row" }, field("Prefix", prefix), field("Start at", start),
    field("Digits", digits), field("Suffix", suffix)), h("p", { class: "hint" }, "Example: ", example));
  const style = textStyle({ size: 10 });
  const mx = number(36, 0, 300), my = number(28, 0, 300);
  const today = new Date(), dd = String(today.getDate()).padStart(2, "0"), mm = String(today.getMonth() + 1).padStart(2, "0");
  const date = select([["%d/%m/%Y", `${dd}/${mm}/${today.getFullYear()}`], ["%m/%d/%Y", `${mm}/${dd}/${today.getFullYear()}`],
    ["%Y-%m-%d", `${today.getFullYear()}-${mm}-${dd}`],
    ["%d %B %Y", `${dd} ${today.toLocaleString("en", { month: "long" })} ${today.getFullYear()}`]]);
  function update() {
    batesBox.hidden = !Object.values(boxes).some((b) => b.value.includes("{bates}"));
    example.textContent = `${prefix.value}${String(start.value).padStart(digits.value, "0")}${suffix.value}`;
  }
  const body = h("div", {}, grid, insert, batesBox,
    group("Appearance", style.el, h("div", { class: "row" }, field("Side margin (pt)", mx), field("Top/bottom margin (pt)", my), field("Date format", date))));
  body.addEventListener("input", update);
  update();
  return scoped(ctx, {
    title: bates ? "Add Bates numbering" : "Add header and footer", ok: "Add", wide: true, body: [body],
    problem: () => (Object.values(boxes).some((b) => b.value.trim()) ? null : "Enter text in at least one box."),
    values: () => ({ spec: {
      texts: Object.fromEntries(Object.entries(boxes).filter(([, b]) => b.value.trim()).map(([k, b]) => [k, b.value])),
      style: style.read(), marginX: +mx.value, marginY: +my.value, prefix: prefix.value, suffix: suffix.value,
      start: +start.value, digits: +digits.value, dateFormat: date.value,
    } }),
  });
}

export function removeStamps(ctx) {
  const a = check("Headers, footers and Bates numbers", true), b = check("Watermarks", true);
  const kinds = () => [a.input.checked && "HeaderFooter", b.input.checked && "Watermark"].filter(Boolean);
  return scoped(ctx, {
    title: "Remove headers, footers and watermarks", ok: "Remove",
    body: [h("p", { class: "hint" }, "Removes what Void PDF added, not text that was part of the original file."), a.el, b.el],
    problem: () => (kinds().length ? null : "Choose what to remove."), values: () => ({ kinds: kinds() }),
  });
}

// ---- page labels --------------------------------------------------------------------

export async function pageLabels(ctx, ranges) {
  const n = ctx.view.pages.length;
  const rows = h("tbody");
  const add = (r) => {
    const start = number(r.start + 1, 1, n);
    const style = select([["D", "1, 2, 3"], ["r", "i, ii, iii"], ["R", "I, II, III"], ["a", "a, b, c"], ["A", "A, B, C"], ["", "Prefix only"]], r.style);
    const prefix = h("input", { type: "text", value: r.prefix, size: 6 });
    const first = number(r.first, 1, 999999);
    const row = h("tr", {}, [start, style, prefix, first].map((x) => h("td", {}, x)),
      h("td", {}, h("button", { type: "button", class: "icon-button", "aria-label": "Remove range", onclick: () => row.remove() }, icon("close"))));
    row.read = () => ({ start: start.value - 1, style: style.value, prefix: prefix.value, first: +first.value });
    rows.append(row);
  };
  ranges.forEach(add);
  const read = () => [...rows.children].map((r) => r.read()).sort((a, b) => a.start - b.start);
  const yes = await dialog({
    title: "Page labels", ok: "Apply", wide: true,
    body: [
      h("p", { class: "hint" }, "The page numbers PDF viewers show, e.g. i, ii, iii for a preface and then 1, 2, 3. With no ranges, pages are numbered 1, 2, 3."),
      h("table", { class: "labels" }, h("thead", {}, h("tr", {}, ["From page", "Style", "Prefix", "Start at", ""].map((t) => h("th", {}, t)))), rows),
      h("button", { type: "button", onclick: () => add({ start: rows.children.length ? ctx.view.current : 0, style: "D", prefix: "", first: 1 }) }, icon("plus"), "Add range"),
    ],
    check: () => {
      const starts = read().map((r) => r.start);
      if (starts.length && starts[0] !== 0) return "The first range must start at page 1.";
      return new Set(starts).size < starts.length ? "Two ranges start on the same page." : null;
    },
  });
  return yes ? read() : null;
}

// ---- merge, split, insert -----------------------------------------------------------

/** Keep the files that can be opened; returns [files, message about the others]. */
export function sortFiles(files) {
  const good = files.filter((f) => isOpenable(f.name));
  const bad = files.filter((f) => !isOpenable(f.name));
  if (!bad.length) return [good, null];
  const office = bad.find((f) => isOffice(f.name));
  return [good, office ? `${office.name}: Office files can't be converted in the browser. Export it as PDF first, or use the desktop app.`
    : `${bad[0].name} isn't a PDF or picture.`];
}

export async function mergeFiles(initial = []) {
  let files = [...initial];
  const list = h("ol", { class: "file-list" });
  const note = h("p", { class: "dialog-error", hidden: true });
  const marks = check("Add a bookmark for each file", true);
  const render = () => list.replaceChildren(...files.map((f, i) => h("li", {},
    h("span", {}, f.name),
    [["up", "Move up", i > 0, () => files.splice(i - 1, 2, f, files[i - 1])],
      ["down", "Move down", i < files.length - 1, () => files.splice(i, 2, files[i + 1], f)],
      ["close", "Remove", true, () => files.splice(i, 1)]].map(([ic, label, on, run]) =>
      h("button", { type: "button", class: "icon-button", "aria-label": `${label}: ${f.name}`, title: label, disabled: !on, onclick: () => { run(); render(); } }, icon(ic))))));
  render();
  const yes = await dialog({
    title: "Merge PDFs", ok: "Merge", wide: true,
    body: [h("p", { class: "hint" }, "PDFs and pictures are joined in this order into a new document."), list, note,
      h("button", { type: "button", autofocus: true, onclick: async () => {
        const [good, problem] = sortFiles(await pickFiles(OPENABLE));
        files.push(...good);
        note.textContent = problem ?? "";
        note.hidden = !problem;
        render();
      } }, icon("plus"), "Add files"), marks.el],
    check: () => (files.length < 2 ? "Add at least two files." : null),
  });
  return yes ? { files, bookmarks: marks.input.checked } : null;
}

export async function splitDocument(ctx) {
  const ranges = h("input", { type: "text", placeholder: "1-3, 4-10, 11-", "aria-label": "Page ranges" });
  const every = number(Math.min(10, ctx.view.pages.length), 1, 99999);
  every.setAttribute("aria-label", "Pages per file");
  const radio = (value, checked, ...label) => h("label", { class: "check" }, h("input", { type: "radio", name: "split", value, checked }), ...label);
  const body = h("div", {}, radio("ranges", true, "Page ranges, one file each:", ranges),
    radio("every", false, "Every", every, "pages"), radio("single", false, "One file per page"));
  body.addEventListener("focusin", (e) => { if (e.target.type !== "radio") e.target.parentElement.querySelector("[type=radio]").checked = true; });
  let result;
  const yes = await dialog({ title: "Split document", ok: "Split and download", body,
    check: async () => {
      const mode = body.querySelector("input:checked").value;
      result = await ctx.query("split", mode, mode === "ranges" ? ranges.value : every.value);
      return null;
    } });
  return yes ? result : null;
}

export async function insertAt(ctx) {
  const { view, selection } = ctx;
  const n = view.pages.length;
  const page = number(view.current + 1, 1, n);
  const where = select([["after", selection.length > 1 ? "After the selection" : "After the current page"], ["before", "Before the current page"],
    ["start", "At the beginning"], ["end", "At the end"], ["page", "After page…"]]);
  const pageField = field("Page", page);
  pageField.hidden = true;
  where.addEventListener("change", () => { pageField.hidden = where.value !== "page"; });
  if (!(await dialog({ title: "Insert pages", ok: "Insert", body: [field("Where", where), pageField] }))) return null;
  const last = selection.length > 1 ? Math.max(...selection.map((id) => view.byId.get(id).index)) : view.current;
  return { after: last + 1, before: view.current, start: 0, end: n, page: +page.value }[where.value];
}

// ---- exports ------------------------------------------------------------------------

export function exportWord(ctx) {
  const notes = check("Include comments, drawings and signatures", true);
  return scoped(ctx, { title: "Export to Word", ok: "Export", body: [
    h("p", { class: "hint" }, "Paragraphs, tables and pictures become editable. Run Recognize text (OCR) first on scans, or they come out as pictures."), notes.el],
  values: () => ({ annotations: notes.input.checked }) });
}

export function exportExcel(ctx) {
  const unruled = check("Also find tables without ruling lines (best effort)");
  const one = check("Put all tables on one sheet");
  const numbers = check("Convert numbers (1,250.00 becomes 1250) so Excel can calculate", true);
  return scoped(ctx, { title: "Export tables to Excel", ok: "Export", body: [unruled.el, one.el, numbers.el],
    values: () => ({ unruled: unruled.input.checked, oneSheet: one.input.checked, numbers: numbers.input.checked }) });
}

export function exportImages(ctx) {
  const format = select([["png", "PNG"], ["jpg", "JPEG"]]);
  const dpi = number(150, 18, 1200);
  return scoped(ctx, { title: "Export pages as images", ok: "Export", body: [h("div", { class: "row" }, field("Format", format), field("Resolution (dpi)", dpi))],
    values: () => ({ format: format.value, dpi: +dpi.value }) });
}

export function exportEmbedded(ctx) {
  const format = select([["", "Original (JPEG stays JPEG, others PNG)"], ["png", "PNG"]]);
  const once = check("Save repeated pictures (logos) only once", true);
  const small = check("Skip tiny pictures (icons, bullets)", true);
  return scoped(ctx, { title: "Export embedded images", ok: "Export", body: [field("Format", format), once.el, small.el],
    values: () => ({ png: format.value === "png", once: once.input.checked, minSize: small.input.checked ? 32 : 0 }) });
}

// ---- signatures ---------------------------------------------------------------------

/** Pick, draw or import a signature. Resolves to PNG bytes to place, or null. */
export async function signature(prepare) {
  let saved = (await store.get("signatures").catch(() => null)) ?? [];
  let chosen = 0;
  const list = h("div", { class: "signatures", role: "listbox", "aria-label": "Saved signatures" });
  const keep = () => store.set("signatures", saved).catch(() => {});
  const urls = [];
  const render = () => {
    chosen = Math.min(chosen, saved.length - 1);
    list.replaceChildren(...(saved.length ? saved.map((png, i) => {
      const url = URL.createObjectURL(new Blob([png], { type: "image/png" }));
      urls.push(url);
      return h("div", { class: `signature${i === chosen ? " selected" : ""}` },
        h("button", { type: "button", role: "option", "aria-selected": String(i === chosen), "aria-label": `Signature ${i + 1}`,
          onclick: () => { chosen = i; render(); } }, h("img", { src: url, alt: "" })),
        h("button", { type: "button", class: "icon-button", "aria-label": `Delete signature ${i + 1}`, onclick: () => { saved.splice(i, 1); keep(); render(); } }, icon("trash")));
    }) : [h("p", { class: "empty" }, "No saved signatures yet.")]));
  };
  const add = (png) => { saved.unshift(png); chosen = 0; keep(); render(); };
  render();
  const yes = await dialog({
    title: "Sign", ok: "Place on page", wide: true,
    body: [list, h("div", { class: "row" },
      h("button", { type: "button", onclick: async () => { const png = await drawSignature(); if (png) add(png); } }, icon("ink"), "Draw"),
      h("button", { type: "button", onclick: async () => {
        const [f] = await pickFiles(IMAGES, false);
        if (f) add(await prepare(f.data));
      } }, icon("image"), "Import image")),
    h("p", { class: "hint" }, "Signatures are kept in this browser only.")],
    check: () => (saved.length ? null : "Draw or import a signature first."),
  });
  urls.forEach((u) => URL.revokeObjectURL(u));
  return yes ? saved[chosen] : null;
}

async function drawSignature() {
  const W = 560, H = 200, k = 3;
  const canvas = h("canvas", { class: "sign-pad", width: W * k, height: H * k, "aria-label": "Draw your signature here" });
  const c = canvas.getContext("2d");
  c.scale(k, k);
  Object.assign(c, { lineCap: "round", lineJoin: "round" });
  const ink = select([["#000000", "Black"], ["#0a2a8a", "Blue"]]);
  let box = null, last = null;
  const at = (e) => { const r = canvas.getBoundingClientRect(); return [(e.clientX - r.left) * W / r.width, (e.clientY - r.top) * H / r.height]; };
  const stroke = (p) => {
    c.strokeStyle = ink.value;
    c.lineWidth = 2.6;
    c.beginPath();
    c.moveTo(...last);
    c.lineTo(...p);
    c.stroke();
    for (const [x, y] of [last, p]) box = box ? [Math.min(box[0], x), Math.min(box[1], y), Math.max(box[2], x), Math.max(box[3], y)] : [x, y, x, y];
    last = p;
  };
  canvas.addEventListener("pointerdown", (e) => { canvas.setPointerCapture(e.pointerId); last = at(e); stroke(last); });
  canvas.addEventListener("pointermove", (e) => { if (last) for (const x of e.getCoalescedEvents?.() ?? [e]) stroke(at(x)); });
  canvas.addEventListener("pointerup", () => { last = null; });
  canvas.addEventListener("pointercancel", () => { last = null; });
  const yes = await dialog({ title: "Draw signature", ok: "Save", wide: true,
    body: [canvas, h("div", { class: "row" }, field("Ink", ink), h("button", { type: "button", onclick: () => { c.clearRect(0, 0, W, H); box = null; } }, "Clear"))],
    check: () => (box ? null : "Draw your signature in the box.") });
  if (!yes) return null;
  const m = 4, x = Math.max(0, box[0] - m), y = Math.max(0, box[1] - m);
  const w = Math.min(W, box[2] + m) - x, ht = Math.min(H, box[3] + m) - y;
  const out = h("canvas", { width: Math.round(w * k), height: Math.round(ht * k) });
  out.getContext("2d").drawImage(canvas, x * k, y * k, w * k, ht * k, 0, 0, out.width, out.height);
  const blob = await new Promise((r) => out.toBlob(r, "image/png"));
  return new Uint8Array(await blob.arrayBuffer());
}

export { check, field, scoped, select };
