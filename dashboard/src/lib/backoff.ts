// backoff.ts — exponential reconnect delay with a cap (pure, unit-tested).
export function backoffDelay(attempt: number, baseMs = 500, maxMs = 15_000): number {
  return Math.min(maxMs, baseMs * 2 ** Math.max(0, attempt));
}
