/**
 * Tests for the Settings CRUD wrappers (Fase 8.7).
 *
 * The Settings API surfaces 7 endpoints:
 *   listSettings, getSetting, upsertSetting, deleteSetting,
 *   reloadSetting, reloadAllSettings, getSettingHistory.
 *
 * We mock globalThis.fetch so the tests stay offline; they only
 * assert the URL/method/body and how the response is parsed.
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

describe("settings api", () => {
  it("listSettings GETs /settings (no category)", async () => {
    const fake = vi.fn().mockResolvedValue(
      new Response(JSON.stringify([]), {
        status: 200,
        headers: { "content-type": "application/json" },
      }),
    );
    globalThis.fetch = fake as unknown as typeof fetch;

    await api.listSettings();

    const [url] = fake.mock.calls[0] as [string, RequestInit];
    expect(url).toBe("/api/settings");
  });

  it("listSettings passes ?category=triangular", async () => {
    const fake = vi.fn().mockResolvedValue(
      new Response(JSON.stringify([]), {
        status: 200,
        headers: { "content-type": "application/json" },
      }),
    );
    globalThis.fetch = fake as unknown as typeof fetch;

    await api.listSettings("triangular");

    const [url] = fake.mock.calls[0] as [string, RequestInit];
    expect(url).toBe("/api/settings?category=triangular");
  });

  it("getSetting GETs /settings/{key} (encoded)", async () => {
    const fake = vi.fn().mockResolvedValue(
      new Response(
        JSON.stringify({
          key: "TRIANGULAR_FEE_BPS",
          value: 12,
          value_type: "int",
          category: "triangular",
          is_sensitive: false,
          version: 1,
        }),
        { status: 200, headers: { "content-type": "application/json" } },
      ),
    );
    globalThis.fetch = fake as unknown as typeof fetch;

    const row = await api.getSetting("TRIANGULAR_FEE_BPS");

    const [url] = fake.mock.calls[0] as [string, RequestInit];
    expect(url).toBe("/api/settings/TRIANGULAR_FEE_BPS");
    expect(row.value).toBe(12);
    expect(row.version).toBe(1);
  });

  it("upsertSetting PUTs JSON body to /settings/{key}", async () => {
    const fake = vi.fn().mockResolvedValue(
      new Response(
        JSON.stringify({
          key: "TRIANGULAR_FEE_BPS",
          value: 20,
          value_type: "int",
          category: "triangular",
          version: 2,
        }),
        { status: 200, headers: { "content-type": "application/json" } },
      ),
    );
    globalThis.fetch = fake as unknown as typeof fetch;

    const payload = {
      value: 20,
      value_type: "int" as const,
      category: "triangular" as const,
      actor: "boris",
      reason: "mainnet test smoke",
    };
    const row = await api.upsertSetting("TRIANGULAR_FEE_BPS", payload);

    const [url, init] = fake.mock.calls[0] as [string, RequestInit];
    expect(url).toBe("/api/settings/TRIANGULAR_FEE_BPS");
    expect(init.method).toBe("PUT");
    const body = JSON.parse(init.body as string);
    expect(body.value).toBe(20);
    expect(body.value_type).toBe("int");
    expect(body.actor).toBe("boris");
    expect(body.reason).toBe("mainnet test smoke");
    expect(row.version).toBe(2);
  });

  it("upsertSetting surfaces 400 with ApiError", async () => {
    globalThis.fetch = vi.fn().mockResolvedValue(
      new Response(
        JSON.stringify({ detail: "value_type mismatch: expected int, got str" }),
        { status: 400, headers: { "content-type": "application/json" } },
      ),
    ) as unknown as typeof fetch;

    const err = await api
      .upsertSetting("TRIANGULAR_FEE_BPS", {
        value: "wrong",
        value_type: "int",
        category: "triangular",
      })
      .catch((e: unknown) => e);

    expect(err).toBeInstanceOf(ApiError);
    expect((err as ApiError).status).toBe(400);
    expect((err as ApiError).body).toContain("value_type mismatch");
  });

  it("deleteSetting returns undefined on 204", async () => {
    const fake = vi.fn().mockResolvedValue(
      new Response(null, { status: 204 }),
    );
    globalThis.fetch = fake as unknown as typeof fetch;

    const out = await api.deleteSetting("TRIANGULAR_FEE_BPS");

    const [url, init] = fake.mock.calls[0] as [string, RequestInit];
    expect(url).toBe("/api/settings/TRIANGULAR_FEE_BPS");
    expect(init.method).toBe("DELETE");
    expect(out).toBeUndefined();
  });

  it("deleteSetting surfaces 404 as ApiError", async () => {
    globalThis.fetch = vi.fn().mockResolvedValue(
      new Response(JSON.stringify({ detail: "unknown key: NOT_THERE" }), {
        status: 404,
      }),
    ) as unknown as typeof fetch;

    const err = await api
      .deleteSetting("NOT_THERE")
      .catch((e: unknown) => e);

    expect(err).toBeInstanceOf(ApiError);
    expect((err as ApiError).status).toBe(404);
  });

  it("reloadSetting POSTs to /settings/{key}/reload", async () => {
    const fake = vi.fn().mockResolvedValue(
      new Response(
        JSON.stringify({ key: "TRIANGULAR_FEE_BPS", value: 12, version: 2 }),
        { status: 200, headers: { "content-type": "application/json" } },
      ),
    );
    globalThis.fetch = fake as unknown as typeof fetch;

    await api.reloadSetting("TRIANGULAR_FEE_BPS");

    const [url, init] = fake.mock.calls[0] as [string, RequestInit];
    expect(url).toBe("/api/settings/TRIANGULAR_FEE_BPS/reload");
    expect(init.method).toBe("POST");
  });

  it("reloadAllSettings POSTs to /settings/reload-all and returns void", async () => {
    const fake = vi.fn().mockResolvedValue(
      new Response(null, { status: 204 }),
    );
    globalThis.fetch = fake as unknown as typeof fetch;

    const out = await api.reloadAllSettings();

    const [url, init] = fake.mock.calls[0] as [string, RequestInit];
    expect(url).toBe("/api/settings/reload-all");
    expect(init.method).toBe("POST");
    expect(out).toBeUndefined();
  });

  it("getSettingHistory GETs /settings/{key}/history?limit=N", async () => {
    const fake = vi.fn().mockResolvedValue(
      new Response(JSON.stringify([]), {
        status: 200,
        headers: { "content-type": "application/json" },
      }),
    );
    globalThis.fetch = fake as unknown as typeof fetch;

    await api.getSettingHistory("TRIANGULAR_FEE_BPS", 25);

    const [url] = fake.mock.calls[0] as [string, RequestInit];
    expect(url).toBe("/api/settings/TRIANGULAR_FEE_BPS/history?limit=25");
  });
});
