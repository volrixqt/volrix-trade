"use client";

import { useCallback, useEffect, useState } from "react";

import { ApiError, api, toApiError } from "./api";

type State<T> = { data: T | undefined; error: ApiError | undefined; loading: boolean };

export function useApi<T>(path: string | null) {
  const [state, setState] = useState<State<T>>({ data: undefined, error: undefined, loading: path !== null });
  const [version, setVersion] = useState(0);

  useEffect(() => {
    if (path === null) return;
    let active = true;
    api<T>(path).then(
      (data) => active && setState({ data, error: undefined, loading: false }),
      (error: unknown) => active && setState((current) => ({ ...current, error: toApiError(error), loading: false })),
    );
    return () => {
      active = false;
    };
  }, [path, version]);

  const reload = useCallback(() => setVersion((value) => value + 1), []);
  const setData = useCallback((data: T) => setState({ data, error: undefined, loading: false }), []);
  return { ...state, reload, setData };
}
