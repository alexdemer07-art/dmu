export type Listener = {
  id: string;
  username: string;
  role: string;
  disabled: boolean;
  online: boolean;
  sessions: number;
  last_login: string | null;
  last_listen: string | null;
  minutes_today: number;
  minutes_7: number;
  minutes_30: number;
  listens_30: number;
  likes: number;
};
export type Invite = {
  id: string;
  role: string;
  created_at: string;
  expires_at: string | null;
  revoked_at: string | null;
  uses: number;
  max_uses: number;
  active: boolean;
};
export type Invitations = { invites: Invite[]; open_registration: boolean };
type Entry = {
  artist: string;
  title?: string;
  minutes: number;
  listens: number;
};
export type Dashboard = {
  generated_at: string;
  totals: {
    seconds_today: number;
    seconds_7: number;
    seconds_30: number;
    listens_30: number;
  };
  now: { people: number; online_count: number; logins_24h: number };
  days: { date: string; seconds: number }[];
  hours: { hour: number; minutes: number }[];
  devices: { device: string; minutes: number; listens: number }[];
  sources: Record<string, { seconds: number; listens: number }>;
  users: Listener[];
  top_artists: Entry[];
  top_tracks: Entry[];
};

export function duration(minutes: number) {
  const min = Math.round(minutes);
  if (minutes > 0 && !min) return "< 1 мин";
  if (min < 60) return min + " мин";
  return (
    Math.floor(min / 60) + " ч" + (min % 60 ? " " + (min % 60) + " мин" : "")
  );
}
export function stamp(value: string | null, clockOnly = false) {
  if (!value) return "—";
  const d = new Date(value.replace(" ", "T") + "Z");
  const fmt: Intl.DateTimeFormatOptions = {
    timeZone: "Europe/Moscow",
    hour: "2-digit",
    minute: "2-digit",
  };
  if (!clockOnly)
    Object.assign(fmt, { day: "numeric", month: "short", year: "numeric" });
  return d.toLocaleString("ru-RU", fmt);
}
export function status(u: Listener) {
  return u.disabled ? "Доступ закрыт" : u.online ? "Онлайн" : "Офлайн";
}
