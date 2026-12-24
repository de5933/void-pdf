// Drives the built site (web/dist) in a real browser.
//   python web/build.py && python web/tests/fixtures.py web/.cache/fixtures
//   npm install --prefix web && node web/tests/e2e.mjs [chrome|msedge] [edit|files|all] [screenshot folder]
// The "edit" and "files" parts are independent and can run at the same time.
import assert from "node:assert/strict";
import fs from "node:fs";
import http from "node:http";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { chromium } from "playwright-core";

const web = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
const dist = path.join(web, "dist"), fixtures = path.join(web, ".cache", "fixtures");
const [channel = "chrome", part = "all", shots] = process.argv.slice(2);

// Served from a sub-folder, like GitHub Pages.
const TYPES = { ".html": "text/html", ".js": "text/javascript", ".mjs": "text/javascript", ".css": "text/css", ".wasm": "application/wasm", ".png": "image/png", ".json": "application/json", ".webmanifest": "application/manifest+json" };
const server = http.createServer((req, res) => {
  const name = decodeURIComponent(new URL(req.url, "http://x").pathname).replace(/^\/void-pdf\//, "") || "index.html";
  const file = path.join(dist, name);
  if (!req.url.startsWith("/void-pdf/") || !file.startsWith(dist) || !fs.existsSync(file)) { res.writeHead(404).end(); return; }
  res.writeHead(200, { "content-type": TYPES[path.extname(file)] ?? "application/octet-stream" });
  fs.createReadStream(file).pipe(res);
}).listen(0, "127.0.0.1");
await new Promise((r) => server.once("listening", r));
const origin = `http://127.0.0.1:${server.address().port}`;

const browser = await chromium.launch({ channel });
const context = await browser.newContext({ viewport: { width: 1360, height: 860 }, acceptDownloads: true });
await context.grantPermissions(["clipboard-read", "clipboard-write"]);
// Tests can't answer the system's file dialogs; without these the app uses inputs and downloads.
await context.addInitScript(() => { delete window.showOpenFilePicker; delete window.showSaveFilePicker; });
const page = await context.newPage();
page.setDefaultTimeout(8000);
const problems = [], foreign = [];
page.on("pageerror", (e) => problems.push(String(e)));
page.on("console", (m) => { if (m.type() === "error") problems.push(m.text()); });
context.on("request", (r) => { if (/^http/.test(r.url()) && !r.url().startsWith(origin)) foreign.push(r.url()); });

const fixture = (n) => path.join(fixtures, n);
const shot = (n) => shots && page.screenshot({ path: path.join(shots, `${n}.png`) });
const toast = (re) => page.locator("#toast", { hasText: re }).waitFor();
async function menu(...labels) {
  await page.locator("#menubar").getByText(labels[0], { exact: true }).click();
  for (const l of labels.slice(1)) await page.locator(".menu button", { hasText: l }).last().click();
}
async function choose(action, ...names) {
  const [chooser] = await Promise.all([page.waitForEvent("filechooser"), action()]);
  await chooser.setFiles(names.map(fixture));
}
async function downloaded(action) {
  const [d] = await Promise.all([page.waitForEvent("download", { timeout: 60000 }), action()]);
  const file = await d.path();
  for (let tries = 0; ; tries++) { // a virus scanner may hold a new file for a moment
    try { return { name: d.suggestedFilename(), data: fs.readFileSync(file) }; } catch (e) { if (tries > 40) throw e; }
    await page.waitForTimeout(100);
  }
}
const doc = () => page.locator(".doc:not([hidden])");
const first = () => doc().locator(".page").first();
/** Client coordinates of a point (in PDF points) on the first page. */
async function at(x, y, width = 612) {
  const b = await first().boundingBox();
  return [b.x + (x / width) * b.width, b.y + (y / width) * b.width];
}
async function drag(from, to) {
  await page.mouse.move(...await at(...from));
  await page.mouse.down();
  await page.mouse.move(...await at((from[0] + to[0]) / 2, (from[1] + to[1]) / 2));
  await page.mouse.move(...await at(...to), { steps: 4 });
  await page.mouse.up();
}
const undoIs = (label) => page.waitForFunction((l) => document.querySelector('#toolbar [aria-label="Undo"]').title === (l ? `Undo ${l}` : "Undo"), label);
const thumbs = (n) => page.waitForFunction((k) => document.querySelectorAll(".doc:not([hidden]) .thumb").length === k, n);
const drawn = () => page.waitForFunction(() => {
  const c = document.querySelector(".doc:not([hidden]) .page canvas");
  return c.width > 300 && [...c.getContext("2d").getImageData(0, 0, c.width, c.height / 4).data].some((v) => v < 100);
});
const settle = () => page.waitForTimeout(500); // page text and comments are fetched just after the picture

const start = {
  async "start and open"() {
    const t = Date.now();
    await page.goto(`${origin}/void-pdf/`);
    await shot("start");
    await page.locator("#engine-status").waitFor({ state: "hidden", timeout: 60000 });
    console.log(`    engine ready in ${((Date.now() - t) / 1000).toFixed(1)} s`);
    await choose(() => page.locator("#start-open").click(), "sample.pdf");
    await thumbs(12);
    await drawn();
    await settle();
  },
};

const edit = {
  async "comments: draw, highlight, text box, move, undo"() {
    await page.keyboard.press("Shift+Digit1"); // whole page in view
    await settle();
    await page.keyboard.press("r");
    await drag([300, 180], [420, 240]);
    await undoIs("Rectangle");
    await page.keyboard.press("h");
    await drag([74, 137], [230, 137]);
    await undoIs("Highlight");
    await page.keyboard.press("t");
    await drag([300, 500], [500, 540]);
    await page.locator(".inline-editor").fill("Typed in the browser");
    await page.keyboard.press("Control+Enter");
    await undoIs("Text Box");
    await page.keyboard.press("Escape");
    await settle();
    await drag([400, 520], [400, 600]);
    await undoIs("Move Annotation");
    await shot("comments");
    await page.keyboard.press("Control+z");
    await undoIs("Text Box");
  },
  async "text: select, copy, find"() {
    await settle();
    await drag([74, 82], [215, 82]);
    await page.keyboard.press("Control+c");
    for (let i = 0; (await page.evaluate(() => navigator.clipboard.readText())) !== "Chapter 1"; i++) {
      assert.ok(i < 30, "the selected text was not copied");
      await page.waitForTimeout(50);
    }
    await page.keyboard.press("Escape");
    await page.keyboard.press("Control+f");
    await page.locator(".searchbar:visible input").fill("lazy dog");
    await page.locator(".searchbar:visible output", { hasText: "1 of 12" }).waitFor();
    await page.keyboard.press("Enter");
    await page.locator(".searchbar:visible output", { hasText: "2 of 12" }).waitFor();
    await page.keyboard.press("Escape");
    await page.locator(".view:visible").press("Home");
  },
  async "pages: move, rotate, delete, go to"() {
    const labels = () => doc().locator(".thumb").evaluateAll((els) => els.map((e) => e.dataset.page).join());
    const before = await labels();
    await doc().locator(".thumb").nth(0).dragTo(doc().locator(".thumb").nth(2), { targetPosition: { x: 80, y: 150 } });
    await undoIs("Move Page");
    assert.notEqual(await labels(), before);
    await page.keyboard.press("Control+z");
    await undoIs("Text Box");
    assert.equal(await labels(), before);
    await doc().locator(".thumb").nth(1).click();
    await doc().locator(".thumb").nth(2).click({ modifiers: ["Shift"] });
    await page.keyboard.press("Delete");
    await thumbs(10);
    await page.keyboard.press("Control+z");
    await thumbs(12);
    await page.locator('#toolbar [aria-label="Page"]').fill("12");
    await page.keyboard.press("Enter");
    await doc().locator(".thumb.current", { hasText: "12" }).waitFor();
    await page.keyboard.press("Home");
    await doc().locator(".thumb").nth(0).click();
  },
  async "edit page text and picture"() {
    await page.keyboard.press("d");
    await settle();
    await page.mouse.click(...await at(120, 137));
    await page.locator(".inline-editor").fill("Completely different words.");
    await shot("edit-text");
    await page.keyboard.press("Control+Enter");
    await undoIs("Edit Text");
    await settle();
    await drag([130, 210], [180, 240]);
    await undoIs("Move Picture");
    await page.keyboard.press("Escape");
  },
  async "stamps, labels, bookmarks"() {
    await menu("Tools", "Add watermark");
    await shot("watermark");
    await page.locator("dialog button[type=submit]").click();
    await undoIs("Add Watermark");
    await menu("Tools", "Add Bates numbering");
    await shot("bates");
    await page.locator("dialog button[type=submit]").click();
    await undoIs("Add Bates Numbers");
    await menu("Pages", "Page labels");
    await page.locator("dialog").getByText("Add range").click();
    await page.locator("dialog tbody select").selectOption("r");
    await page.locator("dialog button[type=submit]").click();
    await doc().locator(".thumb", { hasText: "iv (4)" }).waitFor();
    await page.keyboard.press("Control+b");
    await page.locator("dialog input").fill("My mark");
    await page.keyboard.press("Enter");
    await doc().locator(".bookmark", { hasText: "My mark" }).waitFor();
    await doc().locator(".sidebar-tabs button", { hasText: "Pages" }).click();
  },
  async "sign"() {
    await page.locator('#toolbar [aria-label="Sign"]').click();
    await page.locator("dialog").getByText("Draw", { exact: true }).click();
    const b = await page.locator(".sign-pad").boundingBox();
    await page.mouse.move(b.x + 60, b.y + 90);
    await page.mouse.down();
    for (let i = 1; i < 30; i++) await page.mouse.move(b.x + 60 + i * 9, b.y + 90 + 40 * Math.sin(i));
    await page.mouse.up();
    await page.locator("dialog").last().locator("button[type=submit]").click();
    await page.locator(".signature img").waitFor();
    await shot("sign");
    await page.locator("dialog button[type=submit]").click();
    await page.locator(".view[data-tool=place]:visible").waitFor();
    await page.mouse.click(...await at(200, 620));
    await undoIs("Signature");
    await settle();
    await shot("signed");
  },
  async "redact"() {
    await menu("Tools", "Mark text for redaction");
    await page.locator("dialog input").fill("lazy");
    await page.keyboard.press("Enter");
    await toast(/Marked 11 places/);
    await menu("Tools", "Apply redactions");
    await page.locator("dialog button[type=submit]").click();
    await undoIs("Apply Redactions");
  },
  async "save"() {
    const f = await downloaded(() => page.keyboard.press("Control+s"));
    assert.equal(f.name, "sample.pdf");
    assert.equal(f.data.subarray(0, 5).toString(), "%PDF-");
    if (shots) fs.writeFileSync(path.join(shots, "saved.pdf"), f.data);
    await page.waitForFunction(() => !document.title.startsWith("•"));
  },
  async "context menu"() {
    await page.keyboard.press("Escape");
    await page.mouse.click(...await at(150, 230), { button: "right" });
    await page.locator(".menu button", { hasText: "Recognize text in image" }).waitFor();
    await shot("context-menu");
    await page.keyboard.press("Escape");
  },
  async "export to Word, Excel, images"() {
    const w = await downloaded(async () => { await menu("File", "Export", "To Word"); await page.locator("dialog button[type=submit]").click(); });
    assert.equal(w.name, "sample.docx");
    assert.ok(w.data.length > 10000);
    const x = await downloaded(async () => { await menu("File", "Export", "Tables to Excel"); await page.locator("dialog button[type=submit]").click(); });
    assert.equal(x.name, "sample.xlsx");
    const i = await downloaded(async () => { await menu("File", "Export", "Pages as images"); await page.locator("dialog button[type=submit]").click(); });
    assert.equal(i.name, "sample_pages.zip");
  },
};

const other = {
  async "merge and split"() {
    await menu("File", "Merge PDFs");
    await choose(() => page.locator("dialog").getByText("Add files").click(), "sample.pdf", "picture.png");
    await page.locator(".file-list li").nth(1).waitFor();
    await page.locator("dialog button[type=submit]").click();
    await thumbs(13);
    await menu("Pages", "Split document");
    await page.locator("dialog input[type=text]").fill("1-2, 99");
    await page.locator("dialog button[type=submit]").click();
    await page.locator("dialog .dialog-error", { hasText: "outside 1-13" }).waitFor();
    await page.locator("dialog input[type=text]").fill("1-2, 3-");
    const f = await downloaded(() => page.locator("dialog button[type=submit]").click());
    assert.equal(f.name, "Merged_split.zip");
  },
  async "save in place, where the browser allows it"() {
    // A handle from the browser's private storage behaves like one from the save dialog.
    await page.evaluate(() => {
      window.showSaveFilePicker = async ({ suggestedName }) =>
        (await navigator.storage.getDirectory()).getFileHandle(suggestedName, { create: true });
    });
    const size = () => page.evaluate(async () => (await (await (await navigator.storage.getDirectory()).getFileHandle("Merged.pdf")).getFile()).size);
    await page.keyboard.press("Control+Shift+s");
    await toast(/^Saved Merged.pdf$/);
    const before = await size();
    assert.ok(before > 1000);
    await page.evaluate(() => { window.showSaveFilePicker = () => { throw new Error("asked for a name again"); }; });
    await menu("Tools", "Add watermark");
    await page.locator("dialog button[type=submit]").click();
    await undoIs("Add Watermark");
    await page.keyboard.press("Control+s");
    await page.waitForFunction(() => !document.title.startsWith("•"));
    assert.ok(await size() > before);
    await page.evaluate(() => { delete window.showSaveFilePicker; });
  },
  async "form with a password"() {
    await choose(() => page.keyboard.press("Control+o"), "form.pdf");
    await page.locator("dialog input[type=password]").fill("pw");
    await page.keyboard.press("Enter");
    await toast(/has a form/);
    await settle();
    await page.mouse.click(...await at(200, 112, 595));
    await page.keyboard.type("Ada");
    await page.keyboard.press("Tab");
    await undoIs("Fill Form Field");
    await page.waitForFunction(() => document.querySelector(".inline-editor")?.value === "");
    await page.keyboard.type("Dublin");
    await page.keyboard.press("Enter");
    await settle();
    await page.mouse.click(...await at(110, 190, 595));
    await settle();
    await shot("form");
  },
  async "OCR"() {
    await choose(() => page.keyboard.press("Control+o"), "scan.pdf");
    await toast(/looks like a scan/);
    await page.locator('#toolbar [aria-label="Recognize text (OCR)"]').click();
    await shot("ocr");
    await page.locator("dialog button[type=submit]").click();
    await toast(/Text recognized on 1 page/);
    await page.keyboard.press("Control+f");
    await page.locator(".searchbar:visible input").fill("thirty");
    await page.locator(".searchbar:visible output", { hasText: "1 of 1" }).waitFor();
    await shot("ocr-found");
    await page.keyboard.press("Escape");
  },
  async "zoom in far, stay sharp"() {
    await page.locator("#tabs button", { hasText: "sample.pdf" }).first().click();
    await page.locator("#toolbar .zoom").click();
    await page.locator(".menu button", { hasText: "400%" }).click();
    await page.locator(".view:visible canvas.detail:not([hidden])").first().waitFor();
    await shot("zoomed");
    await page.keyboard.press("Shift+Digit2");
  },
  async "works offline after the first visit"() {
    await page.evaluate(() => navigator.serviceWorker.ready);
    await context.setOffline(true);
    server.close();
    server.closeAllConnections();
    const second = await context.newPage();
    await second.goto(`${origin}/void-pdf/`);
    await second.locator("#engine-status").waitFor({ state: "hidden", timeout: 60000 });
    const [chooser] = await Promise.all([second.waitForEvent("filechooser"), second.locator("#start-open").click()]);
    await chooser.setFiles(fixture("sample.pdf"));
    await second.locator(".thumb").nth(11).waitFor();
    await second.close();
  },
};

const steps = { ...start, ...(part !== "files" && edit), ...(part !== "edit" && other) };
let failed = false;
for (const [name, step] of Object.entries(steps)) {
  const t = Date.now();
  try {
    await step();
    assert.deepEqual(problems, []);
    console.log(`ok    ${name} (${((Date.now() - t) / 1000).toFixed(1)} s)`);
  } catch (e) {
    console.log(`FAIL  ${name}\n${e.stack}\nconsole: ${problems.join("\n")}`);
    await shot(`failure-${part}`);
    failed = true;
    break;
  }
}
if (!failed && foreign.length) {
  console.log("FAIL  requests to other servers:", foreign);
  failed = true;
}
await browser.close();
server.close();
process.exit(failed ? 1 : 0);
