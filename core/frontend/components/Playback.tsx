import {
  useEffect,
  useMemo,
  useRef,
  useState,
  useSyncExternalStore,
} from "react";
import {
  Airplay,
  Ellipsis,
  FastForward,
  FileText,
  ListMusic,
  LoaderCircle,
  Pause,
  Play,
  Repeat,
  Repeat1,
  Rewind,
  Shuffle,
  SkipBack,
  SkipForward,
  SlidersHorizontal,
  Timer,
} from "lucide-react";
import { useSession } from "./session";
import { Ghost } from "./Ghost";
import { Cover, Modal } from "./UI";
import { ArtistPreferences, Like, Meta, Reorder } from "./Tracks";
import { key, read, save, time } from "../lib/api";
import { usePlaybackClock } from "../lib/usePlaybackClock";
import { PlayerCard, speeds } from "./PlayerCard";
import { lyricsKey, parseLyrics, activeLine } from "../lib/lyrics";
import type { Player } from "../lib/player";

export function Timeline({
  player,
  mini = false,
}: {
  player: Player;
  mini?: boolean;
}) {
  const { position: pos, duration: max, refresh } = usePlaybackClock(player);
  const percent = (max ? Math.min(100, (pos / max) * 100) : 0) + "%";
  if (mini)
    return (
      <div className="progress">
        <div style={{ width: percent }} />
      </div>
    );
  return (
    <div className="timeline">
      <input
        aria-label="Перемотка"
        type="range"
        min={0}
        max={max}
        step={0.1}
        value={Math.min(pos, max)}
        style={{
          background:
            "linear-gradient(to right, var(--accent) " +
            percent +
            ", #ffffff30 " +
            percent +
            ") center / 100% 5px no-repeat",
        }}
        onChange={(e) => {
          player.seek(+e.target.value);
          refresh();
        }}
      />
      <div>
        <small>{time(pos)}</small>
        <small>{time(max)}</small>
      </div>
    </div>
  );
}
function TextPanel() {
  const { player, notify } = useSession();
  const id = lyricsKey(player.user, player.current);
  const [text, set] = useState(() => read(id, ""));
  const active = useRef<HTMLButtonElement>(null);
  const lines = useMemo(() => parseLyrics(text), [text]);
  const index = activeLine(lines, usePlaybackClock(player).position);
  useEffect(() => {
    active.current?.scrollIntoView({ block: "center" });
  }, [index]);
  return (
    <>
      <label className="line">
        <FileText />
        Открыть текст .lrc или .txt
        <input
          type="file"
          accept=".txt,.lrc"
          hidden
          onChange={async (e) => {
            const file = e.target.files?.[0];
            if (!file) return;
            if (file.size > 250000) {
              notify("Слишком большой файл");
              return;
            }
            const value = await file.text();
            if (!save(id, value))
              notify("Не удалось сохранить текст на устройстве");
            set(value);
          }}
        />
      </label>
      {lines.map(({ pos, line }, i) =>
        pos < 0 ? (
          <p key={i}>{line}</p>
        ) : (
          <button
            className="line"
            key={i}
            ref={i === index ? active : null}
            aria-pressed={i === index}
            onClick={() => player.seek(pos)}
          >
            {line}
          </button>
        ),
      )}
    </>
  );
}
type TargetAudio = HTMLAudioElement & {
  webkitShowPlaybackTargetPicker?: () => void;
  setSinkId?: (id: string) => Promise<void>;
};
export function Playback({
  hideMini,
  open,
  set,
}: {
  hideMini: boolean;
  open: boolean;
  set: (v: boolean) => void;
}) {
  const { player, more, notify, react, go } = useSession();
  const audio = useRef<TargetAudio>(null);
  const touch = useRef<{ x: number; y: number } | null>(null);
  const [view, viewAs] = useState("Сейчас играет");
  const [eq, change] = useState([0, 0, 0, 0, 0]);
  const [devices, outputs] = useState<MediaDeviceInfo[]>([]);
  useEffect(() => player.connect(audio.current!), [player]);
  const s = useSyncExternalStore(player.subscribe, player.snapshot);
  const t = player.current;
  useEffect(() => {
    if (!open) viewAs("Сейчас играет");
  }, [open]);
  const full = () => {
    viewAs("Сейчас играет");
    set(true);
  };
  const toggle = (
    <button
      className="toggle"
      aria-label={s.playing || s.loading ? "Пауза" : "Воспроизвести"}
      onClick={() => player.toggle()}
    >
      {s.loading ? (
        <LoaderCircle className="spin" />
      ) : s.playing ? (
        <Pause fill="currentColor" />
      ) : (
        <Play fill="currentColor" />
      )}
    </button>
  );
  const next = (
    <button aria-label="Следующий" onClick={() => player.next()}>
      <SkipForward fill="currentColor" />
    </button>
  );
  const prev = (
    <button aria-label="Предыдущий" onClick={() => player.previous()}>
      <SkipBack fill="currentColor" />
    </button>
  );
  const queue = (
    <button
      aria-label="Очередь"
      onClick={() => {
        viewAs("Очередь");
        set(true);
      }}
    >
      <ListMusic />
    </button>
  );
  const missingCover = (
    <Ghost mood={s.playing && !s.loading ? "dance" : "rest"} />
  );
  const output = player.output as TargetAudio | undefined;
  const air = output?.webkitShowPlaybackTargetPicker;
  return (
    <>
      <audio ref={audio} preload="metadata" />
      {t && (
        <>
          {!hideMini && (
            <aside className="mini">
              <button className="item" onClick={full}>
                <Cover src={t.cover} fallback={missingCover} />
                <Meta t={t} />
              </button>
              <div className="desktop">
                {!t.show_id && <Like track={t} />}
                {prev}
              </div>
              {toggle}
              {next}
              <div className="desktop">
                <Timeline player={player} />
                {queue}
              </div>
              <Timeline mini player={player} />
            </aside>
          )}
          {open && (
            <Modal title={view} full close={() => set(false)}>
              {view !== "Сейчас играет" && (
                <button className="item backPlayer" onClick={full}>
                  <Cover src={t.cover} fallback={missingCover} />
                  <Meta t={t} />
                </button>
              )}
              {view === "Очередь" ? (
                s.items.map((track, i) => (
                  <div
                    className={"row " + (s.index === i ? "current" : "")}
                    key={i}
                  >
                    <button
                      className="item"
                      onClick={() => player.play(s.items, i, s.wave)}
                    >
                      <Meta t={track} />
                    </button>
                    <Reorder
                      index={i}
                      count={s.items.length}
                      active={i === s.index}
                      change={(i, to) => player.edit(i, to)}
                    />
                  </div>
                ))
              ) : view === "Текст" ? (
                <TextPanel key={key(t)} />
              ) : view === "Рекомендации" ? (
                <>
                  {t.artist_id && (
                    <>
                      <h3>{t.artist || "Этот артист"}</h3>
                      <ArtistPreferences artistId={t.artist_id} />
                    </>
                  )}
                  <button
                    className="line"
                    onClick={() => {
                      react(t, "dislike");
                      full();
                      player.next();
                    }}
                  >
                    Не рекомендовать этот трек
                  </button>
                  <button
                    className="line"
                    onClick={() => go({ page: "Волна", wave: s.wave })}
                  >
                    Выбрать жанр или станцию
                  </button>
                </>
              ) : view === "Настройки звука" ? (
                <>
                  <label className="line">
                    <input
                      type="checkbox"
                      checked={s.dj}
                      onChange={() => player.dj(!s.dj)}
                    />
                    DJ-режим «Волны»
                  </label>
                  <small>
                    Плавный переход до 8 секунд при автоматической смене трека.
                  </small>
                  <h3>Скорость</h3>
                  <div className="chips">
                    {speeds.map((v) => (
                      <button
                        key={v}
                        aria-pressed={v === s.speed}
                        onClick={() => player.rate(v)}
                      >
                        {v}×
                      </button>
                    ))}
                  </div>
                  <h3>Эквалайзер</h3>
                  {["80 Гц", "300 Гц", "1 кГц", "4 кГц", "12 кГц"].map(
                    (name, i) => (
                      <label className="band" key={name}>
                        {name}
                        <input
                          aria-label={name}
                          type="range"
                          min="-10"
                          max="10"
                          value={eq[i]}
                          onChange={(e) => {
                            player.equalize(i, +e.target.value);
                            change(
                              eq.map((n, j) => (j === i ? +e.target.value : n)),
                            );
                          }}
                        />
                        {eq[i]} дБ
                      </label>
                    ),
                  )}
                  {air && (
                    <button className="line" onClick={() => air.call(output)}>
                      <Airplay />
                      AirPlay
                    </button>
                  )}
                  {devices.map((d, i) => (
                    <button
                      className="line"
                      key={i}
                      onClick={() =>
                        output
                          ?.setSinkId?.(d.deviceId)
                          .catch(() => notify("Устройство недоступно"))
                      }
                    >
                      <Airplay />
                      {d.label || "Выход " + (i + 1)}
                    </button>
                  ))}
                </>
              ) : view === "Таймер сна" ? (
                <>
                  <p>
                    {s.timer
                      ? "Пауза в " +
                        new Date(s.timer).toLocaleTimeString("ru", {
                          hour: "2-digit",
                          minute: "2-digit",
                        })
                      : "Остановить воспроизведение через"}
                  </p>
                  {[10, 15, 30, 45, 60, 90, 0].map((m) => (
                    <button
                      key={m}
                      className="line"
                      onClick={() => {
                        player.timer(m);
                        full();
                      }}
                    >
                      {m ? m + " мин" : "Отключить"}
                    </button>
                  ))}
                </>
              ) : (
                <div
                  className="playing"
                  onTouchCancel={() => {
                    touch.current = null;
                  }}
                  onTouchStart={(e) => {
                    touch.current = null;
                    if (
                      e.touches.length !== 1 ||
                      !(e.target as Element).closest(".playing > .cover")
                    )
                      return;
                    touch.current = {
                      x: e.touches[0].clientX,
                      y: e.touches[0].clientY,
                    };
                  }}
                  onTouchEnd={(e) => {
                    if (!touch.current) return;
                    const dx = e.changedTouches[0].clientX - touch.current.x,
                      dy = e.changedTouches[0].clientY - touch.current.y;
                    touch.current = null;
                    if (Math.abs(dx) > 60 && Math.abs(dx) > Math.abs(dy))
                      dx < 0 ? player.next() : player.previous();
                    else if (dy > 90 && Math.abs(dx) < 40) set(false);
                  }}
                >
                  <Cover src={t.cover} fallback={missingCover} />
                  <div className="row">
                    <Meta t={t} />
                    {!t.show_id && <Like track={t} />}
                    <button aria-label="Действия" onClick={() => more(t)}>
                      <Ellipsis />
                    </button>
                  </div>
                  {s.preview && <small>Превью</small>}
                  <Timeline player={player} />
                  <div className="controls">
                    {t.show_id ? (
                      <button
                        aria-label="Назад 15 секунд"
                        onClick={() => player.seek(player.position - 15)}
                      >
                        <Rewind />
                      </button>
                    ) : (
                      <button
                        aria-label="Перемешать очередь"
                        disabled={s.items.length - s.index < 3}
                        onClick={() => {
                          player.shuffle();
                          notify("Очередь перемешана");
                        }}
                      >
                        <Shuffle />
                      </button>
                    )}
                    {prev}
                    {toggle}
                    {next}
                    {t.show_id ? (
                      <button
                        aria-label="Вперёд 15 секунд"
                        onClick={() => player.seek(player.position + 15)}
                      >
                        <FastForward />
                      </button>
                    ) : (
                      <button
                        aria-label="Повтор"
                        aria-pressed={!!s.repeat}
                        onClick={() => player.repeat()}
                      >
                        {s.repeat === 2 ? <Repeat1 /> : <Repeat />}
                      </button>
                    )}
                  </div>
                  <div className="controls secondary">
                    {!t.show_id && (
                      <button
                        aria-label="Текст"
                        onClick={() => viewAs("Текст")}
                      >
                        <FileText />
                      </button>
                    )}
                    <button
                      aria-label="Таймер сна"
                      aria-pressed={!!s.timer}
                      onClick={() => viewAs("Таймер сна")}
                    >
                      <Timer />
                    </button>
                    <button
                      aria-label="Настройки звука"
                      onClick={() => {
                        viewAs("Настройки звука");
                        if (output?.setSinkId)
                          navigator.mediaDevices
                            ?.enumerateDevices()
                            .then((ds) =>
                              outputs(
                                ds.filter((d) => d.kind === "audiooutput"),
                              ),
                            )
                            .catch(() => {});
                      }}
                    >
                      <SlidersHorizontal />
                    </button>
                    {queue}
                  </div>
                  <PlayerCard key={key(t)} state={s} viewAs={viewAs} />
                </div>
              )}
            </Modal>
          )}
        </>
      )}
    </>
  );
}
