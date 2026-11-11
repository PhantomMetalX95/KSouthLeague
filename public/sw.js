/* K South League service worker
   Bump VERSION whenever you deploy a new index.html so phones pick it up. */
const VERSION = "ksl-v1";
const SHELL = "shell-" + VERSION;
const DATA = "data-" + VERSION;
const ASSETS = "assets-" + VERSION;

const PRECACHE = [
  "/",
  "/manifest.webmanifest",
  "/icons/icon-192.png",
  "/icons/icon-512.png",
];

self.addEventListener("install", (event) => {
  event.waitUntil(
    caches.open(SHELL).then((c) => c.addAll(PRECACHE)).then(() => self.skipWaiting())
  );
});

self.addEventListener("activate", (event) => {
  event.waitUntil(
    caches.keys()
      .then((keys) =>
        Promise.all(
          keys
            .filter((k) => ![SHELL, DATA, ASSETS].includes(k))
            .map((k) => caches.delete(k))
        )
      )
      .then(() => self.clients.claim())
  );
});

async function networkFirst(request, cacheName, fallbackUrl) {
  const cache = await caches.open(cacheName);
  try {
    const fresh = await fetch(request);
    if (fresh && fresh.ok) cache.put(request, fresh.clone());
    return fresh;
  } catch (err) {
    const hit = (await cache.match(request)) || (fallbackUrl && (await cache.match(fallbackUrl)));
    if (hit) return hit;
    throw err;
  }
}

async function staleWhileRevalidate(request, cacheName) {
  const cache = await caches.open(cacheName);
  const hit = await cache.match(request);
  const refresh = fetch(request)
    .then((res) => {
      if (res && (res.ok || res.type === "opaque")) cache.put(request, res.clone());
      return res;
    })
    .catch(() => hit);
  return hit || refresh;
}

self.addEventListener("fetch", (event) => {
  const req = event.request;
  if (req.method !== "GET") return; // never touch POST/PUT (logins, saves, votes)

  const url = new URL(req.url);

  // Google Fonts: fast + works offline after first load
  if (url.hostname === "fonts.googleapis.com" || url.hostname === "fonts.gstatic.com") {
    event.respondWith(staleWhileRevalidate(req, ASSETS));
    return;
  }

  // Everything else cross-origin (Google sign-in, etc.) goes straight to the network
  if (url.origin !== self.location.origin) return;

  // Digital Asset Links must always be fresh
  if (url.pathname.startsWith("/.well-known/")) return;

  // API: cache public data only. Signed-in requests (Authorization header) are never cached.
  if (url.pathname.startsWith("/api/")) {
    if (req.headers.has("Authorization")) return;
    event.respondWith(networkFirst(req, DATA));
    return;
  }

  // Page loads: network first, fall back to the cached shell when offline
  if (req.mode === "navigate") {
    event.respondWith(networkFirst(req, SHELL, "/"));
    return;
  }

  // Icons, images, uploaded news photos
  event.respondWith(staleWhileRevalidate(req, ASSETS));
});
