/**
 * Tests for the triangular Execute flow (Fase 9.5).
 *
 * The Dashboard has a "Triangular" tab with a table of detected cycles.
 * Clicking a row opens an Execute modal. The modal previews edge + legs,
 * allows editing the size, and POSTs to /api/triangular-execute.
 *
 * The current backend endpoint is defined in app/api/triangular.py
 * and accepts a single POST body. We test the API surface (the new
 * executeTriangular function on api.ts) and the store-side wiring.
 */
import { describe, it, expect, beforeEach, vi, afterEach } from "vitest";
import { api, ApiError } from "./api";

let originalFetch: typeof fetch;

beforeEach(() => {
  originalFetch = globalThis.fetch;
});
afterEach(() => {
  globalThis.fetch = originalFetch;
  vi.restoreAllMocks();
});

describe("triangular execute api", () => {
  it("executeTriangular POSTs to /triangular-execute with the cycle id + size", async () => {
    const fake = vi.fn().mockResolvedValue(
      new Response(JSON.stringify({ success: true, cycle_tag: "aabbcc" }), {
        status: 200,
        headers: { "content-type": "application/json" },
      }),
    );
    globalThis.fetch = fake as unknown as typeof fetch;

    const out = await api.executeTriangular({
      opportunity_id: "opp-123",
      notional_usdt: 25.0,
      confirmation: "EXECUTE",
    });

    const [url, init] = fake.mock.calls[0] as [string, RequestInit];
    expect(url).toBe("/api/triangular-execute");
    expect(init.method).toBe("POST");
    const body = JSON.parse(init.body as string);
    expect(body.opportunity_id).toBe("opp-123");
    expect(body.notional_usdt).toBe(25.0);
    expect(body.confirmation).toBe("EXECUTE");
    expect(out.success).toBe(true);
    expect(out.cycle_tag).toBe("aabbcc");
  });

  it("executeTriangular surfaces 4xx as ApiError", async () => {
    globalThis.fetch = vi.fn().mockResolvedValue(
      new Response("risk rejected: drawdown exceeded", {
        status: 403,
        statusText: "Forbidden",
      }),
    ) as unknown as typeof fetch;

    const err = await api
      .executeTriangular({
        opportunity_id: "opp-x",
        notional_usdt: 10,
        confirmation: "EXECUTE",
      })
      .catch((e: unknown) => e);

    expect(err).toBeInstanceOf(ApiError);
    expect((err as ApiError).status).toBe(403);
    expect((err as ApiError).body).toContain("drawdown");
  });

  it("executeTriangular surfaces 5xx as ApiError (DRY_RUN gate closed)", async () => {
    globalThis.fetch = vi.fn().mockResolvedValue(
      new Response("", { status: 503, statusText: "Service Unavailable" }),
    ) as unknown as typeof fetch;

    const err = await api
      .executeTriangular({
        opportunity_id: "opp-y",
        notional_usdt: 10,
        confirmation: "EXECUTE",
      })
      .catch((e: unknown) => e);

    expect(err).toBeInstanceOf(ApiError);
    expect((err as ApiError).status).toBe(503);
  });
});
