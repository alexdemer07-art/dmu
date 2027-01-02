import { useEffect, useState } from "react";
import { api, message } from "./api";
export function useData<T>(path: string, revision = 0) {
  const [state, set] = useState<{
    path: string;
    data?: T;
    error?: string;
    loading?: boolean;
  }>({
    path: "",
  });
  const [retry, refresh] = useState(0);
  useEffect(() => {
    if (!path) return;
    const c = new AbortController();
    set((old) =>
      old.path === path && old.data
        ? { path, data: old.data, loading: true }
        : { path, loading: true },
    );
    api<T>(path, undefined, "GET", c.signal)
      .then((data) => {
        if (!c.signal.aborted) set({ path, data });
      })
      .catch((e) => {
        if (!c.signal.aborted)
          set((old) => ({ ...old, path, loading: false, error: message(e) }));
      });
    return () => c.abort();
  }, [path, revision, retry]);
  return {
    ...(state.path === path ? state : {}),
    reload: () => refresh((n) => n + 1),
  };
}
