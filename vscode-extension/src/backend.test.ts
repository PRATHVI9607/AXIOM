// backend.test.ts — auto-start waits for a rejected candidate to exit before spawning the next one.
import { EventEmitter } from "events";
import { afterEach, describe, expect, it, vi } from "vitest";
import { ensureBackend } from "./backend";

class Child extends EventEmitter {
  pid = 1;
  exitCode: number | null = null;
  signalCode: string | null = null;
  killed = false;
  signals: (string | undefined)[] = [];
  kill(signal?: string): boolean {
    this.killed = true;
    this.signals.push(signal);
    return true;
  }
  exit(): void {
    this.exitCode = 0;
    this.emit("exit", 0, null);
  }
}

const spawned = vi.hoisted(() => [] as unknown[]);
vi.mock("child_process", () => ({ spawn: () => spawned[spawned.push(new Child()) - 1] }));
vi.mock("vscode", () => ({
  ProgressLocation: { Notification: 1 },
  workspace: { getConfiguration: () => ({ get: (_k: string, d: unknown) => d }), workspaceFolders: [] },
  window: {
    createOutputChannel: () => ({ appendLine: () => undefined, append: () => undefined }),
    withProgress: (_o: unknown, task: () => Promise<boolean>) => task(),
    showErrorMessage: async () => undefined,
  },
}));

afterEach(() => {
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

describe("backend auto-start", () => {
  it("spawns the next candidate only after the previous child has exited, escalating if it ignores SIGTERM", async () => {
    vi.useFakeTimers();
    vi.stubGlobal("fetch", async () => Promise.reject(new Error("down")));
    const result = ensureBackend();
    await vi.advanceTimersByTimeAsync(31_000); // first candidate never becomes healthy
    const first = spawned[0] as Child;
    expect(first.signals).toEqual([undefined]);
    expect(spawned).toHaveLength(1);
    await vi.advanceTimersByTimeAsync(5_000);
    expect(first.signals).toEqual([undefined, "SIGKILL"]);
    expect(spawned).toHaveLength(1);
    first.exit();
    await vi.advanceTimersByTimeAsync(0);
    expect(spawned).toHaveLength(2);
    (spawned[1] as Child).exit();
    await vi.advanceTimersByTimeAsync(2_000);
    expect(await result).toBe(false);
  });
});
