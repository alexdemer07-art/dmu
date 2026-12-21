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
  // `app.mjs` импортирует `cache.mjs`: без него в офлайне страница пустая.
  '/cache.mjs',
  // Счётчик прослушанного: его отсутствие ломает импорт всего `app.mjs`.
  '/listen.mjs',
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

/**
 * Адрес полного трека.
 *
 * Сервер отвечает на `/api/play` готовым путём (`stream`) — его и берём. Для
 * трека из библиотеки id уже наш (`tr_...`), путь собирается сразу. Deezer id
 * без префикса — это чужой id: сначала `/api/play`, адрес придёт от сервера.
 */
export function streamUrl(track) {
  const path = typeof track?.stream === 'string' ? track.stream : '';
  if (path.startsWith('/api/stream/')) return path;

  const id = String(track?.id ?? '').trim();
  if (id.startsWith('tr_') && id.length > 3) return `/api/stream/${encodeURIComponent(id)}`;
  return '';
}

/**
 * Тело запроса `/api/play`: только поля карточки, без служебных.
 *
 * `id` уходит без нашего префикса — сервер приклеит его сам, как и при лайке.
 */
export function trackCard(item) {
  return {
    id: String(item?.id ?? '').replace(/^tr_/, ''),
    title: item?.title || '',
    artist: item?.artist ?? null,
    album: item?.album ?? null,
    duration: item?.duration ?? null,
    explicit: Boolean(item?.explicit),
    cover: item?.cover ?? null,
    preview: item?.preview ?? null,
    source: item?.source || 'deezer',
  };
}

/**
 * Просить ли у браузера постоянное хранилище.
 *
 * Android вычищает IndexedDB сайтов при нехватке места. Скачанные лайки —
 * единственное, что нельзя восстановить мгновенно (трек надо снова найти и
 * скачать), поэтому просим «не выкидывай», как только появляется что терять.
 * Спрашиваем один раз: повторные просьбы после отказа — навязчивость, а решает
 * всё равно браузер.
 */
export function needsPersistentStorage({ supported, persisted, asked, favorites } = {}) {
  if (!supported || persisted || asked) return false;
  return (Number(favorites) || 0) > 0;
}

/**
 * Карточки первых треков для прогрева: сервер заранее ищет их ссылки.
 *
 * `limit` по умолчанию совпадает с `player.WARM_LIMIT` на сервере, но истина
 * там: сервер всё равно обрежет список. Мусор без id прогревать нечем.
 */
export function warmCards(items, limit = 3) {
  const max = Number.isFinite(limit) ? Math.floor(limit) : 0;
  if (max <= 0) return [];
  return (items || [])
    .filter((item) => item && item.id)
    .slice(0, max)
    .map(trackCard);
}

/**
 * Что запускать по клику и в каком порядке.
 *
 * `local` — копия на устройстве (играет без сети), `preview` — 30 секунд Deezer
 * (звук через секунду, пока сервер ищет полный трек), `stream` — полный трек.
 * Превью не заменяет полный, а прикрывает ожидание поиска: молчание на 20 секунд
 * человек читает как «сломалось».
 */
export function playbackPlan(item, hasLocalCopy = false) {
  const steps = [];
  if (hasLocalCopy) steps.push('local');
  if (previewUrl(item)) steps.push('preview');
  steps.push('stream');
  return steps;
}

/**
 * Что играть, если полный трек не отдался: превью и честное сообщение.
 *
 * Откат обязателен: источник может не найтись, а 30 секунд лучше тишины.
 * Второго отката нет — превью уже предел.
 */
export function playbackFallback(track, reason = '') {
  const url = previewUrl(track);
  const why = reason ? ` (${reason})` : '';
  if (!url) {
    return { url: '', message: `Полный трек не играется${why}, и превью для него нет` };
  }
  return { url, message: `Полный трек не играется${why}, включено превью` };
}

/** Ключ трека для сопоставления каталога с библиотекой: артист + название. */
export function trackKey(track) {
  const artist = (track?.artist || '').toLowerCase().trim();
  const title = (track?.title || '').toLowerCase().trim();
  return `${artist}|${title}`;
}

/** `tr_123` / `al_42` / `ar_7` → `123` / `42` / `7`: голый id для Deezer-ручек. */
export function bareId(value) {
  return String(value ?? '').trim().replace(/^(?:tr|al|ar)_/, '');
}

/**
 * Параметры дозаправки волны: лимит, сид трека, станция и исключение уже стоящих
 * в очереди.
 *
 * Сервер понимает и голые Deezer id, и префикс `tr_`; приводим к голым, чтобы
 * один и тот же трек из поиска и из волны не задваивался в `exclude`.
 */
export function waveRequestParams({
  limit = 20,
  seedTrackId = null,
  station = null,
  excludeIds = [],
  excludeLimit = 200,
} = {}) {
  const safeLimit = Number.isFinite(Number(limit)) ? Math.max(1, Math.min(50, Math.floor(Number(limit)))) : 20;
  const params = { limit: safeLimit };
  const seed = bareId(seedTrackId);
  if (/^\d+$/.test(seed)) params.seed_track = seed;
  if (station) params.station = String(station);
  const max = Number.isFinite(Number(excludeLimit)) ? Math.max(0, Math.floor(Number(excludeLimit))) : 200;
  const ids = [...new Set((excludeIds || []).map(bareId).filter(Boolean))];
  if (ids.length) params.exclude = ids.slice(-max || ids.length).join(',');
  return params;
}

/**
 * Доклеивает кусок волны к очереди без повторов: по id и по паре «артист + название».
 * Возвращает новую очередь и только добавленные треки (их же греем на сервере).
 * `allowRepeats` — для станций: когда пул прошёл по кругу, трек из старой части
 * очереди разрешено поставить снова (внутри куска дубли всё равно отбрасываются).
 */
export function mergeTracks(existing, incoming, { allowRepeats = false } = {}) {
  const seenIds = new Set();
  const seenKeys = new Set();
  const tracks = [];
  const added = [];
  const take = (item, intoAdded) => {
    if (!item || typeof item !== 'object') return;
    const id = bareId(item.id);
    const key = trackKey(item);
    if (id && seenIds.has(id)) return;
    if (key !== '|' && seenKeys.has(key)) return;
    if (id) seenIds.add(id);
    if (key !== '|') seenKeys.add(key);
    tracks.push(item);
    if (intoAdded) added.push(item);
  };
  for (const item of Array.isArray(existing) ? existing : []) take(item, false);
  if (allowRepeats) {
    const incomingIds = new Set();
    const incomingKeys = new Set();
    for (const item of Array.isArray(incoming) ? incoming : []) {
      if (!item || typeof item !== 'object') continue;
      const id = bareId(item.id);
      const key = trackKey(item);
      if (id && incomingIds.has(id)) continue;
      if (key !== '|' && incomingKeys.has(key)) continue;
      if (id) incomingIds.add(id);
      if (key !== '|') incomingKeys.add(key);
      tracks.push(item);
      added.push(item);
    }
  } else {
    for (const item of Array.isArray(incoming) ? incoming : []) take(item, true);
  }
  return { tracks, added };
}

/** Пора ли просить следующий кусок волны: до конца очереди осталось `ahead` или меньше. */
export function shouldPrefetchWave(index, length, ahead = 3) {
  if (!Number.isFinite(index) || !Number.isFinite(length)) return false;
  if (index < 0 || length <= 0) return false;
  return length - 1 - index <= Math.max(0, Number(ahead) || 0);
}

/**
 * Ключ любимого трека в локальном хранилище.
 *
 * Основа — `trackKey`, а не id: один и тот же трек приезжает из поиска, волны
 * и лайков с разными id, и любимое не должно задваиваться из-за этого.
 */
export function favoriteKey(track) {
  return trackKey(track);
}

/**
 * Влезет ли копия, не съев последние `reserveRatio` квоты.
 *
 * Резерв — не жадность: браузеру нужно место под собственный кэш и под запись
 * базы, иначе сохранение любимого упирается в квоту в самый неподходящий момент.
 * Граница включающая: ровно `quota - reserve` — ещё можно.
 */
export function favoriteFits(usedBytes, incomingBytes, quotaBytes, reserveRatio = 0.1) {
  const values = [usedBytes, incomingBytes, quotaBytes, reserveRatio];
  if (!values.every((value) => typeof value === 'number' && Number.isFinite(value))) {
    return false;
  }
  if (usedBytes < 0 || incomingBytes < 0 || quotaBytes <= 0) return false;
  if (reserveRatio < 0 || reserveRatio >= 1) return false;

  const limit = quotaBytes - quotaBytes * reserveRatio;
  return usedBytes + incomingBytes <= limit;
}

/**
 * Откуда играть любимый трек: локальная копия важнее потока.
 *
 * `none` — нет ни копии, ни адреса: клиент честно скажет, что играть нечего,
 * а не подставит пустой `src` в `<audio>`.
 */
export function favoriteSource(cachedUrl, streamUrl) {
  if (cachedUrl) return { kind: 'local', url: cachedUrl };
  if (streamUrl) return { kind: 'stream', url: streamUrl };
  return { kind: 'none', url: '' };
}

/**
 * Сколько копий докачивать за один заход.
 *
 * Не «все сразу»: на 1 vCPU каждый поток — это поиск источника и всплеск
 * памяти, а на телефоне — ещё и трафик. Остальные докачаются в следующий
 * заход, когда человек снова откроет приложение.
 */
export const AUTOSAVE_LIMIT = 3;

/**
 * Байт в секунду для оценки размера копии.
 *
 * 320 кбит/с — это 40 000 Б/с; берём 48 000, чтобы теги, заголовки и разброс
 * битрейта не превращали проверку места в формальность.
 */
const COPY_BYTES_PER_SECOND = 48000;

/** Оценка размера копии по длительности. Мусор и пустое — 0 (значит «неизвестно»). */
export function estimateCopySize(duration) {
  if (typeof duration !== 'number' || !Number.isFinite(duration) || duration <= 0) return 0;
  return Math.round(duration * COPY_BYTES_PER_SECOND);
}

/**
 * Можно ли докачивать копии без спроса прямо сейчас.
 *
 * Правило простое: чужой трафик и режим экономии — это решение человека, а не
 * наше. `connection` — `navigator.connection`, которого может не быть (Firefox,
 * Safari): тогда не мешаем и считаем, что сеть обычная.
 */
export function copyDownloadAllowed(connection, online = true) {
  if (online === false) return false;
  if (!connection || typeof connection !== 'object') return true;
  if (connection.saveData) return false;

  const type = String(connection.type || '').toLowerCase();
  if (type === 'cellular' || type === 'none') return false;

  // `effectiveType` — не про тариф, но 2G-канал точно не повод тянуть мегабайты.
  const effective = String(connection.effectiveType || '').toLowerCase();
  return effective !== 'slow-2g' && effective !== '2g';
}

/**
 * Любимые с сервера, копий которых на этом устройстве нет: до `limit` штук.
 *
 * Ключ — `favoriteKey`, а не id: лайк приезжает с сервера с одним id, а из
 * поиска с другим, и сравнение по id докачивало бы одно и то же заново.
 * Офлайн-лайк (`pending:`) пропускается: сервер ещё не дал ему id, качать нечего.
 */
export function missingCopies(likes, cachedKeys, limit = AUTOSAVE_LIMIT) {
  const max = Number.isFinite(limit) ? Math.floor(limit) : AUTOSAVE_LIMIT;
  if (max <= 0) return [];

  const cached = cachedKeys instanceof Set ? cachedKeys : new Set(cachedKeys || []);
  const seen = new Set();
  const plan = [];

  for (const track of Array.isArray(likes) ? likes : []) {
    if (!track || typeof track !== 'object') continue;

    const id = String(track.id ?? '').trim();
    if (!id || id.startsWith('pending:')) continue;

    const key = favoriteKey(track);
    if (!key || key === '|' || cached.has(key) || seen.has(key)) continue;

    seen.add(key);
    plan.push(track);
    if (plan.length >= max) break;
  }

  return plan;
}

/**
 * Ключ действия в очереди офлайн-работы.
 *
 * Для `like` основа — `favoriteKey` трека (артист + название): серверных id без
 * сети нет. Для `unlike` — `track_id`, а если его не передали, тот же ключ.
 * Пустая строка означает «действие бессмысленно»: без ключа его не отправить.
 */
function pendingKey(action) {
  if (!action || typeof action !== 'object') return '';
  if (action.action !== 'like' && action.action !== 'unlike') return '';

  const fromTrack =
    action.track && typeof action.track === 'object' ? favoriteKey(action.track) : '';
  // Пустой трек даёт '|' — это не ключ, а «ничего не передали».
  if (fromTrack && fromTrack !== '|') return fromTrack;

  const fromId = typeof action.track_id === 'string' ? action.track_id.trim() : '';
  return fromId;
}

/**
 * Ставит действие в очередь офлайн-работы. Возвращает новый массив.
 *
 * Противоположные действия гасят друг друга в обе стороны: лайк ставится,
 * когда сервер ещё не знает о треке, поэтому `like + unlike` — это «ничего не
 * произошло», а не «сначала лайкни, потом разлайкай». Тот же смысл у обратного
 * порядка: отложенный `unlike` отменяется новым `like`, и слать нечего.
 */
export function enqueuePending(queue, action) {
  const base = Array.isArray(queue) ? queue.filter((item) => pendingKey(item)) : [];
  const key = pendingKey(action);
  if (!key) return base;

  const index = base.findIndex((item) => pendingKey(item) === key);
  if (index < 0) return [...base, action];

  const existing = base[index];
  if (existing.action !== action.action) {
    return base.filter((_, position) => position !== index);
  }
  // То же действие уже стоит — дубль на сервер не нужен.
  return base;
}

/** Сколько в очереди действий, которые действительно можно отправить. */
export function pendingCount(queue) {
  return Array.isArray(queue) ? queue.filter((item) => pendingKey(item)).length : 0;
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
    const count = item.tracks ?? item.songCount;
    const parts = [item.artist, item.year, count ? `${count} трек.` : ''];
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

/** Отчёт по импорту из Яндекса одним действием: забрали, нашли, добавили, в очереди. */
export function summarizeYandexImport(result) {
  const lines = Number(result?.lines) || 0;
  const resolved = Number(result?.resolved) || 0;
  const added = Number(result?.added) || 0;
  const queued = Number(result?.queued) || 0;
  const missed = Number.isFinite(Number(result?.missed))
    ? Math.max(0, Number(result.missed))
    : Math.max(0, lines - resolved);
  return {
    lines,
    resolved,
    added,
    queued,
    missed,
    text:
      `Забрано ${lines}, найдено ${resolved}, добавлено ${added}, в очереди ${queued}` +
      (missed > 0 ? `, не найдено ${missed}` : ''),
  };
}

/**
 * Что можно поставить в очередь: любой трек, у которого есть id.
 *
 * Раньше требовалось превью — и тогда полтрека каталога было «нельзя играть».
 * Теперь сервер сам достаёт полный трек (`/api/play` → `/api/stream`), а превью
 * стало запасным вариантом, а не условием.
 */
export function playableQueue(items) {
  return (items || []).filter((item) => Boolean(item && (item.id || item.stream)));
}
