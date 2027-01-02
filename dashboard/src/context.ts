// context.ts — app-wide context: current project, live socket state, a refetch epoch and the function panel.
import { createContext, useContext } from "react";
import type { Breaker } from "./hooks/useBreak";
import type { FunctionPanelState } from "./hooks/useFunctionPanel";
import type { SocketState } from "./hooks/useProjectSocket";

export interface AppCtx {
  projectId: string | null;
  setProjectId: (id: string) => void;
  socket: SocketState;
  epoch: number;
  /** Re-run every page fetch (after a token change). */
  refresh: () => void;
  /** Use this access token from now on: refetch and reconnect. */
  signIn: (token: string) => void;
  /** The function selected in the URL (`fn`). */
  panel: FunctionPanelState;
  breaker: Breaker;
  openFunction: (id: string) => void;
  closeFunction: () => void;
}

export const AppContext = createContext<AppCtx | null>(null);

export function useApp(): AppCtx {
  const v = useContext(AppContext);
  if (!v) throw new Error("useApp outside provider");
  return v;
}
