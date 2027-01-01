"use client";
import { useEffect, useState } from "react";
import { Access } from "../components/Access";
import { Ghost } from "../components/Ghost";
import { Logo } from "../components/Art";
import { LibraryApp } from "../components/LibraryApp";
import { api, read, save, type Profile } from "../lib/api";

const LAST = "dmu:profile:v1";
export default function Page() {
  const [user, set] = useState<Profile | null>();
  const [offline, setOffline] = useState(false);
  const [error, failed] = useState(false);
  async function check() {
    failed(false);
    try {
      const me = await api<Profile>(
        "me",
        undefined,
        "GET",
        AbortSignal.timeout(8000),
      );
      setOffline(false);
      save(LAST, me);
      set(me);
    } catch (e) {
      const cached = read<Profile | null>(LAST, null);
      if (
        e instanceof TypeError ||
        (e instanceof DOMException && e.name === "TimeoutError")
      ) {
        if (cached) {
          setOffline(true);
          set(cached);
        } else failed(true);
      } else set(null);
    }
  }
  useEffect(() => {
    const invite = new URLSearchParams(location.search).get("invite");
    if (invite) {
      location.replace("/invite/" + encodeURIComponent(invite));
      return;
    }
    if (process.env.NODE_ENV === "production" && "serviceWorker" in navigator)
      navigator.serviceWorker.register("/sw.js").catch(() => {});
    function end() {
      save(LAST, null);
      set(null);
    }
    window.addEventListener("signed-out", end);
    window.addEventListener("online", check);
    check();
    return () => {
      window.removeEventListener("signed-out", end);
      window.removeEventListener("online", check);
    };
  }, []);
  if (user === undefined)
    return (
      <div className="splash">
        <Ghost mood={error ? "offline" : "welcome"} />
        <Logo />
        {error && <button onClick={check}>Нет связи. Повторить</button>}
      </div>
    );
  if (!user) return <Access enter={check} />;
  return (
    <LibraryApp
      key={user.id}
      user={user}
      offline={offline}
      logout={async () => {
        await api("auth/logout", {}, "POST");
        save(LAST, null);
        set(null);
      }}
    />
  );
}
