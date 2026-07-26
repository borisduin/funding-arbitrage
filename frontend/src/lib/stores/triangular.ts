/**
 * Svelte stores for triangular arbitrage data (Fase 8.6 + 8.7).
 *
 * - ``createTriangularOpportunitiesStore``: in-memory list of detected
 *   cycles, refreshed via ``GET /triangular-opportunities`` and
 *   kept fresh via WebSocket subscriptions against
 *   ``/ws/triangular-opportunities`` (Fase 8.7).
 * - ``createTriangularCyclesStore``: just a poll of ``GET /triangular-cycles``.
 *   No live updates (cycles are an audit-trail view, not a ticker).
 *
 * Both stores follow the same shape as ``createOpportunitiesStore``
 * (items + connection + lastError) so the Dashboard tab code can use a
 * uniform store-handling pattern.
 */

import { derived, writable, type Readable } from "svelte/store";
import type {
  TriangularOpportunityOut,
  TriangularCycleOut,
} from "../types";
import { api } from "../api";
import { WsClient } from "../ws";

export interface TriangularState<T> {
  items: T[];
  connection: "idle" | "connecting" | "open" | "closed" | "loading" | "error";
  lastEventAt: number | null;
  lastError: string | null;
}

export interface TriangularOpportunitiesStore extends Readable<TriangularState<TriangularOpportunityOut>> {
  refresh: () => Promise<void>;
  start: (wsUrl: string) => void;
  stop: () => void;
}

/**
 * Insert-or-update a WS message into a sorted (newest first) list of
 * opportunities, capped at ``maxItems``. Used both by the initial
 * HTTP refresh and by the WS data handler so the two paths produce the
 * same in-memory shape.
 */
function upsertAndCap(
  current: TriangularOpportunityOut[],
  incoming: TriangularOpportunityOut,
  maxItems: number,
): TriangularOpportunityOut[] {
  const idx = current.findIndex((o) => o.id === incoming.id);
  let next: TriangularOpportunityOut[];
  if (idx === -1) {
    next = [incoming, ...current];
  } else {
    next = current.slice();
    next[idx] = incoming;
  }
  // Sort newest first by detected_at (stable across runs).
  next.sort((a, b) => (b.detected_at > a.detected_at ? 1 : b.detected_at < a.detected_at ? -1 : 0));
  return next.slice(0, maxItems);
}

export function createTriangularOpportunitiesStore(
  maxItems = 50,
): TriangularOpportunitiesStore {
  const items = writable<TriangularOpportunityOut[]>([]);
  const connection = writable<TriangularState<TriangularOpportunityOut>["connection"]>("idle");
  const lastEventAt = writable<number | null>(null);
  const lastError = writable<string | null>(null);
  let ws: WsClient | null = null;

  async function refresh(): Promise<void> {
    connection.set("loading");
    try {
      const data = await api.listTriangularOpportunities(maxItems);
      const sorted = data
        .slice()
        .sort((a, b) => (b.detected_at > a.detected_at ? 1 : b.detected_at < a.detected_at ? -1 : 0))
        .slice(0, maxItems);
      items.set(sorted);
      lastEventAt.set(Date.now());
      connection.set("idle");
      lastError.set(null);
    } catch (err) {
      lastError.set(err instanceof Error ? err.message : String(err));
      connection.set("error");
    }
  }

  function start(wsUrl: string): void {
    if (ws) return; // idempotent
    connection.set("connecting");
    ws = new WsClient({ url: wsUrl });
    ws.on("open", () => connection.set("open"));
    ws.on("close", () => {
      // "closed" only if WE called stop(); WsClient auto-reconnects on
      // close. The reconnecting state shows up via the "retry" event.
      connection.set("connecting");
    });
    ws.on("retry", () => connection.set("connecting"));
    ws.on("error", (e: unknown) => {
      lastError.set(e instanceof Error ? e.message : String(e));
      connection.set("error");
    });
    ws.on("data", (payload: unknown) => {
      // Hello / ack frames: ignore (they have no `id`).
      const obj = payload as { id?: unknown };
      if (obj === null || typeof obj !== "object" || !obj.id || typeof obj.id !== "string") {
        return;
      }
      const opp = payload as TriangularOpportunityOut;
      items.update((current) => upsertAndCap(current, opp, maxItems));
      lastEventAt.set(Date.now());
      if (connection as unknown === ("error" as typeof connection extends never ? never : string)) {
        connection.set("open");
      }
    });
    ws.connect();
  }

  function stop(): void {
    if (ws) {
      ws.disconnect();
      ws = null;
    }
    connection.set("closed");
  }

  return {
    subscribe: derived(
      [items, connection, lastEventAt, lastError],
      ([$i, $c, $l, $e]) => ({ items: $i, connection: $c, lastEventAt: $l, lastError: $e }),
    ).subscribe,
    refresh,
    start,
    stop,
  };
}

export interface TriangularCyclesStore extends Readable<TriangularState<TriangularCycleOut>> {
  refresh: () => Promise<void>;
}

export function createTriangularCyclesStore(maxItems = 100): TriangularCyclesStore {
  const items = writable<TriangularCycleOut[]>([]);
  const connection = writable<TriangularState<TriangularCycleOut>["connection"]>("idle");
  const lastEventAt = writable<number | null>(null);
  const lastError = writable<string | null>(null);

  async function refresh(): Promise<void> {
    connection.set("loading");
    try {
      const data = await api.listTriangularCycles(maxItems);
      items.set(data);
      lastEventAt.set(Date.now());
      connection.set("idle");
      lastError.set(null);
    } catch (err) {
      lastError.set(err instanceof Error ? err.message : String(err));
      connection.set("error");
    }
  }

  return {
    subscribe: derived(
      [items, connection, lastEventAt, lastError],
      ([$i, $c, $l, $e]) => ({ items: $i, connection: $c, lastEventAt: $l, lastError: $e }),
    ).subscribe,
    refresh,
  };
}
