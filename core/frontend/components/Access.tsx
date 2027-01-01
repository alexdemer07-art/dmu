"use client";
import { useState, useEffect, type FormEvent } from "react";
import {
  ArrowRight,
  Eye,
  EyeOff,
  UserRound,
  LockKeyhole,
  Ticket,
} from "lucide-react";
import { api, message } from "../lib/api";
import { Art, Logo } from "./Art";
import { Install } from "./UI";

export function Access({
  invite = false,
  enter,
}: {
  invite?: boolean;
  enter?: () => void;
}) {
  const [register, toggle] = useState(invite);
  const [code, setCode] = useState("");
  const [visible, show] = useState(false);
  const [busy, wait] = useState(false);
  const [error, fail] = useState("");
  useEffect(() => {
    if (invite) setCode(location.pathname.split("/")[2] || "");
  }, [invite]);
  async function submit(e: FormEvent<HTMLFormElement>) {
    e.preventDefault();
    const form = new FormData(e.currentTarget);
    const credentials = {
      username: String(form.get("username")).trim(),
      password: form.get("password"),
    };
    fail("");
    wait(true);
    try {
      if (register) {
        await api("auth/register", { ...credentials, code: code.trim() });
        toggle(false);
      }
      await api("auth/login", credentials);
      if (enter) enter();
      else location.replace("/");
    } catch (e) {
      fail(message(e));
    } finally {
      wait(false);
    }
  }
  return (
    <div className="access">
      <header>
        <Logo />
        <Install />
      </header>
      <main>
        <Art />
        <form onSubmit={submit}>
          <h1>{register ? "Регистрация" : "Вход в DMU"}</h1>
          <p className="muted">
            {register
              ? "Создайте аккаунт по приглашению."
              : "Введите логин и пароль от вашего аккаунта."}
          </p>
          <label>
            Логин
            <span className="field">
              <UserRound />
              <input
                required
                placeholder="Ваш логин"
                name="username"
                autoComplete="username"
                autoCapitalize="none"
                spellCheck={false}
              />
            </span>
          </label>
          <label>
            Пароль
            <span className="field">
              <LockKeyhole />
              <input
                required
                placeholder={register ? "Минимум 8 символов" : "Ваш пароль"}
                minLength={register ? 8 : 1}
                name="password"
                type={visible ? "text" : "password"}
                autoComplete={register ? "new-password" : "current-password"}
              />
              <button
                type="button"
                onClick={() => show(!visible)}
                aria-label={visible ? "Скрыть пароль" : "Показать пароль"}
              >
                {visible ? <EyeOff /> : <Eye />}
              </button>
            </span>
          </label>
          {register && (
            <label>
              Код приглашения
              <span className="field">
                <Ticket />
                <input
                  placeholder="Если требуется"
                  autoCapitalize="none"
                  value={code}
                  onChange={(e) => setCode(e.target.value)}
                />
              </span>
            </label>
          )}
          {error && <p role="alert">{error}</p>}
          <button type="submit" className="primary" disabled={busy}>
            {busy ? "Подождите…" : register ? "Создать аккаунт" : "Войти"}
            <ArrowRight size={20} />
          </button>
          <div className="switch">
            {register ? "Уже есть аккаунт?" : "Есть приглашение?"}{" "}
            <button
              type="button"
              onClick={() => {
                toggle(!register);
                fail("");
              }}
            >
              {register ? "Войти" : "Регистрация"}
            </button>
          </div>
        </form>
      </main>
    </div>
  );
}
