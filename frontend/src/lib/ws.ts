/**
 * Reconnect-aware WebSocket client.
 *
 * Wraps the native WebSocket and re-emits each incoming message as a typed
 * ``"data"`` event. On close, the client reconnects with exponential backoff
 * (capped at 5s) up to ``maxAttempts``. Call ``disconnect()`` to stop and
 * release resources.
 *
 * Designed to be polled from a Svelte store: pass an instance to
 * :func:`createOpportunitiesStore` and the store will subscribe to ``"data"``.
 */

export type WsEvent = "open" | "close" | "error" | "data" | "retry";
type Listener = (payload: unknown) => void;

export interface WsClientOptions {
  url: string;
  maxAttempts?: number;
  baseBackoffMs?: number;
  maxBackoffMs?: number;
  /** Override WebSocket constructor (used by tests). */
  socketFactory?: (url: string) => WebSocket;
}

export class WsClient {
  private url: string;
  private maxAttempts: number;
  private baseBackoffMs: number;
  private maxBackoffMs: number;
  private socketFactory: (url: string) => WebSocket;
  private ws: WebSocket | null = null;
  private attempts = 0;
  private stopped = false;
  private retryTimer: ReturnType<typeof setTimeout> | null = null;
  private listeners: Map<WsEvent, Set<Listener>> = new Map();

  constructor(opts: WsClientOptions) {
    this.url = opts.url;
    this.maxAttempts = opts.maxAttempts ?? 30;
    this.baseBackoffMs = opts.baseBackoffMs ?? 250;
    this.maxBackoffMs = opts.maxBackoffMs ?? 5000;
    this.socketFactory = opts.socketFactory ?? ((u) => new WebSocket(u));
  }

  on(event: WsEvent, fn: Listener): () => void {
    const set = this.listeners.get(event) ?? new Set();
    set.add(fn);
    this.listeners.set(event, set);
    return () => set.delete(fn);
  }

  private emit(event: WsEvent, payload: unknown): void {
    for (const fn of this.listeners.get(event) ?? []) {
      try { fn(payload); } catch { /* swallow listener errors */ }
    }
  }

  connect(): void {
    this.stopped = false;
    this.openSocket();
  }

  private openSocket(): void {
    if (this.stopped) return;
    if (this.attempts >= this.maxAttempts) {
      this.emit("error", new Error("WS max attempts reached"));
      return;
    }
    try {
      this.ws = this.socketFactory(this.url);
    } catch (err) {
      this.scheduleReconnect();
      this.emit("error", err);
      return;
    }
    this.ws.onopen = () => { this.attempts = 0; this.emit("open", null); };
    this.ws.onmessage = (ev: MessageEvent) => {
      let parsed: unknown = ev.data;
      if (typeof ev.data === "string") {
        try { parsed = JSON.parse(ev.data); } catch { /* keep raw */ }
      }
      this.emit("data", parsed);
    };
    this.ws.onerror = (ev) => this.emit("error", ev);
    this.ws.onclose = () => {
      this.emit("close", null);
      this.scheduleReconnect();
    };
  }

  private scheduleReconnect(): void {
    if (this.stopped) return;
    if (this.attempts >= this.maxAttempts) return;
    this.attempts += 1;
    const delay = Math.min(this.baseBackoffMs * 2 ** (this.attempts - 1), this.maxBackoffMs);
    this.emit("retry", { attempt: this.attempts, delayMs: delay });
    this.retryTimer = setTimeout(() => this.openSocket(), delay);
  }

  send(payload: unknown): void {
    if (!this.ws || this.ws.readyState !== WebSocket.OPEN) {
      throw new Error("WebSocket is not open");
    }
    this.ws.send(typeof payload === "string" ? payload : JSON.stringify(payload));
  }

  disconnect(): void {
    this.stopped = true;
    if (this.retryTimer) { clearTimeout(this.retryTimer); this.retryTimer = null; }
    if (this.ws) { try { this.ws.close(); } catch { /* ignore */ } this.ws = null; }
    this.emit("close", null);
  }

  isOpen(): boolean {
    return !!this.ws && this.ws.readyState === WebSocket.OPEN;
  }
}
