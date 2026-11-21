// Локальное хранилище любимых треков: тонкая обёртка над IndexedDB.
//
// Зачем отдельный модуль: `app.mjs` — DOM и сеть, `lib.mjs` — чистые функции,
// а здесь только база. Так браузерную часть можно менять, не трогая плеер, и
// наоборот.
//
// Правила, которые здесь держатся:
// * `indexedDB` читается только в момент вызова: без него модуль импортируется
//   молча, а функция отказывает понятной ошибкой (приватный режим, старый браузер);
// * метаданные (`favorites`) и аудио (`blobs`) — разные store: список любимых
//   не тянет из базы мегабайты аудио;
// * транзакции закрываются сами: мы всегда дожидаемся `complete`, а не глотаем
//   ошибку в `onsuccess` одного запроса.
//
// Никакого DOM и `app.mjs` здесь нет и быть не должно.

const DB_NAME = 'dmu-favorites';
const DB_VERSION = 1;
const FAVORITES_STORE = 'favorites';
const BLOBS_STORE = 'blobs';

/** Обещание открытой базы: одна на процесс, создаётся при первом вызове. */
let opening = null;

function indexedDb() {
  const factory = globalThis.indexedDB;
  if (!factory) {
    throw new Error(
      'IndexedDB недоступен: браузер не даёт локальное хранилище (приватный режим?)',
    );
  }
  return factory;
}

function openDatabase() {
  if (opening) return opening;

  opening = new Promise((resolve, reject) => {
    let request;
    try {
      request = indexedDb().open(DB_NAME, DB_VERSION);
    } catch (error) {
      reject(error);
      return;
    }

    request.onupgradeneeded = () => {
      const db = request.result;
      if (!db.objectStoreNames.contains(FAVORITES_STORE)) {
        db.createObjectStore(FAVORITES_STORE, { keyPath: 'key' });
      }
      if (!db.objectStoreNames.contains(BLOBS_STORE)) {
        db.createObjectStore(BLOBS_STORE, { keyPath: 'key' });
      }
    };
    request.onsuccess = () => resolve(request.result);
    request.onerror = () =>
      reject(request.error || new Error('не удалось открыть локальное хранилище'));
    request.onblocked = () =>
      reject(new Error('локальное хранилище занято другой вкладкой, закрой её'));
  });

  // Неудачное открытие не кэшируем навсегда: следующая попытка может пройти.
  opening.catch(() => {
    opening = null;
  });
  return opening;
}

/** Ждёт завершения транзакции, а не только одного запроса. */
function transact(stores, mode, work) {
  return openDatabase().then(
    (db) =>
      new Promise((resolve, reject) => {
        let tx;
        try {
          tx = db.transaction(stores, mode);
        } catch (error) {
          reject(error);
          return;
        }

        tx.oncomplete = () => resolve();
        tx.onerror = () => reject(tx.error || new Error('транзакция не удалась'));
        tx.onabort = () => reject(tx.error || new Error('транзакция отменена'));

        try {
          work(tx);
        } catch (error) {
          try {
            tx.abort();
          } catch {
            // Транзакция уже закрыта — важен исходный отказ, а не этот.
          }
          reject(error);
        }
      }),
  );
}

/**
 * Сохраняет любимый трек: метаданные и аудио одной транзакцией.
 *
 * `blob` может быть `null` (трек отмечен, копии ещё нет) — тогда в `blobs`
 * ложится пустая запись, и `getFavorite` вернёт `blob: null`.
 */
export async function putFavorite({ key, track, blob = null, size = 0, addedAt } = {}) {
  if (!key) throw new Error('putFavorite: нужен ключ трека');

  await transact([FAVORITES_STORE, BLOBS_STORE], 'readwrite', (tx) => {
    tx.objectStore(FAVORITES_STORE).put({
      key,
      track: track ?? null,
      size: Number(size) || 0,
      addedAt: addedAt ?? Date.now(),
    });
    tx.objectStore(BLOBS_STORE).put({ key, blob });
  });
}

/** Любимый трек целиком: `{track, blob, size, addedAt}` или `null`. */
export async function getFavorite(key) {
  if (!key) return null;

  return openDatabase().then(
    (db) =>
      new Promise((resolve, reject) => {
        const tx = db.transaction([FAVORITES_STORE, BLOBS_STORE], 'readonly');
        const meta = tx.objectStore(FAVORITES_STORE).get(key);
        const audio = tx.objectStore(BLOBS_STORE).get(key);

        tx.oncomplete = () => {
          if (!meta.result) {
            resolve(null);
            return;
          }
          resolve({
            track: meta.result.track,
            blob: audio.result ? audio.result.blob : null,
            size: meta.result.size,
            addedAt: meta.result.addedAt,
          });
        };
        tx.onerror = () => reject(tx.error || new Error('чтение любимого не удалось'));
        tx.onabort = () => reject(tx.error || new Error('чтение любимого отменено'));
      }),
  );
}

/** Удаляет и метаданные, и копию: «убрал лайк» не должен оставлять мусор. */
export async function deleteFavorite(key) {
  if (!key) return;

  await transact([FAVORITES_STORE, BLOBS_STORE], 'readwrite', (tx) => {
    tx.objectStore(FAVORITES_STORE).delete(key);
    tx.objectStore(BLOBS_STORE).delete(key);
  });
}

/** Список любимых без аудио, свежие сверху. */
export async function listFavorites() {
  const db = await openDatabase();

  return new Promise((resolve, reject) => {
    const tx = db.transaction(FAVORITES_STORE, 'readonly');
    const request = tx.objectStore(FAVORITES_STORE).getAll();

    // Ждём закрытия транзакции, а не ответа одного запроса: так отмена
    // транзакции не оставит нас с половиной данных.
    tx.oncomplete = () => {
      const rows = request.result || [];
      resolve(
        rows
          .map(({ key, track, size, addedAt }) => ({ key, track, size, addedAt }))
          .sort((left, right) => (right.addedAt || 0) - (left.addedAt || 0)),
      );
    };
    tx.onerror = () => reject(tx.error || new Error('чтение любимых не удалось'));
    tx.onabort = () => reject(tx.error || new Error('чтение любимых отменено'));
  });
}

/** Сколько байт занято любимыми: `size` из метаданных, без чтения аудио. */
export async function favoritesUsage() {
  const rows = await listFavorites();
  return rows.reduce((total, row) => total + (Number(row.size) || 0), 0);
}
