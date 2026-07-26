import { describe, it, expect, beforeEach, afterEach, vi } from "vitest";
import { api, ApiError } from "./api";

let originalFetch: typeof fetch;

function mockJsonResponse(body: unknown, init: ResponseInit = { status: 200 }) {
  return new Response(JSON.stringify(body), { headers: { "content-type": "application/json" }, ...init });
}

describe("api", () => {
  beforeEach(() => { originalFetch = globalThis.fetch; });
  afterEach(() => { globalThis.fetch = originalFetch; });

  it("listOpportunities hits /opportunities with limit and status query", async () => {
    const fake = vi.fn().mockResolvedValue(mockJsonResponse([]));
    globalThis.fetch = fake as unknown as typeof fetch;
    await api.listOpportunities(25, "new");
    const [url, init] = fake.mock.calls[0] as [string, RequestInit];
    expect(url).toBe("/api/opportunities?limit=25&status=new");
    expect((init.method ?? "GET")).toBe("GET");
  });

  it("listOpenPositions hits /positions", async () => {
    const fake = vi.fn().mockResolvedValue(mockJsonResponse([]));
    globalThis.fetch = fake as unknown as typeof fetch;
    await api.listOpenPositions();
    const [url] = fake.mock.calls[0] as [string, RequestInit];
    expect(url).toBe("/api/positions");
  });

  it("listTrades hits /positions/history with limit", async () => {
    const fake = vi.fn().mockResolvedValue(mockJsonResponse([]));
    globalThis.fetch = fake as unknown as typeof fetch;
    await api.listTrades(10);
    const [url] = fake.mock.calls[0] as [string, RequestInit];
    expect(url).toBe("/api/positions/history?limit=10");
  });

  it("previewOrder POSTs JSON to /orders/preview", async () => {
    const fake = vi.fn().mockResolvedValue(mockJsonResponse({ approved: true, reason: "ok" }));
    globalThis.fetch = fake as unknown as typeof fetch;
    await api.previewOrder({ asset: "BTC", long_venue: "a", short_venue: "b", notional_usd: 600 });
    const [url, init] = fake.mock.calls[0] as [string, RequestInit];
    expect(url).toBe("/api/orders/preview");
    expect(init.method).toBe("POST");
    expect(JSON.parse(init.body as string)).toEqual({ asset: "BTC", long_venue: "a", short_venue: "b", notional_usd: 600 });
    expect((init.headers as Record<string, string>)["Content-Type"]).toBe("application/json");
  });

  it("executeOrder POSTs JSON to /orders/execute", async () => {
    const fake = vi.fn().mockResolvedValue(mockJsonResponse({ success: true }));
    globalThis.fetch = fake as unknown as typeof fetch;
    await api.executeOrder({ asset: "BTC", long_venue: "a", short_venue: "b", notional_usd: 100, confirmation: "CONFIRM" });
    const [url, init] = fake.mock.calls[0] as [string, RequestInit];
    expect(url).toBe("/api/orders/execute");
    expect(JSON.parse(init.body as string).confirmation).toBe("CONFIRM");
  });

  it("throws ApiError on non-2xx with status + body", async () => {
    // Body is whatever the server returned as text. For JSON it comes back
    // with the outer quotes (Response.text() does not decode JSON).
    globalThis.fetch = vi.fn().mockResolvedValue(mockJsonResponse("bad", { status: 400, statusText: "Bad Request" })) as unknown as typeof fetch;
    const err = await api.listOpportunities().catch((e: unknown) => e);
    expect(err).toBeInstanceOf(ApiError);
    expect((err as ApiError).status).toBe(400);
    expect((err as ApiError).statusText).toBe("Bad Request");
    expect((err as ApiError).body).toContain("bad");
  });
});


describe("triangular api", () => {
  beforeEach(() => { originalFetch = globalThis.fetch; });
  afterEach(() => { globalThis.fetch = originalFetch; });

  it("listTriangularOpportunities hits /triangular-opportunities with limit and status query", async () => {
    const fake = vi.fn().mockResolvedValue(mockJsonResponse([]));
    globalThis.fetch = fake as unknown as typeof fetch;
    await api.listTriangularOpportunities(50, "new");
    const [url, init] = fake.mock.calls[0] as [string, RequestInit];
    expect(url).toBe("/api/triangular-opportunities?limit=50&status=new");
    expect((init.method ?? "GET")).toBe("GET");
  });

  it("listTriangularOpportunities omits status when not provided", async () => {
    const fake = vi.fn().mockResolvedValue(mockJsonResponse([]));
    globalThis.fetch = fake as unknown as typeof fetch;
    await api.listTriangularOpportunities(20);
    const [url] = fake.mock.calls[0] as [string, RequestInit];
    expect(url).toBe("/api/triangular-opportunities?limit=20");
  });

  it("listTriangularCycles hits /triangular-cycles with limit", async () => {
    const fake = vi.fn().mockResolvedValue(mockJsonResponse([]));
    globalThis.fetch = fake as unknown as typeof fetch;
    await api.listTriangularCycles(15);
    const [url] = fake.mock.calls[0] as [string, RequestInit];
    expect(url).toBe("/api/triangular-cycles?limit=15");
  });
});


describe("getMarkPrices", () => {
  it("calls /mark-prices with the three query params and returns the parsed body", async () => {
    const fake = {
      symbol: "BTC/USDT:USDT",
      long:  { venue: "binanceusdm", ccxt_id: "binanceusdm", symbol: "BTC/USDT:USDT", last: 64096.5, bid: 64096.0, ask: 64096.1, mark: null,       reference_price: 64096.5, ts: 0 },
      short: { venue: "bybit",       ccxt_id: "bybit",        symbol: "BTC/USDT:USDT", last: 64097.0, bid: 64096.8, ask: 64097.1, mark: 64123.7,  reference_price: 64123.7, ts: 0 },
    };
    const ok = new Response(JSON.stringify(fake), { status: 200 });
    const spy = vi.fn(() => Promise.resolve(ok));
    originalFetch = globalThis.fetch;
    globalThis.fetch = spy as unknown as typeof fetch;
    try {
      const r = await api.getMarkPrices({ long_venue: "binanceusdm", short_venue: "bybit", symbol: "BTC/USDT:USDT" });
      expect(r.long?.reference_price).toBe(64096.5);
      expect(r.short?.mark).toBe(64123.7);
      expect(r.symbol).toBe("BTC/USDT:USDT");
      expect(spy).toHaveBeenCalledTimes(1);
      const [url] = spy.mock.calls[0];
      expect(url).toContain("long_venue=binanceusdm");
      expect(url).toContain("short_venue=bybit");
      expect(url).toContain("symbol=BTC%2FUSDT%3AUSDT"); // URL-encoded "/:"
    } finally {
      globalThis.fetch = originalFetch;
    }
  });
});
