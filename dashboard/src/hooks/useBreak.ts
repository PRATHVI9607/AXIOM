// useBreak.ts — one "Break it" run: starts the job, polls it and keeps its result while other functions are looked at.
import { useCallback, useEffect, useRef, useState } from "react";
import { api, describeError, type BreakResult } from "../api";

const POLL_MS = 700;

export interface BreakState {
  /** The function that is or was broken. */
  fid: string | null;
  busy: boolean;
  progress: string;
  result: BreakResult | null;
  error: string | null;
}
export interface Breaker extends BreakState {
  start: (fid: string) => void;
}

const IDLE: BreakState = { fid: null, busy: false, progress: "", result: null, error: null };

export function useBreak(projectId: string | null): Breaker {
  const [state, setState] = useState<BreakState>(IDLE);
  const run = useRef(0); // replies of an earlier run or project are dropped

  useEffect(() => {
    setState(IDLE);
    return () => void run.current++;
  }, [projectId]);

  const start = useCallback(
    (fid: string) => {
      if (!projectId) return;
      const mine = ++run.current;
      const set = (s: Partial<BreakState>) => run.current === mine && setState({ ...IDLE, fid, ...s });
      set({ busy: true, progress: "starting" });
      void (async () => {
        try {
          const { job_id } = await api.breakFunction(projectId, fid);
          while (run.current === mine) {
            const job = await api.breakJob(job_id);
            if (job.status === "done") return set({ result: job.result as BreakResult });
            if (job.status === "failed") return set({ error: job.error ?? "The run failed." });
            set({ busy: true, progress: (job.result as { progress?: string } | null)?.progress ?? "starting" });
            await new Promise((r) => setTimeout(r, POLL_MS));
          }
        } catch (e) {
          set({ error: describeError(e) });
        }
      })();
    },
    [projectId],
  );

  return { ...state, start };
}
