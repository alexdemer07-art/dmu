// Тесты чистой логики веб-клиента. Запуск: node --test core/web/tests
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import test from 'node:test';
import { fileURLToPath } from 'node:url';

import {
  SHELL_PATHS,
  apiUrl,
  buildUrl,
  copyDownloadAllowed,
  errorMessage,
  enqueuePending,
  estimateCopySize,
  favoriteFits,
  favoriteKey,
  favoriteSource,
  formatDuration,
  inviteCodeFromPath,
  isAuthFailure,
  isShellPath,
  bareId,
  mergeTracks,
  missingCopies,
  needsCsrf,
  needsPersistentStorage,
  pendingCount,
  pickMatched,
  shouldPrefetchWave,
  waveRequestParams,
  playbackFallback,
  playbackPlan,
  playableQueue,
  previewUrl,
  requestHeaders,
  streamUrl,
  subtitleFor,
  summarizeCommit,
  summarizeResolve,
  summarizeYandexImport,
  trackCard,
  trackKey,
  warmCards,
} from '../lib.mjs';

const CREDS = { u: 'demer', p: 'secret-pass' };

function params(url) {
  return new URL(url, 'https://music.demerdxbx.ru').searchParams;
}

test('buildUrl кладёт авторизацию и параметры запроса', () => {
  const url = buildUrl(CREDS, 'search', { q: 'daft punk' });
  const sp = params(url);

  assert.equal(url.split('?').length, 2, 'ровно один разделитель запроса');
  assert.equal(sp.get('u'), 'demer');
  assert.equal(sp.get('p'), 'secret-pass');
  assert.equal(sp.get('v'), '1.15.0');
  assert.equal(sp.get('c'), 'web');
  assert.equal(sp.get('f'), 'json');
  assert.equal(sp.get('q'), 'daft punk');
});

test('buildUrl не ломается на амперсандах и кириллице в запросе', () => {
  const query = 'AC/DC & Кино';
  const sp = params(buildUrl(CREDS, 'search', { q: query }));

  assert.equal(sp.get('q'), query);
  assert.equal(sp.get('u'), 'demer', 'авторизация не должна уехать внутрь q');
});

test('buildUrl пропускает пустые параметры', () => {
  const sp = params(buildUrl(CREDS, 'likes', { q: undefined, page: null }));
  assert.equal(sp.has('q'), false);
  assert.equal(sp.has('page'), false);
});

test('buildUrl без параметров всё равно содержит логин и пароль', () => {
  const sp = params(buildUrl(CREDS, 'likes'));
  assert.equal(sp.get('u'), 'demer');
  assert.equal(sp.get('p'), 'secret-pass');
});

// --- браузерный вход: cookie вместо пароля в URL --------------------------

test('apiUrl не тащит логин и пароль', () => {
  const url = apiUrl('search', { q: 'daft punk' });
  const sp = params(url);

  assert.equal(url.startsWith('/api/search?'), true);
  assert.equal(sp.get('q'), 'daft punk');
  // Пароль в адресе — это пароль в логах прокси и в истории браузера.
  for (const key of ['u', 'p', 't', 's']) {
    assert.equal(sp.has(key), false, key);
  }
});

test('apiUrl без параметров не оставляет висячий вопрос', () => {
  assert.equal(apiUrl('likes'), '/api/likes');
  assert.equal(apiUrl('likes', { q: undefined, page: null }), '/api/likes');
});

test('apiUrl не ломается на кириллице и амперсандах', () => {
  const query = 'AC/DC & Кино';
  assert.equal(params(apiUrl('search', { q: query })).get('q'), query);
});

test('CSRF-заголовок нужен только не-GET', () => {
  assert.equal(needsCsrf('GET'), false);
  assert.equal(needsCsrf('get'), false);
  assert.equal(needsCsrf('HEAD'), false);
  assert.equal(needsCsrf('POST'), true);
  assert.equal(needsCsrf('delete'), true);

  assert.deepEqual(requestHeaders('GET'), {});
  assert.equal(requestHeaders('POST')['X-DMU-CSRF'], '1');
  assert.equal(requestHeaders('post', { 'Content-Type': 'application/json' })['Content-Type'], 'application/json');
  assert.equal(requestHeaders('GET', { 'Content-Type': 'application/json' })['X-DMU-CSRF'], undefined);
});

test('inviteCodeFromPath достаёт код приглашения', () => {
  assert.equal(inviteCodeFromPath('/invite/abc-DEF_123'), 'abc-DEF_123');
  assert.equal(inviteCodeFromPath('/invite/abc/'), 'abc');
  assert.equal(inviteCodeFromPath('/invite/'), '');
  assert.equal(inviteCodeFromPath('/'), '');
  assert.equal(inviteCodeFromPath('/invite/a%20b'), 'a b');
});

test('errorMessage понимает и конверт Subsonic, и обычный JSON', () => {
  assert.equal(
    errorMessage({ 'subsonic-response': { error: { message: 'Неверный логин или пароль' } } }),
    'Неверный логин или пароль',
  );
  assert.equal(errorMessage({ status: 'failed', error: 'CSRF' }), 'CSRF');
  assert.equal(errorMessage(null, 'Ошибка'), 'Ошибка');
  assert.equal(errorMessage({ 'subsonic-response': { status: 'ok' } }, 'Ошибка'), 'Ошибка');
});

test('isAuthFailure ловит 10, 40 и HTTP 401', () => {
  assert.equal(isAuthFailure({ status: 200 }, { 'subsonic-response': { error: { code: 40 } } }), true);
  assert.equal(isAuthFailure({ status: 200 }, { 'subsonic-response': { error: { code: 10 } } }), true);
  assert.equal(isAuthFailure({ status: 401 }, {}), true);
  assert.equal(isAuthFailure({ status: 200 }, { tracks: [] }), false);
  assert.equal(isAuthFailure({ status: 200 }, { 'subsonic-response': { error: { code: 50 } } }), false);
});

test('trackKey приводит артиста и название к одному виду', () => {
  assert.equal(trackKey({ artist: ' Daft Punk ', title: 'One More Time' }), 'daft punk|one more time');
  assert.equal(trackKey({}), '|');
});

test('bareId снимает только известные префиксы библиотеки', () => {
  assert.equal(bareId('tr_123'), '123');
  assert.equal(bareId('al_42'), '42');
  assert.equal(bareId('ar_7'), '7');
  assert.equal(bareId(' 123 '), '123');
  assert.equal(bareId(''), '');
  assert.equal(bareId(null), '');
});

test('waveRequestParams собирает лимит, seed_track и exclude без дублей', () => {
  assert.deepEqual(waveRequestParams({ limit: 20 }), { limit: 20 });
  assert.deepEqual(
    waveRequestParams({
      limit: 100,
      seedTrackId: 'tr_99',
      excludeIds: ['tr_1', '2', 'tr_1', '', 'abc'],
    }),
    { limit: 50, seed_track: '99', exclude: '1,2,abc' },
  );
  assert.deepEqual(
    waveRequestParams({ limit: 0, seedTrackId: 'not-a-number', excludeLimit: 2, excludeIds: ['1', '2', '3'] }),
    { limit: 1, exclude: '2,3' },
  );
  assert.deepEqual(
    waveRequestParams({ limit: 20, station: 'work', excludeIds: ['tr_7'] }),
    { limit: 20, station: 'work', exclude: '7' },
  );
});

test('mergeTracks доклеивает волну без повторов по id и артист+название', () => {
  const queue = [
    { id: 'tr_1', artist: 'A', title: 'One' },
    { id: '2', artist: 'B', title: 'Two' },
  ];
  const incoming = [
    { id: '1', artist: 'A', title: 'One' },
    { id: '3', artist: 'a', title: 'one' },
    { id: '4', artist: 'C', title: 'Three' },
  ];
  const { tracks, added } = mergeTracks(queue, incoming);
  assert.deepEqual(tracks.map((track) => track.id), ['tr_1', '2', '4']);
  assert.deepEqual(added.map((track) => track.id), ['4']);

  // Станция пошла по кругу: старые треки из очереди разрешены, но внутри
  // нового куска дубли всё равно отбрасываются.
  const repeated = mergeTracks(queue, incoming, { allowRepeats: true });
  assert.deepEqual(repeated.tracks.map((track) => track.id), ['tr_1', '2', '1', '4']);
  assert.deepEqual(repeated.added.map((track) => track.id), ['1', '4']);
});

test('shouldPrefetchWave просит дозаправку перед концом очереди', () => {
  assert.equal(shouldPrefetchWave(0, 30, 3), false);
  assert.equal(shouldPrefetchWave(26, 30, 3), true);
  assert.equal(shouldPrefetchWave(29, 30, 3), true);
  assert.equal(shouldPrefetchWave(0, 0, 3), false);
  assert.equal(shouldPrefetchWave(-1, 5, 3), false);
});

test('formatDuration печатает минуты и секунды', () => {
  assert.equal(formatDuration(224), '3:44');
  assert.equal(formatDuration(65), '1:05');
  assert.equal(formatDuration(0), '');
  assert.equal(formatDuration(null), '');
  assert.equal(formatDuration('224'), '');
});

test('subtitleFor собирает строку для трека, альбома и исполнителя', () => {
  const track = { artist: 'Сплин', album: 'Гранатовый альбом', duration: 240 };
  assert.equal(subtitleFor(track, 'tracks'), 'Сплин · Гранатовый альбом · 4:00');

  const album = { artist: 'Сплин', year: '1998', tracks: 12 };
  assert.equal(subtitleFor(album, 'albums'), 'Сплин · 1998 · 12 трек.');

  const artist = { albums: 9, fans: 1000 };
  assert.equal(subtitleFor(artist, 'artists'), '9 альбомов · 1000 слушателей');
});

test('playableQueue берёт все треки, а не только с превью', () => {
  // Превью больше не условие: сервер сам достаёт полный трек, а превью — запас.
  const items = [
    { id: 'tr_1', title: 'a', preview: 'https://x/1.mp3' },
    { id: 'tr_2', title: 'b', preview: null },
    { id: 'tr_3', title: 'c' },
  ];
  assert.deepEqual(
    playableQueue(items).map((item) => item.title),
    ['a', 'b', 'c'],
  );
  assert.deepEqual(playableQueue(null), []);
  assert.deepEqual(playableQueue([null, undefined, {}]), [], 'пустая карточка — не трек');
});

test('pickMatched берёт только найденные треки', () => {
  const results = [
    { matched: true, track: { id: '1', title: 'A' } },
    { matched: false, track: null },
    { matched: true, track: { id: '2', title: 'B' } },
    { matched: true },
  ];
  assert.deepEqual(
    pickMatched(results).map((track) => track.id),
    ['1', '2'],
  );
  assert.deepEqual(pickMatched(null), []);
});

test('summarizeResolve считает найденное и потерянное', () => {
  const summary = summarizeResolve({ total: 10, matched: 7 });
  assert.equal(summary.notFound, 3);
  assert.match(summary.text, /Разобрано 10, найдено 7/);
  assert.match(summary.text, /не найдено 3/);

  const perfect = summarizeResolve({ total: 2, matched: 2 });
  assert.equal(perfect.notFound, 0);
  assert.doesNotMatch(perfect.text, /не найдено/);
});

test('summarizeCommit сообщает о добавленном и очереди', () => {
  const summary = summarizeCommit({ added: 5, queued: 12 });
  assert.equal(summary.text, 'Добавлено 5, в очереди 12');
  assert.equal(summarizeCommit({}).added, 0);
});

test('summarizeYandexImport собирает отчёт одним действием', () => {
  const summary = summarizeYandexImport({ lines: 60, resolved: 41, added: 41, queued: 41, missed: 19 });
  assert.equal(summary.missed, 19);
  assert.equal(
    summary.text,
    'Забрано 60, найдено 41, добавлено 41, в очереди 41, не найдено 19',
  );

  const perfect = summarizeYandexImport({ lines: 3, resolved: 3, added: 3, queued: 3, missed: 0 });
  assert.doesNotMatch(perfect.text, /не найдено/);

  // Сервер не прислал missed — считаем сами, чтобы строка не врала.
  assert.equal(summarizeYandexImport({ lines: 4, resolved: 1 }).missed, 3);
  assert.equal(summarizeYandexImport({}).lines, 0);
});

test('isShellPath: оболочка кэшируется, данные — нет', () => {
  // Оболочка: страница, модули, манифест, иконки, приглашение.
  for (const path of ['/', '/index.html', '/app.mjs', '/lib.mjs', '/manifest.webmanifest']) {
    assert.equal(isShellPath(path), true, path);
  }
  // Данные: каталог, Subsonic, аудио. Закэшированный каталог показывал бы вчерашний.
  for (const path of ['/api/wave', '/api/search', '/rest/stream', '/track.mp3', '/sw.js']) {
    assert.equal(isShellPath(path), false, path);
  }
  assert.equal(isShellPath(undefined), false);
});

test('все относительные импорты app.mjs лежат в SHELL_PATHS', () => {
  // Офлайн-оболочка должна содержать всё, что тянет `app.mjs`: иначе страница
  // открывается пустой — модуль не пришёл из кэша, а сети нет.
  const source = readFileSync(fileURLToPath(new URL('../app.mjs', import.meta.url)), 'utf8');
  const imports = [...source.matchAll(/from\s+['"]\.\/([\w.-]+\.mjs)['"]/g)].map(
    (match) => `/${match[1]}`,
  );

  assert.ok(imports.length > 0, 'относительные импорты app.mjs не нашлись');
  for (const path of imports) {
    assert.equal(isShellPath(path), true, `${path} нет в SHELL_PATHS: в офлайне не загрузится`);
  }
});

test('SHELL_PATHS не содержит данных и путей с параметрами', () => {
  assert.ok(SHELL_PATHS.length > 0);
  for (const path of SHELL_PATHS) {
    assert.ok(path.startsWith('/'), path);
    assert.equal(path.includes('?'), false, path);
    assert.equal(path.startsWith('/api'), false, path);
    assert.equal(path.startsWith('/rest'), false, path);
  }
});

test('previewUrl берёт свежий токен по id, а не протухшую ссылку', () => {
  assert.equal(
    previewUrl({ id: 'tr_3135553', preview: 'https://old.example/x.mp3' }),
    '/api/preview?track_id=3135553',
  );
  assert.equal(previewUrl({ id: '3135553' }), '/api/preview?track_id=3135553');
});

test('previewUrl отдаёт прямую ссылку, если id не числовой', () => {
  assert.equal(
    previewUrl({ id: 'tr_unknown', preview: 'https://cdn.example/x.mp3' }),
    'https://cdn.example/x.mp3',
  );
  assert.equal(previewUrl(null), '');
});

// --- этап 3: любимое на устройстве ---------------------------------------

test('favoriteKey стабилен и не зависит от id', () => {
  // Один трек приезжает из поиска, волны и лайков с разными id — ключ один.
  const fromSearch = { id: '3135553', artist: 'Сплин', title: 'Романс' };
  const fromLikes = { id: 'tr_3135553', artist: ' СПЛИН ', title: 'романс ' };
  assert.equal(favoriteKey(fromSearch), favoriteKey(fromLikes));
  assert.equal(favoriteKey(fromSearch), 'сплин|романс');
  assert.equal(favoriteKey(null), '|');
  assert.equal(favoriteKey({ id: 42 }), '|');
});

test('favoriteFits оставляет последние 10% квоты', () => {
  // Квота 1000, резерв 100: класть можно, пока не занято больше 900.
  assert.equal(favoriteFits(0, 900, 1000), true);
  assert.equal(favoriteFits(800, 100, 1000), true, 'ровно на границе — можно');
  assert.equal(favoriteFits(800, 101, 1000), false, 'на байт больше — нельзя');
  assert.equal(favoriteFits(950, 1, 1000), false, 'уже в резерве');
  // Резерв настраивается.
  assert.equal(favoriteFits(950, 50, 1000, 0), true);
  assert.equal(favoriteFits(950, 51, 1000, 0), false);
});

test('favoriteFits отвергает мусор, нулевую квоту и отрицательные байты', () => {
  assert.equal(favoriteFits(0, 0, 0), false, 'нулевая квота');
  assert.equal(favoriteFits(-1, 10, 1000), false);
  assert.equal(favoriteFits(10, -1, 1000), false);
  assert.equal(favoriteFits(10, 10, -1000), false);
  for (const garbage of [null, undefined, '100', NaN, Infinity]) {
    assert.equal(favoriteFits(garbage, 10, 1000), false, String(garbage));
    assert.equal(favoriteFits(10, garbage, 1000), false, String(garbage));
    assert.equal(favoriteFits(10, 10, garbage), false, String(garbage));
  }
  assert.equal(favoriteFits(10, 10, 1000, -0.5), false, 'резерв не может быть отрицательным');
  assert.equal(favoriteFits(10, 10, 1000, null), false);
});

test('favoriteSource: локальная копия важнее потока', () => {
  assert.deepEqual(favoriteSource('blob:cached', '/api/stream/tr_1'), {
    kind: 'local',
    url: 'blob:cached',
  });
  assert.deepEqual(favoriteSource('', '/api/stream/tr_1'), {
    kind: 'stream',
    url: '/api/stream/tr_1',
  });
  assert.deepEqual(favoriteSource(null, '/api/stream/tr_1'), {
    kind: 'stream',
    url: '/api/stream/tr_1',
  });
  assert.deepEqual(favoriteSource('', ''), { kind: 'none', url: '' });
  assert.deepEqual(favoriteSource(null, undefined), { kind: 'none', url: '' });
});

// --- этап 3: очередь офлайн-действий -------------------------------------

const ROMANS = { id: '3135553', artist: 'Сплин', title: 'Романс' };
const SONNE = { id: '77', artist: 'Rammstein', title: 'Sonne' };

const like = (track) => ({ action: 'like', track });
const unlike = (track) => ({ action: 'unlike', track, track_id: `tr_${track.id}` });

test('очередь: like и unlike одного трека гасят друг друга', () => {
  assert.deepEqual(enqueuePending([], like(ROMANS)), [like(ROMANS)]);
  assert.deepEqual(enqueuePending([like(ROMANS)], unlike(ROMANS)), []);
  assert.deepEqual(enqueuePending([unlike(ROMANS)], like(ROMANS)), []);
});

test('очередь: два like одного трека не дублируются', () => {
  const queue = enqueuePending([like(ROMANS)], like(ROMANS));
  assert.equal(queue.length, 1);
  assert.equal(queue[0].action, 'like');
});

test('очередь: порядок остальных действий сохраняется', () => {
  let queue = [];
  queue = enqueuePending(queue, like(ROMANS));
  queue = enqueuePending(queue, like(SONNE));
  queue = enqueuePending(queue, unlike(ROMANS));

  assert.equal(queue.length, 1);
  assert.equal(pendingCount(queue), 1);
  assert.equal(favoriteKey(queue[0].track), favoriteKey(SONNE));
});

test('очередь: unlike без парного like стоит один раз', () => {
  const queue = enqueuePending(enqueuePending([], unlike(SONNE)), unlike(SONNE));
  assert.equal(queue.length, 1);
  assert.equal(queue[0].action, 'unlike');
});

test('очередь: мусор игнорируется, исходный массив не меняется', () => {
  const original = [like(ROMANS)];
  const snapshot = JSON.stringify(original);

  const queue = enqueuePending(original, { action: 'rewind' });
  assert.deepEqual(queue.map((item) => item.action), ['like']);
  assert.equal(JSON.stringify(original), snapshot, 'входной массив не мутируется');

  assert.deepEqual(enqueuePending(original, null), [like(ROMANS)]);
  assert.deepEqual(enqueuePending(original, { action: 'like' }), [like(ROMANS)]);
  assert.deepEqual(enqueuePending(null, like(ROMANS)), [like(ROMANS)]);
  assert.deepEqual(enqueuePending([null, 'x', { action: 'like', track: {} }], like(SONNE)), [
    like(SONNE),
  ]);
  assert.equal(pendingCount(null), 0);
  assert.equal(pendingCount([null, {}, { action: 'like', track: {} }]), 0);
});

// --- полный трек: /api/play → /api/stream ---------------------------------

test('streamUrl собирает адрес полного трека', () => {
  // Сервер уже ответил на /api/play: адрес берём как есть.
  assert.equal(streamUrl({ stream: '/api/stream/tr_3135553' }), '/api/stream/tr_3135553');
  // Трек из библиотеки: id уже наш, префикс tr_.
  assert.equal(streamUrl({ id: 'tr_3135553' }), '/api/stream/tr_3135553');
  // Deezer id без префикса: сначала /api/play, иначе это чужой id.
  assert.equal(streamUrl({ id: '3135553' }), '');
  // Чужой адрес в поле stream — не наш маршрут.
  assert.equal(streamUrl({ stream: 'https://evil.example/x.mp3' }), '');
  assert.equal(streamUrl({ stream: '/rest/stream.view?id=1' }), '');
  assert.equal(streamUrl(null), '');
});

test('trackCard собирает тело запроса /api/play', () => {
  const card = trackCard({
    id: 'tr_3135553',
    title: 'Романс',
    artist: 'Сплин',
    album: 'Гранатовый альбом',
    duration: 205,
    explicit: true,
    cover: 'https://cdn.example/c.jpg',
    preview: 'https://cdn.example/p.mp3',
    лишнее: 'не уходит на сервер',
  });

  assert.deepEqual(card, {
    id: '3135553',
    title: 'Романс',
    artist: 'Сплин',
    album: 'Гранатовый альбом',
    duration: 205,
    explicit: true,
    cover: 'https://cdn.example/c.jpg',
    preview: 'https://cdn.example/p.mp3',
    source: 'deezer',
  });
  assert.equal(trackCard({}).id, '');
  assert.equal(trackCard({ id: 'tr_1' }).explicit, false);
});

test('ошибка полного файла даёт запасной адрес превью', () => {
  const track = { id: 'tr_3135553', preview: 'https://cdn.example/p.mp3' };
  const fallback = playbackFallback(track, 'источник не найден');

  assert.equal(fallback.url, '/api/preview?track_id=3135553');
  assert.match(fallback.message, /превью/);
  assert.match(fallback.message, /источник не найден/);

  // Ни превью, ни числового id — запасного адреса нет, но сообщение честное.
  const empty = playbackFallback({ id: 'tr_unknown' }, '');
  assert.equal(empty.url, '');
  assert.match(empty.message, /не играется|не удалось/i);
});

// --- докачка любимого на устройство --------------------------------------

test('missingCopies берёт любимые, которых нет на этом устройстве', () => {
  const plan = missingCopies([ROMANS, SONNE], [favoriteKey(ROMANS)]);

  assert.deepEqual(plan.map(favoriteKey), [favoriteKey(SONNE)]);
});

test('missingCopies уважает лимит и не повторяет один трек', () => {
  const twin = { ...SONNE, id: '78' };

  assert.equal(missingCopies([ROMANS, SONNE], [], 1).length, 1);
  assert.deepEqual(missingCopies([SONNE, twin, ROMANS], [], 10).map(favoriteKey), [
    favoriteKey(SONNE),
    favoriteKey(ROMANS),
  ]);
  assert.deepEqual(missingCopies([ROMANS, SONNE], []), [ROMANS, SONNE]);
});

test('missingCopies пропускает лайки без серверного id', () => {
  // Офлайн-лайк живёт с сентинелом: скачивать нечего, пока сервер не дал id.
  const pending = { ...ROMANS, id: `pending:${favoriteKey(ROMANS)}` };
  const broken = { artist: 'Сплин', title: 'Романс' };

  assert.deepEqual(missingCopies([pending, broken, null, SONNE], [], 5), [SONNE]);
  assert.deepEqual(missingCopies(null, null, 5), []);
  assert.deepEqual(missingCopies([ROMANS], null, 0), []);
});

test('copyDownloadAllowed не докачивает на мобильном трафике', () => {
  assert.equal(copyDownloadAllowed(undefined, true), true);
  assert.equal(copyDownloadAllowed({}, true), true);
  assert.equal(copyDownloadAllowed({ type: 'wifi', effectiveType: '4g' }, true), true);
  assert.equal(copyDownloadAllowed({ effectiveType: '3g' }, true), true);

  // Сотовая сеть, экономия трафика и совсем медленный канал — только по спросу.
  assert.equal(copyDownloadAllowed({ type: 'cellular', effectiveType: '4g' }, true), false);
  assert.equal(copyDownloadAllowed({ saveData: true, effectiveType: '4g' }, true), false);
  assert.equal(copyDownloadAllowed({ effectiveType: '2g' }, true), false);
  assert.equal(copyDownloadAllowed({ effectiveType: 'slow-2g' }, true), false);

  // Нет сети — нет докачки, что бы ни говорил браузер.
  assert.equal(copyDownloadAllowed({ type: 'wifi' }, false), false);
  assert.equal(copyDownloadAllowed(undefined, false), false);
});

test('estimateCopySize считает с запасом и переживает мусор', () => {
  assert.equal(estimateCopySize(205), 205 * 48000);
  assert.equal(estimateCopySize(0), 0);
  assert.equal(estimateCopySize(-10), 0);
  assert.equal(estimateCopySize(null), 0);
  assert.equal(estimateCopySize(Number.NaN), 0);
  assert.equal(estimateCopySize('205'), 0);
});

// --- постоянное хранилище: Android не должен вычищать лайкнутое -----------

test('needsPersistentStorage просит хранилище только когда есть что терять', () => {
  const base = { supported: true, persisted: false, asked: false, favorites: 0 };

  assert.equal(needsPersistentStorage(base), false, 'лайков нет — просить нечего');
  assert.equal(needsPersistentStorage({ ...base, favorites: 3 }), true);
  assert.equal(needsPersistentStorage({ ...base, favorites: 3, persisted: true }), false);
  assert.equal(needsPersistentStorage({ ...base, favorites: 3, supported: false }), false);
  assert.equal(
    needsPersistentStorage({ ...base, favorites: 3, asked: true }),
    false,
    'уже спрашивали — не пристаём каждый запуск',
  );
});

// --- что запускать по клику и в каком порядке -----------------------------

test('playbackPlan: превью идёт до полного трека', () => {
  // Числовой Deezer id: превью есть, звук начнётся почти сразу.
  assert.deepEqual(playbackPlan(ROMANS), ['preview', 'stream']);
  // Локальная копия — первая: она не требует ни сети, ни поиска.
  assert.deepEqual(playbackPlan(ROMANS, true), ['local', 'preview', 'stream']);
});

test('playbackPlan: без превью остаётся только полный трек', () => {
  // `tr_3135553` — тоже числовой Deezer id: превью для него есть.
  assert.deepEqual(playbackPlan({ id: 'tr_3135553', title: 'Романс' }), ['preview', 'stream']);
  assert.deepEqual(playbackPlan(null), ['stream']);
  assert.deepEqual(playbackPlan({ id: 'tr_unknown', title: '' }), ['stream']);
  assert.deepEqual(playbackPlan({ id: 'abc', preview: '' }), ['stream']);
});

// --- прогрев волны --------------------------------------------------------

test('warmCards берёт первые треки и готовит карточки для /api/warm', () => {
  const wave = [ROMANS, SONNE, { id: '99', artist: 'Кино', title: 'Группа крови' }];

  const cards = warmCards(wave, 2);

  assert.deepEqual(cards.map((card) => card.id), ['3135553', '77'], 'id без нашего префикса');
  assert.equal(cards[0].title, 'Романс');
  assert.equal(cards[0].source, 'deezer');
});

test('warmCards не греет мусор и уважает странный лимит', () => {
  const cards = warmCards([null, { title: 'без id' }, ROMANS]);

  assert.equal(cards.length, 1);
  assert.equal(cards[0].id, '3135553');
  assert.deepEqual(warmCards([ROMANS], 0), []);
  assert.deepEqual(warmCards([ROMANS], -1), []);
  assert.deepEqual(warmCards(null), []);
  assert.equal(warmCards([ROMANS, SONNE]).length, 2, 'по умолчанию — первые три');
});
