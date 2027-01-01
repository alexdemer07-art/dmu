import { useState } from "react";
import { api, message, type Track } from "../lib/api";
import { useData } from "../lib/useData";
import { useSession } from "./session";
import { Tracks } from "./Tracks";
import { Status } from "./UI";

export function Import() {
  const { sync } = useSession();
  const [text, set] = useState("");
  const [tracks, found] = useState<Track[]>([]);
  const [report, say] = useState("");
  const [busy, wait] = useState(false);
  const [token, change] = useState("");
  const [include, check] = useState(true);
  async function run(action: string) {
    wait(true);
    say("");
    try {
      if (action === "resolve") {
        const r = await api<{
          results: { matched: boolean; track: Track }[];
          total: number;
          matched: number;
        }>("import/resolve", { text, limit: 200 });
        found(r.results.filter((i) => i.matched).map((i) => i.track));
        say("Найдено " + r.matched + " из " + r.total);
      } else if (action === "parse") {
        const r = await api<{ total: number; skipped: number }>(
          "import/parse",
          { text },
        );
        say("Распознано строк — " + r.total + " · Пропущено — " + r.skipped);
      } else {
        const result =
          action === "commit"
            ? await api<{ added: number }>("import/commit", { tracks })
            : await api<{ added: number }>("import/yandex/all", {
                token,
                include_playlists: include,
              });
        found([]);
        change("");
        sync();
        say("Добавлено в любимые — " + result.added);
      }
    } catch (e) {
      say(message(e));
    } finally {
      wait(false);
    }
  }
  return (
    <>
      <h2>Список треков</h2>
      <p>До 200 строк в формате «Артист — Название».</p>
      <textarea
        rows={6}
        aria-label="Список треков"
        value={text}
        onChange={(e) => {
          set(e.target.value);
          found([]);
          say("");
        }}
      />
      <div className="inline">
        <button disabled={busy || !text} onClick={() => run("parse")}>
          Проверить
        </button>
        <button
          className="primary"
          disabled={busy || !text}
          onClick={() => run("resolve")}
        >
          Найти треки
        </button>
      </div>
      <details>
        <summary>Из Яндекс Музыки</summary>
        <p>До 60 треков за один раз. Токен используется для этого запроса.</p>
        <label className="field">
          <input
            type="password"
            autoComplete="off"
            placeholder="OAuth-токен"
            value={token}
            onChange={(e) => change(e.target.value)}
          />
        </label>
        <label className="line">
          <input
            type="checkbox"
            checked={include}
            onChange={() => check(!include)}
          />
          Включить плейлисты
        </label>
        <button
          className="primary"
          disabled={!token || busy}
          onClick={() => run("yandex")}
        >
          Импортировать
        </button>
      </details>
      <p role="status">{busy ? "Подождите…" : report}</p>
      {!!tracks.length && (
        <>
          <button
            className="primary"
            onClick={() => run("commit")}
            disabled={busy}
          >
            Добавить в любимые
          </button>
          <Tracks items={tracks} />
        </>
      )}
    </>
  );
}

type Stats = {
  summary: {
    minutes: number;
    plays: number;
    unique_tracks: number;
    unique_artists: number;
  };
  top_artists: { name: string; plays: number }[];
  top_tracks: (Track & { track_id: string })[];
  top_genres: { name: string; seconds: number }[];
  activity: { points: { key: string; seconds: number }[] };
};
export function Chart({
  points,
}: {
  points: { key: string; seconds: number }[];
}) {
  const max = Math.max(1, ...points.map((d) => d.seconds));
  return (
    <div className="chart">
      {points.map((p) => (
        <span
          key={p.key}
          title={p.key + " · " + Math.round(p.seconds / 60) + " мин"}
          style={{ height: Math.max(2, (100 * p.seconds) / max) + "%" }}
        />
      ))}
    </div>
  );
}
export function StatsPage() {
  const [period, choose] = useState("month");
  const result = useData<Stats>("stats/me?period=" + period);
  const d = result.data;
  return (
    <>
      <div className="chips">
        {Object.entries({ week: "Неделя", month: "Месяц", year: "Год" }).map(
          ([v, label]) => (
            <button
              key={v}
              aria-pressed={period === v}
              onClick={() => choose(v)}
            >
              {label}
            </button>
          ),
        )}
      </div>
      <Status {...result} />
      {d && (
        <>
          <h2>
            {d.summary.minutes} мин · {d.summary.plays} прослушиваний
          </h2>
          <Chart points={d.activity.points} />
          <h2>Исполнители · {d.summary.unique_artists}</h2>
          {d.top_artists.map((t) => (
            <div className="line" key={t.name}>
              {t.name}
              <small>{t.plays}</small>
            </div>
          ))}
          <h2>Жанры</h2>
          {d.top_genres.map((g) => (
            <div className="line" key={g.name}>
              {g.name}
              <small>{Math.round(g.seconds / 60)} мин</small>
            </div>
          ))}
          <h2>Треки · {d.summary.unique_tracks}</h2>
          <Tracks items={d.top_tracks.map((t) => ({ ...t, id: t.track_id }))} />
        </>
      )}
    </>
  );
}
