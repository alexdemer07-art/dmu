// Обёртка над IndexedDB для любимых треков: только хранилище, без DOM.
//
// Тест проверяет две вещи, которые легко сломать: импорт ничего не открывает
// (иначе модуль падал бы там, где IndexedDB нет) и API действительно экспортирован.
// Настоящую работу с базой проверяет браузер: в Node нет IndexedDB.
import assert from 'node:assert/strict';
import test from 'node:test';

const API = ['deleteFavorite', 'favoritesUsage', 'getFavorite', 'listFavorites', 'putFavorite'];

test('импорт не трогает indexedDB и отдаёт все функции', async () => {
  // Если модуль читает globalThis.indexedDB на верхнем уровне, геттер бросит.
  let touched = 0;
  Object.defineProperty(globalThis, 'indexedDB', {
    configurable: true,
    get() {
      touched += 1;
      throw new Error('indexedDB трогать на импорте нельзя');
    },
  });

  try {
    const module = await import(`../cache.mjs?lazy=${Date.now()}`);
    assert.equal(touched, 0, 'импорт не должен обращаться к indexedDB');
    assert.deepEqual(Object.keys(module).sort(), API);
    for (const name of API) {
      assert.equal(typeof module[name], 'function', name);
    }
  } finally {
    delete globalThis.indexedDB;
  }
});

test('без indexedDB функции отказывают понятной ошибкой', async () => {
  const module = await import('../cache.mjs');

  await assert.rejects(module.listFavorites(), (error) => /IndexedDB/i.test(error.message));
  await assert.rejects(module.getFavorite('сплин|романс'), (error) => /IndexedDB/i.test(error.message));
  await assert.rejects(
    module.putFavorite({ key: 'сплин|романс', track: { title: 'Романс' }, blob: null, size: 1 }),
    (error) => /IndexedDB/i.test(error.message),
  );
});
