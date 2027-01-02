import { useState, type FormEvent } from "react";
import { Check, Copy, Link2, Link2Off, Ticket } from "lucide-react";
import { api, message } from "../../lib/api";
import { Modal, Status } from "../../components/UI";
import { useData } from "../../lib/useData";
import { stamp, type Invite, type Invitations } from "./data";

function state(i: Invite) {
  if (i.revoked_at) return "Отозвано";
  if (i.uses >= i.max_uses) return "Использовано";
  return i.active ? "Активно" : "Срок истёк";
}
const shortId = (id: string) => "№ " + id.slice(-6).toUpperCase();

export function InviteList({
  revision,
  done,
  create,
}: {
  revision: number;
  done: (text: string) => void;
  create: () => void;
}) {
  const result = useData<Invitations>("admin/invites", revision);
  const [archive, view] = useState(false);
  const [target, set] = useState<Invite>();
  const [busy, wait] = useState(false);
  const [error, fail] = useState("");
  const items = result.data?.invites || [];
  const shown = items.filter((i) => i.active !== archive);
  async function revoke() {
    if (!target || busy) return;
    wait(true);
    fail("");
    try {
      await api(
        "admin/invites/" + encodeURIComponent(target.id),
        undefined,
        "DELETE",
      );
      set(undefined);
      done("Приглашение отозвано");
    } catch (e) {
      fail(message(e));
    } finally {
      wait(false);
    }
  }
  return (
    <section className="panel invites">
      <div className="sectionHead">
        <div className="switches">
          {[false, true].map((a) => (
            <button
              key={String(a)}
              aria-pressed={a === archive}
              onClick={() => view(a)}
            >
              {a ? "Архив" : "Активные"} ·{" "}
              {items.filter((i) => i.active !== a).length}
            </button>
          ))}
        </div>
        <small>Время по Москве</small>
      </div>
      {result.data?.open_registration && (
        <p role="status">На сервере разрешена регистрация без приглашения.</p>
      )}
      <Status {...result} />
      {result.data && !shown.length && (
        <div className="empty">
          <Ticket />
          <p>
            {archive
              ? "История приглашений пока пуста"
              : "Активных приглашений пока нет"}
          </p>
          {!archive && (
            <button className="textAction" onClick={create}>
              Создать приглашение
            </button>
          )}
        </div>
      )}
      {shown.map((i) => (
        <div key={i.id} className="inviteRow">
          <div>
            <strong>{shortId(i.id)}</strong>
            <small>Создано {stamp(i.created_at)}</small>
          </div>
          <div>
            <small>Регистрации</small>
            {i.uses} из {i.max_uses}
            {i.role === "owner" && " · Владелец"}
          </div>
          <div>
            <small>Срок действия</small>
            {i.expires_at ? stamp(i.expires_at) : "Без ограничений"}
          </div>
          <span className={i.active ? "online" : "muted"}>{state(i)}</span>
          {i.active && (
            <button
              aria-label={"Отозвать " + shortId(i.id)}
              className="denied"
              onClick={() => {
                fail("");
                set(i);
              }}
            >
              <Link2Off />
              Отозвать
            </button>
          )}
        </div>
      ))}
      {target && (
        <Modal
          title="Отозвать приглашение?"
          close={() => {
            if (!busy) set(undefined);
          }}
        >
          <div className="adminForm">
            <p>
              Ссылка {shortId(target.id)} перестанет работать. Уже
              зарегистрированные пользователи сохранят доступ.
            </p>
            {error && <p role="alert">{error}</p>}
            <div className="confirm">
              <button disabled={busy} onClick={() => set(undefined)}>
                Отмена
              </button>
              <button
                className="primary danger"
                disabled={busy}
                onClick={revoke}
              >
                Отозвать
              </button>
            </div>
          </div>
        </Modal>
      )}
    </section>
  );
}

export function NewInvite({
  close,
  updated,
}: {
  close: () => void;
  updated: () => void;
}) {
  const [busy, wait] = useState(false);
  const [error, fail] = useState("");
  const [link, set] = useState<{ id: string; url: string }>();
  const [copied, mark] = useState(false);
  async function create(e: FormEvent<HTMLFormElement>) {
    e.preventDefault();
    if (busy) return;
    const values = new FormData(e.currentTarget);
    wait(true);
    fail("");
    try {
      const result = await api<{ id: string; url: string }>("admin/invites", {
        ttl_hours: Number(values.get("ttl")),
        max_uses: Number(values.get("uses")),
      });
      set({ id: result.id, url: new URL(result.url, location.origin).href });
      updated();
    } catch (e) {
      fail(message(e));
    } finally {
      wait(false);
    }
  }
  async function copy() {
    if (!link) return;
    try {
      await navigator.clipboard.writeText(link.url);
      mark(true);
      fail("");
    } catch {
      fail("Выделите ссылку и скопируйте её вручную.");
    }
  }
  return (
    <Modal
      title={link ? "Приглашение создано" : "Новое приглашение"}
      close={() => {
        if (!busy) close();
      }}
    >
      {link ? (
        <div className="adminForm">
          <p>
            Ссылка {shortId(link.id)} видна только сейчас. Скопируйте её перед
            закрытием окна.
          </p>
          <textarea
            readOnly
            aria-label="Ссылка приглашения"
            value={link.url}
            rows={3}
            onFocus={(e) => e.target.select()}
          />
          <button className="primary" onClick={copy}>
            {copied ? <Check /> : <Copy />}
            {copied ? "Скопировано" : "Скопировать ссылку"}
          </button>
          <button onClick={close}>Готово</button>
        </div>
      ) : (
        <form className="adminForm" onSubmit={create}>
          <p>По ссылке можно создать аккаунт слушателя.</p>
          <label>
            Срок действия
            <select name="ttl" defaultValue="168">
              <option value="24">1 день</option>
              <option value="72">3 дня</option>
              <option value="168">7 дней</option>
              <option value="720">30 дней</option>
            </select>
          </label>
          <label>
            Количество регистраций
            <input
              type="number"
              inputMode="numeric"
              name="uses"
              min="1"
              max="1000"
              required
              defaultValue="1"
            />
          </label>
          <button className="primary" disabled={busy}>
            <Link2 />
            {busy ? "Создаём…" : "Создать ссылку"}
          </button>
        </form>
      )}
      {error && <p role="alert">{error}</p>}
    </Modal>
  );
}
