import { useState } from "react";
import {
  ChevronRight,
  LockKeyhole,
  LogOut,
  Search,
  ShieldCheck,
  UnlockKeyhole,
} from "lucide-react";
import { Modal } from "../../components/UI";
import { api, message } from "../../lib/api";
import { duration, stamp, status, type Listener } from "./data";

export function Person({ user: u }: { user: Listener }) {
  return (
    <span className="person">
      <span
        aria-hidden="true"
        className={"avatar tone" + (u.username.charCodeAt(0) % 5)}
      >
        {u.username.slice(0, 2).toUpperCase()}
      </span>
      <span className="meta">
        <strong>{u.username}</strong>
        <small className={u.disabled ? "denied" : u.online ? "online" : ""}>
          {status(u)}
          {u.role === "owner" ? " · Владелец" : ""}
        </small>
      </span>
    </span>
  );
}
const filters = ["Все", "Онлайн", "Офлайн", "Доступ закрыт"];
export function People({
  users,
  details,
}: {
  users: Listener[];
  details: (u: Listener) => void;
}) {
  const [query, search] = useState("");
  const [filter, choose] = useState("Все");
  const [order, sort] = useState("time");
  const matches = users.filter(
    (u) =>
      (filter === "Все" || status(u) === filter) &&
      u.username.toLowerCase().includes(query.trim().toLowerCase()),
  );
  matches.sort((a, b) =>
    order === "name"
      ? a.username.localeCompare(b.username, "ru")
      : order === "likes"
        ? b.likes - a.likes
        : order === "recent"
          ? (b.last_listen || "").localeCompare(a.last_listen || "")
          : b.minutes_30 - a.minutes_30,
  );
  return (
    <section className="panel people">
      <div className="tools">
        <label className="field">
          <Search />
          <input
            aria-label="Поиск по логину"
            placeholder="Поиск по логину"
            type="search"
            value={query}
            onChange={(e) => search(e.target.value)}
          />
        </label>
        <select
          aria-label="Статус доступа"
          value={filter}
          onChange={(e) => choose(e.target.value)}
        >
          {filters.map((f) => (
            <option key={f}>{f}</option>
          ))}
        </select>
        <select
          aria-label="Сортировка"
          value={order}
          onChange={(e) => sort(e.target.value)}
        >
          <option value="time">По времени</option>
          <option value="name">По логину</option>
          <option value="likes">По лайкам</option>
          <option value="recent">По активности</option>
        </select>
      </div>
      <div className="personLine tableHeader">
        <span>Слушатели · {matches.length}</span>
        <span>Сегодня</span>
        <span>7 дней</span>
        <span>30 дней</span>
        <span>Лайки</span>
        <span>Слушал, МСК</span>
      </div>
      {!matches.length && (
        <p className="empty">Слушателей с такими параметрами нет</p>
      )}
      {matches.map((u) => (
        <button
          key={u.username}
          className="personLine"
          onClick={() => details(u)}
        >
          <Person user={u} />
          <span>{duration(u.minutes_today)}</span>
          <span>{duration(u.minutes_7)}</span>
          <span className="month">
            <b>{duration(u.minutes_30)}</b>
            <small>За 30 дней</small>
          </span>
          <span>{u.likes}</span>
          <span>{stamp(u.last_listen)}</span>
          <ChevronRight />
        </button>
      ))}
    </section>
  );
}

const actions = {
  logout: {
    title: "Завершить сеансы",
    info: "Потребуется снова войти на всех устройствах. Пароль останется прежним.",
    icon: LogOut,
  },
  disable: {
    title: "Закрыть доступ",
    info: "Все сеансы завершатся. Вход будет заблокирован, а библиотека и история сохранятся.",
    icon: LockKeyhole,
  },
  enable: {
    title: "Вернуть доступ",
    info: "Слушатель снова сможет войти со своим паролем.",
    icon: UnlockKeyhole,
  },
};
type Action = keyof typeof actions;
export function ListenerPanel({
  user: u,
  close,
  done,
}: {
  user: Listener;
  close: () => void;
  done: (text: string) => void;
}) {
  const [action, choose] = useState<Action>();
  const [busy, wait] = useState(false);
  const [error, fail] = useState("");
  const available: Action[] = u.disabled ? ["enable"] : ["logout", "disable"];
  async function apply() {
    if (!action || busy) return;
    wait(true);
    fail("");
    try {
      const result = await api<{ closed: number }>(
        "admin/users/" + encodeURIComponent(u.id) + "/access",
        { action },
      );
      done(
        u.username +
          " · " +
          (action === "disable"
            ? "Доступ закрыт"
            : action === "enable"
              ? "Доступ восстановлен"
              : "Завершено сеансов · " + result.closed),
      );
    } catch (e) {
      fail(message(e));
      wait(false);
    }
  }
  return (
    <Modal
      title={action ? actions[action].title : "Профиль слушателя"}
      close={() => {
        if (!busy) close();
      }}
    >
      <div className="adminForm">
        <Person user={u} />
        {action ? (
          <>
            <p>{actions[action].info}</p>
            <div className="confirm">
              <button
                disabled={busy}
                onClick={() => {
                  choose(undefined);
                  fail("");
                }}
              >
                Отмена
              </button>
              <button
                disabled={busy}
                className={"primary " + (action === "enable" ? "" : "danger")}
                onClick={apply}
              >
                {actions[action].title}
              </button>
            </div>
          </>
        ) : (
          <>
            <dl>
              {[
                ["Сегодня", duration(u.minutes_today)],
                ["За 7 дней", duration(u.minutes_7)],
                ["За 30 дней", duration(u.minutes_30)],
                ["Замеры за 30 дней", u.listens_30],
                ["Лайки", u.likes],
                ["Активные сеансы", u.sessions ?? "—"],
                ["Вход, МСК", stamp(u.last_login)],
                ["Слушал, МСК", stamp(u.last_listen)],
              ].map(([label, value]) => (
                <div key={label}>
                  <dt>{label}</dt>
                  <dd>{value}</dd>
                </div>
              ))}
            </dl>
            {u.role === "owner" ? (
              <p className="guard">
                <ShieldCheck /> Доступ владельца защищён
              </p>
            ) : u.id ? (
              available.map((a) => {
                const Icon = actions[a].icon;
                return (
                  <button
                    className={"line " + (a === "disable" ? "denied" : "")}
                    key={a}
                    onClick={() => choose(a)}
                    disabled={a === "logout" && !u.sessions}
                  >
                    <Icon />
                    {actions[a].title}
                  </button>
                );
              })
            ) : (
              <p>Для управления доступом обновите сервер DMU.</p>
            )}
          </>
        )}
        {error && <p role="alert">{error}</p>}
      </div>
    </Modal>
  );
}
