// Promise interface to a worker running the PDF engine.

export class EngineError extends Error {
  constructor(info) {
    super(info.message);
    Object.assign(this, info);
  }
}

export class Engine {
  constructor() {
    this.pending = new Map();
    this.next = 1;
    this.onprogress = null;
    this.worker = new Worker(new URL("./worker.js", import.meta.url), { type: "module" });
    this.ready = new Promise((resolve, reject) => {
      this.worker.onmessage = ({ data }) => {
        if (data.ready) return resolve();
        if (data.failed) return reject(new Error(data.failed));
        if (data.progress !== undefined) return this.onprogress?.(data.progress);
        const call = this.pending.get(data.id);
        if (!call) return;
        this.pending.delete(data.id);
        if (data.error) call.reject(new EngineError(data.error));
        else call.resolve(data.ok);
      };
      this.worker.onerror = (e) => reject(new Error(e.message || "The PDF engine could not start"));
    });
    this.ready.catch(() => {});
  }

  call(method, ...args) {
    return this.callWith([], method, ...args);
  }

  /** `packs`: optional Python packages the call needs ("ocr", "word", "excel"). */
  callWith(packs, method, ...args) {
    return new Promise((resolve, reject) => {
      const id = this.next++;
      this.pending.set(id, { resolve, reject });
      this.worker.postMessage({ id, method, args, packs });
    });
  }

  terminate() {
    this.worker.terminate();
    for (const { reject } of this.pending.values()) reject(new EngineError({ kind: "cancelled", message: "Cancelled" }));
    this.pending.clear();
  }
}
