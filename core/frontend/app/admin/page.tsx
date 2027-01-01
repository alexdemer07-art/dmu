"use client";
import { useState, useEffect } from "react";
import { Logo } from "../../components/Art";
import { Chart } from "../../components/Extras";
import { Status } from "../../components/UI";
import { useData } from "../../lib/useData";
type Entry = {
  minutes: number;
  listens: number;
  artist: string;
  title?: string;
  device?: string;
};
type Dashboard = {
  totals: {
    seconds_today: number;
    seconds_7: number;
    seconds_30: number;
    listens_30: number;
  };
  now: { online_count: number; people: number; logins_24h: number };
  days: { date: string; seconds: number }[];
  hours: { hour: number; minutes: number }[];
  users: {
    online: boolean;
    username: string;
    role: string;
    last_login: string;
    last_listen: string;
    minutes_today: number;
    minutes_7: number;
    minutes_30: number;
    listens_30: number;
    likes: number;
  }[];
  sources: Record<string, { seconds: number; listens: number }>;
  devices: Entry[];
  top_artists: Entry[];
  top_tracks: Entry[];
};
export default function Admin() {
  const [rev, tick] = useState(0);
  useEffect(() => {
    const n = setInterval(() => tick((v) => v + 1), 60000);
    return () => clearInterval(n);
  }, []);
  const res = useData<Dashboard>("admin/stats", rev);
  const d = res.data;
  return (
    <main className="admin">
      <header>
        <Logo />
        <a href="/">К плееру</a>
      </header>
      <h1>Обзор сервера</h1>
      <Status {...res} />
      {d && (
        <>
          <p>
            Онлайн {d.now.online_count} из {d.now.people} · Заходили за сутки{" "}
            {d.now.logins_24h}
          </p>
          <h2>Время прослушивания</h2>
          <p>
            Сегодня {Math.round(d.totals.seconds_today / 60)} мин · 7 дней{" "}
            {Math.round(d.totals.seconds_7 / 60)} мин · 30 дней{" "}
            {Math.round(d.totals.seconds_30 / 60)} мин
          </p>
          <Chart
            points={d.days.map((t) => ({ key: t.date, seconds: t.seconds }))}
          />
          <h2>По часам</h2>
          <Chart
            points={d.hours.map((t) => ({
              key: String(t.hour),
              seconds: t.minutes * 60,
            }))}
          />
          <h2>Слушатели</h2>
          <div className="scroll">
            <table>
              <thead>
                <tr>
                  {[
                    "Логин",
                    "Вход, UTC",
                    "Слушал, UTC",
                    "Сегодня, мин",
                    "7 дней",
                    "30 дней",
                    "Замеры",
                    "Лайки",
                  ].map((h) => (
                    <th key={h}>{h}</th>
                  ))}
                </tr>
              </thead>
              <tbody>
                {d.users.map((u) => (
                  <tr key={u.username}>
                    <td>
                      {u.username} {u.online ? "онлайн" : ""}{" "}
                      {u.role === "owner" ? "· владелец" : ""}
                    </td>
                    <td>{u.last_login}</td>
                    <td>{u.last_listen}</td>
                    <td>{u.minutes_today}</td>
                    <td>{u.minutes_7}</td>
                    <td>{u.minutes_30}</td>
                    <td>{u.listens_30}</td>
                    <td>{u.likes}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          <h2>Источники и устройства</h2>
          {Object.entries(d.sources).map(([k, s]) => (
            <p key={k}>
              {k} · {Math.round(s.seconds / 60)} мин · {s.listens} замеров
            </p>
          ))}
          {d.devices.map((s) => (
            <p key={s.device}>
              {s.device} · {s.minutes} мин · {s.listens} замеров
            </p>
          ))}
          <h2>Артисты и треки</h2>
          {[...d.top_artists, ...d.top_tracks].map((e, i) => (
            <div className="line" key={i}>
              {[e.artist, e.title].filter(Boolean).join(" — ")}
              <small>{e.minutes} мин</small>
            </div>
          ))}
        </>
      )}
    </main>
  );
}
