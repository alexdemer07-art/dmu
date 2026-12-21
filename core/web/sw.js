// Service worker: офлайн — только оболочка, данные всегда из сети.
//
// Что кэшируем: HTML, модули, манифест, иконки. Что не кэшируем никогда:
// `/api/*` (каталог, лайки, очередь), `/rest/*` (Subsonic), аудио и превью,
// обложки с чужих домов. Причина простая: закэшированный каталог показывал бы
// вчерашние цены и треки, а аудио на VPS не хранится и храниться не будет.
//
// Список путей совпадает с `SHELL_PATHS` из `lib.mjs` — совпадение проверяет
// `core/tests/test_pwa.py`, чтобы оболочка не «потерялась» при переименовании.

const VERSION = 'dmu-shell-v14';
const SHELL = [
  '/',
  '/index.html',
  '/app.mjs',
  '/lib.mjs',
  // `app.mjs` импортирует `cache.mjs`: без него офлайн-страница пустая.
  '/cache.mjs',
  // Счётчик прослушанного импортируется из `app.mjs`: без него страница не стартует.
  '/listen.mjs',
  '/manifest.webmanifest',
  '/icons/icon-192.png',
  '/icons/icon-512.png',
  '/invite.html',
  '/invite.mjs',
];

// Префиксы, которые не кэшируются даже случайно: иначе один неверный `match`
// и сервис начинает отдавать чужие ответы из кэша.
const NEVER_CACHE = ['/api/', '/rest/'];

function isShellPath(pathname) {
  return SHELL.includes(pathname);
}

function isNeverCache(pathname) {
  return NEVER_CACHE.some((prefix) => pathname.startsWith(prefix));
}

self.addEventListener('install', (event) => {
  event.waitUntil(
    caches
      .open(VERSION)
      // По одному, а не `addAll`: один недоступный файл не должен отменять
      // установку целиком — оболочка из остальных всё равно полезна.
      .then((cache) => Promise.all(SHELL.map((path) => cache.add(path).catch(() => null))))
      .then(() => self.skipWaiting()),
  );
});

self.addEventListener('activate', (event) => {
  event.waitUntil(
    caches
      .keys()
      .then((keys) =>
        Promise.all(keys.filter((key) => key !== VERSION).map((key) => caches.delete(key))),
      )
      .then(() => self.clients.claim()),
  );
});

self.addEventListener('fetch', (event) => {
  const request = event.request;
  if (request.method !== 'GET') return;

  const url = new URL(request.url);
  // Чужой origin — это Deezer, обложки и превью. Их кэш только мешает.
  if (url.origin !== self.location.origin) return;
  if (isNeverCache(url.pathname)) return;
  if (!isShellPath(url.pathname)) return;

  event.respondWith(
    caches.match(request).then((cached) => {
      if (cached) return cached;
      return fetch(request)
        .then((response) => {
          // Ответ мог быть ошибкой: такое в кэш не кладём, иначе оно там застрянет.
          if (response && response.ok) {
            const copy = response.clone();
            caches.open(VERSION).then((cache) => cache.put(request, copy)).catch(() => null);
          }
          return response;
        })
        .catch(() => caches.match('/index.html'));
    }),
  );
});
