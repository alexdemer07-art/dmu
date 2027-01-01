import { useId, useState } from "react";
import {
  Activity,
  CalendarDays,
  CalendarRange,
  ChevronRight,
  Headphones,
} from "lucide-react";
import { duration, type Dashboard, type Listener } from "./data";
import { Person } from "./People";

function ActivityChart({ data }: { data: Dashboard }) {
  const [mode, change] = useState("30 дней");
  const [picked, pick] = useState<number>();
  const gradient = useId();
  const hours = mode === "По часам";
  const points = hours
    ? data.hours.map((h) => ({
        label: String(h.hour).padStart(2, "0") + ":00",
        min: h.minutes,
      }))
    : data.days.slice(mode === "7 дней" ? -7 : -30).map((day) => ({
        label: new Date(day.date + "T12:00:00Z").toLocaleDateString("ru-RU", {
          day: "numeric",
          month: "short",
          timeZone: "UTC",
        }),
        min: day.seconds / 60,
      }));
  const max = Math.max(0, ...points.map((p) => p.min));
  const step =
    max > 120
      ? Math.ceil(max / 240) * 60
      : Math.max(1, Math.ceil(max / 20)) * 5;
  const top = step * 4;
  const y = (min: number) => 100 - (100 * min) / top;
  const x = (i: number) => (100 * i) / (points.length - 1);
  const selected =
    picked ??
    (hours ? points.findIndex((p) => p.min === max) : points.length - 1);
  const current = points[selected];
  const text = current.label + " · " + duration(current.min);
  const line = points
    .map((p, i) => {
      if (!i) return "M0 " + y(p.min);
      const mid = (x(i) + x(i - 1)) / 2;
      return `C${mid} ${y(points[i - 1].min)} ${mid} ${y(p.min)} ${x(i)} ${y(p.min)}`;
    })
    .join(" ");
  function point(clientX: number, el: HTMLElement) {
    const r = el.getBoundingClientRect();
    pick(
      Math.round(
        Math.min(1, Math.max(0, (clientX - r.left) / r.width)) *
          (points.length - 1),
      ),
    );
  }
  return (
    <section className="panel trend">
      <div className="sectionHead">
        <h2>Время прослушивания</h2>
        <div className="switches">
          {["7 дней", "30 дней", "По часам"].map((v) => (
            <button
              key={v}
              aria-pressed={mode === v}
              onClick={() => {
                change(v);
                pick(undefined);
              }}
            >
              {v}
            </button>
          ))}
        </div>
      </div>
      <div className="chartReadout">
        <output>{text}</output>
        {hours && <small>За 30 дней · МСК</small>}
      </div>
      <div className="plot">
        {[0, 1, 2, 3, 4].map((i) => (
          <div key={i} style={{ bottom: 25 * i + "%" }} className="gridline">
            <span>{i === 0 ? "0" : duration(i * step)}</span>
          </div>
        ))}
        <svg
          viewBox="0 0 100 100"
          preserveAspectRatio="none"
          aria-hidden="true"
        >
          <defs>
            <linearGradient id={gradient} x2="0" y2="1">
              <stop stopColor="currentColor" stopOpacity=".33" />
              <stop offset="1" stopColor="currentColor" stopOpacity=".01" />
            </linearGradient>
          </defs>
          <path d={line + " L100 100 H0 Z"} fill={"url(#" + gradient + ")"} />
          <path
            d={line}
            fill="none"
            stroke="currentColor"
            strokeWidth="2.6"
            vectorEffect="non-scaling-stroke"
          />
        </svg>
        <div className="cursor" style={{ left: x(selected) + "%" }}>
          <i style={{ top: y(current.min) + "%" }} />
        </div>
        <div className="dates">
          {points.map((p, i) =>
            i % (hours ? 4 : mode === "7 дней" ? 2 : 6) === 0 ||
            i === points.length - 1 ? (
              <span key={p.label} style={{ left: x(i) + "%" }}>
                {hours ? p.label.slice(0, 2) : p.label}
              </span>
            ) : null,
          )}
        </div>
        <input
          aria-label={hours ? "Час прослушивания" : "День прослушивания"}
          aria-valuetext={text}
          type="range"
          min="0"
          max={points.length - 1}
          value={selected}
          onChange={(e) => pick(+e.target.value)}
          onPointerMove={(e) => {
            if (e.pointerType === "mouse") point(e.clientX, e.currentTarget);
          }}
        />
      </div>
    </section>
  );
}

function Distribution({ data }: { data: Dashboard }) {
  const [sources, toggle] = useState(false);
  const [selected, select] = useState<string>();
  const labels: Record<string, string> = {
    web: "Веб-плеер",
    app: "Приложение",
    phone: "Subsonic",
  };
  const rows = sources
    ? Object.entries(data.sources)
        .map(([k, v]) => ({
          name: labels[k] || k,
          minutes: v.seconds / 60,
          listens: v.listens,
        }))
        .sort((a, b) => b.minutes - a.minutes)
    : data.devices.map((d) => ({ ...d, name: d.device }));
  const total = rows.reduce((n, r) => n + r.minutes, 0);
  const current = rows.find((r) => r.name === selected);
  let offset = 0;
  const portions = rows.map((r, i) => {
    const start = offset;
    const share = total ? (100 * r.minutes) / total : 0;
    offset += share;
    return { ...r, start, share, color: "var(--segment" + i + ")" };
  });
  return (
    <section className="panel distribution">
      <div className="sectionHead">
        <h2>{sources ? "Источники" : "Устройства"}</h2>
        <button
          className="textAction"
          onClick={() => {
            toggle(!sources);
            select(undefined);
          }}
        >
          {sources ? "Устройства" : "Источники"}
          <ChevronRight />
        </button>
      </div>
      {total > 0 ? (
        <>
          <div className="ring">
            <svg viewBox="0 0 100 100" aria-hidden="true">
              {portions.map((p) => (
                <circle
                  key={p.name}
                  cx="50"
                  cy="50"
                  r="44"
                  pathLength="100"
                  stroke={p.color}
                  fill="none"
                  strokeWidth="9"
                  strokeDasharray={
                    Math.max(
                      0.1,
                      p.share -
                        (rows.length > 1 ? Math.min(0.6, p.share * 0.2) : 0),
                    ) + " 100"
                  }
                  strokeDashoffset={-p.start}
                  opacity={current && current.name !== p.name ? 0.3 : 1}
                />
              ))}
            </svg>
            <strong>{duration(current?.minutes ?? total)}</strong>
            <small>{current ? current.name : "За 30 дней"}</small>
          </div>
          <div className="legend">
            {portions.map((p) => (
              <button
                key={p.name}
                aria-pressed={selected === p.name}
                onClick={() => select(p.name === selected ? undefined : p.name)}
              >
                <i style={{ background: p.color }} />
                {p.name}
                <b>{Math.round(p.share)}%</b>
              </button>
            ))}
          </div>
          {current && (
            <small className="annotation">
              Замеров за 30 дней · {current.listens}
            </small>
          )}
        </>
      ) : (
        <p className="empty">Пока нет данных за 30 дней</p>
      )}
    </section>
  );
}

function Ranking({ data }: { data: Dashboard }) {
  const [artists, select] = useState(false);
  const [all, expand] = useState(false);
  const rows = artists ? data.top_artists : data.top_tracks;
  return (
    <section className="panel ranking">
      <div className="sectionHead">
        <h2>Топ за 30 дней</h2>
        <div className="switches">
          {["Треки", "Артисты"].map((v, i) => (
            <button
              key={v}
              aria-pressed={artists === !!i}
              onClick={() => {
                select(!!i);
                expand(false);
              }}
            >
              {v}
            </button>
          ))}
        </div>
      </div>
      {rows.length === 0 && (
        <p className="empty">Рейтинг появится после первых прослушиваний</p>
      )}
      {rows.slice(0, all ? 10 : 5).map((r, i) => (
        <div className="rankRow" key={i}>
          <span>{i + 1}</span>
          <div className="meta">
            <strong>{r.title || r.artist}</strong>
            {r.title && <small>{r.artist}</small>}
          </div>
          <b>{duration(r.minutes)}</b>
        </div>
      ))}
      {rows.length > 5 && (
        <button className="textAction" onClick={() => expand(!all)}>
          {all ? "Свернуть" : "Все позиции"}
        </button>
      )}
    </section>
  );
}

export function Overview({
  data,
  people,
  details,
}: {
  data: Dashboard;
  people: () => void;
  details: (u: Listener) => void;
}) {
  const { now, totals } = data;
  const metrics = [
    {
      title: "Сейчас онлайн",
      icon: Activity,
      value: (
        <>
          {now.online_count}
          <span> из {now.people}</span>
        </>
      ),
      caption: "Заходили за сутки · " + now.logins_24h,
    },
    {
      title: "Сегодня",
      icon: Headphones,
      value: duration(totals.seconds_today / 60),
      caption: "С полуночи по Москве",
    },
    {
      title: "За 7 дней",
      icon: CalendarRange,
      value: duration(totals.seconds_7 / 60),
      caption: duration(totals.seconds_7 / (60 * 7)) + " в день",
    },
    {
      title: "За 30 дней",
      icon: CalendarDays,
      value: duration(totals.seconds_30 / 60),
      caption: "Замеров · " + totals.listens_30.toLocaleString("ru-RU"),
    },
  ];
  return (
    <>
      <div className="metrics">
        {metrics.map(({ title, icon: Icon, value, caption }) => (
          <section className="panel metric" key={title}>
            <div>
              <Icon />
              {title}
            </div>
            <strong>{value}</strong>
            <small>{caption}</small>
          </section>
        ))}
      </div>
      <div className="adminGrid">
        <ActivityChart data={data} />
        <Distribution data={data} />
      </div>
      <div className="adminGrid lowerGrid">
        <section className="panel">
          <div className="sectionHead">
            <h2>Слушатели</h2>
            <button className="textAction" onClick={people}>
              Все ({data.users.length}) <ChevronRight />
            </button>
          </div>
          <div className="previewHead">
            <span>Пользователь</span>
            <span>За 30 дней</span>
          </div>
          {data.users.slice(0, 5).map((u) => (
            <button
              className="personPreview"
              key={u.username}
              onClick={() => details(u)}
            >
              <Person user={u} />
              <b>{duration(u.minutes_30)}</b>
              <ChevronRight />
            </button>
          ))}
        </section>
        <Ranking data={data} />
      </div>
    </>
  );
}
