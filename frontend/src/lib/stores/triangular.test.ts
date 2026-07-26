import { describe, it, expect, vi, afterEach } from "vitest";
import { get } from "svelte/store";
import { createTriangularOpportunitiesStore, createTriangularCyclesStore } from "./triangular";
import { api } from "../api";
import type { TriangularOpportunityOut, TriangularCycleOut } from "../types";

function makeOpp(overrides: Partial<TriangularOpportunityOut> = {}): TriangularOpportunityOut {
  return {
    id: overrides.id ?? "opp-1",
    venue: overrides.venue ?? "binance",
    legs: overrides.legs ?? ["USDT/BTC", "BTC/ETH", "ETH/USDT"],
    edge_bps: overrides.edge_bps ?? 612.5,
    gross_edge_bps: overrides.gross_edge_bps ?? 627.5,
    suggested_size_usdt: overrides.suggested_size_usdt ?? 100,
    status: overrides.status ?? "new",
    detected_at: overrides.detected_at ?? new Date().toISOString(),
  };
}

function makeCycle(overrides: Partial<TriangularCycleOut> = {}): TriangularCycleOut {
  return {
    tag: overrides.tag ?? "aabbcc",
    venue: overrides.venue ?? "binance",
    legs: overrides.legs ?? [],
    total_qty: overrides.total_qty ?? 0.01,
    filled_at: overrides.filled_at ?? new Date().toISOString(),
  };
}

afterEach(() => { vi.restoreAllMocks(); });

/**
 * Fake WebSocket stand-in. Mirrors the pattern in
 * ``opportunities.test.ts`` so we can drive the WS client from tests.
 */
class FakeSocket {
  static OPEN = 1;
  static CLOSED = 3;
  readyState = 0; // CONNECTING
  url: string;
  onopen: ((ev: Event) => void) | null = null;
  onmessage: ((ev: MessageEvent) => void) | null = null;
  onerror: ((ev: Event) => void) | null = null;
  onclose: ((ev: Event) => void) | null = null;
  sent: string[] = [];
  closed = false;
  constructor(url: string) { this.url = url; }
  send(data: string): void { this.sent.push(data); }
  close(): void {
    this.closed = true;
    this.readyState = FakeSocket.CLOSED;
    this.onclose?.(new Event("close"));
  }
  simulateOpen(): void {
    this.readyState = FakeSocket.OPEN;
    this.onopen?.(new Event("open"));
  }
  simulateMessage(data: string): void {
    this.onmessage?.(new MessageEvent("message", { data }));
  }
  simulateError(): void {
    this.onerror?.(new Event("error"));
    this.readyState = FakeSocket.CLOSED;
    this.onclose?.(new Event("close"));
  }
  simulateClose(): void {
    this.readyState = FakeSocket.CLOSED;
    this.onclose?.(new Event("close"));
  }
}

let sockets: FakeSocket[] = [];
let originalWebSocket: typeof WebSocket;

beforeEach(() => {
  sockets = [];
  originalWebSocket = globalThis.WebSocket;
  (globalThis as { WebSocket: typeof WebSocket }).WebSocket = class {
    constructor(url: string) {
      const s = new FakeSocket(url);
      sockets.push(s);
      return s as unknown as WebSocket;
    }
    static readonly OPEN = 1;
    static readonly CLOSED = 3;
  } as unknown as typeof WebSocket;
});

afterEach(() => {
  (globalThis as { WebSocket: typeof WebSocket }).WebSocket = originalWebSocket;
  sockets = [];
});

describe("triangular opportunities store", () => {
  it("refresh() loads, sorts newest first, and updates lastEventAt", async () => {
    vi.spyOn(api, "listTriangularOpportunities").mockResolvedValue([
      makeOpp({ id: "old", detected_at: "2026-01-01T00:00:00Z" }),
      makeOpp({ id: "new", detected_at: "2026-01-02T00:00:00Z" }),
    ]);
    const store = createTriangularOpportunitiesStore(50);
    await store.refresh();
    const state = get(store);
    expect(state.items).toHaveLength(2);
    expect(state.items[0].id).toBe("new");
    expect(state.items[1].id).toBe("old");
    expect(state.lastEventAt).not.toBeNull();
    expect(state.connection).toBe("idle");
    expect(state.lastError).toBeNull();
  });

  it("caps items at maxItems (drops oldest)", async () => {
    vi.spyOn(api, "listTriangularOpportunities").mockResolvedValue(
      Array.from({ length: 5 }, (_, i) => makeOpp({
        id: `id-${i}`,
        detected_at: `2026-01-0${i + 1}T00:00:00Z`,
      })),
    );
    const store = createTriangularOpportunitiesStore(3);
    await store.refresh();
    expect(get(store).items.map((o) => o.id)).toEqual([
      "id-4", "id-3", "id-2", // id-0 and id-1 dropped
    ]);
  });

  it("flips to 'error' and stores lastError when the API rejects", async () => {
    vi.spyOn(api, "listTriangularOpportunities").mockRejectedValue(new Error("network down"));
    const store = createTriangularOpportunitiesStore(50);
    await store.refresh();
    const state = get(store);
    expect(state.connection).toBe("error");
    expect(state.lastError).toContain("network down");
    expect(state.items).toEqual([]);
  });

  it("default state is idle with empty items", () => {
    const store = createTriangularOpportunitiesStore(50);
    const state = get(store);
    expect(state.items).toEqual([]);
    expect(state.connection).toBe("idle");
    expect(state.lastEventAt).toBeNull();
    expect(state.lastError).toBeNull();
  });

  it("start() flips to 'connecting' and a successful WS open flips to 'open'", () => {
    const store = createTriangularOpportunitiesStore(50);
    void store.start("ws://test");
    expect(get(store).connection).toBe("connecting");
    sockets[0]!.simulateOpen();
    expect(get(store).connection).toBe("open");
    store.stop();
  });

  it("a WS message inserts a new opportunity at the top of the list", () => {
    const store = createTriangularOpportunitiesStore(50);
    void store.start("ws://test");
    sockets[0]!.simulateOpen();
    sockets[0]!.simulateMessage(JSON.stringify(
      makeOpp({ id: "x", detected_at: "2026-07-19T00:00:00Z", edge_bps: 700 }),
    ));
    const items = get(store).items;
    expect(items[0]!.id).toBe("x");
    expect(items[0]!.edge_bps).toBe(700);
    expect(get(store).lastEventAt).not.toBeNull();
  });

  it("a WS message with existing id updates in place (no duplicates)", () => {
    vi.spyOn(api, "listTriangularOpportunities").mockResolvedValue([
      makeOpp({ id: "a", detected_at: "2026-01-01T00:00:00Z", edge_bps: 500 }),
    ]);
    const store = createTriangularOpportunitiesStore(50);
    void store.refresh();
    void store.start("ws://test");
    sockets[0]!.simulateOpen();
    sockets[0]!.simulateMessage(JSON.stringify(
      makeOpp({ id: "a", detected_at: "2026-01-01T00:00:00Z", edge_bps: 999 }),
    ));
    const items = get(store).items;
    expect(items).toHaveLength(1);
    expect(items[0]!.edge_bps).toBe(999);
  });

  it("ignores WS messages without an id (server hello / ack)", () => {
    const store = createTriangularOpportunitiesStore(50);
    void store.start("ws://test");
    sockets[0]!.simulateOpen();
    sockets[0]!.simulateMessage(JSON.stringify({ type: "hello", channel: "tri_opportunities:new" }));
    expect(get(store).items).toEqual([]);
  });

  it("caps items at maxItems (FIFO eviction on WS push)", () => {
    const store = createTriangularOpportunitiesStore(3);
    void store.start("ws://test");
    sockets[0]!.simulateOpen();
    for (let i = 0; i < 5; i++) {
      sockets[0]!.simulateMessage(JSON.stringify(
        makeOpp({ id: `id-${i}`, detected_at: `2026-07-19T00:0${i}:00Z` }),
      ));
    }
    const ids = get(store).items.map((o) => o.id);
    expect(ids).toEqual(["id-4", "id-3", "id-2"]); // oldest two dropped
  });

  it("stop() flips to 'closed' and the underlying socket is closed", () => {
    const store = createTriangularOpportunitiesStore(50);
    void store.start("ws://test");
    sockets[0]!.simulateOpen();
    store.stop();
    expect(get(store).connection).toBe("closed");
    expect(sockets[0]!.closed).toBe(true);
  });

  it("start() is idempotent (a second call is a no-op)", () => {
    const store = createTriangularOpportunitiesStore(50);
    void store.start("ws://test");
    void store.start("ws://test");
    expect(sockets).toHaveLength(1);
  });
});

describe("triangular cycles store", () => {
  it("refresh() loads cycles and updates lastEventAt", async () => {
    vi.spyOn(api, "listTriangularCycles").mockResolvedValue([
      makeCycle({ tag: "aaaaaa" }),
      makeCycle({ tag: "bbbbbb" }),
    ]);
    const store = createTriangularCyclesStore(10);
    await store.refresh();
    const state = get(store);
    expect(state.items).toHaveLength(2);
    expect(state.items.map((c) => c.tag)).toEqual(["aaaaaa", "bbbbbb"]);
    expect(state.connection).toBe("idle");
  });

  it("flips to 'error' on API rejection", async () => {
    vi.spyOn(api, "listTriangularCycles").mockRejectedValue(new Error("temporal"));
    const store = createTriangularCyclesStore(10);
    await store.refresh();
    const state = get(store);
    expect(state.connection).toBe("error");
    expect(state.lastError).toContain("temporal");
  });

  it("default state is idle with empty items", () => {
    const store = createTriangularCyclesStore();
    const state = get(store);
    expect(state.items).toEqual([]);
    expect(state.connection).toBe("idle");
  });
});
