import { identify, key, stream, type Track } from "./api";

// Separate metadata so opening the library does not read all audio into RAM.
// WebKit can reject Blob writes in private sessions. Store bytes and MIME instead.
type FileData = { bytes: ArrayBuffer; type: string };
function store<T>(
  user: string,
  access: IDBTransactionMode,
  run: (tracks: IDBObjectStore, files: IDBObjectStore) => IDBRequest<T>,
): Promise<T> {
  return new Promise((resolve, reject) => {
    const open = indexedDB.open("dmu-downloads-v1-" + user, 1);
    open.onupgradeneeded = () => {
      open.result.createObjectStore("tracks");
      open.result.createObjectStore("files");
    };
    open.onerror = () => reject(open.error);
    open.onsuccess = () => {
      const db = open.result;
      const tx = db.transaction(["tracks", "files"], access);
      try {
        const req = run(tx.objectStore("tracks"), tx.objectStore("files"));
        tx.oncomplete = () => resolve(req.result);
        tx.onabort = () => reject(tx.error);
      } catch (e) {
        tx.abort();
        reject(e);
      } finally {
        db.close();
      }
    };
  });
}
export async function copy(user: string, t: Track) {
  const data = await store<FileData | undefined>(user, "readonly", (_, files) =>
    files.get(key(t)),
  );
  return data ? new Blob([data.bytes], { type: data.type }) : undefined;
}
export const remove = (user: string, t: Track) =>
  store(user, "readwrite", (tracks, files) => {
    files.delete(key(t));
    return tracks.delete(key(t));
  });
export const copies = (user: string) =>
  store<Track[]>(user, "readonly", (tracks) => tracks.getAll());
export async function download(user: string, t: Track) {
  const id = await identify(t);
  const response = await fetch(stream(id), { cache: "no-store" });
  const type = response.headers.get("content-type") || "";
  if (
    response.status !== 200 ||
    !/^audio\/|^application\/octet-stream/.test(type)
  )
    throw Error("Не удалось скачать полную версию");
  const estimate = await navigator.storage?.estimate?.().catch(() => undefined);
  const size =
    Number(response.headers.get("content-length")) ||
    (t.duration || 240) * 40000;
  if (estimate?.quota && (estimate.usage || 0) + size > estimate.quota * 0.9)
    throw Error("Недостаточно места для загрузки");
  const bytes = await response.arrayBuffer();
  if (!bytes.byteLength) throw Error("Пустой файл");
  await store(user, "readwrite", (tracks, files) => {
    files.put({ bytes, type }, key(t));
    return tracks.put({ ...t, id }, key(t));
  });
  navigator.storage?.persist?.().catch(() => {});
}
