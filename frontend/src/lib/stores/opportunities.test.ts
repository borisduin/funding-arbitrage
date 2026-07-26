import { describe, it, expect, beforeEach, afterEach, vi } from "vitest";
import { get } from "svelte/store";
import { createOpportunitiesStore } from "./opportunities";
import { api } from "../api";
import { WsClient } from "../ws";
import type { Opportunity } from "../types";

function makeOpp(id: string, asset: string, detected_at: string, extra: Partial<Opportunity> = {}): Opportunity {
  return {
    id, asset, long_venue: "bybit", short_venue: "binanceusdm",
    long_symbol: asset + "/USDT:USDT", short_symbol: asset + "/USDT:USDT",
    long_funding_rate: 0.0001, short_funding_rate: 0.0009,
    spread_pct: 5, net_apr_pct: 4.5, min_volume_usd: 1000000,
    status: "new", detected_at, expires_at: detected_at, ...extra,
  };
}

describe("opportunities store", () => {
  let sockets: FakeSocket[];
  let originalWebSocket: typeof WebSocket;
  beforeEach(() => {
    sockets = [];
    originalWebSocket = globalThis.WebSocket;
    (globalThis as any).WebSocket = class {
      static OPEN = 1; static CLOSED = 3;
      readyState = 0; url: string;
      onopen: any = null; onmessage: any = null; onerror: any = null; onclose: any = null;
      sent: string[] = []; closed = false;
      constructor(url: string) { this.url = url; sockets.push(this as any); }
      send(d: string) { this.sent.push(d); }
      close() { this.closed = true; this.readyState = 3; this.onclose?.(new Event("close")); }
      simulateOpen() { this.readyState = 1; this.onopen?.(new Event("open")); }
      simulateMessage(d: string) { this.onmessage?.(new MessageEvent("message", { data: d })); }
    };
  });
  afterEach(() => { (globalThis as any).WebSocket = originalWebSocket; });
  afterEach(() => { vi.restoreAllMocks(); });
  afterEach(() => { (globalThis as any).WebSocket = originalWebSocket; });

  it("refresh() loads initial list and sets lastEventAt", async () => {
    vi.spyOn(api, "listOpportunities").mockResolvedValue([
      makeOpp("a", "BTC", "2026-01-01T00:00:00Z"),
      makeOpp("b", "ETH", "2026-01-02T00:00:00Z"),
    ]);
    const store = createOpportunitiesStore(50);
    await store.refresh();
    const state = get(store);
    expect(state.items).toHaveLength(2);
    expect(state.items[0].asset).toBe("ETH"); // sorted desc
    expect(state.lastEventAt).not.toBeNull();
  });

  it("WS message inserts a new opportunity at the top", async () => {
    vi.spyOn(api, "listOpportunities").mockResolvedValue([]);
    const store = createOpportunitiesStore(50);
    await store.start("ws://test");
    sockets[0].simulateOpen();
    sockets[0].simulateMessage(JSON.stringify(makeOpp("z", "X", "2026-01-01T00:00:00Z")));
    expect(get(store).items[0].id).toBe("z");
  });

  it("WS message with existing id updates in place (not duplicated)", async () => {
    vi.spyOn(api, "listOpportunities").mockResolvedValue([makeOpp("a", "BTC", "2026-01-01T00:00:00Z", { net_apr_pct: 4 })]);
    const store = createOpportunitiesStore(50);
    await store.start("ws://test");
    sockets[0].simulateOpen();
    sockets[0].simulateMessage(JSON.stringify(makeOpp("a", "BTC", "2026-01-01T00:00:00Z", { net_apr_pct: 99 })));
    const items = get(store).items;
    expect(items).toHaveLength(1);
    expect(items[0].net_apr_pct).toBe(99);
  });

  it("ignores messages with no id (e.g. server 'hello' greeting)", async () => {
    vi.spyOn(api, "listOpportunities").mockResolvedValue([]);
    const store = createOpportunitiesStore(50);
    await store.start("ws://test");
    sockets[0].simulateOpen();
    sockets[0].simulateMessage(JSON.stringify({ type: "hello", msg: "ready" }));
    expect(get(store).items).toHaveLength(0);
  });

  it("caps items at maxItems (FIFO eviction)", async () => {
    vi.spyOn(api, "listOpportunities").mockResolvedValue([]);
    const store = createOpportunitiesStore(3);
    await store.start("ws://test");
    sockets[0].simulateOpen();
    for (const id of ["a", "b", "c", "d", "e"]) {
      sockets[0].simulateMessage(JSON.stringify(makeOpp(id, "X", `2026-01-01T00:0${id}:00Z`)));
    }
    const ids = get(store).items.map((o) => o.id);
    expect(ids).toEqual(["e", "d", "c"]); // oldest two dropped
  });

  it("connection flips to 'open' on WS open and 'closed' after stop()", async () => {
    vi.spyOn(api, "listOpportunities").mockResolvedValue([]);
    const store = createOpportunitiesStore(50);
    await store.start("ws://test");
    expect(get(store).connection).toBe("connecting");
    sockets[0].simulateOpen();
    expect(get(store).connection).toBe("open");
    store.stop();
    expect(get(store).connection).toBe("closed");
  });

  it("start() is idempotent (second call is no-op)", async () => {
    vi.spyOn(api, "listOpportunities").mockResolvedValue([]);
    const store = createOpportunitiesStore(50);
    await store.start("ws://test");
    await store.start("ws://test");
    expect(sockets).toHaveLength(1);
  });
});
