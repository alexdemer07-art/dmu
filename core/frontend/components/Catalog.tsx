import { useEffect, useState } from "react";
import {
  ArrowRight,
  ChevronRight,
  Download,
  Heart,
  History,
  ListMusic,
  Pencil,
  Play,
  Plus,
  RefreshCw,
  Search,
  Shuffle,
  Trash2,
  Upload,
} from "lucide-react";
import {
  api,
  message,
  read,
  save,
  wavePath,
  type Track,
  type Wave,
  type Playlist,
} from "../lib/api";
import { shuffled } from "../lib/player";
import { useData } from "../lib/useData";
import { useSession, type Route } from "./session";
import { Tracks, Meta, ArtistPreferences } from "./Tracks";
import { Ghost, GhostStatus } from "./Ghost";
import { Art } from "./Art";
import { Cover, Status } from "./UI";

type Song = Track & { coverArt?: string; albumId?: string; artistId?: string };
type Shelf = {
  key: string;
  title: string;
  songs: Song[];
  genre?: string;
  subgenres?: string[];
};
type Artist = { id: string; name: string; picture?: string };
type Album = { id: string; title: string; cover?: string; year?: string };
type Show = {
  id: string;
  title: string;
  cover_url?: string;
  author?: string;
  is_favorite: boolean;
  description?: string;
};
type Episode = Track & { show_title?: string; cover_url?: string };
const episodes = (items: Episode[], show?: Show) =>
  items.map((t) => ({
    ...t,
    artist: t.show_title || show?.title,
    cover: t.cover_url || show?.cover_url,
  }));

function Hero({
  wave = {},
  title = "Моя волна",
}: {
  wave?: Wave;
  title?: string;
}) {
  const { player, notify } = useSession();
  const [busy, set] = useState(false);
  async function start() {
    set(true);
    try {
      const { tracks } = await api<{ tracks: Track[] }>(wavePath(wave));
      if (!tracks.length) throw Error("Нет подходящих треков");
      player.play(tracks, 0, wave);
    } catch (e) {
      notify(message(e));
    } finally {
      set(false);
    }
  }
  return (
    <div className="hero">
      {busy ? <Ghost /> : <Art />}
      <div>
        <h2>{title}</h2>
        <button className="primary" onClick={start} disabled={busy}>
          <Play fill="currentColor" />
          {busy ? "Подбираем…" : "Слушать"}
        </button>
      </div>
    </div>
  );
}

export function Home() {
  const { go, player, more } = useSession();
  const feed = useData<{ shelves: Shelf[] }>("home");
  return (
    <>
      <Hero />
      <Status
        {...feed}
        empty={
          feed.data && !feed.data.shelves.length
            ? "Каталог пока пуст"
            : undefined
        }
      />
      {feed.data?.shelves.map((s) => {
        const tracks = s.songs.map((t) => ({
          ...t,
          cover: t.cover || t.coverArt,
          album_id: t.album_id || t.albumId,
          artist_id: t.artist_id || t.artistId,
        }));
        const wave =
          s.key === "mood:work"
            ? { station: "work" }
            : s.genre
              ? { genre: s.genre }
              : undefined;
        return (
          tracks.length > 0 && (
            <section key={s.key}>
              <button
                className="heading"
                onClick={() =>
                  go({ page: "Подборка", name: s.title, tracks, wave })
                }
              >
                {s.title}
                <ChevronRight />
              </button>
              <div className="cards">
                {tracks.map((t, i) => (
                  <div className="tile" key={t.id}>
                    <button onClick={() => player.play(tracks, i, wave)}>
                      <Cover src={t.cover} />
                      <Meta t={t} />
                    </button>
                    <button
                      aria-label={"Меню · " + t.title}
                      className="tileMenu"
                      onClick={() => more(t)}
                    >
                      •••
                    </button>
                  </div>
                ))}
              </div>
            </section>
          )
        );
      })}
    </>
  );
}

export function WavePage({ route }: { route: Route }) {
  const [choice, choose] = useState<Wave>(route.wave || {});
  const list = useData<{ tracks: Track[] }>(wavePath(choice));
  const { player } = useSession();
  const genres = [
    "Pop",
    "Electronic",
    "Hip-Hop & R&B",
    "Rock & Alternative",
    "Afro & Latin",
    "Jazz & Classical",
    "Chanson",
    "Folk & Acoustic",
    "Blues",
  ];
  return (
    <>
      <div className="chips">
        <button
          aria-pressed={!Object.keys(choice).length}
          onClick={() => choose({})}
        >
          Для вас
        </button>
        <button
          aria-pressed={!!choice.station}
          onClick={() => choose({ station: "work" })}
        >
          Для работы
        </button>
        {genres.map((g) => (
          <button
            key={g}
            aria-pressed={choice.genre === g}
            onClick={() => choose({ genre: g })}
          >
            {g}
          </button>
        ))}
      </div>
      <div className="inline">
        <button
          className="primary"
          disabled={list.loading || !list.data?.tracks.length}
          onClick={() => player.play(list.data!.tracks, 0, choice)}
        >
          <Play />
          Слушать волну
        </button>
        <button
          aria-label="Обновить волну"
          disabled={list.loading}
          onClick={list.reload}
        >
          <RefreshCw />
        </button>
      </div>
      {list.loading || (!list.data && !list.error) ? (
        <GhostStatus>Подбираем музыку…</GhostStatus>
      ) : (
        <Status
          {...list}
          empty={
            list.data && !list.data.tracks.length
              ? "Выберите другой жанр"
              : undefined
          }
        />
      )}
      {list.data && !list.loading && (
        <Tracks items={list.data.tracks} wave={choice} />
      )}
    </>
  );
}

function Cards({
  artists,
  albums,
  shows,
}: {
  artists?: Artist[];
  albums?: Album[];
  shows?: Show[];
}) {
  const { go } = useSession();
  return (
    <div className="cards">
      {artists?.map((a) => (
        <button
          key={a.id}
          className="tile artist"
          onClick={() => go({ page: "Артист", name: a.name, id: a.id })}
        >
          <Cover src={a.picture} />
          <strong>{a.name}</strong>
        </button>
      ))}
      {albums?.map((a) => (
        <button
          key={a.id}
          className="tile"
          onClick={() => go({ page: "Альбом", name: a.title, id: a.id })}
        >
          <Cover src={a.cover} />
          <strong>{a.title}</strong>
          <small>{a.year}</small>
        </button>
      ))}
      {shows?.map((s) => (
        <button
          key={s.id}
          className="tile"
          onClick={() => go({ page: "Подкаст", name: s.title, id: s.id })}
        >
          <Cover src={s.cover_url} />
          <strong>{s.title}</strong>
          <small>{s.author}</small>
        </button>
      ))}
    </div>
  );
}
export function SearchPage({ podcasts = false }: { podcasts?: boolean }) {
  const { player } = useSession();
  const [query, type] = useState("");
  const [q, set] = useState("");
  const historyKey = "dmu:search:" + player.user;
  const history = read<string[]>(historyKey, []);
  useEffect(() => {
    const timer = setTimeout(() => set(query.trim()), 330);
    return () => clearTimeout(timer);
  }, [query]);
  const result = useData<{
    tracks?: Track[];
    artists?: Artist[];
    shows?: Show[];
  }>(
    q
      ? (podcasts ? "podcasts/" : "") + "search?q=" + encodeURIComponent(q)
      : "",
  );
  const searching =
    query.trim() && (q !== query.trim() || (!result.data && !result.error));
  const { tracks, artists, shows } = result.data || {};
  useEffect(() => {
    if (q && result.data)
      save(historyKey, [q, ...history.filter((v) => v !== q)].slice(0, 8));
  }, [result.data]);
  return (
    <>
      <label className="field">
        <Search />
        <input
          placeholder={podcasts ? "Поиск подкастов" : "Трек или исполнитель"}
          aria-label="Поиск"
          autoFocus={!podcasts}
          value={query}
          onChange={(e) => type(e.target.value)}
          type="search"
        />
      </label>
      {searching ? (
        <GhostStatus>
          {podcasts ? "Ищем подкасты…" : "Ищем музыку…"}
        </GhostStatus>
      ) : query.trim() ? (
        <>
          <Status
            {...result}
            empty={
              !tracks?.length && !artists?.length && !shows?.length
                ? "Ничего не найдено"
                : undefined
            }
          />
          {!!artists?.length && (
            <>
              <h2>Исполнители</h2>
              <Cards artists={artists} />
            </>
          )}
          {!!shows?.length && <Cards shows={shows} />}
          {!!tracks?.length && (
            <>
              <h2>Треки</h2>
              <Tracks items={tracks} />
            </>
          )}
        </>
      ) : podcasts ? (
        <Podcasts />
      ) : (
        <>
          {!!history.length && (
            <>
              <h2>Недавние запросы</h2>
              {history.map((h) => (
                <button key={h} className="line" onClick={() => type(h)}>
                  <History />
                  {h}
                </button>
              ))}
            </>
          )}
          <h2>Жанры</h2>
          <div className="genres">
            {[
              "Pop",
              "Electronic",
              "Hip-Hop & R&B",
              "Rock & Alternative",
              "Jazz & Classical",
              "Folk & Acoustic",
            ].map((g) => (
              <Genre key={g} genre={g} />
            ))}
          </div>
        </>
      )}
    </>
  );
}
function Genre({ genre }: { genre: string }) {
  const { go } = useSession();
  return (
    <button onClick={() => go({ page: "Волна", name: genre, wave: { genre } })}>
      {genre}
      <ArrowRight />
    </button>
  );
}
export function Details({ route: r }: { route: Route }) {
  const { go } = useSession();
  const artist = r.page === "Артист";
  const detail = useData<{
    tracks?: Track[];
    top?: Track[];
    artist?: Artist;
    album?: Album;
    albums: Album[];
    similar: Artist[];
  }>((artist ? "artist/" : "album/") + encodeURIComponent(r.id!));
  const d = detail.data;
  return (
    <>
      <Status {...detail} />
      {d && (
        <>
          <div className="feature">
            <Cover src={d.artist?.picture || d.album?.cover} />
            <div>
              {artist ? (
                <ArtistPreferences artistId={r.id!} />
              ) : (
                <button
                  onClick={() =>
                    go({
                      page: "Артист",
                      name: d.tracks?.[0]?.artist,
                      id: d.tracks?.[0]?.artist_id,
                    })
                  }
                >
                  {d.tracks?.[0]?.artist}
                  <ChevronRight />
                </button>
              )}
            </div>
          </div>
          <Collection items={d.top || d.tracks || []} />
          {!!d.albums?.length && (
            <>
              <h2>Альбомы</h2>
              <Cards albums={d.albums} />
            </>
          )}
          {!!d.similar?.length && (
            <>
              <h2>Похожие исполнители</h2>
              <Cards artists={d.similar} />
            </>
          )}
        </>
      )}
    </>
  );
}
export function Collection({ items, wave }: { items: Track[]; wave?: Wave }) {
  const { player } = useSession();
  const [filter, set] = useState("");
  const visible = filter
    ? items.filter((t) =>
        (t.title + " " + t.artist).toLowerCase().includes(filter.toLowerCase()),
      )
    : items;
  if (!items.length) return <p className="notice">Здесь пока нет треков</p>;
  return (
    <>
      {items.length > 10 && (
        <label className="field">
          <Search />
          <input
            type="search"
            aria-label="Фильтр"
            placeholder="Найти в списке"
            value={filter}
            onChange={(e) => set(e.target.value)}
          />
        </label>
      )}
      <div className="inline">
        <button
          className="primary"
          disabled={!visible.length}
          onClick={() => player.play(visible, 0, wave)}
        >
          <Play />
          Слушать
        </button>
        <button
          disabled={!visible.length}
          onClick={() =>
            player.play(shuffled({ items: visible, index: -1 }).items, 0, wave)
          }
        >
          <Shuffle />
          Перемешать
        </button>
      </div>
      <Tracks items={visible} wave={wave} />
    </>
  );
}
export function Library() {
  const { go, likes, saved, revision, reload, notify } = useSession();
  const lists = useData<{ playlists: Playlist[] }>("playlists", revision);
  async function create() {
    const name = prompt("Название плейлиста")?.trim();
    if (!name) return;
    try {
      const p = await api<Playlist>("playlists", { name });
      reload();
      go({ page: "Плейлист", id: p.id, name });
    } catch (e) {
      notify(message(e));
    }
  }
  return (
    <>
      <button className="line" onClick={() => go({ page: "Любимые" })}>
        <Heart />
        Любимые<small>{likes.length}</small>
      </button>
      <button className="line" onClick={() => go({ page: "Загрузки" })}>
        <Download />
        Загрузки<small>{saved.length}</small>
      </button>
      <button className="line" onClick={() => go({ page: "Импорт" })}>
        <Upload />
        Импорт музыки
      </button>
      <header>
        <h2>Плейлисты</h2>
        <button onClick={create}>
          <Plus />
          Создать
        </button>
      </header>
      <Status {...lists} />
      {lists.data &&
        !lists.error &&
        !lists.data.playlists.length &&
        !likes.length &&
        !saved.length && (
          <div className="libraryWelcome">
            <Ghost mood="welcome" />
            <strong>Привет!</strong>
            <p>Здесь появятся любимые треки и плейлисты.</p>
            <button onClick={() => go({ page: "Поиск" })}>
              <Search />
              Найти музыку
            </button>
          </div>
        )}
      {lists.data?.playlists.map((p) => (
        <button
          key={p.id}
          className="line"
          onClick={() => go({ page: "Плейлист", id: p.id, name: p.name })}
        >
          <ListMusic />
          {p.name}
          <small>{p.songCount}</small>
        </button>
      ))}
    </>
  );
}
export function PlaylistPage({ id }: { id: string }) {
  const { go, revision, reload, notify } = useSession();
  const list = useData<Playlist & { tracks: Track[] }>(
    "playlists/" + id,
    revision,
  );
  const [edit, toggle] = useState(false);
  async function update(body?: unknown) {
    try {
      const p = await api<Playlist>(
        "playlists/" + id,
        body,
        body ? "PATCH" : "DELETE",
      );
      reload();
      if (!body) go({ page: "Библиотека" });
      else if ((body as { name?: string }).name)
        go({ page: "Плейлист", id, name: p.name });
    } catch (e) {
      notify(message(e));
    }
  }
  function change(i: number, to: number | null) {
    if (to === null) {
      update({ remove: [i] });
      return;
    }
    const replace = list.data!.tracks.map((t) => t.id);
    replace.splice(to, 0, replace.splice(i, 1)[0]);
    update({ replace });
  }
  return (
    <>
      <Status {...list} />
      {list.data && (
        <>
          <div className="inline">
            <button onClick={() => toggle(!edit)}>
              <Pencil />
              {edit ? "Готово" : "Изменить"}
            </button>
            {edit && (
              <>
                <button
                  onClick={() => {
                    const name = prompt("Название", list.data?.name);
                    if (name) update({ name });
                  }}
                >
                  Переименовать
                </button>
                <button
                  aria-label="Удалить плейлист"
                  onClick={() => {
                    if (confirm("Удалить плейлист?")) update();
                  }}
                >
                  <Trash2 />
                </button>
              </>
            )}
          </div>
          {edit ? (
            <Tracks items={list.data.tracks} edit={change} />
          ) : list.data.tracks.length ? (
            <Collection items={list.data.tracks} />
          ) : (
            <p>Откройте меню трека и выберите «Добавить в плейлист».</p>
          )}
        </>
      )}
    </>
  );
}

function Podcasts() {
  const { revision } = useSession();
  const feed = useData<{ shelves: { title: string; shows: Show[] }[] }>(
    "podcasts/home",
  );
  const favorites = useData<{ shows: Show[]; new_episodes: Episode[] }>(
    "podcasts/favorites",
    revision,
  );
  const recent = useData<{ episodes: Episode[] }>(
    "podcasts/continue",
    revision,
  );
  return (
    <>
      {!!recent.data?.episodes.length && (
        <>
          <h2>Дослушать</h2>
          <Tracks items={episodes(recent.data.episodes)} />
        </>
      )}
      {!!favorites.data?.shows.length && (
        <>
          <h2>Избранное</h2>
          <Cards shows={favorites.data.shows} />
        </>
      )}
      {!!favorites.data?.new_episodes.length && (
        <>
          <h2>Новые выпуски</h2>
          <Tracks items={episodes(favorites.data.new_episodes)} />
        </>
      )}
      <Status {...feed} />
      {feed.data?.shelves.map((s) => (
        <section key={s.title}>
          <h2>{s.title}</h2>
          <Cards shows={s.shows} />
        </section>
      ))}
    </>
  );
}
export function ShowPage({ id }: { id: string }) {
  const { revision, reload, notify } = useSession();
  const [offset, set] = useState(0);
  const detail = useData<{
    show: Show;
    episodes: Episode[];
    has_more: boolean;
    refresh_error?: string;
  }>(
    "podcasts/" + encodeURIComponent(id) + "?limit=40&offset=" + offset,
    revision,
  );
  const d = detail.data;
  return (
    <>
      <Status {...detail} />
      {d && (
        <>
          <div className="feature">
            <Cover src={d.show.cover_url} />
            <div>
              {d.show.author}
              <button
                aria-pressed={d.show.is_favorite}
                onClick={() =>
                  api("podcasts/" + id + "/favorite", {
                    favorite: !d.show.is_favorite,
                  })
                    .then(reload)
                    .catch((e) => notify(message(e)))
                }
              >
                <Heart />
                {d.show.is_favorite ? "В избранном" : "В избранное"}
              </button>
            </div>
          </div>
          <details>
            <summary>О подкасте</summary>
            {d.show.description}
          </details>
          {d.refresh_error && <p>{d.refresh_error}</p>}
          <Tracks items={episodes(d.episodes, d.show)} />
          <div className="inline">
            {offset > 0 && (
              <button onClick={() => set(offset - 40)}>Назад</button>
            )}
            {d.has_more && (
              <button onClick={() => set(offset + 40)}>Дальше</button>
            )}
          </div>
        </>
      )}
    </>
  );
}
