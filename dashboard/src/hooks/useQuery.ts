// useQuery.ts — fetch one view of the current project; cached per project and analysis version.
import { useCallback, useEffect, useRef, useState } from "react";
import { useApp } from "../context";
import { readCache, writeCache } from "../lib/queryCache";

export interface Query<T> {
  data: T | null;
  error: unknown;
  loading: boolean;
  reload: () => void;
}

/**
 * `key` names the request within the project (null = do not fetch). The previous page of the
 * same project stays visible while the next one loads; late responses are dropped.
 */
export function useQuery<T>(key: string | null, fetcher: (projectId: string) => Promise<T>): Query<T> {
  const { projectId, socket, epoch } = useApp();
  const live = socket.status === "open"; // without live updates a cached page could be stale
  const cacheKey = `${projectId}|${socket.version}|${epoch}|${key}`;
  const [state, setState] = useState<{ project: string | null; data: T | null; error: unknown; loading: boolean }>({
    project: projectId,
    data: null,
    error: null,
    loading: true,
  });
  const [attempt, setAttempt] = useState(0);
  const run = useRef({ fetcher, live });
  run.current = { fetcher, live };

  useEffect(() => {
    if (!projectId || key === null) return;
    const hit = run.current.live ? readCache<T>(cacheKey) : undefined;
    if (hit !== undefined) {
      setState({ project: projectId, data: hit, error: null, loading: false });
      return;
    }
    let stale = false;
    setState((s) => ({ project: projectId, data: s.project === projectId ? s.data : null, error: null, loading: true }));
    run.current
      .fetcher(projectId)
      .then((data) => {
        writeCache(cacheKey, data);
        // An unchanged refetch keeps the old object, so the graph does not lay itself out again.
        if (!stale)
          setState((s) => ({
            project: projectId,
            data: s.project === projectId && JSON.stringify(s.data) === JSON.stringify(data) ? s.data : data,
            error: null,
            loading: false,
          }));
      })
      .catch((error: unknown) => {
        if (!stale) setState({ project: projectId, data: null, error, loading: false });
      });
    return () => {
      stale = true;
    };
  }, [projectId, key, cacheKey, attempt]);

  const reload = useCallback(() => setAttempt((n) => n + 1), []);
  const current = state.project === projectId;
  return { data: current ? state.data : null, error: current ? state.error : null, loading: !current || state.loading, reload };
}
