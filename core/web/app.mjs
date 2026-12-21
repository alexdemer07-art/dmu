// Обвязка интерфейса. Логика — в lib.mjs (там же её тесты), здесь только DOM.

import {
  AUTOSAVE_LIMIT,
  apiUrl,
  bareId,
  copyDownloadAllowed,
  enqueuePending,
  errorMessage,
  estimateCopySize,
  favoriteFits,
  favoriteKey,
  formatDuration,
  isAuthFailure,
  mergeTracks,
  missingCopies,
  needsPersistentStorage,
  pickMatched,
  playbackFallback,
  playbackPlan,
  playableQueue,
  previewUrl,
  requestHeaders,
  shouldPrefetchWave,
  streamUrl,
  subtitleFor,
  summarizeCommit,
  summarizeResolve,
  summarizeYandexImport,
  trackCard,
  trackKey,
  warmCards,
  waveRequestParams,
} from './lib.mjs';
import { deleteFavorite, getFavorite, listFavorites, putFavorite } from './cache.mjs';
import { createMeter } from './listen.mjs';

const $ = (id) => document.getElementById(id);

const state = {
  tab: 'home',
  data: { home: [], tracks: [], wave: [], artists: [], likes: [] },
  liked: new Map(), // ключ трека → id в библиотеке
  queue: [],
  index: -1,
  // Подэкран «артист» / «альбом» поверх вкладки; back — куда вернуться.
  subview: null,
  homeLoading: false,
  searching: false,
  // Волна — бесконечная: дозаправляем очередь кусками, помня контекст.
  waveMode: { active: false, seedTrackId: null, station: null, loading: false },
};

const audio = $('audio');
const fmt = formatDuration;
const keyOf = trackKey;

/** Ошибка, после которой нужно показать форму входа, а не тост. */
class AuthRequired extends Error {}

/**
 * Замер прослушанного времени для дашборда владельца.
 *
 * Отправка нарочно «выстрелил и забыл»: замер — побочный эффект, и его сбой
 * не должен ни показывать тост, ни останавливать музыку. Считается только
 * реально проигранное медиавремя, а не открытая вкладка (см. `listen.mjs`).
 */
const meter = createMeter({
  send: (packet) => api('listens', { method: 'POST', body: packet }).catch(() => {}),
});

async function api(path, options = {}) {
  const method = (options.method || 'GET').toUpperCase();
  const init = {
    method,
    // Cookie сессии прикладывается только к своему origin — так и задумано.
    credentials: 'same-origin',
    headers: requestHeaders(method, options.body ? { 'Content-Type': 'application/json' } : {}),
  };
  if (options.body) init.body = JSON.stringify(options.body);

  const response = await fetch(apiUrl(path, options.params), init);
  if (response.status === 403) {
    // Единственный 403 в API — отсутствующий CSRF-заголовок.
    throw new Error('Сервер отклонил запрос (CSRF). Обнови страницу и попробуй снова');
  }

  let data = null;
  try {
    data = await response.json();
  } catch {
    throw new Error('Сервер ответил не JSON');
  }

  if (isAuthFailure(response, data)) {
    showLogin();
    throw new AuthRequired('Нужно войти');
  }

  const sr = data['subsonic-response'];
  if (sr) {
    if (sr.status === 'failed') throw withCode(errorMessage(data), sr.error?.code);
    return sr;
  }
  if (data.status === 'failed') throw withCode(errorMessage(data), data.error?.code);
  return data;
}

/** Ошибка API с кодом Subsonic: по нему очередь решает, повторять действие или нет. */
function withCode(message, code) {
  const error = new Error(message);
  error.code = typeof code === 'number' ? code : null;
  return error;
}

let toastTimer;
function toast(text) {
  const el = $('toast');
  el.textContent = text;
  el.classList.add('on');
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => el.classList.remove('on'), 2800);
}

function showLogin() {
  $('login').classList.add('on');
}

function hideLogin() {
  $('login').classList.remove('on');
}

function render() {
  const list = $('list');
  const empty = $('empty');
  const importPanel = $('import');
  const crumbs = $('crumbs');

  if (state.tab === 'import' && !state.subview) {
    importPanel.style.display = 'block';
    list.style.display = 'none';
    empty.style.display = 'none';
    crumbs.style.display = 'none';
    return;
  }
  importPanel.style.display = 'none';
  list.innerHTML = '';

  if (state.subview) {
    crumbs.style.display = 'flex';
    $('crumbTitle').textContent = state.subview.title || '';
    renderSubview(list, empty);
    return;
  }
  crumbs.style.display = 'none';

  if (state.tab === 'home') {
    renderHome(list, empty);
    return;
  }
  if (state.tab === 'search') {
    renderSearch(list, empty);
    return;
  }
  if (state.tab === 'wave') {
    const items = state.data.wave || [];
    if (!items.length) {
      showEmpty(list, empty, 'Волна пуста. Нажми «Волна» ещё раз — каталог мог не ответить.');
      return;
    }
    list.style.display = 'flex';
    empty.style.display = 'none';
    items.forEach((item) =>
      list.appendChild(row(item, 'track', { onPlay: () => playQueue(items, item, { wave: true }) })),
    );
    return;
  }

  const items = state.data[state.tab] || [];
  if (!items.length) {
    showEmpty(
      list,
      empty,
      state.tab === 'likes'
        ? 'Пока пусто. Лайкни трек в поиске — он появится здесь.'
        : 'Введи запрос в поиске сверху.',
    );
    return;
  }
  list.style.display = 'flex';
  empty.style.display = 'none';
  items.forEach((item) =>
    list.appendChild(row(item, 'track', { onPlay: () => playQueue(items, item) })),
  );
}

function showEmpty(list, empty, text) {
  empty.style.display = 'block';
  empty.textContent = text;
  list.style.display = 'none';
  list.innerHTML = '';
}

function sectionTitle(text) {
  const el = document.createElement('div');
  el.className = 'section-title';
  el.textContent = text;
  return el;
}

function renderHome(list, empty) {
  const shelves = state.data.home || [];
  if (!shelves.length) {
    showEmpty(
      list,
      empty,
      state.homeLoading ? 'Загружаю главную…' : 'Главная пуста. Каталог мог не ответить.',
    );
    return;
  }
  empty.style.display = 'none';
  list.style.display = 'block';
  for (const shelf of shelves) {
    const songs = shelf.songs || [];
    if (!songs.length) continue;
    list.appendChild(sectionTitle(shelf.title || 'Полка'));
    const cards = document.createElement('div');
    cards.className = 'cards';
    // Полка-станция («Музыка для работы») играет вечной волной, а не обрывается
    // на последнем из своих 20 треков.
    const station = typeof shelf.key === 'string' && shelf.key.startsWith('mood:')
      ? shelf.key.slice('mood:'.length)
      : null;
    songs.forEach((song) =>
      cards.appendChild(
        trackCardEl(song, {
          onPlay: () => playQueue(songs, song, { station }),
          onWave: () => startWaveFromTrack(song),
        }),
      ),
    );
    list.appendChild(cards);
  }
}

function renderSearch(list, empty) {
  const tracks = state.data.tracks || [];
  const artists = state.data.artists || [];
  if (!tracks.length && !artists.length) {
    if (state.searching) {
      list.innerHTML = '';
      list.style.display = 'none';
      empty.style.display = 'none';
      return;
    }
    showEmpty(
      list,
      empty,
      searchSettled ? 'Ничего не найдено.' : 'Введи запрос в поиске сверху.',
    );
    return;
  }
  empty.style.display = 'none';
  list.style.display = 'flex';
  if (artists.length) {
    list.appendChild(sectionTitle('Исполнители'));
    artists.forEach((artist) =>
      list.appendChild(row(artist, 'artist', { onOpen: () => openArtist(artist) })),
    );
  }
  if (tracks.length) {
    list.appendChild(sectionTitle('Треки'));
    tracks.forEach((track) =>
      list.appendChild(row(track, 'track', { onPlay: () => playQueue(tracks, track) })),
    );
  }
}

function renderSubview(list, empty) {
  const view = state.subview;
  empty.style.display = 'none';
  list.style.display = 'flex';
  if (view.kind === 'artist') {
    const top = view.top || [];
    const albums = view.albums || [];
    const similar = view.similar || [];
    if (top.length) {
      list.appendChild(sectionTitle('Топ треков'));
      top.forEach((track) =>
        list.appendChild(row(track, 'track', { onPlay: () => playQueue(top, track) })),
      );
    }
    if (albums.length) {
      list.appendChild(sectionTitle('Альбомы'));
      albums.forEach((album) =>
        list.appendChild(row(album, 'album', { onOpen: () => openAlbum(album) })),
      );
    }
    if (similar.length) {
      list.appendChild(sectionTitle('Похожие исполнители'));
      similar.forEach((artist) =>
        list.appendChild(row(artist, 'artist', { onOpen: () => openArtist(artist) })),
      );
    }
    if (!top.length && !albums.length && !similar.length) {
      showEmpty(list, empty, 'У артиста пока нет треков.');
    }
    return;
  }
  const tracks = view.tracks || [];
  if (!tracks.length) {
    showEmpty(list, empty, 'В альбоме нет треков.');
    return;
  }
  tracks.forEach((track) =>
    list.appendChild(row(track, 'track', { onPlay: () => playQueue(tracks, track) })),
  );
}

function placeholderCover() {
  return 'data:image/svg+xml,%3Csvg xmlns="http://www.w3.org/2000/svg" width="44" height="44"%3E%3Crect width="44" height="44" fill="%231e222c"/%3E%3C/svg%3E';
}

function coverSrc(item) {
  for (const value of [item?.cover, item?.picture, item?.artistImageUrl, item?.coverArt]) {
    if (typeof value === 'string' && /^https?:\/\//.test(value)) return value;
  }
  return placeholderCover();
}

function attachCover(img, item) {
  img.loading = 'lazy';
  img.alt = '';
  img.src = coverSrc(item);
  // Без сети обложка не придёт: заглушка вместо битой иконки.
  img.onerror = () => {
    img.onerror = null;
    img.src = placeholderCover();
  };
}

function trackCardEl(item, opts = {}) {
  const card = document.createElement('div');
  card.className = 'card';
  const img = document.createElement('img');
  img.className = 'cover';
  attachCover(img, item);
  card.appendChild(img);
  const title = document.createElement('div');
  title.className = 'title';
  title.textContent = item.title || '—';
  card.appendChild(title);
  const sub = document.createElement('div');
  sub.className = 'sub';
  sub.textContent = [item.artist, fmt(item.duration)].filter(Boolean).join(' · ');
  card.appendChild(sub);
  card.addEventListener('click', (event) => {
    if (event.target.closest('.action')) return;
    opts.onPlay?.();
  });
  const actions = document.createElement('div');
  actions.style.cssText = 'display:flex;gap:2px;margin-top:4px';
  const play = document.createElement('button');
  play.className = 'action';
  play.textContent = '▶';
  play.title = 'Слушать';
  play.addEventListener('click', (event) => {
    event.stopPropagation();
    opts.onPlay?.();
  });
  actions.appendChild(play);
  const wave = document.createElement('button');
  wave.className = 'action';
  wave.textContent = '🌊';
  wave.title = 'Волна по треку';
  wave.addEventListener('click', (event) => {
    event.stopPropagation();
    opts.onWave?.();
  });
  actions.appendChild(wave);
  card.appendChild(actions);
  return card;
}

function row(item, kind, opts = {}) {
  const div = document.createElement('div');
  div.className = 'row' + (kind === 'artist' || kind === 'album' ? ' clickable' : '');

  const cover = document.createElement('img');
  cover.className = 'cover';
  attachCover(cover, item);
  div.appendChild(cover);

  const meta = document.createElement('div');
  meta.className = 'meta';

  const title = document.createElement('div');
  title.className = 'title';
  title.textContent = kind === 'artist' ? item.name : kind === 'album' ? item.name || item.title : item.title;
  if (item.explicit) title.appendChild(badge('explicit', 'badge explicit'));
  if (kind === 'track' && item.state === 'pending') title.appendChild(badge('в очереди', 'badge'));
  meta.appendChild(title);

  const sub = document.createElement('div');
  sub.className = 'sub';
  sub.textContent =
    kind === 'artist'
      ? subtitleFor(item, 'artists', fmt)
      : kind === 'album'
        ? subtitleFor(item, 'albums', fmt)
        : [item.artist, item.album, fmt(item.duration)].filter(Boolean).join(' · ');
  meta.appendChild(sub);
  div.appendChild(meta);

  if (kind === 'artist' || kind === 'album') {
    div.addEventListener('click', () => opts.onOpen?.(item));
    return div;
  }

  const play = document.createElement('button');
  play.className = 'action';
  play.textContent = '▶';
  play.title = 'Слушать';
  play.setAttribute('aria-label', 'Слушать');
  play.addEventListener('click', (event) => {
    event.stopPropagation();
    if (opts.onPlay) opts.onPlay();
    else playItem(item);
  });
  div.appendChild(play);

  const wave = document.createElement('button');
  wave.className = 'action';
  wave.textContent = '🌊';
  wave.title = 'Волна по треку';
  wave.setAttribute('aria-label', 'Волна по треку');
  wave.addEventListener('click', (event) => {
    event.stopPropagation();
    startWaveFromTrack(item);
  });
  div.appendChild(wave);

  const albumRef = item.album_id || item.albumId;
  if (albumRef) {
    const album = document.createElement('button');
    album.className = 'action';
    album.textContent = '💿';
    album.title = 'Открыть альбом';
    album.setAttribute('aria-label', 'Открыть альбом');
    album.addEventListener('click', (event) => {
      event.stopPropagation();
      openAlbumById(albumRef, item.album || '');
    });
    div.appendChild(album);
  }

  const likedKey = keyOf(item);
  const isLiked = state.liked.has(likedKey);
  const like = document.createElement('button');
  like.className = 'action' + (isLiked ? ' liked' : '');
  like.textContent = isLiked ? '♥' : '♡';
  like.title = isLiked ? 'Убрать лайк' : 'Лайкнуть и скачать';
  like.setAttribute('aria-label', like.title);
  like.addEventListener('click', (event) => {
    event.stopPropagation();
    toggleLike(item, like, likedKey);
  });
  div.appendChild(like);

  return div;
}

function badge(text, className) {
  const el = document.createElement('span');
  el.className = className;
  el.textContent = text;
  return el;
}

const PENDING_KEY = 'dmu-pending-v1';
let flushing = false;

/** Карточка для очереди: без `preview` — там подписанный токен Deezer. */
function storableTrack(item) {
  const { preview, ...rest } = item || {};
  return rest;
}

/** Очередь офлайн-действий. Битый JSON — это пустая очередь, а не падение. */
function readPending() {
  try {
    const parsed = JSON.parse(localStorage.getItem(PENDING_KEY) || '[]');
    return Array.isArray(parsed) ? parsed : [];
  } catch {
    return [];
  }
}

function writePending(queue) {
  try {
    localStorage.setItem(PENDING_KEY, JSON.stringify(queue));
  } catch {
    // Приватный режим или переполнение: экран уже показывает итог, очередь — нет.
  }
}

/** Сбой именно сети, а не отказ сервера: HTTP-ошибка приходит обычным `Error`. */
function isNetworkFailure(error) {
  if (typeof navigator !== 'undefined' && navigator.onLine === false) return true;
  return error instanceof TypeError;
}

function forgetLikeState(item, likedKey, button) {
  state.liked.delete(likedKey);
  const sentinel = `pending:${favoriteKey(item)}`;
  state.data.likes = (state.data.likes || []).filter(
    (track) => keyOf(track) !== likedKey && track.id !== sentinel,
  );
  if (button) {
    button.textContent = '♡';
    button.classList.remove('liked');
  }
  deleteFavorite(favoriteKey(item)).catch(() => {});
}

async function toggleLike(item, button, likedKey) {
  const existing = state.liked.get(likedKey);
  try {
    if (existing) {
      // Локальный лайк сервер ещё не видел: снимаем через очередь, не по сети.
      if (String(existing).startsWith('pending:')) {
        writePending(
          enqueuePending(readPending(), { action: 'unlike', track: storableTrack(item), track_id: existing }),
        );
        forgetLikeState(item, likedKey, button);
        toast('Лайк убран');
        return;
      }

      await api(`want/${existing}`, { method: 'DELETE' });
      forgetLikeState(item, likedKey, button);
      toast('Лайк убран');
    } else {
      const res = await api('want', {
        method: 'POST',
        body: {
          id: item.id,
          title: item.title,
          artist: item.artist,
          artist_id: item.artist_id,
          album: item.album,
          album_id: item.album_id,
          duration: item.duration,
          explicit: Boolean(item.explicit),
          cover: item.cover,
          preview: item.preview,
          source: item.source || 'deezer',
        },
      });
      state.liked.set(likedKey, res.track_id);
      button.textContent = '♥';
      button.classList.add('liked');
      toast('Лайк поставлен, скачиваю на устройство…');
      // Намеренно без await: лайк уже поставлен, кнопка должна остаться живой.
      saveFavoriteCopy(item, res.track_id);
    }
  } catch (err) {
    if (err instanceof AuthRequired || !isNetworkFailure(err)) {
      toast(err.message);
      return;
    }
    // Сеть пропала: действие в очередь, экран отвечает сразу.
    if (existing) {
      writePending(
        enqueuePending(readPending(), {
          action: 'unlike',
          track: storableTrack(item),
          track_id: existing,
        }),
      );
      forgetLikeState(item, likedKey, button);
      toast('Нет сети: убрал локально');
    } else {
      const sentinel = `pending:${favoriteKey(item)}`;
      writePending(
        enqueuePending(readPending(), { action: 'like', track: storableTrack(item) }),
      );
      state.liked.set(likedKey, sentinel);
      state.data.likes = [ { ...item, id: sentinel, pending: true }, ...(state.data.likes || []) ];
      button.textContent = '♥';
      button.classList.add('liked');
      toast('Нет сети: лайк сохранён, отправлю позже');
    }
  }
}

/** Отправляет одно действие. Возвращает id трека для like, '' для unlike. */
async function sendPending(action) {
  if (action.action === 'unlike') {
    try {
      await api(`want/${action.track_id}`, { method: 'DELETE' });
    } catch (err) {
      // 70 — «трека нет»: значит и лайка на сервере нет, цель достигнута.
      if (err.code !== 70) throw err;
    }
    return '';
  }
  const res = await api('want', { method: 'POST', body: trackCard(action.track) });
  return res.track_id || '';
}

/**
 * Досылает офлайн-очередь по порядку. Останавливается на сети/авторизации:
 * остаток останется до следующего раза.
 */
async function flushPending() {
  if (flushing || navigator.onLine === false) return;

  let queue = readPending();
  if (!queue.length) return;

  flushing = true;
  try {
    while (queue.length) {
      const action = queue[0];
      let trackId = '';
      try {
        trackId = await sendPending(action);
      } catch (err) {
        if (err instanceof AuthRequired || isNetworkFailure(err)) break;
        // Сервер отказал по существу: держать такое действие вечно нельзя.
        queue = queue.slice(1);
        writePending(queue);
        continue;
      }
      queue = queue.slice(1);
      writePending(queue);
      if (action.action === 'like' && action.track && trackId) {
        saveFavoriteCopy(action.track, trackId);
      }
    }
  } finally {
    flushing = false;
  }

  // Сентинелы отправленных лайков больше не нужны; оставшиеся — живут.
  const waiting = new Set(queue.filter((action) => action.track).map((a) => keyOf(a.track)));
  for (const [key, id] of [...state.liked]) {
    if (String(id).startsWith('pending:') && !waiting.has(key)) state.liked.delete(key);
  }

  await loadLikes();
  render();
}

/** Есть ли место под копию, оставив браузеру резерв (см. `favoriteFits`). */
async function hasRoomFor(size) {
  const storage = navigator.storage;
  if (!storage || typeof storage.estimate !== 'function') {
    // Браузер не умеет считать место: отказать хуже, чем попробовать сохранить.
    return true;
  }
  const { usage = 0, quota = 0 } = await storage.estimate();
  return favoriteFits(usage, size, quota);
}

/**
 * Скачивает полную копию трека и кладёт её в IndexedDB.
 *
 * Лайк к этому моменту уже стоит: любая ошибка здесь — это тост, а не откат
 * лайка. Копия нужна, чтобы любимый трек играл без сети.
 *
 * `quiet` — для докачки пачкой: три тоста подряд читать невозможно, итог
 * сообщает вызывающий. Возвращает `true`, только если копия действительно лежит
 * в базе.
 */
async function saveFavoriteCopy(item, trackId, { quiet = false } = {}) {
  const say = (text) => {
    if (!quiet) toast(text);
  };

  try {
    const key = favoriteKey(item);
    const existing = await getFavorite(key);
    // Запись без аудио — не копия: её надо дополнить, а не считать готовой.
    if (existing && existing.blob) {
      say('Копия уже сохранена на устройство');
      return true;
    }

    // Cookie сессии прикладывается сама: `credentials` по умолчанию same-origin,
    // но здесь это важное условие, поэтому пишем явно.
    const response = await fetch(`/api/stream/${trackId}`, { credentials: 'same-origin' });
    if (!response.ok) throw new Error(`сервер ответил ${response.status}`);
    const contentType = (response.headers.get('content-type') || '').toLowerCase();
    if (!contentType.startsWith('audio/')) throw new Error('пришёл не звук');

    const blob = await response.blob();
    if (!(await hasRoomFor(blob.size))) {
      say('Мало места: лайк сохранён, копия не поместилась');
      return false;
    }

    await putFavorite({
      key,
      track: item,
      blob,
      size: blob.size,
      addedAt: Date.now(),
    });
    say('Сохранено на устройство');
    return true;
  } catch {
    say('Лайк поставлен, но сохранить не вышло');
    return false;
  }
}

let filling = false;

const PERSIST_KEY = 'dmu-persist-asked-v1';

/**
 * Просит браузер не вычищать скачанные копии при нехватке места.
 *
 * Android без этого считает IndexedDB сайта временными данными и может удалить
 * их молча — человек теряет офлайн-библиотеку. Просим один раз, когда есть что
 * терять; отказ запоминаем, чтобы не приставать при каждом запуске.
 */
async function ensurePersistentStorage(favorites) {
  const storage = navigator.storage;
  const supported = Boolean(storage && typeof storage.persist === 'function');

  let persisted = false;
  try {
    persisted = supported && (await storage.persisted());
  } catch {
    persisted = false;
  }

  let asked = false;
  try {
    asked = localStorage.getItem(PERSIST_KEY) === '1';
  } catch {
    asked = true; // приватный режим: спросить негде запомнить, значит не просим
  }

  if (!needsPersistentStorage({ supported, persisted, asked, favorites })) return;

  try {
    if (await storage.persist()) localStorage.setItem(PERSIST_KEY, '1');
  } catch {
    // Не критично: копии работают, просто система вправе их вытеснить.
  }
}

/** Сеть, о которой браузер готов рассказать: у Firefox и Safari такого API нет. */
function connectionInfo() {
  return navigator.connection || navigator.mozConnection || navigator.webkitConnection || null;
}

/**
 * Докачивает любимое, поставленное на другом устройстве.
 *
 * Лайк живёт на сервере, копия — на устройстве, поэтому телефон узнаёт о
 * вчерашнем лайке с ПК только здесь. Ограничения осознанные: не больше
 * `AUTOSAVE_LIMIT` за заход, только при месте под копию и никогда на мобильном
 * трафике без спроса — иначе «синхронизация» тихо съест гигабайты.
 */
async function fillMissingCopies() {
  if (filling) return;
  if (!copyDownloadAllowed(connectionInfo(), navigator.onLine !== false)) return;

  filling = true;
  try {
    let entries = [];
    try {
      entries = await listFavorites();
    } catch {
      return; // IndexedDB недоступен: докачивать некуда.
    }

    // Копия — это запись с аудио: `size` есть только у неё, метаданные весят 0.
    const cached = new Set(
      entries.filter((entry) => Number(entry.size) > 0).map((entry) => entry.key),
    );
    const plan = missingCopies(state.data.likes, cached, AUTOSAVE_LIMIT);
    if (!plan.length) return;

    let saved = 0;
    for (const track of plan) {
      const trackId = state.liked.get(keyOf(track));
      if (!trackId || String(trackId).startsWith('pending:')) continue;

      // Оценка до скачивания: узнать настоящий размер — это уже потраченный трафик.
      if (!(await hasRoomFor(estimateCopySize(track.duration)))) {
        toast('Мало места: копии любимого не докачиваю');
        break;
      }
      if (await saveFavoriteCopy(track, trackId, { quiet: true })) saved += 1;
    }

    if (saved) toast(`Докачано на устройство: ${saved}`);
  } finally {
    filling = false;
  }
}

async function openArtist(artist) {
  try {
    const res = await api(`artist/${bareId(artist.id)}`);
    state.subview = {
      kind: 'artist',
      title: res.artist?.name || artist.name || '',
      artist: res.artist || artist,
      albums: res.albums || [],
      top: res.top || [],
      similar: res.similar || [],
      back: state.subview || null,
    };
    render();
    window.scrollTo({ top: 0, behavior: 'smooth' });
  } catch (err) {
    toast(err.message);
  }
}

async function openAlbum(album) {
  await openAlbumById(album?.id, album?.name || album?.title || '');
}

async function openAlbumById(rawId, fallbackTitle = '') {
  const id = bareId(rawId);
  if (!/^\d+$/.test(id)) {
    toast('Альбом не найден');
    return;
  }
  try {
    const res = await api(`album/${id}`);
    const back = state.subview?.kind === 'artist' ? state.subview : state.subview?.back || null;
    const album = res.album || {};
    state.subview = {
      kind: 'album',
      title: album.title || album.name || fallbackTitle || 'Альбом',
      album,
      tracks: res.tracks || [],
      back,
    };
    render();
    window.scrollTo({ top: 0, behavior: 'smooth' });
  } catch (err) {
    toast(err.message);
  }
}

function sourceForCurrentView() {
  if (state.subview?.kind === 'album') return state.subview.tracks || [];
  return state.data[state.tab] || state.data.tracks || [];
}

async function playQueue(items, item, { wave = false, seedTrackId = null, station = null } = {}) {
  // В очередь идут все треки: полный файл сервер достанет сам, превью — запас.
  state.queue = playableQueue(items);
  state.index = state.queue.findIndex(
    (track) =>
      (track.id && item.id && bareId(track.id) === bareId(item.id)) || keyOf(track) === keyOf(item),
  );
  if (state.index < 0) {
    state.queue = [item];
    state.index = 0;
  }
  const endless = Boolean(wave || station);
  state.waveMode = {
    active: endless,
    seedTrackId: wave ? seedTrackId : null,
    station: station || null,
    loading: false,
  };
  if (wave && state.tab === 'wave' && !state.subview) state.data.wave = state.queue.slice();
  await startTrack(item);
  maybePrefetchWave();
}

async function playItem(item) {
  const wave = state.tab === 'wave' && !state.subview;
  await playQueue(sourceForCurrentView(), item, { wave });
}

async function startWaveFromTrack(item) {
  const seed = bareId(item.id);
  if (!/^\d+$/.test(seed)) {
    toast('Для этого трека волна недоступна');
    return;
  }
  state.subview = null;
  state.tab = 'wave';
  state.data.wave = [item];
  syncTabs();
  state.queue = [item];
  state.index = 0;
  state.waveMode = { active: true, seedTrackId: seed, station: null, loading: false };
  render();
  await startTrack(item);
  maybePrefetchWave();
}

function maybePrefetchWave() {
  if (!state.waveMode.active) return;
  if (!shouldPrefetchWave(state.index, state.queue.length, 4)) return;
  ensureWaveChunk().catch(() => {});
}

/** Дозаправка бесконечной волны: тот же контекст (сид трека или персональная). */
async function ensureWaveChunk() {
  const mode = state.waveMode;
  if (!mode.active || mode.loading) return false;
  mode.loading = true;
  try {
    const params = waveRequestParams({
      limit: 20,
      seedTrackId: mode.seedTrackId,
      station: mode.station,
      excludeIds: state.queue.map((track) => track.id),
    });
    const res = await api('wave', { params });
    const { tracks, added } = mergeTracks(state.queue, res.tracks || [], {
      allowRepeats: Boolean(mode.station),
    });
    state.queue = tracks;
    if (state.tab === 'wave' && !state.subview) {
      state.data.wave = tracks.slice();
      if (added.length) render();
    }
    if (added.length) warmWave(added);
    return added.length > 0;
  } catch (err) {
    if (err instanceof AuthRequired) throw err;
    toast(err.message);
    return false;
  } finally {
    mode.loading = false;
  }
}

let current = null;
/** Blob URL локальной копии: его нужно отзывать, иначе память течёт. */
let objectUrl = null;

function clearObjectUrl() {
  if (!objectUrl) return;
  URL.revokeObjectURL(objectUrl);
  objectUrl = null;
}

// Уход со страницы — последняя точка, где старый blob ещё можно освободить.
window.addEventListener('beforeunload', clearObjectUrl);

// И последняя точка, где можно отдать накопленный замер. `pagehide` вызывается
// и при закрытии вкладки, и при уходе в фон на телефоне; `keepalive` запроса
// здесь не нужен — обычный fetch успевает уйти до выгрузки на практике, а его
// потеря в худшем случае стоит нескольких секунд статистики.
window.addEventListener('pagehide', () => {
  meter.pause();
  meter.flush();
});

function showPlayer(item) {
  $('player').classList.add('on');
  $('ptitle').textContent = item.title;
  $('pcover').onerror = () => {
    $('pcover').onerror = null;
    $('pcover').src = placeholderCover();
  };
  $('pcover').src = item.cover || placeholderCover();
  $('ptoggle').textContent = '⏸';
}

function subtitleNow(item) {
  return [item.artist, item.album].filter(Boolean).join(' · ');
}

/**
 * Играет трек по порядку: превью (сразу) → локальная копия → полный поток.
 *
 * Порядок запуска важен не для UX, а для браузера: первый `play()` обязан
 * случиться в том же тике, что и касание. Любой `await` до него (чтение
 * IndexedDB, запрос к серверу) «сжигает» жест, и на телефоне звук молча
 * блокируется — ровно это и выглядело как «нажал, а ничего не играет».
 */
async function startTrack(item) {
  current = item;
  // Новый трек — новый замер: остаток предыдущего уходит с его же id.
  meter.switchTo(item?.id);
  showPlayer(item);
  clearObjectUrl();
  stopWarm();
  audio.dataset.stage = '';

  // 0. Звук сразу: превью, пока не знаем, есть ли копия и найдётся ли трек.
  const previewed = playbackPlan(item)[0] === 'preview' && startPreview(item);
  if (!previewed) $('psub').textContent = 'ищу трек…';

  // 1. Любимый трек с копией на устройстве важнее превью: играет без сети.
  let local = null;
  try {
    local = await getFavorite(favoriteKey(item));
  } catch {
    // IndexedDB недоступен (приватный режим) — это не повод не играть.
    local = null;
  }
  if (current !== item) return;

  if (local && local.blob) {
    objectUrl = URL.createObjectURL(local.blob);
    audio.dataset.stage = 'local';
    $('psub').textContent = `${subtitleNow(item)} · офлайн-копия`;
    audio.src = objectUrl;
    playOrAsk();
    toast('Играет офлайн-копия');
    return;
  }

  if (previewed) {
    prepareFull(item);
    return;
  }

  await playStream(item);
}

/**
 * Запускает звук и, если браузер не дал, честно просит ещё одно касание.
 *
 * Молчаливое `.catch(() => {})` — худшее, что можно сделать: человек видит
 * «нажал и тишина» и не понимает, что от него хотят.
 */
function playOrAsk() {
  const attempt = audio.play();
  if (!attempt || typeof attempt.catch !== 'function') return;
  attempt.catch((error) => {
    const blocked = error && (error.name === 'NotAllowedError' || error.name === 'AbortError');
    if (!blocked) return;
    $('psub').textContent = 'нажми на плеер ещё раз: браузер ждёт касания';
    toast('Браузер заблокировал звук: нажми ещё раз');
  });
}

/**
 * Второй элемент, который тянет полный трек, пока играет превью.
 * `stopWarm()` освобождает его соединение: держать два потока незачем.
 */
let warm = null;

function stopWarm() {
  if (!warm) return;
  try {
    warm.pause();
    warm.removeAttribute('src');
    warm.load();
  } catch {
    // Элемент мог быть уже выброшен браузером — важен сам факт освобождения.
  }
  warm = null;
}

/** Превью в основном плеере: звук без ожидания поиска и без потери касания. */
function startPreview(item) {
  const url = previewUrl(item);
  if (!url) return false;
  audio.dataset.stage = 'preview';
  $('psub').textContent = `${subtitleNow(item)} · превью, ищу полный трек…`;
  audio.src = url;
  playOrAsk();
  return true;
}

/** Просит у сервера полный трек и подменяет превью, когда тот готов. */
async function prepareFull(item) {
  try {
    const card = await api('play', { method: 'POST', body: trackCard(item) });
    if (current !== item) return;
    // Сервер дал настоящий id каталога: накопленное переезжает на него, чтобы
    // трек из поиска (id Deezer) попал в топ с человеческим названием.
    meter.retarget(card?.track_id);
    const url = streamUrl(card);
    if (!url) throw new Error('сервер не дал адрес трека');
    swapWhenReady(item, url);
  } catch (err) {
    if (current !== item) return;
    // Превью уже играет: объясняем, почему полного не будет, и не мешаем слушать.
    if (audio.dataset.stage === 'preview') $('psub').textContent = subtitleNow(item);
    toast(`Полный трек не играется (${err.message}), включено превью`);
  }
}

/**
 * Ждёт готовности полного трека и меняет источник без паузы.
 *
 * Позицию переносим: превью — это начало той же песни, поэтому секунда
 * `audio.currentTime` значит то же самое. Если человек успел поставить паузу,
 * сами играть не начинаем.
 */
function swapWhenReady(item, url) {
  const probe = new Audio();
  probe.preload = 'auto';
  warm = probe;

  probe.addEventListener(
    'canplay',
    () => {
      if (current !== item) {
        stopWarm();
        return;
      }
      const pos = Number.isFinite(audio.currentTime) ? audio.currentTime : 0;
      const wasPlaying = !audio.paused;
      audio.dataset.stage = 'stream';
      audio.src = url;

      const start = () => {
        if (pos > 0.5) {
          try {
            audio.currentTime = pos;
          } catch {
            // Некоторые форматы не дают прыгнуть до `canplay` — играем с начала.
          }
        }
        if (wasPlaying) {
          playOrAsk();
        }
      };

      if (audio.readyState >= 1) start();
      else audio.addEventListener('loadedmetadata', start, { once: true });

      $('psub').textContent = subtitleNow(item);
      stopWarm();
    },
    { once: true },
  );
  // Полный трек не открылся: превью продолжает играть, ничего не ломаем.
  probe.addEventListener('error', stopWarm, { once: true });
  probe.src = url;
}

/** Поток с сервера без превью: `/api/play` → `/api/stream/<id>`. */
async function playStream(item, reason = '') {
  if (current !== item) return;
  audio.dataset.stage = 'stream';
  $('psub').textContent = 'ищу трек…';

  try {
    const card = await api('play', { method: 'POST', body: trackCard(item) });
    if (current !== item) return;
    // Сервер дал настоящий id каталога: накопленное переезжает на него, чтобы
    // трек из поиска (id Deezer) попал в топ с человеческим названием.
    meter.retarget(card?.track_id);
    const url = streamUrl(card);
    if (!url) throw new Error('сервер не дал адрес трека');
    $('psub').textContent = subtitleNow(item);
    audio.src = url;
    playOrAsk();
  } catch (err) {
    if (current !== item) return;
    fallbackToPreview(item, reason || err.message);
  }
}

/** 3. Превью — дальше откатываться некуда. */
function fallbackToPreview(item, reason) {
  const { url, message } = playbackFallback(item, reason);
  audio.dataset.stage = 'preview';
  if (!url) {
    audio.pause();
    toast(message);
    return;
  }
  audio.src = url;
  playOrAsk();
  toast(message);
}

async function next() {
  if (state.index + 1 < state.queue.length) {
    state.index += 1;
    await startTrack(state.queue[state.index]);
    maybePrefetchWave();
    return;
  }
  if (state.waveMode.active) {
    const got = await ensureWaveChunk();
    if (got && state.index + 1 < state.queue.length) {
      state.index += 1;
      await startTrack(state.queue[state.index]);
      maybePrefetchWave();
      return;
    }
    toast('Волна закончилась');
  }
  audio.pause();
}

audio.addEventListener('timeupdate', () => {
  if (!audio.duration) return;
  $('pbar').style.width = `${(audio.currentTime / audio.duration) * 100}%`;
  // Счётчик прослушанного: `timeupdate` — единственный равномерный источник
  // позиции, которая двигается только когда звук реально идёт.
  meter.tick(audio.currentTime);
});
audio.addEventListener('ended', () => {
  // Превью кончилось, а полный трек всё ещё не готов. Пробуем его напрямую:
  // повторный `playStream` сработает из кэша сервера, если поиск уже закончился.
  // Если и это не выйдет — сработает откат на перезапуск превью, а следующий
  // `ended` уже уйдёт на следующий трек: цикла нет.
  const stage = audio.dataset.stage;
  if (stage === 'stream' || stage === 'local') {
    // Доигранный трек — завершённое прослушивание. Превью таким не считается:
    // 30 секунд отрывка не значат «человек дослушал песню».
    meter.end(true);
  } else {
    meter.pause();
  }
  if (warm) {
    stopWarm();
    playStream(current, 'превью кончилось');
    return;
  }
  next().catch(() => {});
});
audio.addEventListener('error', () => {
  // Откатываемся строго на шаг вперёд: local → stream → preview.
  const stage = audio.dataset.stage;
  if (!current || stage === 'preview' || !stage) return;
  if (stage === 'local') {
    playStream(current, 'копия не открылась');
    return;
  }
  fallbackToPreview(current, 'файл не открылся');
});
audio.addEventListener('pause', () => {
  $('ptoggle').textContent = '▶';
  // Остановились — закрываем то, что успели прослушать: держать замер в памяти
  // значит потерять его при закрытии вкладки.
  meter.pause();
  meter.flush();
});
audio.addEventListener('play', () => {
  $('ptoggle').textContent = '⏸';
  meter.play(audio.currentTime);
});

$('ptoggle').addEventListener('click', () => {
  if (audio.paused) playOrAsk();
  else audio.pause();
});

// Касание по полосе плеера — ещё один шанс включить звук, если браузер
// заблокировал автозапуск. На телефоне это штатная ситуация, а не сбой.
$('player').addEventListener('click', (event) => {
  if (event.target.closest('#ptoggle')) return;
  if (audio.paused && audio.src) playOrAsk();
});

let searchTimer;
let searchSeq = 0;
let searchSettled = false;

$('q').addEventListener('input', (event) => {
  clearTimeout(searchTimer);
  const query = event.target.value.trim();
  if (query.length < 2) {
    searchSeq += 1;
    searchSettled = false;
    state.searching = false;
    $('searching').style.display = 'none';
    state.data.tracks = [];
    state.data.artists = [];
    if (state.tab === 'search') render();
    return;
  }
  state.searching = true;
  state.data.tracks = [];
  state.data.artists = [];
  state.tab = 'search';
  state.subview = null;
  syncTabs();
  $('searching').style.display = 'block';
  render();
  searchTimer = setTimeout(() => doSearch(query), 380);
});

async function doSearch(query) {
  const seq = ++searchSeq;
  state.searching = true;
  $('searching').style.display = 'block';
  try {
    const res = await api('search', { params: { q: query } });
    if (seq !== searchSeq) return;
    state.data.tracks = res.tracks || [];
    state.data.artists = res.artists || [];
    searchSettled = true;
    setHint('');
    state.tab = 'search';
    state.subview = null;
    syncTabs();
    render();
  } catch (err) {
    if (seq !== searchSeq) return;
    toast(err.message);
  } finally {
    if (seq === searchSeq) {
      state.searching = false;
      $('searching').style.display = 'none';
      if (state.tab === 'search') render();
    }
  }
}

function syncTabs() {
  document.querySelectorAll('.tab').forEach((tab) => {
    tab.classList.toggle('active', tab.dataset.tab === state.tab);
  });
}

$('tabs').addEventListener('click', async (event) => {
  const btn = event.target.closest('.tab');
  if (!btn) return;
  state.tab = btn.dataset.tab;
  state.subview = null;
  syncTabs();
  if (state.tab === 'home' && !state.data.home.length) await loadHome().catch(() => {});
  if (state.tab === 'likes' && !(await loadLikes())) {
    // Без сети — сохранённые копии, а не тост с ошибкой.
    await showCachedLikes();
    return;
  }
  if (state.tab === 'wave') await loadWave();
  render();
});

$('crumbBack').addEventListener('click', () => {
  state.subview = state.subview?.back || null;
  render();
});

async function loadLikes() {
  try {
    const res = await api('likes');
    state.data.likes = res.tracks || [];
    state.data.likes.forEach((track) => state.liked.set(keyOf(track), track.id));
    // Просим «не выкидывай копии» ровно там, где узнали, что есть что терять.
    // Без await: экран не должен ждать решения браузера.
    ensurePersistentStorage(state.data.likes.length);
    return true;
  } catch (err) {
    // «Не вошёл» — это не ошибка загрузки, а сигнал показать форму входа.
    if (err instanceof AuthRequired) throw err;
    // Сеть пропала: вызывающий решает, показать кэш или тост.
    return false;
  }
}

/**
 * Офлайн-режим: любимые из локального хранилища вместо сервера.
 *
 * Ключ здесь — `favoriteKey` (артист + название): серверных id без сети нет,
 * а играть и лайкать копии это не мешает.
 */
async function showCachedLikes() {
  let entries = [];
  try {
    entries = await listFavorites();
  } catch {
    entries = [];
  }

  state.data.likes = entries.map((entry) => entry.track).filter(Boolean);
  state.liked.clear();
  state.data.likes.forEach((track) => state.liked.set(favoriteKey(track), track.id));

  state.tab = 'likes';
  syncTabs();
  render();

  const text = state.data.likes.length
    ? 'Офлайн: играют сохранённые треки'
    : 'Нет сети и нет сохранённых треков';
  setHint(text);
  if (!state.data.likes.length) $('empty').textContent = text;
}

const HINT_TEXT = $('hint').textContent.trim();

function setHint(text) {
  $('hint').textContent = text || HINT_TEXT;
}

/**
 * Просит сервер заранее найти ссылки первых треков волны.
 *
 * Клик по волне сейчас ждёт поиск источника 7–16 с. Прогрев идёт фоном на
 * сервере, поэтому к клику ссылка обычно уже в кэше. Намеренно без await:
 * интерфейс не должен ждать этой роскоши, а ошибку прогрева человек всё равно
 * увидит при клике — уже с понятным сообщением.
 */
function warmWave(tracks) {
  const cards = warmCards(tracks);
  if (!cards.length) return;
  api('warm', { method: 'POST', body: { tracks: cards } }).catch(() => {});
}

/** «Главная»: серверные полки (новинки, жанры, чарты) — как в десктопе. */
async function loadHome(force = false) {
  state.homeLoading = true;
  try {
    const res = await api('home', { params: force ? { force: '1' } : {} });
    state.data.home = res.shelves || [];
  } catch (err) {
    if (err instanceof AuthRequired) throw err;
    toast(err.message);
  } finally {
    state.homeLoading = false;
    if (state.tab === 'home' && !state.subview) render();
  }
}

/**
 * «Моя волна»: сервер собирает её из истории, клиент ничего не досчитывает.
 * `seed` показываем строкой — иначе непонятно, откуда вообще взялись треки.
 */
async function loadWave() {
  state.waveMode = { active: true, seedTrackId: null, station: null, loading: false };
  try {
    const res = await api('wave', { params: { limit: 30 } });
    state.data.wave = res.tracks || [];
    const seed = res.seed || {};
    const names = (seed.artists || []).map((artist) => artist.name).filter(Boolean);
    if (seed.mode === 'history') {
      setHint(
        names.length
          ? `Волна по мотивам: ${names.join(', ')}. Обновится сама, когда появятся новые лайки.`
          : 'Волна по твоей истории. Обновится сама, когда появятся новые лайки.',
      );
    } else if (seed.mode === 'chart') {
      setHint('Волна по глобальному чарту: личной истории пока мало. Лайкни пару треков — станет точнее.');
    } else {
      setHint('Волна собрана по твоей истории.');
    }
    warmWave(state.data.wave);
  } catch (err) {
    if (err instanceof AuthRequired) throw err;
    toast(err.message);
  }
}

// --- импорт ---------------------------------------------------------------

let importTracks = [];

function importReport(text) {
  $('importReport').textContent = text;
}

$('importParse').addEventListener('click', async () => {
  const text = $('importText').value || '';
  try {
    const res = await api('import/parse', { method: 'POST', body: { text } });
    importTracks = [];
    $('importCommit').disabled = true;
    importReport(
      `Разобрано строк: ${res.total}. Строки без «Артист - Название» пропущены.`,
    );
  } catch (err) {
    toast(err.message);
  }
});

$('importResolve').addEventListener('click', async () => {
  const text = $('importText').value || '';
  if (!text.trim()) {
    toast('Сначала вставь список треков');
    return;
  }
  try {
    importReport('Ищу в каталоге…');
    const res = await api('import/resolve', {
      method: 'POST',
      body: { text, limit: 60 },
    });
    importTracks = pickMatched(res.results);
    $('importCommit').disabled = importTracks.length === 0;
    const summary = summarizeResolve(res);
    importReport(
      summary.text +
        (importTracks.length ? '\nНажми «Добавить всё» — треки встанут в очередь на скачивание.' : ''),
    );
  } catch (err) {
    importReport('');
    toast(err.message);
  }
});

$('importCommit').addEventListener('click', async () => {
  if (!importTracks.length) return;
  try {
    importReport('Добавляю…');
    const res = await api('import/commit', { method: 'POST', body: { tracks: importTracks } });
    importReport(summarizeCommit(res).text);
    importTracks = [];
    $('importCommit').disabled = true;
    await loadLikes();
    toast('Готово, задачи в очереди');
  } catch (err) {
    toast(err.message);
  }
});

$('yandexImport').addEventListener('click', async () => {
  const token = $('yandexToken').value.trim();
  if (!token) {
    toast('Вставь токен или оставь блок пустым — импорт списком работает без него');
    return;
  }
  try {
    // Один запрос вместо трёх: сервер сам забирает лайки, ищет их в каталоге
    // и ставит найденное в очередь. Токен в поле больше не нужен.
    importReport('Импортирую из Яндекса: забираю, ищу, добавляю…');
    const res = await api('import/yandex/all', {
      method: 'POST',
      body: { token, include_playlists: $('yandexPlaylists').checked, limit: 60 },
    });
    $('yandexToken').value = '';
    importReport(summarizeYandexImport(res).text);
    await loadLikes();
    toast('Готово, задачи в очереди');
  } catch (err) {
    importReport('');
    toast(err.message);
  }
});

$('loginForm').addEventListener('submit', async (event) => {
  event.preventDefault();
  const username = $('u').value.trim();
  const password = $('p').value;
  const button = event.target.querySelector('button');
  button.disabled = true;
  try {
    // Пароль уходит один раз, в теле запроса, и никуда не сохраняется:
    // дальше браузер носит только HttpOnly-cookie сессии.
    await api('auth/login', { method: 'POST', body: { username, password } });
    $('p').value = '';
    hideLogin();
    await loadLikes();
    render();
    loadHome().catch(() => {});
    fillMissingCopies();
    toast('Зашёл. Ищи музыку.');
  } catch (err) {
    if (err instanceof AuthRequired) {
      toast('Неверный логин или пароль');
    } else {
      toast(err.message);
    }
  } finally {
    button.disabled = false;
  }
});

$('logout').addEventListener('click', async () => {
  try {
    await api('auth/logout', { method: 'POST' });
  } catch {
    // Сессия могла уже истечь: выходим локально в любом случае.
  }
  state.data = { home: [], tracks: [], wave: [], artists: [], likes: [] };
  state.liked = new Map();
  state.subview = null;
  state.queue = [];
  state.index = -1;
  state.waveMode = { active: false, seedTrackId: null, station: null, loading: false };
  state.tab = 'home';
  searchSettled = false;
  state.searching = false;
  $('q').value = '';
  $('searching').style.display = 'none';
  $('list').innerHTML = '';
  syncTabs();
  audio.pause();
  $('player').classList.remove('on');
  setHint('');
  showLogin();
});

/**
 * Офлайн-оболочка: HTML, модули и иконки в кэше, данные — всегда из сети.
 *
 * Регистрация молчаливая и необязательная: без HTTPS браузер воркер не даст,
 * без воркера приложение работает так же — просто каждый заход тянет оболочку
 * заново. Ошибку не показываем: человеку она ничего не даст.
 */
function registerOfflineShell() {
  if (!('serviceWorker' in navigator)) return;
  window.addEventListener('load', () => {
    navigator.serviceWorker.register('/sw.js').catch(() => {});
  });
}

async function boot() {
  // Ссылка вида `/?invite=<code>` — это приглашение: уводим на форму регистрации.
  const invited = new URLSearchParams(location.search).get('invite');
  if (invited) {
    location.replace(`/invite/${encodeURIComponent(invited)}`);
    return;
  }

  try {
    // Сессия в cookie: если она жива, сервер ответит данными, а не кодом 40.
    if (await loadLikes()) {
      hideLogin();
      render();
      // Недосланные офлайн-лайки: досылаем молча, интерфейс уже готов.
      flushPending();
      // Лайки с других устройств: копий здесь ещё нет, докачиваем понемногу.
      fillMissingCopies();
      // Главная грузится фоном: сервер может собирать полки несколько секунд.
      loadHome().catch(() => {});
      return;
    }
    // Сети нет: показываем сохранённые копии, а не пустой экран.
    hideLogin();
    await showCachedLikes();
  } catch (err) {
    if (!(err instanceof AuthRequired)) showLogin();
  }
}

// Сеть вернулась: тихо догружаем лайки с сервера. Пока человек в форме входа,
// не мешаем ему вводить пароль.
window.addEventListener('online', async () => {
  try {
    if ($('login').classList.contains('on')) return;
    await flushPending();
    if (!(await loadLikes())) return;
    setHint('');
    render();
    fillMissingCopies();
    if (!state.data.home.length) loadHome().catch(() => {});
  } catch (err) {
    if (!(err instanceof AuthRequired)) toast(err.message);
  }
});

boot();
registerOfflineShell();
