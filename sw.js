const CACHE_NAME = "oidoclaro-v2-cache-v6";
const CORE_ASSETS = [
  "./",
  "./index.html",
  "./manifest.json",
  "./icons/icon-192.png",
  "./icons/icon-512.png"
];

self.addEventListener("install", (event) => {
  event.waitUntil(
    (async () => {
      const cache = await caches.open(CACHE_NAME);
      await Promise.allSettled(CORE_ASSETS.map((url) => cache.add(url)));

      try {
        const resp = await fetch("./manifest.json", { cache: "no-store" });
        if (resp.ok) {
          const data = await resp.json();
          const banco = data.banco || data;
          const urls = new Set();
          if (banco.babble_archivo) urls.add("./" + banco.babble_archivo);
          for (const item of [...(banco.pares_minimos || []), ...(banco.frases_cotidianas || [])]) {
            if (item.archivo) urls.add("./" + item.archivo);
          }
          await Promise.allSettled(Array.from(urls).map((u) => cache.add(u)));
        }
      } catch (_) {
        // Si falla la red durante la instalación, los MP3 se cachearán bajo demanda.
      }
      await self.skipWaiting();
    })()
  );
});

self.addEventListener("activate", (event) => {
  event.waitUntil(
    (async () => {
      const keys = await caches.keys();
      await Promise.all(
        keys.filter((k) => k !== CACHE_NAME).map((k) => caches.delete(k))
      );
      await self.clients.claim();
    })()
  );
});

self.addEventListener("fetch", (event) => {
  const req = event.request;
  if (req.method !== "GET") return;
  const url = new URL(req.url);
  if (url.origin !== self.location.origin) return;

  const isAudioOrIcon =
    url.pathname.includes("/audios/") || url.pathname.includes("/icons/");

  if (isAudioOrIcon) {
    event.respondWith(
      caches.match(req).then((cached) => {
        if (cached) return cached;
        return fetch(req).then((resp) => {
          if (resp.ok) {
            const copy = resp.clone();
            caches.open(CACHE_NAME).then((c) => c.put(req, copy));
          }
          return resp;
        });
      })
    );
    return;
  }

  // Network-first con fallback a caché para HTML y manifest.json
  event.respondWith(
    fetch(req)
      .then((resp) => {
        if (resp.ok) {
          const copy = resp.clone();
          caches.open(CACHE_NAME).then((c) => c.put(req, copy));
        }
        return resp;
      })
      .catch(() => caches.match(req).then((cached) => cached || caches.match("./index.html")))
  );
});
