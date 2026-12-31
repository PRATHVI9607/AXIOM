// queryCache.ts — small LRU of fetched pages; cleared whenever live updates could have been missed.
const MAX = 100;
const entries = new Map<string, unknown>();

export function readCache<T>(key: string): T | undefined {
  const v = entries.get(key);
  if (v !== undefined) {
    entries.delete(key);
    entries.set(key, v);
  }
  return v as T | undefined;
}

export function writeCache(key: string, value: unknown): void {
  entries.delete(key);
  entries.set(key, value);
  if (entries.size > MAX) entries.delete(entries.keys().next().value as string);
}

export const clearCache = (): void => entries.clear();
