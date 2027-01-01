import { createContext, useContext, useState, useEffect, useRef } from "react";
import {
  api,
  card,
  key,
  message,
  read,
  save,
  type Reaction,
  type Track,
  type Wave,
} from "../lib/api";
import { Player } from "../lib/player";
import { copies, download, remove } from "../lib/offline";

export type Page =
  | "Главная"
  | "Поиск"
  | "Волна"
  | "Подкасты"
  | "Библиотека"
  | "Загрузки"
  | "Любимые"
  | "Импорт"
  | "Настройки"
  | "Статистика"
  | "Альбом"
  | "Артист"
  | "Плейлист"
  | "Подкаст"
  | "Подборка";
export type Route = {
  page: Page;
  id?: string;
  name?: string;
  tracks?: Track[];
  wave?: Wave;
};

export function useLibrary(user: string, notify: (s: string) => void) {
  const [saved, setSaved] = useState<Track[]>([]);
  const [likes, setLikes] = useState<Track[]>([]);
  const [busy, setBusy] = useState(new Set<string>());
  const [problem, setProblem] = useState("");
  const pending = "dmu:pending:v1:" + user;
  const cache = "dmu:likes:v1:" + user;
  const working = useRef(false);
  const attempts = useRef(new Set<string>());
  const generation = useRef(0);
  function refresh() {
    copies(user)
      .then(setSaved)
      .catch(() => {});
  }
  async function store(track: Track) {
    const k = key(track);
    if (attempts.current.has(k)) return;
    attempts.current.add(k);
    setBusy(new Set(attempts.current));
    try {
      await download(user, track);
      refresh();
      notify("Сохранено в загрузках");
    } catch (e) {
      notify(message(e));
    } finally {
      attempts.current.delete(k);
      setBusy(new Set(attempts.current));
    }
  }
  function remember(tracks: Track[]) {
    setLikes(tracks);
    save(cache, tracks);
  }
  async function sync() {
    if (working.current || !navigator.onLine) return;
    working.current = true;
    let version = generation.current;
    try {
      while (true) {
        const [item] = read<Reaction[]>(pending, []);
        if (!item) break;
        const result = await api<{ track_id: string }>("reaction", {
          ...item,
          profile: user,
          track: card(item.track),
        });
        const current = read<Reaction[]>(pending, []);
        if (
          current[0]?.mode === item.mode &&
          key(current[0].track) === key(item.track)
        ) {
          if (!save(pending, current.slice(1)))
            throw Error("Не удалось обновить очередь лайков");
        }
        if (item.mode === "like" && read(user + ":auto", true))
          store({ ...item.track, id: result.track_id });
      }
      version = generation.current;
      const res = await api<{ tracks: Track[] }>("likes");
      if (version === generation.current) remember(res.tracks);
      setProblem("");
    } catch (e) {
      setProblem(message(e));
    } finally {
      working.current = false;
      if (generation.current !== version) sync();
    }
  }
  useEffect(() => {
    refresh();
    setLikes(read(cache, []));
    sync();
    window.addEventListener("online", sync);
    return () => window.removeEventListener("online", sync);
  }, [user]);
  function react(track: Track, mode: Reaction["mode"]) {
    const queue = read<Reaction[]>(pending, []).filter(
      (r) => key(r.track) !== key(track),
    );
    if (!save(pending, [...queue, { track, mode }])) {
      notify("Не удалось сохранить действие");
      return;
    }
    generation.current++;
    const others = likes.filter((t) => key(t) !== key(track));
    remember(mode === "like" ? [track, ...others] : others);
    if (!navigator.onLine) notify("Изменения отправятся при подключении");
    sync();
  }
  return {
    saved,
    likes,
    react,
    store,
    busy,
    sync,
    problem,
    erase: (t: Track) =>
      remove(user, t)
        .then(refresh)
        .catch((e) => notify(message(e))),
  };
}
export const Session = createContext<
  ReturnType<typeof useLibrary> & {
    player: Player;
    go: (r: Route) => void;
    more: (t: Track) => void;
    notify: (s: string) => void;
    revision: number;
    reload: () => void;
  }
>(null!);
export const useSession = () => useContext(Session);
