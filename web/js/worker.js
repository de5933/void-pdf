// Runs the PDF engine (Pyodide + PyMuPDF + pdfeditor/core) off the main thread.
import config from "./config.js";

const root = new URL("../", import.meta.url);
const get = async (path) => {
  const r = await fetch(new URL(path, root));
  if (!r.ok) throw new Error(`Could not load ${path} (${r.status})`);
  return r.arrayBuffer();
};

let py, bridge;
const loaded = new Map(); // wheel -> promise

function loadPack(name) {
  return Promise.all(config.packs[name].map((path) => {
    if (!loaded.has(path)) {
      const p = get(path).then((buf) => py.unpackArchive(buf, "wheel"));
      p.catch(() => loaded.delete(path)); // offline: allow another try
      loaded.set(path, p);
    }
    return loaded.get(path);
  }));
}

async function start() {
  const base = new URL(config.pyodide, root).href;
  const [{ loadPyodide }, core] = await Promise.all([import(`${base}pyodide.mjs`), get("core.zip")]);
  py = await loadPyodide({ indexURL: base, convertNullToNone: true, stdout: () => {}, stderr: () => {} });
  await loadPack("base");
  py.unpackArchive(core, "zip");
  bridge = py.pyimport("voidweb");
  bridge.progress = (fraction) => postMessage({ progress: fraction });
}
const ready = start();
ready.then(() => postMessage({ ready: true }), (e) => postMessage({ failed: String(e?.message ?? e) }));

const toJs = { dict_converter: Object.fromEntries, create_pyproxies: false };

/** RGB rows from MuPDF -> something a canvas can draw. */
function bitmap({ width, height, stride, rgb, rev }) {
  const out = new Uint32Array(width * height);
  for (let y = 0, k = 0; y < height; y++) {
    for (let x = 0, i = y * stride; x < width; x++, i += 3) {
      out[k++] = 0xff000000 | (rgb[i + 2] << 16) | (rgb[i + 1] << 8) | rgb[i];
    }
  }
  return { rev, image: new ImageData(new Uint8ClampedArray(out.buffer), width, height) };
}

// One request at a time, in order.
let queue = ready;
onmessage = ({ data: { id, method, args, packs } }) => {
  queue = queue.catch(() => {}).then(async () => {
    let reply;
    try {
      await ready;
      for (const p of packs ?? []) await loadPack(p);
      const pyArgs = py.toPy(args);
      const result = bridge.dispatch(method, pyArgs);
      pyArgs.destroy();
      reply = result.toJs(toJs);
      result.destroy();
    } catch (e) {
      reply = { error: { kind: "internal", message: String(e?.message ?? e) } };
    }
    if (method === "render" && reply.ok) reply.ok = bitmap(reply.ok);
    const transfer = [];
    const data = reply.ok?.image?.data ?? reply.ok?.data ?? reply.ok;
    if (ArrayBuffer.isView(data)) transfer.push(data.buffer);
    postMessage({ id, ...reply }, transfer);
  });
};
