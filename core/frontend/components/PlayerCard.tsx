import { useMemo, useRef, useState } from "react";
import { ChevronRight, Clock3, ListMusic, Settings2 } from "lucide-react";
import { read, time } from "../lib/api";
import { activeLine, lyricsKey, parseLyrics } from "../lib/lyrics";
import type { Player } from "../lib/player";
import { usePlaybackClock } from "../lib/usePlaybackClock";
import { useSession } from "./session";
import { Cover } from "./UI";

export const speeds = [0.75, 1, 1.25, 1.5, 2];

function Podcast({ speed }: { speed: number }) {
  const { player } = useSession();
  const { position, duration } = usePlaybackClock(player);
  return (
    <div className="cardPage">
      <Clock3 className="cardIcon" />
      <span className="meta">
        <small>Осталось слушать</small>
        <strong>
          {duration ? time(Math.ceil((duration - position) / speed)) : "—"}
        </strong>
      </span>
      <label className="speed">
        {speed}×
        <select
          aria-label="Скорость воспроизведения"
          value={speed}
          onChange={(e) => player.rate(Number(e.target.value))}
        >
          {speeds.map((v) => (
            <option key={v} value={v}>
              {v}×
            </option>
          ))}
        </select>
      </label>
    </div>
  );
}

function LyricsPreview({
  lines,
  open,
}: {
  lines: ReturnType<typeof parseLyrics>;
  open: () => void;
}) {
  const { player } = useSession();
  const { position } = usePlaybackClock(player);
  const index = Math.max(0, activeLine(lines, position));
  return (
    <button
      className="cardPage"
      aria-label="Открыть текст песни"
      onClick={open}
    >
      <span className="meta">
        <strong>{lines[index].line}</strong>
        <small>{lines[index + 1]?.line || "Открыть текст песни"}</small>
      </span>
      <ChevronRight size={18} />
    </button>
  );
}

type Props = {
  state: ReturnType<Player["snapshot"]>;
  viewAs: (view: string) => void;
};
function ContextPage({ state, viewAs }: Props) {
  const { items, index, speed, playing, repeat, wave } = state;
  if (items[index].show_id) return <Podcast speed={speed} />;
  if (wave)
    return (
      <button
        className="cardPage"
        aria-label="Настроить рекомендации"
        onClick={() => viewAs("Рекомендации")}
      >
        <span className="waveBars" aria-hidden="true">
          {[8, 15, 24, 16, 10, 20, 32, 24, 12, 17, 8].map((height, i) => (
            <i
              key={i}
              style={{
                height,
                animationDelay: -i * 0.19 + "s",
                animationPlayState: playing ? "running" : "paused",
              }}
            />
          ))}
        </span>
        <span className="meta">
          <strong>Моя волна</strong>
          <small>Настроить рекомендации</small>
        </span>
        <Settings2 className="cardIcon" />
      </button>
    );
  const next =
    repeat === 2
      ? items[index]
      : (items[index + 1] ?? (repeat === 1 ? items[0] : undefined));
  return (
    <button className="cardPage" onClick={() => viewAs("Очередь")}>
      {next ? <Cover src={next.cover} /> : <ListMusic className="cardIcon" />}
      <span className="meta">
        <small>
          {repeat === 2 ? "На повторе" : next ? "Далее" : "Конец очереди"}
        </small>
        <strong>
          {next ? next.title : "Открыть очередь"}
          {next?.artist && <span> · {next.artist}</span>}
        </strong>
      </span>
      <ChevronRight size={18} />
    </button>
  );
}

export function PlayerCard(props: Props) {
  const { player } = useSession();
  const track = player.current;
  const id = track.show_id ? null : lyricsKey(player.user, track);
  const lines = useMemo(
    () => (id ? parseLyrics(read(id, "")).filter((l) => l.line.trim()) : []),
    [id],
  );
  const pages = useRef<HTMLDivElement>(null);
  const [second, select] = useState(false);
  return (
    <div className="playerCard">
      <div className="cardTint" aria-hidden="true">
        <Cover src={track.cover} />
      </div>
      <div
        className="cardPages"
        ref={pages}
        onScroll={(e) => {
          const el = e.currentTarget;
          select(el.scrollLeft > el.clientWidth / 2);
        }}
      >
        <ContextPage {...props} />
        {lines.length > 0 && (
          <LyricsPreview lines={lines} open={() => props.viewAs("Текст")} />
        )}
      </div>
      {lines.length > 0 && (
        <button
          className="cardSwitch"
          aria-label={
            second ? "Вернуться к воспроизведению" : "Показать текст песни"
          }
          onClick={() => {
            const el = pages.current!;
            el.scrollTo({ left: second ? 0 : el.clientWidth });
          }}
        >
          <i className={second ? "" : "selected"} />
          <i className={second ? "selected" : ""} />
        </button>
      )}
    </div>
  );
}
