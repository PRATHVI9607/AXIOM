// keys.ts — global keyboard shortcuts: "g" then a letter to navigate, "?" for help, Esc to close.
export const GO_KEYS: Record<string, { to: string; label: string }> = {
  d: { to: "/", label: "Overview (dashboard)" },
  g: { to: "/graph", label: "Graph" },
  i: { to: "/insights", label: "Insights" },
  s: { to: "/security", label: "Security" },
};

export type KeyAction = { type: "go"; to: string } | { type: "help" } | { type: "close" } | null;

export interface KeyInput {
  key: string;
  ctrlKey: boolean;
  metaKey: boolean;
  altKey: boolean;
}

/** What a key press does. `pending` is true after a lone "g"; keys typed into a field do nothing. */
export function readKey(pending: boolean, e: KeyInput, typing: boolean): { action: KeyAction; pending: boolean } {
  if (typing || e.ctrlKey || e.metaKey || e.altKey) return { action: null, pending: false };
  if (e.key === "Escape") return { action: { type: "close" }, pending: false };
  if (e.key === "?") return { action: { type: "help" }, pending: false };
  if (pending && GO_KEYS[e.key]) return { action: { type: "go", to: GO_KEYS[e.key].to }, pending: false };
  return { action: null, pending: e.key === "g" };
}
