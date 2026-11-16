// Тесты чистой логики веб-клиента. Запуск: node --test core/web/tests
import assert from 'node:assert/strict';
import test from 'node:test';

import {
  SHELL_PATHS,
  apiUrl,
  buildUrl,
  errorMessage,
  formatDuration,
  inviteCodeFromPath,
  isAuthFailure,
  isShellPath,
  needsCsrf,
  pickMatched,
  playableQueue,
  previewUrl,
  requestHeaders,
  subtitleFor,
  summarizeCommit,
  summarizeResolve,
  trackKey,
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

test('playableQueue оставляет только то, что можно проиграть', () => {
  const items = [
    { title: 'a', preview: 'https://x/1.mp3' },
    { title: 'b', preview: null },
    { title: 'c' },
  ];
  assert.deepEqual(
    playableQueue(items).map((item) => item.title),
    ['a'],
  );
  assert.deepEqual(playableQueue(null), []);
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
