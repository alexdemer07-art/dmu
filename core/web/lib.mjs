// Чистые функции веб-клиента. Никакого DOM — чтобы это можно было тестировать.

export const API_VERSION = '1.15.0';
export const CLIENT_NAME = 'web';

/** Методы, которые не меняют состояние: CSRF-заголовок им не нужен. */
export const SAFE_METHODS = ['GET', 'HEAD', 'OPTIONS'];

/**
 * Собирает адрес запроса к `/api` для браузера, который уже вошёл.
 *
 * Пароля здесь нет и быть не должно: браузер прикладывает HttpOnly-cookie сам,
 * а `u`/`p` остались только для Subsonic-клиентов (`buildUrl` ниже).
 */
export function apiUrl(path, params = {}) {
  const qs = new URLSearchParams();
  for (const [key, value] of Object.entries(params)) {
    if (value === undefined || value === null) continue;
    qs.set(key, String(value));
  }
  const suffix = qs.toString();
  return suffix ? `/api/${path}?${suffix}` : `/api/${path}`;
}

/**
 * Адрес 30-секундного превью.
 *
 * Сервер разрешает свежий токен Deezer по id: сам `preview` из каталога живёт
 * около 15 минут, а кэш каталога — час, поэтому прямая ссылка уже мертва.
 */
export function previewUrl(track) {
  const id = String(track?.id ?? '').replace(/^tr_/, '');
  if (/^\d+$/.test(id)) return `/api/preview?track_id=${id}`;
  return track?.preview || '';
}

/**
 * Пути оболочки приложения: их можно класть в офлайн-кэш.
 *
 * Список тот же, что в `sw.js` (совпадение проверяет pytest). Данные сюда не
 * попадают никогда: закэшированный `/api/search` показывал бы вчерашний каталог,
 * а `/rest/stream` — тянул бы аудио через сервер.
 */
export const SHELL_PATHS = Object.freeze([
  '/',
  '/index.html',
  '/app.mjs',
  '/lib.mjs',
  '/manifest.webmanifest',
  '/icons/icon-192.png',
  '/icons/icon-512.png',
  '/invite.html',
  '/invite.mjs',
]);

/** Путь относится к оболочке (а не к данным): только такое можно кэшировать. */
export function isShellPath(path) {
  return SHELL_PATHS.includes(String(path));
}

/** Нужен ли CSRF-заголовок: да для любого не-GET запроса. */
export function needsCsrf(method = 'GET') {
  return !SAFE_METHODS.includes(String(method).toUpperCase());
}

/** Заголовки запроса: CSRF добавляется только там, где сервер его требует. */
export function requestHeaders(method = 'GET', extra = {}) {
  return needsCsrf(method) ? { 'X-DMU-CSRF': '1', ...extra } : { ...extra };
}

/**
 * Код приглашения из пути `/invite/<code>`. Пустая строка — если пути нет:
 * страница регистрации тогда честно скажет, что ссылка битая.
 */
export function inviteCodeFromPath(pathname = '') {
  const match = /^\/invite\/([^/?#]+)\/?$/.exec(String(pathname));
  return match ? decodeURIComponent(match[1]) : '';
}

/**
 * Текст ошибки из ответа сервера. `/api` отвечает Subsonic-конвертом,
 * `/api/auth/*` — тем же конвертом, но CSRF — обычным JSON с `error`.
 */
export function errorMessage(data, fallback = 'Ошибка сервера') {
  if (!data) return fallback;
  const sr = data['subsonic-response'];
  if (sr?.error?.message) return sr.error.message;
  if (typeof data.error === 'string' && data.error) return data.error;
  return fallback;
}

/** Запрос упал из-за отсутствия/протухания сессии, а не из-за данных. */
export function isAuthFailure(response, data) {
  if (response?.status === 401) return true;
  // 10 — «нет параметра u» (браузер пришёл без cookie), 40 — сессия не подошла.
  // Для формы входа это одно и то же: пароль нужен.
  const code = data?.['subsonic-response']?.error?.code;
  return code === 10 || code === 40;
}

/**
 * Собирает адрес запроса. Параметры идут в один URLSearchParams:
 * ручная склейка "path?q=x" + "?u=..." уже один раз сломала вход.
 *
 * Осталось для Subsonic-совместимости: Tempus и сторонние клиенты ходят
 * с `u`/`p`/`t`+`s` в query string. Веб этим больше не пользуется.
 */
export function buildUrl(creds, path, params = {}) {
  const qs = new URLSearchParams({
    u: creds.u,
    p: creds.p,
    v: API_VERSION,
    c: CLIENT_NAME,
    f: 'json',
  });
  for (const [key, value] of Object.entries(params)) {
    if (value === undefined || value === null) continue;
    qs.set(key, String(value));
  }
  return `/api/${path}?${qs}`;
}

/** Ключ трека для сопоставления каталога с библиотекой: артист + название. */
export function trackKey(track) {
  const artist = (track?.artist || '').toLowerCase().trim();
  const title = (track?.title || '').toLowerCase().trim();
  return `${artist}|${title}`;
}

/** Секунды → "3:44". Мусор и пустое — пустая строка. */
export function formatDuration(seconds) {
  if (!Number.isFinite(seconds) || seconds <= 0) return '';
  const total = Math.round(seconds);
  const minutes = Math.floor(total / 60);
  return `${minutes}:${String(total % 60).padStart(2, '0')}`;
}

/** Человеческое описание строки списка. */
export function subtitleFor(item, tab, fmt = formatDuration) {
  if (tab === 'albums') {
    const parts = [item.artist, item.year, item.tracks ? `${item.tracks} трек.` : ''];
    return parts.filter(Boolean).join(' · ');
  }
  if (tab === 'artists') {
    const parts = [
      item.albums ? `${item.albums} альбомов` : '',
      item.fans ? `${item.fans} слушателей` : '',
    ];
    return parts.filter(Boolean).join(' · ');
  }
  return [item.artist, item.album, fmt(item.duration)].filter(Boolean).join(' · ');
}

/** Какие строки из результата подбора можно ставить в очередь. */
export function pickMatched(results) {
  return (results || []).filter((item) => item?.matched && item?.track).map((item) => item.track);
}

/** Короткий отчёт по подбору: сколько нашли, сколько нет. */
export function summarizeResolve(result) {
  const total = Number(result?.total) || 0;
  const matched = Number(result?.matched) || 0;
  return {
    total,
    matched,
    notFound: Math.max(0, total - matched),
    text: `Разобрано ${total}, найдено ${matched}` + (total - matched > 0 ? `, не найдено ${total - matched}` : ''),
  };
}

/** Отчёт по импорту в библиотеку. */
export function summarizeCommit(result) {
  const added = Number(result?.added) || 0;
  const queued = Number(result?.queued) || 0;
  return { added, queued, text: `Добавлено ${added}, в очереди ${queued}` };
}

/** Какие строки можно проиграть: только те, у кого есть превью. */
export function playableQueue(items) {
  return (items || []).filter((item) => Boolean(item?.preview));
}
