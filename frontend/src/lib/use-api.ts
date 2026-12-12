"use client";

import { useCallback, useEffect, useState } from "react";
import { errorText, request } from "./api";

type State<T> = { path: string | null; data?: T; error?: string };

/**
 * Reads `path` and, with `pollMs`, reads it again that long after each answer.
 *
 * A `null` path reads nothing. Changing `pollMs` reads at once, so the last
 * state is fetched when polling stops. After a failed poll the earlier data
 * stays next to the error.
 */
export function useApi<T>(path: string | null, pollMs: number | null = null) {
  const [state, setState] = useState<State<T>>({ path: null });
  const [version, setVersion] = useState(0);

  useEffect(() => {
    if (path === null) return;
    const controller = new AbortController();
    const { signal } = controller;
    let timer: ReturnType<typeof setTimeout> | undefined;

    async function load(target: string) {
      try {
        const data = await request<T>(target, { signal });
        if (signal.aborted) return;
        setState({ path: target, data });
      } catch (cause) {
        if (signal.aborted) return;
        setState((previous) => ({
          path: target,
          data: previous.path === target ? previous.data : undefined,
          error: errorText(cause),
        }));
      }
      if (pollMs !== null) timer = setTimeout(() => load(target), pollMs);
    }

    void load(path);
    return () => {
      controller.abort();
      clearTimeout(timer);
    };
  }, [path, pollMs, version]);

  const reload = useCallback(() => setVersion((value) => value + 1), []);
  const current = state.path === path ? state : undefined;
  return { data: current?.data, error: current?.error, reload };
}
