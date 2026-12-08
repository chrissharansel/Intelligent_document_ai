import { useCallback, useEffect, useRef, useState } from "react";
import { errorMessage } from "../services/api";

/** Runs an async loader, exposing data / loading / error and a reload function. */
export function useAsync<T>(loader: () => Promise<T>, deps: unknown[] = [], options: { pollMs?: number } = {}) {
  const [data, setData] = useState<T | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const loaderRef = useRef(loader);
  loaderRef.current = loader;

  const reload = useCallback(async (silent = false) => {
    if (!silent) setLoading(true);
    try {
      setData(await loaderRef.current());
      setError(null);
    } catch (e) {
      setError(errorMessage(e));
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    void reload();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, deps);

  useEffect(() => {
    if (!options.pollMs) return;
    // Skip polls while the tab is hidden: a backgrounded dashboard no longer queries every 15 s.
    const t = setInterval(() => { if (!document.hidden) void reload(true); }, options.pollMs);
    return () => clearInterval(t);
  }, [options.pollMs, reload]);

  return { data, loading, error, reload, setData };
}

export function useDebounced<T>(value: T, ms = 250): T {
  const [v, setV] = useState(value);
  useEffect(() => {
    const t = setTimeout(() => setV(value), ms);
    return () => clearTimeout(t);
  }, [value, ms]);
  return v;
}
