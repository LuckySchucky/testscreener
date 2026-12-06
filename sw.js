const CACHE_NAME = 'alphapulse-pwa-v3';
const STATIC_ASSETS = [
  './',
  './index.html',
  './rueckblick.html',
  './manifest.json',
  './icon-192.svg',
  './icon-512.svg'
];

// Diese Dateien werden immer zuerst vom Netz geholt (Offline-Fallback aus dem Cache)
const NETWORK_FIRST = ['data.json', 'backtest.json', 'themes.json'];

self.addEventListener('install', (event) => {
  event.waitUntil(
    caches.open(CACHE_NAME).then((cache) => cache.addAll(STATIC_ASSETS))
  );
  self.skipWaiting();
});

self.addEventListener('activate', (event) => {
  event.waitUntil(
    caches.keys().then((keys) =>
      Promise.all(keys.filter((k) => k !== CACHE_NAME).map((k) => caches.delete(k)))
    )
  );
  self.clients.claim();
});

self.addEventListener('fetch', (event) => {
  if (event.request.method !== 'GET') return;
  const url = new URL(event.request.url);
  const nf = NETWORK_FIRST.find((name) => url.pathname.endsWith('/' + name) || url.pathname === '/' + name);

  // Network-First für Daten, damit Kurse, Signale und Auswertung frisch bleiben
  if (nf) {
    const key = './' + nf;
    event.respondWith(
      fetch(event.request)
        .then((response) => {
          if (response && response.status === 200) {
            const clone = response.clone();
            caches.open(CACHE_NAME).then((cache) => cache.put(key, clone));
          }
          return response;
        })
        .catch(() => caches.match(key))
    );
    return;
  }

  // Stale-While-Revalidate für App-Shell
  event.respondWith(
    caches.match(event.request).then((cached) => {
      const fetchPromise = fetch(event.request)
        .then((networkResp) => {
          if (networkResp && networkResp.status === 200) {
            const clone = networkResp.clone();
            caches.open(CACHE_NAME).then((cache) => cache.put(event.request, clone));
          }
          return networkResp;
        })
        .catch(() => cached);
      return cached || fetchPromise;
    })
  );
});
