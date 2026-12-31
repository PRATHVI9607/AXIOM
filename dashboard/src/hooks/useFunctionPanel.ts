// useFunctionPanel.ts — detail and blast radius of the function selected in the URL; stale responses are dropped.
import { useEffect, useState } from "react";
import { api, describeError, type FunctionAnalysis, type FunctionDetail } from "../api";

export interface FunctionPanelState {
  id: string | null;
  detail: FunctionDetail | null;
  analysis: FunctionAnalysis | null;
  error: string | null;
}

export function useFunctionPanel(projectId: string | null, id: string | null, version: number): FunctionPanelState {
  const [state, setState] = useState<FunctionPanelState>({ id: null, detail: null, analysis: null, error: null });

  useEffect(() => {
    let stale = false;
    setState((s) => (s.id === id ? { ...s, error: null } : { id, detail: null, analysis: null, error: null }));
    if (!projectId || !id) return;
    void (async () => {
      try {
        const [detail, analysis] = await Promise.all([api.functionDetail(projectId, id), api.analyzeFunction(projectId, id)]);
        if (!stale) setState({ id, detail, analysis, error: null });
      } catch (e) {
        if (!stale) setState({ id, detail: null, analysis: null, error: describeError(e) });
      }
    })();
    return () => {
      stale = true;
    };
  }, [projectId, id, version]);

  return state.id === id ? state : { id, detail: null, analysis: null, error: null };
}
