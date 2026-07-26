/**
 * Svelte store for the live opportunities feed.
 *
 * - Initial load: GET /opportunities (latest N).
 * - Live updates: WebSocket messages on /ws/opportunities are merged in by id.
 * - The store exposes a derived connection status so the UI can show a
 *   "live / reconnecting / offline" badge.
 */

import { derived, writable, type Readable } from "svelte/store";
import type { Opportunity } from "../types";
import { api } from "../api";
import { WsClient } from "../ws";

export type ConnectionState = "idle" | "connecting" | "open" | "retrying" | "closed" | "error";

export interface OpportunitiesState {
  items: Opportunity[];
  connection: ConnectionState;
  lastEventAt: number | null;
  lastError: string | null;
}

export interface OpportunitiesStore extends Readable<OpportunitiesState> {
  start: (wsUrl: string) => Promise<void>;
  stop: () => void;
  refresh: () => Promise<void>;
}

export function createOpportunitiesStore(maxItems = 100): OpportunitiesStore {
  const items = writable<Opportunity[]>([]);
  const connection = writable<ConnectionState>("idle");
  const lastEventAt = writable<number | null>(null);
  const lastError = writable<string | null>(null);

  let ws: WsClient | null = null;
  let started = false;

  function ingest(msg: unknown): void {
    if (!msg || typeof msg !== "object") return;
    const m = msg as Partial<Opportunity> & { type?: string };
    if (m.type === "hello") return; // ignore server greeting
    if (!m.id || !m.asset) return;
    lastEventAt.set(Date.now());
    items.update((prev) => {
      const idx = prev.findIndex((o) => o.id === m.id);
      let next: Opportunity[];
      if (idx >= 0) {
        next = prev.slice();
        next[idx] = { ...prev[idx], ...m } as Opportunity;
      } else {
        next = [m as Opportunity, ...prev];
      }
      next.sort((a, b) => (b.detected_at > a.detected_at ? 1 : b.detected_at < a.detected_at ? -1 : 0));
      return next.slice(0, maxItems);
    });
  }

  async function refresh(): Promise<void> {
    const data = await api.listOpportunities(maxItems);
    const sorted = data.slice().sort((a, b) => (b.detected_at > a.detected_at ? 1 : b.detected_at < a.detected_at ? -1 : 0));
    items.set(sorted);
    lastEventAt.set(Date.now());
  }

  function start(wsUrl: string): Promise<void> {
    if (started) return Promise.resolve();
    started = true;
    connection.set("connecting");
    ws = new WsClient({ url: wsUrl, socketFactory: (u) => new WebSocket(u) });
    ws.on("open", () => connection.set("open"));
    ws.on("retry", () => connection.set("retrying"));
    ws.on("close", () => connection.set((s) => (s === "open" ? "retrying" : "closed")));
    ws.on("error", (err) => {
      lastError.set(err instanceof Error ? err.message : String(err));
      connection.set("error");
    });
    ws.on("data", ingest);
    ws.connect();
    return refresh().catch((err) => {
      lastError.set(err instanceof Error ? err.message : String(err));
    });
  }

  function stop(): void {
    ws?.disconnect();
    ws = null;
    started = false;
    connection.set("closed");
  }

  return {
    subscribe: derived(
      [items, connection, lastEventAt, lastError],
      ([$i, $c, $l, $e]) => ({ items: $i, connection: $c, lastEventAt: $l, lastError: $e }),
    ).subscribe,
    start,
    stop,
    refresh,
  };
}
