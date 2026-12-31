// urlState.ts — pure helpers for view state kept in the URL query (tab, filters, page, selected function).
export type Patch = Record<string, string | number | null | undefined>;

/** A copy of `prev` with `patch` applied; null, undefined and "" remove the key. */
export function patchParams(prev: URLSearchParams, patch: Patch): URLSearchParams {
  const next = new URLSearchParams(prev);
  for (const [k, v] of Object.entries(patch)) {
    if (v === null || v === undefined || v === "") next.delete(k);
    else next.set(k, String(v));
  }
  return next;
}

/** An integer param within [min, max]; anything else is `fallback`. */
export function intParam(p: URLSearchParams, name: string, fallback: number, min = 1, max = Number.MAX_SAFE_INTEGER): number {
  const raw = p.get(name);
  const n = raw === null || raw === "" ? NaN : Number(raw);
  return Number.isInteger(n) && n >= min && n <= max ? n : fallback;
}

/** A param restricted to known values. */
export function oneOf<T extends string>(p: URLSearchParams, name: string, allowed: readonly T[], fallback: T): T {
  const raw = p.get(name);
  return allowed.find((v) => v === raw) ?? fallback;
}

/** Path plus query without the secrets a sign-in link may carry. */
export function scrubbed(pathname: string, search: string): string {
  const q = patchParams(new URLSearchParams(search), { token: null }).toString();
  return q ? `${pathname}?${q}` : pathname;
}
