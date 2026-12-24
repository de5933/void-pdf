// Text recognition with Tesseract (WebAssembly). It returns a PDF page holding only
// invisible text, which pdfeditor/core lays over the scanned page.
import config from "./config.js";
import { check, field, scoped, select } from "./dialogs.js";
import { h, progressBox, plural, toast } from "./ui.js";
import { keyValue, settings } from "./files.js";

const DOWNLOAD = "https://raw.githubusercontent.com/tesseract-ocr/tessdata_fast/4.1.0/";
const LANGUAGES = {
  eng: "English", ara: "Arabic", bul: "Bulgarian", ces: "Czech", chi_sim: "Chinese (simplified)", chi_tra: "Chinese (traditional)",
  dan: "Danish", deu: "German", ell: "Greek", est: "Estonian", fin: "Finnish", fra: "French", gle: "Irish", heb: "Hebrew", hin: "Hindi",
  hrv: "Croatian", hun: "Hungarian", ita: "Italian", jpn: "Japanese", kor: "Korean", lav: "Latvian", lit: "Lithuanian", nld: "Dutch",
  nor: "Norwegian", pol: "Polish", por: "Portuguese", ron: "Romanian", rus: "Russian", slk: "Slovak", slv: "Slovenian", spa: "Spanish",
  swe: "Swedish", tur: "Turkish", ukr: "Ukrainian", vie: "Vietnamese",
};
const url = (path) => new URL(`../${path}`, import.meta.url).href;

// tesseract.js looks for language data in this idb-keyval table before fetching it.
const cache = keyValue("keyval-store", "keyval");
const cacheKey = (code) => `./${code}.traineddata`;

async function installed() {
  const keys = await cache.keys().catch(() => []);
  return ["eng", ...Object.keys(LANGUAGES).filter((c) => c !== "eng" && keys.includes(cacheKey(c)))];
}

async function recognizer(languages, dpi) {
  const { default: Tesseract } = await import(url(`${config.tesseract}tesseract.esm.min.js`));
  const worker = await Tesseract.createWorker(languages, 1, {
    workerPath: url(`${config.tesseract}worker.min.js`), corePath: url(config.tesseractCore).replace(/\/$/, ""),
    langPath: url("vendor/tessdata"), workerBlobURL: false, gzip: false, cacheMethod: "readOnly",
    errorHandler: (e) => console.error(e),
  });
  await worker.setParameters({ user_defined_dpi: String(dpi) });
  return {
    async read(png) {
      const { data } = await worker.recognize(new Blob([png], { type: "image/png" }), { pdfTextOnly: true }, { text: false, pdf: true });
      return new Uint8Array(data.pdf);
    },
    end: () => worker.terminate(),
  };
}

const savedLanguages = async () => {
  const have = await installed();
  const use = settings.get("ocrLanguages", ["eng"]).filter((c) => have.includes(c));
  return use.length ? use : ["eng"];
};

/** The OCR dialog, then the work. ctx: {view, selection, query, exec, engine, doc} */
export async function recognizePages(ctx, only) {
  let have = await installed();
  const chosen = new Set(await savedLanguages());
  const langs = h("div", { class: "langs" });
  const more = select([["", "Add language…"], ...Object.entries(LANGUAGES).filter(([c]) => c !== "eng")]);
  const render = () => langs.replaceChildren(...have.map((c) => {
    const box = check(LANGUAGES[c], chosen.has(c));
    box.input.addEventListener("change", () => { if (box.input.checked) chosen.add(c); else chosen.delete(c); });
    return box.el;
  }), more);
  more.addEventListener("change", async () => {
    const code = more.value;
    more.value = "";
    if (!code) return;
    more.disabled = true;
    try {
      const r = await fetch(`${DOWNLOAD}${code}.traineddata`);
      if (!r.ok) throw new Error(`the server answered ${r.status}`);
      await cache.set(cacheKey(code), new Uint8Array(await r.arrayBuffer()));
      chosen.add(code);
      have = await installed();
    } catch (e) {
      toast(`Could not download ${LANGUAGES[code]}: ${e.message}`, { error: true });
    }
    more.disabled = false;
    render();
  });
  render();
  const quality = select([["300", "Standard (300 dpi)"], ["200", "Fast (200 dpi)"], ["400", "Small print (400 dpi)"]]);
  const skip = check("Skip pages that already have text", true);
  const choice = await scoped(ctx, {
    title: "Recognize text (OCR)", ok: "Start", scope: only ? "current" : "all",
    body: [h("p", { class: "hint" }, "Makes scanned pages searchable and selectable. They look exactly the same. "
      + "Adding a language downloads it once from GitHub; your document never leaves this device."),
    h("fieldset", {}, h("legend", {}, "Languages"), langs), field("Quality", quality), skip.el],
    problem: () => (chosen.size ? null : "Choose at least one language."),
    values: () => ({ dpi: +quality.value, skip: skip.input.checked }),
  });
  if (!choice) return;
  settings.set("ocrLanguages", [...chosen]);
  const pages = choice.skip ? await ctx.query("pages_without_text", choice.pages) : choice.pages;
  if (!pages.length) { toast("Those pages already have text."); return; }

  const layers = await progressBox("Recognizing text", async (box) => {
    const out = [];
    const todo = [...pages];
    const team = [];
    let stop;
    const stopped = new Promise((r) => { stop = r; }); // recognize() never settles once its worker is ended
    box.onCancel(() => stop());
    const size = Math.min(pages.length, 4, Math.max(1, (navigator.hardwareConcurrency || 2) - 1));
    box.update(0, `Page 1 of ${pages.length}`);
    const work = Promise.all(Array.from({ length: size }, async () => {
      const r = await recognizer([...chosen], choice.dpi);
      team.push(r);
      while (todo.length && !box.cancelled) {
        const id = todo.shift();
        const png = await ctx.engine.callWith(["ocr"], "ocr_page", ctx.doc, id, choice.dpi);
        out.push([id, await r.read(png)]);
        box.update(out.length / pages.length, `${out.length} of ${plural(pages.length, "page")} done`);
      }
    }));
    try {
      await Promise.race([work, stopped]);
    } finally {
      work.catch(() => {}).then(() => team.forEach((r) => r.end()));
      team.forEach((r) => r.end());
    }
    return out;
  });
  if (!layers) return;
  const s = await ctx.exec("ocr_apply", layers);
  if (s) toast(s.count ? `Text recognized on ${plural(s.count, "page")}. It can now be searched, selected and copied.` : "No text was found.");
}

/** Recognize the text in one picture; `nm` when it is a placed image. */
export async function recognizePicture(ctx, page, rect, nm = null) {
  const s = await progressBox("Recognizing text", async (box) => {
    const { png, region } = await ctx.engine.callWith(["ocr"], "ocr_region", ctx.doc, page.id, rect, 300);
    const r = await recognizer(await savedLanguages(), 300);
    let layer;
    try {
      layer = await Promise.race([r.read(png), new Promise((done) => { box.onCancel(() => done(null)); })]);
    } finally {
      r.end();
    }
    return layer && !box.cancelled ? ctx.exec("ocr_apply_region", page.id, layer, region, nm) : null;
  });
  if (!s) return;
  if (!s.words.length) { toast("No text was found in the picture."); return; }
  const preview = s.words.slice(0, 8).join(" ") + (s.words.length > 8 ? " …" : "");
  toast(`Recognized ${plural(s.words.length, "word")}: “${preview}”.${nm ? " The image is now part of the page (Undo to move it again)." : ""}`, { ms: 9000 });
}
