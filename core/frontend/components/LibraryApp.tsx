import { createPortal } from "react-dom";
import {
  useCallback,
  useEffect,
  useRef,
  useState,
  useSyncExternalStore,
} from "react";
import {
  BarChart3,
  ChevronLeft,
  House,
  LibraryBig,
  LogOut,
  Podcast,
  Radio,
  Search,
  Settings,
} from "lucide-react";
import { Player } from "../lib/player";
import { message, read, save, type Profile, type Track } from "../lib/api";
import {
  Session,
  useLibrary,
  useSession,
  type Route,
  type Page,
} from "./session";
import { Ghost } from "./Ghost";
import { Logo } from "./Art";
import { Install } from "./UI";
import { WavePage } from "./WavePage";
import { Playback } from "./Playback";
import { TrackMenu } from "./Tracks";
import {
  Home,
  Library,
  SearchPage,
  Collection,
  PlaylistPage,
  Details,
  ShowPage,
} from "./Catalog";
import { Import, StatsPage } from "./Extras";

const nav = [
  ["Главная", House],
  ["Поиск", Search],
  ["Волна", Radio],
  ["Подкасты", Podcast],
  ["Библиотека", LibraryBig],
] as const;
function Browser({ route: r }: { route: Route }) {
  const { saved, likes, problem, sync } = useSession();
  switch (r.page) {
    case "Главная":
      return <Home />;
    case "Подкасты":
      return <SearchPage podcasts />;
    case "Поиск":
      return <SearchPage />;
    case "Подкаст":
      return <ShowPage id={r.id!} />;
    case "Библиотека":
      return <Library />;
    case "Подборка":
      return <Collection items={r.tracks!} wave={r.wave} />;
    case "Загрузки":
      return <Collection items={saved} />;
    case "Любимые":
      return (
        <>
          {problem && <button onClick={sync}>{problem} · Повторить</button>}
          <Collection items={likes} />
        </>
      );
    case "Альбом":
    case "Артист":
      return <Details route={r} />;
    case "Плейлист":
      return <PlaylistPage id={r.id!} />;
    case "Импорт":
      return <Import />;
    case "Статистика":
      return <StatsPage />;
  }
}
export function LibraryApp({
  user,
  offline,
  logout,
}: {
  user: Profile;
  offline: boolean;
  logout: () => Promise<void>;
}) {
  const [toast, say] = useState("");
  const timer = useRef<ReturnType<typeof setTimeout>>(undefined);
  const notify = useCallback((s: string) => {
    say(s);
    clearTimeout(timer.current);
    timer.current = setTimeout(() => say(""), 3200);
  }, []);
  const [player] = useState(() => new Player(user.id, notify));
  const [routes, push] = useState<Route[]>([
    { page: navigator.onLine && !offline ? "Главная" : "Загрузки" },
  ]);
  const [online, connect] = useState(navigator.onLine);
  const [track, more] = useState<Track>();
  const [open, set] = useState(false);
  const [revision, invalidate] = useState(0);
  const library = useLibrary(user.id, notify);
  const [dark, black] = useState(() => read("dmu:black", false));
  const [auto, download] = useState(() => read(user.id + ":auto", true));
  const route = routes.at(-1)!;
  const onWave = route.page === "Волна";
  const scroll = useRef<HTMLDivElement>(null);
  function clear() {
    more(undefined);
    set(false);
    scroll.current?.scrollTo(0, 0);
  }
  function go(r: Route) {
    clear();
    push((old) => [...old, r]);
  }
  function tab(page: Page) {
    clear();
    push([{ page }]);
  }
  const state = useSyncExternalStore(player.subscribe, player.snapshot);
  useEffect(() => {
    function status() {
      connect(navigator.onLine);
    }
    function keys(e: KeyboardEvent) {
      if (
        document.querySelector("dialog[open]") ||
        (e.target as HTMLElement)?.closest("input,textarea,select")
      )
        return;
      if (e.code === "Space" && !(e.target as HTMLElement)?.closest("button")) {
        e.preventDefault();
        player.toggle();
      }
      if (!e.metaKey && !e.ctrlKey) return;
      if (
        !["KeyF", "KeyP", "Comma", "ArrowLeft", "ArrowRight"].includes(e.code)
      )
        return;
      e.preventDefault();
      if (e.code === "KeyF") tab("Поиск");
      if (e.code === "KeyP" && player.current) set(true);
      if (e.code === "Comma") go({ page: "Настройки" });
      if (e.code === "ArrowLeft") player.previous();
      if (e.code === "ArrowRight") player.next();
    }
    window.addEventListener("keydown", keys);
    window.addEventListener("offline", status);
    window.addEventListener("online", status);
    return () => {
      clearTimeout(timer.current);
      window.removeEventListener("keydown", keys);
      window.removeEventListener("offline", status);
      window.removeEventListener("online", status);
    };
  }, [player]);
  const settings = (
    <button aria-label="Настройки" onClick={() => go({ page: "Настройки" })}>
      <Settings />
      <span>Настройки</span>
    </button>
  );
  const back = routes.length > 1 && (
    <button
      aria-label="Назад"
      onClick={() => {
        clear();
        push(routes.slice(0, -1));
      }}
    >
      <ChevronLeft />
    </button>
  );
  const target = document.querySelector("dialog[open]:last-of-type .sheet");
  const notification = (
    <div className="toast" role="status">
      {toast}
    </div>
  );
  return (
    <Session.Provider
      value={{
        ...library,
        notify,
        player,
        go,
        more,
        revision,
        reload: () => invalidate((n) => n + 1),
      }}
    >
      <div
        className={
          "app " +
          (dark ? "black " : "") +
          (onWave ? "waveScreen" : state.index >= 0 ? "hasTrack" : "")
        }
      >
        <nav>
          <Logo />
          {nav.map(([page, Icon]) => (
            <button
              key={page}
              aria-current={
                (onWave ? route.page : routes[0].page) === page
                  ? "page"
                  : undefined
              }
              onClick={() => tab(page)}
            >
              <Icon />
              {page}
            </button>
          ))}
          {settings}
        </nav>
        <main ref={scroll}>
          {onWave ? (
            <WavePage
              key={routes.length}
              route={route}
              leading={back || settings}
              openPlayer={() => set(true)}
            />
          ) : (
            <>
              <header>
                {back}
                <h1>{route.name || route.page}</h1>
                {(!online || offline) && (
                  <button
                    className="offlineBadge"
                    onClick={() => {
                      if (route.page !== "Загрузки") go({ page: "Загрузки" });
                      else scroll.current?.scrollTo(0, 0);
                    }}
                  >
                    <Ghost mood="offline" />
                    Офлайн
                  </button>
                )}
                {route.page !== "Настройки" && settings}
              </header>
              {route.page === "Настройки" ? (
                <>
                  <h2>{user.username}</h2>
                  <button
                    className="line"
                    onClick={() => go({ page: "Статистика" })}
                  >
                    <BarChart3 />
                    Статистика
                  </button>
                  <label className="line">
                    <input
                      type="checkbox"
                      checked={auto}
                      onChange={() => {
                        save(user.id + ":auto", !auto);
                        download(!auto);
                      }}
                    />
                    Скачивать новые любимые треки
                  </label>
                  <label className="line">
                    <input
                      type="checkbox"
                      checked={dark}
                      onChange={() => {
                        save("dmu:black", !dark);
                        black(!dark);
                      }}
                    />
                    Чёрный фон
                  </label>
                  <Install />
                  {user.role === "owner" && (
                    <a href="/admin" className="line">
                      Обзор сервера
                    </a>
                  )}
                  <button
                    className="line"
                    onClick={() => logout().catch((e) => notify(message(e)))}
                  >
                    <LogOut />
                    Выйти
                  </button>
                </>
              ) : (
                <Browser
                  key={route.page + route.id + routes.length}
                  route={route}
                />
              )}
            </>
          )}
        </main>
        <Playback hideMini={onWave} open={open} set={set} />
        {track && <TrackMenu track={track} close={() => more(undefined)} />}
        {toast && (target ? createPortal(notification, target) : notification)}
      </div>
    </Session.Provider>
  );
}
