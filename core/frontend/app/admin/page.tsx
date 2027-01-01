"use client";
import { useEffect, useState } from "react";
import { ArrowLeft, RefreshCw, UserRoundPlus } from "lucide-react";
import { Logo } from "../../components/Art";
import { Status } from "../../components/UI";
import { useData } from "../../lib/useData";
import { stamp, type Dashboard, type Listener } from "./data";
import { Overview } from "./Overview";
import { ListenerPanel, People } from "./People";
import { InviteList, NewInvite } from "./Invitations";
import "./admin.css";

const sections = {
  overview: "Обзор",
  listeners: "Слушатели",
  invites: "Приглашения",
};
type Section = keyof typeof sections;
export default function Admin() {
  const [section, show] = useState<Section>("overview");
  const [revision, tick] = useState(0);
  const [selected, open] = useState<string>();
  const [creating, create] = useState(false);
  const [notice, say] = useState("");
  const refresh = () => tick((n) => n + 1);
  useEffect(() => {
    const navigate = () => {
      const hash = location.hash.slice(1);
      window.scrollTo(0, 0);
      show(hash === "listeners" || hash === "invites" ? hash : "overview");
      open(undefined);
      create(false);
    };
    const exit = () => location.replace("/");
    navigate();
    const timer = setInterval(() => {
      if (!document.hidden) refresh();
    }, 60000);
    window.addEventListener("hashchange", navigate);
    window.addEventListener("signed-out", exit);
    return () => {
      clearInterval(timer);
      window.removeEventListener("hashchange", navigate);
      window.removeEventListener("signed-out", exit);
    };
  }, []);
  useEffect(() => {
    if (!notice) return;
    const t = setTimeout(() => say(""), 3500);
    return () => clearTimeout(t);
  }, [notice]);
  const stats = useData<Dashboard>("admin/stats", revision);
  const d = stats.error ? undefined : stats.data;
  const person = d?.users.find((u) => (u.id ?? u.username) === selected);
  function done(text: string) {
    open(undefined);
    say(text);
    refresh();
  }
  function details(u: Listener) {
    open(u.id ?? u.username);
  }
  return (
    <main className="admin">
      <div className="adminTop">
        <div className="wrap">
          <Logo />
          <div
            className="adminNav"
            role="navigation"
            aria-label="Разделы управления"
          >
            {Object.entries(sections).map(([id, label]) => (
              <a
                key={id}
                href={"#" + id}
                aria-current={section === id ? "page" : undefined}
              >
                {label}
              </a>
            ))}
          </div>
          <a className="toPlayer" href="/">
            <ArrowLeft />К плееру
          </a>
        </div>
      </div>
      <div className="wrap adminBody">
        <div className="adminTitle">
          <div>
            <h1>
              {section === "overview" ? "Обзор сервера" : sections[section]}
            </h1>
            {d && <small>Обновлено в {stamp(d.generated_at, true)} МСК</small>}
          </div>
          {d && (
            <div className="adminActions">
              <button
                className="refresh"
                aria-label="Обновить данные"
                onClick={() => {
                  refresh();
                  say("Обновляем данные…");
                }}
              >
                <RefreshCw />
              </button>
              <button
                className="primary"
                aria-label="Пригласить слушателя"
                onClick={() => create(true)}
              >
                <UserRoundPlus />
                <span>Пригласить</span>
              </button>
            </div>
          )}
        </div>
        <Status {...stats} />
        {d && (
          <>
            {section === "overview" ? (
              <Overview
                data={d}
                people={() => {
                  location.hash = "listeners";
                }}
                details={details}
              />
            ) : section === "listeners" ? (
              <People users={d.users} details={details} />
            ) : (
              <InviteList
                revision={revision}
                create={() => create(true)}
                done={done}
              />
            )}
            {person && (
              <ListenerPanel
                key={person.id ?? person.username}
                user={person}
                close={() => open(undefined)}
                done={done}
              />
            )}
          </>
        )}
        {creating && (
          <NewInvite close={() => create(false)} updated={refresh} />
        )}
        {notice && (
          <div className="toast" role="status">
            {notice}
          </div>
        )}
      </div>
    </main>
  );
}
