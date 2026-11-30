// context.ts — app-wide context: current project, live socket state, and a refetch epoch bumped after token entry.
import { createContext, useContext } from "react";
import type { SocketState } from "./hooks/useProjectSocket";

export interface AppCtx {
  projectId: string | null;
  setProjectId: (id: string) => void;
  socket: SocketState;
  epoch: number;
}

export const AppContext = createContext<AppCtx | null>(null);

export function useApp(): AppCtx {
  const v = useContext(AppContext);
  if (!v) throw new Error("useApp outside provider");
  return v;
}
