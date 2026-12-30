// Service worker for the installable app. It only makes the site installable: nothing is stored for
// offline use (owner's rule, 30 Dec 2026). Every page is fetched fresh from the network and checked
// against the server each time, so the installed app always shows the newest version, ads included.
// Without a connection it shows a short "you're offline" message, never an old page.
// Other requests (images, ads, analytics, videos, forms) are left to the browser.
self.addEventListener('install', () => self.skipWaiting());
self.addEventListener('activate', (e) => {
  e.waitUntil((async () => {
    for (const k of await caches.keys()) await caches.delete(k);   // removes anything an earlier version kept
    await self.clients.claim();
  })());
});

const OFFLINE = '<!doctype html><html lang="en"><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">' +
  '<title>Offline</title><body style="margin:0;display:grid;place-items:center;min-height:100vh;font:17px/1.5 system-ui,sans-serif;background:#1D2733;color:#fff;text-align:center;padding:24px">' +
  '<div><h1 style="font-size:22px">You are offline</h1><p>Home Cost Pulse needs an internet connection. Check your connection and try again.</p><p><a href="" style="color:#fff">Try again</a></p></div>';

self.addEventListener('fetch', (e) => {
  if (e.request.mode !== 'navigate' || e.request.method !== 'GET') return;
  e.respondWith(fetch(e.request, { cache: 'no-cache' }).catch(() =>
    new Response(OFFLINE, { status: 503, headers: { 'Content-Type': 'text/html; charset=utf-8', 'Cache-Control': 'no-store' } })));
});
