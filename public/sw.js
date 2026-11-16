/* K South League service worker. It lets the site install as an app and open without a connection.
   Pages: network first (always fresh online), the saved copy when offline.
   League data (GET /api/data only): network first, the last saved copy when offline.
   Everything else under /api (sign-in, Fantasy, voting, admin) is never saved. */
const VER = "ksl-v1", STATIC = VER + "-static", PAGES = VER + "-pages", DATA = VER + "-data";
const PRECACHE = ["/manifest.webmanifest", "/three.r128.min.js", "/icon-192.png", "/icon-512.png", "/apple-touch-icon.png"];
const STATIC_RE = /^\/(three\.r128\.min\.js|manifest\.webmanifest|icon-192\.png|icon-512\.png|icon-maskable-512\.png|apple-touch-icon\.png|og-image\.png)$/;
const OFFLINE = '<!DOCTYPE html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>Offline | K South League</title></head><body style="font:16px/1.6 system-ui,sans-serif;max-width:520px;margin:64px auto;padding:0 20px"><h1>You are offline</h1><p>Connect to the internet and open K South League again.</p></body></html>';

const within = (p, ms) => new Promise((res, rej) => {
  const t = setTimeout(() => rej(new Error("timeout")), ms);
  p.then(v => { clearTimeout(t); res(v); }, e => { clearTimeout(t); rej(e); });
});

self.addEventListener("install", e => {
  e.waitUntil((async () => {
    const c = await caches.open(STATIC);
    await Promise.all(PRECACHE.map(u => c.add(u).catch(() => {})));
    try { const r = await fetch("/", { cache: "reload" }); if (r.ok) await (await caches.open(PAGES)).put("/", r); } catch (x) {}
    await self.skipWaiting();
  })());
});

self.addEventListener("activate", e => {
  e.waitUntil((async () => {
    for (const k of await caches.keys()) if (!k.startsWith(VER + "-")) await caches.delete(k);
    await self.clients.claim();
  })());
});

/* network first; if a saved copy exists, give up on a slow network after `ms` and use it */
async function networkFirst(e, req, cacheName, key, ms, accept) {
  const c = await caches.open(cacheName), old = await c.match(key);
  try {
    const r = await (old ? within(fetch(req), ms) : fetch(req));
    if (r && r.ok && (!accept || accept(r))) e.waitUntil(c.put(key, r.clone()));
    return r;
  } catch (x) {
    if (old) return old;
    throw x;
  }
}

async function cacheFirst(e, req) {
  const c = await caches.open(STATIC), m = await c.match(req);
  if (m) return m;
  const r = await fetch(req);
  if (r.ok) e.waitUntil(c.put(req, r.clone()));
  return r;
}

self.addEventListener("fetch", e => {
  const req = e.request;
  if (req.method !== "GET") return;
  const u = new URL(req.url);
  if (u.origin !== location.origin) return;
  if (u.pathname === "/api/data") { e.respondWith(networkFirst(e, req, DATA, "/api/data", 6000)); return; }
  if (u.pathname.startsWith("/api/")) return;
  if (STATIC_RE.test(u.pathname)) { e.respondWith(cacheFirst(e, req)); return; }
  if (req.mode === "navigate" && !/\.[a-z0-9]{2,5}$/i.test(u.pathname)) {
    e.respondWith(
      networkFirst(e, req, PAGES, "/", 4000, r => (r.headers.get("content-type") || "").includes("text/html"))
        .catch(() => new Response(OFFLINE, { status: 503, headers: { "Content-Type": "text/html; charset=utf-8" } }))
    );
  }
});
