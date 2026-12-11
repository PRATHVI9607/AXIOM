// useFunctionPanel.ts — selected function + its detail/blast-radius fetch for the FunctionPanel; stale responses are dropped.
import { useCallback, useRef, useState } from "react";
import { api, describeError, type FunctionAnalysis, type FunctionDetail } from "../api";

export interface FunctionPanelState {
  id: string | null;
  detail: FunctionDetail | null;
  analysis: FunctionAnalysis | null;
  error: string | null;
  open: (id: string) => Promise<void>;
  close: () => void;
}

export function useFunctionPanel(projectId: string | null): FunctionPanelState {
  const [id, setId] = useState<string | null>(null);
  const [detail, setDetail] = useState<FunctionDetail | null>(null);
  const [analysis, setAnalysis] = useState<FunctionAnalysis | null>(null);
  const [error, setError] = useState<string | null>(null);
  const seq = useRef(0);

  const open = useCallback(
    async (fid: string) => {
      if (!projectId || !fid) return;
      const n = ++seq.current;
      setId(fid);
      setError(null);
      setDetail(null);
      setAnalysis(null);
      try {
        const [d, a] = await Promise.all([api.functionDetail(projectId, fid), api.analyzeFunction(projectId, fid)]);
        if (n !== seq.current) return;
        setDetail(d);
        setAnalysis(a);
      } catch (e) {
        if (n === seq.current) setError(describeError(e));
      }
    },
    [projectId],
  );
  const close = useCallback(() => setId(null), []);
  return { id, detail, analysis, error, open, close };
}
