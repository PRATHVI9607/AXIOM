// freshness.ts — the oldest analysis version shown per project, so the live socket can tell a page is behind.
const loaded = new Map<string, number>();
const listeners = new Set<() => void>();

export function noteLoaded(projectId: string, version: number): void {
  loaded.set(projectId, Math.min(version, loaded.get(projectId) ?? version));
  listeners.forEach((l) => l());
}

/** True when something loaded is older than `version`; forgets it, as the caller refetches. */
export function takeStale(projectId: string, version: number): boolean {
  if ((loaded.get(projectId) ?? version) >= version) return false;
  loaded.delete(projectId);
  return true;
}

export function onLoaded(listener: () => void): () => void {
  listeners.add(listener);
  return () => void listeners.delete(listener);
}
