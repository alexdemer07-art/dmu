"use client";
import { useEffect, useRef, useState, type ReactNode } from "react";
import { Download, Share, SquarePlus, X, Disc3 } from "lucide-react";
export function Modal({
  title,
  close,
  children,
  full = false,
}: {
  title: string;
  close: () => void;
  children: ReactNode;
  full?: boolean;
}) {
  const ref = useRef<HTMLDialogElement>(null);
  useEffect(() => {
    const d = ref.current!;
    d.showModal();
    return () => d.close();
  }, []);
  return (
    <dialog
      ref={ref}
      aria-label={title}
      className={full ? "full" : ""}
      onCancel={close}
      onClick={(e) => {
        if (e.target === ref.current) close();
      }}
    >
      <div className="sheet">
        <header>
          <h2>{title}</h2>
          <button aria-label="Закрыть" onClick={close}>
            <X />
          </button>
        </header>
        {children}
      </div>
    </dialog>
  );
}
export function Install() {
  const [open, set] = useState(false);
  const [installed, hide] = useState(false);
  useEffect(() => hide(matchMedia("(display-mode: standalone)").matches), []);
  if (installed) return null;
  return (
    <>
      <button className="install" onClick={() => set(true)}>
        <Download size={18} />
        Установить
      </button>
      {open && (
        <Modal title="Установить DMU" close={() => set(false)}>
          <p>Откройте эту страницу в Safari на iPhone.</p>
          <p className="inline">
            <Share />
            Нажмите «Поделиться».
          </p>
          <p className="inline">
            <SquarePlus />
            Выберите «На экран Домой».
          </p>
          <p>
            Если есть переключатель «Открывать как веб-приложение», включите
            его. Нажмите «Добавить».
          </p>
          <p className="muted">
            В Chrome на компьютере и Android выберите установку приложения в
            меню браузера.
          </p>
        </Modal>
      )}
    </>
  );
}
export function Cover({
  src,
  fallback,
}: {
  src?: string;
  fallback?: ReactNode;
}) {
  const [failed, set] = useState("");
  return src && failed !== src && /^https?:\/\/|^\/api\//.test(src) ? (
    <img
      className="cover"
      loading="lazy"
      src={src}
      alt=""
      onError={() => set(src)}
    />
  ) : (
    <span className="cover blank">{fallback ?? <Disc3 />}</span>
  );
}
export function Status({
  error,
  reload,
  data,
  empty,
}: {
  error?: string;
  reload: () => void;
  data?: unknown;
  empty?: string;
}) {
  if (error)
    return (
      <div className="notice" role="alert">
        {error}
        <button onClick={reload}>Повторить</button>
      </div>
    );
  if (!data)
    return (
      <div className="notice" role="status">
        Загрузка…
      </div>
    );
  return empty ? <p className="notice">{empty}</p> : null;
}
