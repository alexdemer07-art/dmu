import {
  useEffect,
  useState,
  useRef,
  useSyncExternalStore,
  type ReactNode,
} from "react";
import {
  AudioLines,
  BriefcaseBusiness,
  Disc3,
  Guitar,
  Headphones,
  LoaderCircle,
  Mic2,
  Music2,
  Pause,
  Piano,
  Play,
  Radio,
  RefreshCw,
  SkipForward,
  Sparkles,
  Sun,
  Waves,
  type LucideIcon,
} from "lucide-react";
import {
  api,
  bare,
  message,
  wavePath,
  type Track,
  type Wave,
} from "../lib/api";
import { useData } from "../lib/useData";
import { useSession, type Route } from "./session";
import { Ghost, GhostStatus } from "./Ghost";
import { Like } from "./Tracks";
import { Timeline } from "./Playback";

type Station = [string, Wave, LucideIcon];
const stations: Station[] = [
  ["Для вас", {}, Sparkles],
  ["Для работы", { station: "work" }, BriefcaseBusiness],
  ["Поп", { genre: "Pop" }, Mic2],
  ["Электроника", { genre: "Electronic" }, AudioLines],
  ["Хип-хоп и R&B", { genre: "Hip-Hop & R&B" }, Headphones],
  ["Рок", { genre: "Rock & Alternative" }, Guitar],
  ["Афро и латино", { genre: "Afro & Latin" }, Sun],
  ["Джаз и классика", { genre: "Jazz & Classical" }, Piano],
  ["Шансон", { genre: "Chanson" }, Disc3],
  ["Фолк и акустика", { genre: "Folk & Acoustic" }, Music2],
  ["Блюз", { genre: "Blues" }, Waves],
];

function WaveArt({ track, dancing }: { track: Track; dancing: boolean }) {
  const id = bare(track.artist_id || "");
  const { data } = useData<{ picture?: string }>(
    /^\d+$/.test(id) ? "artist/" + id + "/picture" : "",
  );
  const [failedPicture, failPicture] = useState("");
  const [failedCover, failCover] = useState("");
  const picture =
    data?.picture && data.picture !== failedPicture ? data.picture : "";
  const cover =
    track.cover &&
    track.cover !== failedCover &&
    /^https?:\/\/|^\/api\//.test(track.cover)
      ? track.cover
      : "";
  return (
    <span className="waveArt">
      {picture && (
        <img
          className="wavePortrait"
          src={picture}
          alt=""
          onError={() => failPicture(picture)}
        />
      )}
      {cover && (
        <img
          className="waveAlbum"
          src={cover}
          alt=""
          onError={() => failCover(cover)}
        />
      )}
      {!picture && !cover && <Ghost mood={dancing ? "dance" : "rest"} />}
    </span>
  );
}

function StationStrip({
  choice,
  select,
}: {
  choice: Wave;
  select: (wave: Wave) => void;
}) {
  const path = wavePath(choice);
  const selected = useRef<HTMLButtonElement>(null);
  useEffect(() => {
    selected.current?.scrollIntoView({ block: "nearest", inline: "nearest" });
  }, [path]);
  const options: Station[] = stations.some(([, w]) => wavePath(w) === path)
    ? stations
    : [
        [choice.subgenre || choice.genre || "По треку", choice, Radio],
        ...stations,
      ];
  return (
    <div className="stations" role="group" aria-label="Станции и жанры">
      {options.map(([title, wave, Icon]) => (
        <button
          key={wavePath(wave)}
          ref={wavePath(wave) === path ? selected : undefined}
          aria-pressed={wavePath(wave) === path}
          onClick={() => {
            if (wavePath(wave) !== path) select(wave);
          }}
        >
          <Icon />
          {title}
        </button>
      ))}
    </div>
  );
}

type WaveRequest = { wave: Wave; autoplay: boolean };
export function WavePage({
  route,
  leading,
  openPlayer,
}: {
  route: Route;
  leading: ReactNode;
  openPlayer: () => void;
}) {
  const { player, notify } = useSession();
  const state = useSyncExternalStore(player.subscribe, player.snapshot);
  // A direct link can preview a new seed without replacing the current queue.
  const [request, load] = useState<WaveRequest | null>(() =>
    state.wave &&
    player.current &&
    (!route.wave || wavePath(route.wave) === wavePath(state.wave))
      ? null
      : { wave: route.wave || {}, autoplay: false },
  );
  const [tracks, preview] = useState<Track[]>();
  const [error, fail] = useState("");
  // Keep the pause button available while the next station loads.
  const active = !!state.wave && (!request || (request.autoplay && !tracks));
  const choice = request?.wave || state.wave || {};
  const track = active ? player.current : tracks?.[0];
  const playing = active && (state.playing || state.loading);
  const busy = !!request && !tracks && !error;

  function select(wave: Wave) {
    fail("");
    preview(undefined);
    load({ wave, autoplay: playing || !!request?.autoplay });
  }
  useEffect(() => {
    if (!request) return;
    const controller = new AbortController();
    const { signal } = controller;
    api<{ tracks: Track[] }>(wavePath(request.wave), undefined, "GET", signal)
      .then(({ tracks }) => {
        if (signal.aborted) return;
        if (!tracks.length) throw Error("Нет треков. Выберите другую станцию");
        if (
          request.autoplay &&
          (player.snapshot().playing || player.snapshot().loading)
        ) {
          player.play(tracks, 0, request.wave);
          load(null);
        } else preview(tracks);
      })
      .catch((e) => {
        if (signal.aborted) return;
        if (request.autoplay) {
          load(null);
          notify(message(e));
        } else fail(message(e));
      });
    return () => controller.abort();
  }, [request, player, notify]);

  function start() {
    if (active) player.toggle();
    else if (tracks) {
      player.play(tracks, 0, choice);
      load(null);
      preview(undefined);
    }
  }

  function showPlayer() {
    if (!active) start();
    openPlayer();
  }

  return (
    <>
      <header>
        {leading}
        <h1>Моя волна</h1>
        <button
          aria-label="Обновить волну"
          disabled={busy}
          onClick={() => select(choice)}
        >
          <RefreshCw className={busy ? "spin" : ""} />
        </button>
      </header>
      <div className="waveStage">
        <div className="waveScene">
          {busy ? (
            <GhostStatus>Подбираем музыку…</GhostStatus>
          ) : track ? (
            <>
              <h2
                className={(track.artist?.length || 0) > 14 ? "longArtist" : ""}
              >
                {track.artist || "Моя волна"}
              </h2>
              <button
                className="waveVisual"
                aria-label="Открыть плеер"
                aria-haspopup="dialog"
                onClick={showPlayer}
              >
                <WaveArt track={track} dancing={playing} />
              </button>
            </>
          ) : (
            <div className="waveError" role="status">
              <Ghost mood="offline" />
              {error}
              <button onClick={() => select(choice)}>Повторить</button>
            </div>
          )}
        </div>
        {track && (
          <div className="waveControls">
            <button
              className="wavePlay"
              aria-label={
                playing ? "Пауза" : active ? "Воспроизвести" : "Слушать волну"
              }
              onClick={start}
            >
              {active && state.loading ? (
                <LoaderCircle className="spin" />
              ) : playing ? (
                <Pause fill="currentColor" />
              ) : (
                <Play fill="currentColor" />
              )}
            </button>
            <div className="waveTitle">
              <button aria-haspopup="dialog" onClick={showPlayer}>
                <strong>{track.title}</strong>
              </button>
              {active && (
                <>
                  <button aria-label="Следующий" onClick={() => player.next()}>
                    <SkipForward fill="currentColor" />
                  </button>
                  <Timeline mini player={player} />
                </>
              )}
            </div>
            {!track.show_id && <Like track={track} />}
          </div>
        )}
        <StationStrip choice={choice} select={select} />
      </div>
    </>
  );
}
