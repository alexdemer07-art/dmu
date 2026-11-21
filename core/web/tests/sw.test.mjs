// Поведение service worker: что кэшируется, а что — никогда.
//
// Строки в `sw.js` не проверяем: тест поднимает файл в `node:vm` с моками
// `self`, `caches` и `fetch` и дёргает настоящий обработчик `fetch`. Так мутация
// вида «убрать guard» ловится по последствиям, а не по тексту файла.
import assert from 'node:assert/strict';
import { readFile } from 'node:fs/promises';
import test from 'node:test';
import vm from 'node:vm';

const ORIGIN = 'https://music.test';
const SW_PATH = new URL('../sw.js', import.meta.url);

/**
 * Поднимает sw.js в песочнице.
 *
 * `cacheHit` — что вернёт `caches.match` (то есть «ответ уже в кэше»).
 */
async function loadWorker({ cacheHit = undefined } = {}) {
  const source = await readFile(SW_PATH, 'utf8');
  const handlers = new Map();
  const calls = { fetched: [], put: [], matched: [] };

  const cache = {
    add: async () => undefined,
    put: async (request) => {
      calls.put.push(request.url);
    },
    match: async () => undefined,
  };

  const self = {
    location: { origin: ORIGIN },
    addEventListener: (name, handler) => handlers.set(name, handler),
    skipWaiting: () => undefined,
    clients: { claim: () => undefined },
  };

  const caches = {
    open: async () => cache,
    keys: async () => [],
    delete: async () => true,
    match: async (request) => {
      calls.matched.push(request.url);
      return cacheHit;
    },
  };

  const context = vm.createContext({
    self,
    caches,
    URL,
    console,
    fetch: async (request) => {
      calls.fetched.push(request.url);
      return { ok: true, clone: () => ({ copy: true }) };
    },
  });

  vm.runInContext(source, context, { filename: 'sw.js' });

  const onFetch = handlers.get('fetch');
  assert.equal(typeof onFetch, 'function', 'sw.js должен регистрировать fetch');

  /** Один запрос через обработчик: вернёт `respondWith`-промис или undefined. */
  function request(url, method = 'GET') {
    const event = {
      request: { url, method },
      response: undefined,
      respondWith(promise) {
        this.response = promise;
      },
    };
    onFetch(event);
    return event.response;
  }

  return { request, calls };
}

test('данные не кэшируются: /api и /rest не проходят в respondWith', async () => {
  const { request, calls } = await loadWorker();

  for (const url of [`${ORIGIN}/api/search?q=daft`, `${ORIGIN}/rest/stream?id=tr_1`]) {
    assert.equal(request(url), undefined, url);
  }
  assert.deepEqual(calls.fetched, []);
  assert.deepEqual(calls.put, []);
});

test('аудио и прочие данные мимо оболочки не кэшируются', async () => {
  const { request, calls } = await loadWorker();

  for (const url of [`${ORIGIN}/track.mp3`, `${ORIGIN}/api/stream/tr_1`]) {
    assert.equal(request(url), undefined, url);
  }
  assert.deepEqual(calls.put, []);
});

test('не-GET и чужой origin не кэшируются', async () => {
  const { request, calls } = await loadWorker();

  assert.equal(request(`${ORIGIN}/app.mjs`, 'POST'), undefined);
  assert.equal(request('https://deezer.example/cover.jpg'), undefined);
  assert.deepEqual(calls.fetched, []);
});

test('оболочка кэшируется: fetch и put для /app.mjs', async () => {
  const { request, calls } = await loadWorker();

  const response = request(`${ORIGIN}/app.mjs`);
  assert.ok(response, 'оболочка должна идти через respondWith');
  await response;

  assert.deepEqual(calls.fetched, [`${ORIGIN}/app.mjs`]);
  assert.deepEqual(calls.put, [`${ORIGIN}/app.mjs`]);
});

test('готовая копия оболочки отдаётся из кэша без сети', async () => {
  const cached = { fromCache: true };
  const { request, calls } = await loadWorker({ cacheHit: cached });

  const response = request(`${ORIGIN}/index.html`);
  assert.equal(await response, cached);
  assert.deepEqual(calls.fetched, [], 'при попадании в кэш сеть не трогаем');
});
