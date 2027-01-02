/* Service worker for Shopping Cart Builder.
 *
 * The page is a single self-contained HTML file. The worker keeps a cached
 * copy of the app shell so the app opens and works fully offline (encrypted
 * snapshot + locally remembered passphrase), and uses network-first for page
 * navigations so each daily update is picked up as soon as the phone is online.
 */
const CACHE = 'cart-builder-v1';
const ASSETS = [
  './',
  './manifest.webmanifest',
  './icons/icon-192.png',
  './icons/icon-512.png',
  './icons/icon-maskable-512.png',
  './icons/apple-touch-icon.png',
];

self.addEventListener('install', (event) => {
  self.skipWaiting();
  event.waitUntil(
    caches.open(CACHE).then((cache) => cache.addAll(ASSETS)).catch(() => {})
  );
});

self.addEventListener('activate', (event) => {
  event.waitUntil(
    caches.keys()
      .then((keys) => Promise.all(keys.filter((k) => k !== CACHE).map((k) => caches.delete(k))))
      .then(() => self.clients.claim())
  );
});

self.addEventListener('fetch', (event) => {
  const req = event.request;
  if (req.method !== 'GET') return;
  const url = new URL(req.url);
  if (url.origin !== self.location.origin) return;
  // Live-price API of the local server is never cached.
  if (url.pathname.includes('/api/')) return;
  // Never serve the worker script itself from cache.
  if (url.pathname.endsWith('/sw.js')) return;

  if (req.mode === 'navigate') {
    // Network-first: always try to get the latest daily page; offline -> cache.
    event.respondWith(
      fetch(req, { cache: 'no-store' })
        .then((res) => {
          if (res && res.ok) {
            const copy = res.clone();
            caches.open(CACHE).then((cache) => cache.put('./', copy)).catch(() => {});
          }
          return res;
        })
        .catch(() =>
          caches.match('./').then((r) => r || caches.match('./index.html'))
        )
    );
    return;
  }

  // Static assets (icons, manifest): cache-first with background fill.
  event.respondWith(
    caches.match(req).then((cached) => {
      if (cached) return cached;
      return fetch(req).then((res) => {
        if (res && res.ok) {
          const copy = res.clone();
          caches.open(CACHE).then((cache) => cache.put(req, copy)).catch(() => {});
        }
        return res;
      });
    })
  );
});
