export type Profile = { id: string; username: string; role: string };
export type Track = {
  id: string;
  title: string;
  artist?: string;
  artist_id?: string;
  album?: string;
  album_id?: string;
  cover?: string;
  year?: number;
  duration?: number;
  explicit?: boolean;
  preview?: string;
  show_id?: string;
  position_ms?: number;
  played?: boolean;
  description?: string;
};
export type Wave = {
  seed_track?: string;
  station?: string;
  genre?: string;
  subgenre?: string;
};
export type Playlist = { id: string; name: string; songCount: number };
export type Reaction = { track: Track; mode: "like" | "dislike" | "neutral" };
export const bare = (id: string) => String(id).replace(/^(tr|ar|al)_/, "");
export const key = (t: Track) => (t.show_id ? t.id : bare(t.id));
export function card(t: Track) {
  return {
    ...t,
    id: bare(t.id),
    artist_id: t.artist_id ? bare(t.artist_id) : null,
    album_id: t.album_id ? bare(t.album_id) : null,
    source: "deezer",
  };
}
export function time(seconds = 0) {
  const s = Number.isFinite(seconds) ? Math.max(0, Math.floor(seconds)) : 0;
  return Math.floor(s / 60) + ":" + String(s % 60).padStart(2, "0");
}
export const message = (e: unknown) =>
  e instanceof Error ? e.message : "Не удалось выполнить запрос";
export async function api<T = unknown>(
  path: string,
  body?: unknown,
  method = body ? "POST" : "GET",
  signal?: AbortSignal,
): Promise<T> {
  const res = await fetch("/api/" + path, {
    method,
    signal,
    credentials: "same-origin",
    cache: "no-store",
    headers:
      method === "GET"
        ? {}
        : { "X-DMU-CSRF": "1", "Content-Type": "application/json" },
    body: JSON.stringify(body),
    keepalive: path === "listens" || path === "podcasts/progress",
  });
  const json = await res.json().catch(() => null);
  const data = json?.["subsonic-response"] ?? json;
  if (!res.ok || !data || data.status === "failed") {
    const err = data?.error;
    if (
      !path.startsWith("auth/") &&
      (res.status === 401 ||
        err?.code === 40 ||
        err?.message === "Required parameter is missing: u")
    )
      window.dispatchEvent(new Event("signed-out"));
    throw Error(
      err?.message ||
        (typeof err === "string" && err) ||
        (typeof data?.detail === "string" && data.detail) ||
        "Сервер DMU недоступен",
    );
  }
  return data;
}
export async function identify(t: Track) {
  if (t.id.startsWith("tr_")) return t.id;
  return (await api<{ track_id: string }>("play", card(t))).track_id;
}
export const stream = (id: string) => "/api/stream/" + encodeURIComponent(id);
export function wavePath(wave: Wave, tracks: Track[] = []) {
  const params = new URLSearchParams(wave);
  if (tracks.length)
    params.set("exclude", tracks.slice(-200).map(key).join(","));
  return "wave?" + params;
}
export function read<T>(id: string, initial: T): T {
  try {
    return JSON.parse(localStorage.getItem(id) ?? "null") ?? initial;
  } catch {
    return initial;
  }
}
export function save(id: string, value: unknown) {
  try {
    localStorage.setItem(id, JSON.stringify(value));
    return true;
  } catch {
    return false;
  }
}
