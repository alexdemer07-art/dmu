import { useState, useSyncExternalStore } from "react";
import {
  ArrowDown,
  ArrowUp,
  ChevronRight,
  Disc3,
  Download,
  Ellipsis,
  Heart,
  ListEnd,
  ListPlus,
  Play,
  Plus,
  Radio,
  ThumbsDown,
  Trash2,
  UserRound,
  X,
} from "lucide-react";
import {
  api,
  bare,
  identify,
  key,
  message,
  time,
  type Playlist,
  type Track,
  type Wave,
} from "../lib/api";
import { useData } from "../lib/useData";
import { useSession } from "./session";
import { Cover, Modal, Status } from "./UI";

export function ArtistPreferences({ artistId }: { artistId: string }) {
  const { notify } = useSession();
  function pref(mode: string) {
    const id = bare(artistId);
    const call = mode
      ? api("artist-pref", { artist_id: id, mode })
      : api("artist-pref/" + encodeURIComponent(id), undefined, "DELETE");
    call
      .then(() => notify("Рекомендации обновлены"))
      .catch((e) => notify(message(e)));
  }
  return (
    <div className="chips">
      <button onClick={() => pref("more")}>Чаще</button>
      <button onClick={() => pref("mute")}>Не играть</button>
      <button onClick={() => pref("")}>Сбросить</button>
    </div>
  );
}

export function Like({ track }: { track: Track }) {
  const { likes, react } = useSession();
  const liked = likes.some((t) => key(t) === key(track));
  return (
    <button
      aria-pressed={liked}
      aria-label={liked ? "Убрать из любимых" : "В любимые"}
      onClick={() => react(track, liked ? "neutral" : "like")}
    >
      <Heart fill={liked ? "currentColor" : "none"} />
    </button>
  );
}
export function Meta({ t }: { t: Track }) {
  return (
    <span className="meta">
      <strong>
        {t.title}
        {t.explicit && <sup> E</sup>}
      </strong>
      <small>
        {t.artist}
        {t.played
          ? " · Прослушано"
          : t.position_ms
            ? " · " + time(t.position_ms / 1000)
            : ""}
      </small>
    </span>
  );
}
export function Reorder({
  index,
  count,
  change,
  active = false,
}: {
  index: number;
  count: number;
  change: (from: number, to: number | null) => void;
  active?: boolean;
}) {
  return (
    <>
      <button
        disabled={!index}
        aria-label="Выше"
        onClick={() => change(index, index - 1)}
      >
        <ArrowUp />
      </button>
      <button
        disabled={index === count - 1}
        aria-label="Ниже"
        onClick={() => change(index, index + 1)}
      >
        <ArrowDown />
      </button>
      <button
        disabled={active}
        aria-label="Удалить из списка"
        onClick={() => change(index, null)}
      >
        <X />
      </button>
    </>
  );
}
export function Tracks({
  items,
  wave,
  edit,
}: {
  items: Track[];
  wave?: Wave;
  edit?: (i: number, to: number | null) => void;
}) {
  const { player, more } = useSession();
  const state = useSyncExternalStore(player.subscribe, player.snapshot);
  return (
    <div>
      {items.map((t, i) => (
        <div
          className={
            "row " +
            (key(t) === (player.current && key(player.current))
              ? "current"
              : "")
          }
          key={t.id + i}
        >
          <button
            className="item"
            onClick={() =>
              state.items === items && state.index === i
                ? player.toggle()
                : player.play(items, i, wave)
            }
          >
            <Cover src={t.cover} />
            <Meta t={t} />
          </button>
          {edit ? (
            <Reorder index={i} count={items.length} change={edit} />
          ) : (
            <>
              <small className="length">{time(t.duration)}</small>
              {!t.show_id && <Like track={t} />}
              <button aria-label={"Меню · " + t.title} onClick={() => more(t)}>
                <Ellipsis />
              </button>
            </>
          )}
        </div>
      ))}
    </div>
  );
}
export function TrackMenu({
  track: t,
  close,
}: {
  track: Track;
  close: () => void;
}) {
  const { player, go, notify, saved, store, busy, erase, react, reload } =
    useSession();
  const [adding, add] = useState(false);
  const lists = useData<{ playlists: Playlist[] }>(adding ? "playlists" : "");
  const has = saved.some((s) => key(s) === key(t));
  function action(fn: () => unknown) {
    close();
    Promise.resolve()
      .then(fn)
      .catch((e) => notify(message(e)));
  }
  function append(id?: string) {
    const name = id ? undefined : prompt("Название плейлиста")?.trim();
    if (!id && !name) return;
    action(async () => {
      await api(
        id ? "playlists/" + id : "playlists",
        { name, add: [await identify(t)] },
        id ? "PATCH" : "POST",
      );
      reload();
      notify("Трек добавлен");
    });
  }
  return (
    <Modal title={adding ? "В плейлист" : t.title} close={close}>
      {adding ? (
        <>
          <button className="line" onClick={() => append()}>
            <Plus />
            Новый плейлист
          </button>
          <Status {...lists} />
          {lists.data?.playlists.map((p) => (
            <button className="line" key={p.id} onClick={() => append(p.id)}>
              {p.name}
              <ChevronRight />
            </button>
          ))}
        </>
      ) : (
        <>
          <div className="inline">
            <Cover src={t.cover} />
            <Meta t={t} />
            {!t.show_id && <Like track={t} />}
          </div>
          <p className="muted">
            {[t.album, t.year, time(t.duration)].filter(Boolean).join(" · ")}
          </p>
          <button
            className="line"
            onClick={() => action(() => player.add(t, true))}
          >
            <Play />
            Слушать следующим
          </button>
          <button
            className="line"
            onClick={() => action(() => player.add(t, false))}
          >
            <ListEnd />В конец очереди
          </button>
          {t.show_id ? (
            <>
              <button
                className="line"
                onClick={() => go({ page: "Подкаст", id: t.show_id })}
              >
                <Radio />К подкасту
              </button>
              <button
                className="line"
                onClick={() =>
                  action(async () => {
                    await api("podcasts/progress/" + t.id, undefined, "DELETE");
                    reload();
                  })
                }
              >
                <Trash2 />
                Сбросить прогресс
              </button>
              <p>{t.description}</p>
            </>
          ) : (
            <>
              <button className="line" onClick={() => add(true)}>
                <ListPlus />
                Добавить в плейлист
              </button>
              <button
                className="line"
                disabled={busy.has(key(t))}
                onClick={() => action(() => (has ? erase(t) : store(t)))}
              >
                {has ? <Trash2 /> : <Download />}
                {has
                  ? "Удалить загрузку"
                  : busy.has(key(t))
                    ? "Загрузка…"
                    : "Скачать"}
              </button>
              <button
                className="line"
                onClick={() =>
                  go({
                    page: "Волна",
                    name: t.title,
                    wave: { seed_track: key(t) },
                  })
                }
              >
                <Radio />
                Волна по треку
              </button>
              {t.artist_id && (
                <button
                  className="line"
                  onClick={() =>
                    go({
                      page: "Артист",
                      id: bare(t.artist_id!),
                      name: t.artist,
                    })
                  }
                >
                  <UserRound />К артисту
                </button>
              )}
              {t.album_id && (
                <button
                  className="line"
                  onClick={() =>
                    go({ page: "Альбом", id: bare(t.album_id!), name: t.album })
                  }
                >
                  <Disc3 />К альбому
                </button>
              )}
              <button
                className="line"
                onClick={() =>
                  action(() => {
                    react(t, "dislike");
                    notify("Трек скрыт из рекомендаций");
                  })
                }
              >
                <ThumbsDown />
                Не рекомендовать трек
              </button>
            </>
          )}
        </>
      )}
    </Modal>
  );
}
