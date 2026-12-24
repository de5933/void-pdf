// Makes the app work offline. build.py fills in the placeholders.
const VERSION = __VERSION__;
const APP = __APP__;
const ENGINE = __ENGINE__;
const VENDOR = new Set(__VENDOR__);
const APP_CACHE = `void-app-${VERSION}`;
const VENDOR_CACHE = "void-vendor";
const BASE = new URL("./", self.location).href;

self.addEventListener("install", (e) => {
  e.waitUntil((async () => {
    const app = await caches.open(APP_CACHE);
    // "reload" skips the HTTP cache, so files of two releases are never mixed.
    await app.addAll(["./", ...APP].map((u) => new Request(u, { cache: "reload" })));
    const vendor = await caches.open(VENDOR_CACHE);
    for (const url of ENGINE) if (!(await vendor.match(url))) await vendor.add(url);
  })());
});

self.addEventListener("activate", (e) => {
  e.waitUntil((async () => {
    for (const name of await caches.keys()) {
      if (name.startsWith("void-app-") && name !== APP_CACHE) await caches.delete(name);
    }
    const vendor = await caches.open(VENDOR_CACHE);
    for (const req of await vendor.keys()) {
      if (!VENDOR.has(req.url.slice(BASE.length))) await vendor.delete(req);
    }
    await self.clients.claim();
  })());
});

self.addEventListener("fetch", (e) => {
  const { request } = e;
  if (request.method !== "GET" || !request.url.startsWith(BASE)) return;
  const path = request.url.slice(BASE.length).split(/[?#]/)[0];
  const isVendor = path.startsWith("vendor/");
  e.respondWith((async () => {
    const cache = await caches.open(isVendor ? VENDOR_CACHE : APP_CACHE);
    const hit = await cache.match(BASE + path);
    if (hit) return hit;
    const response = await fetch(request);
    if (isVendor && response.status === 200) e.waitUntil(cache.put(BASE + path, response.clone()));
    return response;
  })());
});
