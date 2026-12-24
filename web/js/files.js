// Reading and writing files on the user's device, and small persistent storage.

const PDF_TYPE = { description: "PDF document", accept: { "application/pdf": [".pdf"] } };
const IMAGE_ENDINGS = [".jpg", ".jpeg", ".jpe", ".png", ".tif", ".tiff", ".bmp", ".gif", ".jp2", ".jpx", ".jxr"];
export const OPENABLE = [".pdf", ...IMAGE_ENDINGS];
export const IMAGES = IMAGE_ENDINGS;
const OFFICE = /\.(docx?|odt|rtf|xlsx?|ods|pptx?|odp)$/i;

export const isOffice = (name) => OFFICE.test(name);
export const isOpenable = (name) => OPENABLE.some((e) => name.toLowerCase().endsWith(e));

export async function readFile(file, handle = null) {
  return { name: file.name, data: new Uint8Array(await file.arrayBuffer()), handle };
}

/** Ask for files; resolves to [{name, data, handle}] ([] when cancelled). */
export async function pickFiles(endings, multiple = true) {
  if (window.showOpenFilePicker && endings.includes(".pdf")) {
    let handles;
    try {
      handles = await showOpenFilePicker({
        multiple,
        types: [{ description: "PDF and picture files",
          accept: { "application/pdf": [".pdf"], "image/*": endings.filter((e) => e !== ".pdf") } }],
      });
    } catch (e) {
      if (e.name === "AbortError") return [];
      throw e;
    }
    return Promise.all(handles.map(async (x) => readFile(await x.getFile(), x)));
  }
  return new Promise((resolve) => {
    const input = document.createElement("input");
    Object.assign(input, { type: "file", multiple, accept: endings.join(",") });
    input.addEventListener("change", async () => resolve(await Promise.all([...input.files].map((f) => readFile(f)))));
    input.addEventListener("cancel", () => resolve([]));
    input.click();
  });
}

/** Files from a drop. Must be called synchronously in the drop event. */
export function droppedFiles(dataTransfer) {
  const items = [...dataTransfer.items].filter((i) => i.kind === "file");
  return Promise.all(items.map(async (item) => {
    const file = item.getAsFile();
    let handle = null;
    if (item.getAsFileSystemHandle) {
      handle = await item.getAsFileSystemHandle().catch(() => null);
      if (handle?.kind === "directory") return null;
    }
    return file && readFile(file, handle);
  })).then((files) => files.filter(Boolean));
}

/** Where to save: a file handle, null (cancelled), or "download" when the browser has no save dialog. */
export async function pickSaveTarget(name) {
  if (!window.showSaveFilePicker) return "download";
  try {
    return await showSaveFilePicker({ suggestedName: name, types: [PDF_TYPE] });
  } catch (e) {
    if (e.name === "AbortError") return null;
    throw e;
  }
}

/** Must run in the click itself: browsers only ask for write access after a user action. */
export async function canWrite(handle) {
  const mode = { mode: "readwrite" };
  return (await handle.queryPermission?.(mode)) === "granted" || (await handle.requestPermission?.(mode)) === "granted";
}

export async function writeTo(handle, data) {
  const out = await handle.createWritable(); // a temporary file, swapped in by close()
  try {
    await out.write(data);
    await out.close();
  } catch (e) {
    await out.abort().catch(() => {});
    throw e;
  }
}

const MIME = { pdf: "application/pdf", png: "image/png", jpg: "image/jpeg", zip: "application/zip" };
export function download(name, data) {
  const url = URL.createObjectURL(new Blob([data], { type: MIME[name.split(".").pop()] ?? "application/octet-stream" }));
  const a = document.createElement("a");
  Object.assign(a, { href: url, download: name });
  a.click();
  setTimeout(() => URL.revokeObjectURL(url), 60_000);
}

// ---- storage --------------------------------------------------------------------

/** One key-value table in IndexedDB. */
export function keyValue(dbName, store) {
  let db;
  const open = () => (db ??= new Promise((resolve, reject) => {
    const r = indexedDB.open(dbName);
    r.onupgradeneeded = () => r.result.createObjectStore(store);
    r.onsuccess = () => resolve(r.result);
    r.onerror = () => { db = null; reject(r.error); };
  }));
  const run = async (mode, fn) => {
    const s = (await open()).transaction(store, mode).objectStore(store);
    return new Promise((resolve, reject) => {
      const r = fn(s);
      r.onsuccess = () => resolve(r.result);
      r.onerror = () => reject(r.error);
    });
  };
  return {
    get: (k) => run("readonly", (s) => s.get(k)),
    set: (k, v) => run("readwrite", (s) => s.put(v, k)),
    keys: () => run("readonly", (s) => s.getAllKeys()),
  };
}
export const store = keyValue("void-pdf", "kv");

export const settings = {
  get(key, fallback) {
    try { return JSON.parse(localStorage.getItem(`void.${key}`)) ?? fallback; } catch { return fallback; }
  },
  set(key, value) {
    try { localStorage.setItem(`void.${key}`, JSON.stringify(value)); } catch { /* storage blocked or full */ }
  },
};
