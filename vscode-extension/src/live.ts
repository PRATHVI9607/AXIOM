// live.ts — project WebSocket client: auth first frame, backoff reconnect, 25 s ping, health_update callback.
import type { AxiomClient } from "./axiomClient";
import { backoffDelay, liveClose, wsUrl } from "./util";

const WS_UNAUTHORIZED = 4401;

export class LiveSocket {
  private ws?: WebSocket;
  private retry?: ReturnType<typeof setTimeout>;
  private ping?: ReturnType<typeof setInterval>;
  private attempt = 0;
  private generation = 0;

  constructor(
    private readonly client: AxiomClient,
    /** `fromSave`: an editor save caused it, and its reply already carries the diagnostics. */
    private readonly onHealthUpdate: (fromSave: boolean) => void,
    private readonly onFailure: (error: string) => void,
    private readonly onRefused: (message: string) => void,
  ) {}

  start(projectId: string): void {
    this.stop();
    const gen = ++this.generation;
    this.attempt = 0;
    void this.connect(projectId, gen);
  }

  stop(): void {
    this.generation++;
    clearTimeout(this.retry);
    clearInterval(this.ping);
    this.ws?.close();
    this.ws = undefined;
  }

  private async connect(projectId: string, gen: number): Promise<void> {
    const token = await this.client.getToken();
    if (gen !== this.generation) return;
    const ws = new WebSocket(wsUrl(this.client.baseUrl, projectId));
    this.ws = ws;
    ws.onopen = () => {
      if (token) ws.send(JSON.stringify({ type: "auth", token }));
      this.ping = setInterval(() => ws.readyState === WebSocket.OPEN && ws.send(JSON.stringify({ type: "ping" })), 25_000);
    };
    ws.onmessage = (m: MessageEvent) => {
      try {
        const ev = JSON.parse(String(m.data)) as { type?: string; error?: string; source?: string };
        if (ev.type === "ready") {
          if (this.attempt > 0) this.onHealthUpdate(false); // what happened while there was no connection was never sent
          this.attempt = 0;
        }
        else if (ev.type === "health_update") this.onHealthUpdate(ev.source === "save");
        else if (ev.type === "analysis_failed") this.onFailure(ev.error ?? "unknown error");
      } catch {
        /* malformed frame: ignore */
      }
    };
    ws.onclose = async (ev: { code: number }) => {
      clearInterval(this.ping);
      if (gen !== this.generation) return;
      let { reconnect, message } = liveClose(ev.code);
      if (ev.code === WS_UNAUTHORIZED) {
        reconnect = (await this.client.renew(token)) !== undefined; // an access token lasts minutes, a window days
        if (gen !== this.generation) return;
      }
      if (message) this.onRefused(message);
      if (!reconnect) return;
      this.retry = setTimeout(() => void this.connect(projectId, gen), backoffDelay(this.attempt++));
    };
    ws.onerror = () => undefined; // onclose follows and schedules the reconnect
  }
}
