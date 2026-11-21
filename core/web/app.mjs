// Обвязка интерфейса. Логика — в lib.mjs (там же её тесты), здесь только DOM.

import {
  apiUrl,
  errorMessage,
  formatDuration,
  isAuthFailure,
  pickMatched,
  playbackFallback,
  playableQueue,
  requestHeaders,
  streamUrl,
  subtitleFor,
  summarizeCommit,
  summarizeResolve,
  trackCard,
  trackKey,
} from './lib.mjs';

const $ = (id) => document.getElementById(id);

const state = {
  tab: 'tracks',
  data: { tracks: [], wave: [], albums: [], artists: [], likes: [] },
  liked: new Map(), // ключ трека → id в библиотеке
  queue: [],
  index: -1,
};

const audio = $('audio');
const fmt = formatDuration;
const keyOf = trackKey;

/** Ошибка, после которой нужно показать форму входа, а не тост. */
class AuthRequired extends Error {}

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
    if (sr.status === 'failed') throw new Error(errorMessage(data));
    return sr;
  }
  if (data.status === 'failed') throw new Error(errorMessage(data));
  return data;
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

  if (state.tab === 'import') {
    importPanel.style.display = 'block';
    list.style.display = 'none';
    empty.style.display = 'none';
    return;
  }
  importPanel.style.display = 'none';
  list.innerHTML = '';

  const items = state.data[state.tab] || [];
  if (!items.length) {
    empty.style.display = 'block';
    empty.textContent =
      state.tab === 'likes'
        ? 'Пока пусто. Лайкни трек в поиске — он появится здесь.'
        : state.tab === 'wave'
          ? 'Волна пуста. Нажми «Волна» ещё раз — каталог мог не ответить.'
          : 'Введи запрос в поиске сверху.';
    list.style.display = 'none';
    return;
  }
  empty.style.display = 'none';
  list.style.display = 'flex';
  items.forEach((item) => list.appendChild(row(item, state.tab)));
}

function placeholderCover() {
  return 'data:image/svg+xml,%3Csvg xmlns="http://www.w3.org/2000/svg" width="44" height="44"%3E%3Crect width="44" height="44" fill="%231e222c"/%3E%3C/svg%3E';
}

function row(item, tab) {
  const div = document.createElement('div');
  div.className = 'row';

  const cover = document.createElement('img');
  cover.className = 'cover';
  cover.loading = 'lazy';
  cover.alt = '';
  cover.src = item.cover || item.picture || placeholderCover();
  div.appendChild(cover);

  const meta = document.createElement('div');
  meta.className = 'meta';

  const title = document.createElement('div');
  title.className = 'title';
  title.textContent = tab === 'artists' ? item.name : item.title;
  if (item.explicit) title.appendChild(badge('explicit', 'badge explicit'));
  if (tab === 'likes' && item.state === 'pending') title.appendChild(badge('в очереди', 'badge'));
  meta.appendChild(title);

  const sub = document.createElement('div');
  sub.className = 'sub';
  sub.textContent = subtitleFor(item, tab, fmt);
  meta.appendChild(sub);

  div.appendChild(meta);

  if (tab === 'artists' || tab === 'albums') {
    div.style.cursor = 'pointer';
    div.addEventListener('click', () => openCollection(item, tab));
    return div;
  }

  const play = document.createElement('button');
  play.className = 'action';
  play.textContent = '▶';
  play.title = 'Слушать';
  play.setAttribute('aria-label', 'Слушать');
  play.addEventListener('click', () => playItem(item));
  div.appendChild(play);

  const likedKey = keyOf(item);
  const isLiked = state.liked.has(likedKey);
  const like = document.createElement('button');
  like.className = 'action' + (isLiked ? ' liked' : '');
  like.textContent = isLiked ? '♥' : '♡';
  like.title = isLiked ? 'Убрать лайк' : 'Лайкнуть и скачать';
  like.addEventListener('click', () => toggleLike(item, like, likedKey));
  div.appendChild(like);

  return div;
}

function badge(text, className) {
  const el = document.createElement('span');
  el.className = className;
  el.textContent = text;
  return el;
}

async function toggleLike(item, button, likedKey) {
  const existing = state.liked.get(likedKey);
  try {
    if (existing) {
      await api(`want/${existing}`, { method: 'DELETE' });
      state.liked.delete(likedKey);
      button.textContent = '♡';
      button.classList.remove('liked');
      state.data.likes = state.data.likes.filter((track) => track.id !== existing);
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
      toast('Лайк поставлен, трек в очереди на скачивание');
    }
  } catch (err) {
    toast(err.message);
  }
}

async function openCollection(item, tab) {
  try {
    if (tab === 'artists') {
      const res = await api(`artist/${item.id}`);
      state.data.albums = res.albums || [];
      state.tab = 'albums';
    } else {
      const res = await api(`album/${item.id}`);
      state.data.tracks = res.tracks || [];
      state.tab = 'tracks';
    }
    syncTabs();
    render();
  } catch (err) {
    toast(err.message);
  }
}

function playItem(item) {
  // В очередь идут все треки: полный файл сервер достанет сам, превью — запас.
  const source = state.data[state.tab] || state.data.tracks;
  state.queue = playableQueue(source);
  state.index = state.queue.findIndex((track) => keyOf(track) === keyOf(item));
  if (state.index < 0) {
    state.queue = [item];
    state.index = 0;
  }
  startTrack(item);
}

let current = null;

function showPlayer(item) {
  $('player').classList.add('on');
  $('ptitle').textContent = item.title;
  $('pcover').src = item.cover || placeholderCover();
  $('ptoggle').textContent = '⏸';
}

function subtitleNow(item) {
  return [item.artist, item.album].filter(Boolean).join(' · ');
}

/**
 * Играет полный трек: сначала `/api/play`, потом `/api/stream`.
 *
 * Пока сервер ищет источник (на 1 vCPU это секунды), в плеере честно написано
 * «ищу трек…»: висящий интерфейс выглядит как поломка.
 */
async function startTrack(item) {
  current = item;
  showPlayer(item);
  $('psub').textContent = 'ищу трек…';
  audio.dataset.full = '1';
  try {
    const card = await api('play', { method: 'POST', body: trackCard(item) });
    const url = streamUrl(card);
    if (!url) throw new Error('сервер не дал адрес трека');
    $('psub').textContent = subtitleNow(item);
    audio.src = url;
    audio.play().catch(() => toast('Браузер не дал воспроизвести, нажми ещё раз'));
  } catch (err) {
    fallbackToPreview(item, err.message);
  }
}

/** Полный файл не отдался — играем превью и говорим, почему. */
function fallbackToPreview(item, reason) {
  const { url, message } = playbackFallback(item, reason);
  audio.dataset.full = '';
  if (!url) {
    audio.pause();
    toast(message);
    return;
  }
  audio.src = url;
  audio.play().catch(() => {});
  toast(message);
}

function next() {
  if (state.index + 1 < state.queue.length) {
    state.index += 1;
    startTrack(state.queue[state.index]);
  } else {
    audio.pause();
  }
}

audio.addEventListener('timeupdate', () => {
  if (!audio.duration) return;
  $('pbar').style.width = `${(audio.currentTime / audio.duration) * 100}%`;
});
audio.addEventListener('ended', next);
audio.addEventListener('error', () => {
  // Полный файл не открылся (источник умер или не нашёлся) — запасное превью.
  if (!current || audio.dataset.full !== '1') return;
  fallbackToPreview(current, 'файл не открылся');
});
audio.addEventListener('pause', () => {
  $('ptoggle').textContent = '▶';
});
audio.addEventListener('play', () => {
  $('ptoggle').textContent = '⏸';
});

$('ptoggle').addEventListener('click', () => {
  if (audio.paused) audio.play();
  else audio.pause();
});

let searchTimer;
$('q').addEventListener('input', (event) => {
  clearTimeout(searchTimer);
  const query = event.target.value.trim();
  if (query.length < 2) return;
  searchTimer = setTimeout(() => doSearch(query), 380);
});

async function doSearch(query) {
  try {
    const res = await api('search', { params: { q: query } });
    state.data.tracks = res.tracks || [];
    state.data.albums = res.albums || [];
    state.data.artists = res.artists || [];
    setHint('');
    if (state.tab === 'likes') state.tab = 'tracks';
    syncTabs();
    render();
  } catch (err) {
    toast(err.message);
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
  syncTabs();
  if (state.tab === 'likes') await loadLikes();
  if (state.tab === 'wave') await loadWave();
  render();
});

async function loadLikes() {
  try {
    const res = await api('likes');
    state.data.likes = res.tracks || [];
    state.data.likes.forEach((track) => state.liked.set(keyOf(track), track.id));
  } catch (err) {
    // «Не вошёл» — это не ошибка загрузки, а сигнал показать форму входа.
    if (err instanceof AuthRequired) throw err;
    toast(err.message);
  }
}

const HINT_TEXT = $('hint').textContent.trim();

function setHint(text) {
  $('hint').textContent = text || HINT_TEXT;
}

/**
 * «Моя волна»: сервер собирает её из истории, клиент ничего не досчитывает.
 * `seed` показываем строкой — иначе непонятно, откуда вообще взялись треки.
 */
async function loadWave() {
  try {
    const res = await api('wave', { params: { limit: 30 } });
    state.data.wave = res.tracks || [];
    const names = ((res.seed && res.seed.artists) || []).map((artist) => artist.name).filter(Boolean);
    setHint(
      res.seed && res.seed.mode === 'history' && names.length
        ? `Волна по мотивам: ${names.join(', ')}. Обновится сама, когда появятся новые лайки.`
        : 'Волна по глобальному чарту: личной истории пока мало. Лайкни пару треков — станет точнее.',
    );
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

$('yandexFetch').addEventListener('click', async () => {
  const token = $('yandexToken').value.trim();
  if (!token) {
    toast('Вставь токен или оставь блок пустым — импорт списком работает без него');
    return;
  }
  try {
    importReport('Читаю Яндекс Музыку…');
    const res = await api('import/yandex', {
      method: 'POST',
      body: { token, include_playlists: $('yandexPlaylists').checked },
    });
    $('importText').value = res.text || '';
    $('yandexToken').value = '';
    importReport(`Забрано из Яндекса: ${res.total}. Теперь «Найти в каталоге».`);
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
  state.data = { tracks: [], wave: [], albums: [], artists: [], likes: [] };
  state.liked = new Map();
  $('list').innerHTML = '';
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
    await loadLikes();
    hideLogin();
    render();
  } catch (err) {
    if (!(err instanceof AuthRequired)) showLogin();
  }
}

boot();
registerOfflineShell();
