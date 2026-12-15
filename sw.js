const CACHE_NAME = 'vam-cloud-BLD-20261215-VAM-V3C-FINAL';
const SHELL = ['./', './index.html', './manifest.json', './icon-192.png', './icon-512.png'];
self.addEventListener('install', (e) => {
  self.skipWaiting();
  e.waitUntil(caches.open(CACHE_NAME).then((c) => c.addAll(SHELL)).catch(() => {}));
});
self.addEventListener('activate', (e) => {
  e.waitUntil(caches.keys().then((ks) => Promise.all(ks.filter((k) => k !== CACHE_NAME).map((k) => caches.delete(k)))).then(() => self.clients.claim()));
});
self.addEventListener('fetch', (e) => {
  const url = e.request.url;
  if (e.request.method !== 'GET' || url.includes('script.google.com') || url.includes('version.json')) return;
  e.respondWith(fetch(e.request).then((res) => {
    const cp = res.clone();
    caches.open(CACHE_NAME).then((c) => c.put(e.request, cp)).catch(() => {});
    return res;
  }).catch(() => caches.match(e.request)));
});
