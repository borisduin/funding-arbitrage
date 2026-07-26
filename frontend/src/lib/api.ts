/**
 * Typed fetch wrappers for the arbitrage backend.
 */

import type {
  Opportunity,
  Position,
  Trade,
  OrderPreview,
  OrderExecution,
  OrderPreviewResponse,
  OrderExecutionResponse,
  TriangularOpportunityOut,
  TriangularCycleOut,
  TriangularScannerStatusOut,
  TriangularRunNowOut,
  MarkPricesResponse,
  AppSettingCategory,
  AppSettingOut,
  AppSettingUpdatePayload,
  AppSettingHistoryOut,
} from "./types";

const BASE = "/api";

async function request<T>(path: string, init: RequestInit = {}): Promise<T> {
  const res = await fetch(`${BASE}${path}`, {
    headers: { "Content-Type": "application/json", ...(init.headers ?? {}) },
    ...init,
  });
  if (!res.ok) {
    const text = await res.text().catch(() => "");
    throw new ApiError(res.status, res.statusText, text);
  }
  return res.json() as Promise<T>;
}

export class ApiError extends Error {
  constructor(public readonly status: number, public readonly statusText: string, public readonly body: string) {
    super(`API ${status} ${statusText}: ${body || "<empty body>"}`);
    this.name = "ApiError";
  }
}

export const api = {
  listOpportunities(limit = 50, status?: string): Promise<Opportunity[]> {
    const q = new URLSearchParams({ limit: String(limit), ...(status ? { status } : {}) });
    return request<Opportunity[]>(`/opportunities?${q}`);
  },
  listOpenPositions(): Promise<Position[]> {
    return request<Position[]>("/positions");
  },
  listTrades(limit = 100): Promise<Trade[]> {
    return request<Trade[]>(`/positions/history?limit=${limit}`);
  },
  previewOrder(req: OrderPreview): Promise<OrderPreviewResponse> {
    return request<OrderPreviewResponse>("/orders/preview", { method: "POST", body: JSON.stringify(req) });
  },
  executeOrder(req: OrderExecution): Promise<OrderExecutionResponse> {
    return request<OrderExecutionResponse>("/orders/execute", { method: "POST", body: JSON.stringify(req) });
  },

  // ---- Triangular (Fase 8.4 / Fase 8.6) ---------------------------------
  /** Detected cycles from `GET /triangular-opportunities`. */
  listTriangularOpportunities(
    limit = 50,
    status?: string,
  ): Promise<TriangularOpportunityOut[]> {
    const q = new URLSearchParams({ limit: String(limit), ...(status ? { status } : {}) });
    return request<TriangularOpportunityOut[]>(`/triangular-opportunities?${q}`);
  },
  /** Grouped cycles from `GET /triangular-cycles`. */
  listTriangularCycles(limit = 100): Promise<TriangularCycleOut[]> {
    return request<TriangularCycleOut[]>(`/triangular-cycles?limit=${limit}`);
  },

  /**
   * POST /triangular-execute - manually trigger one cycle.
   * Returns the cycle tag on success so the dashboard can pin the
   * cycle in the WS feed.
   */
  executeTriangular(req: {
    opportunity_id: string;
    notional_usdt: number;
    confirmation: string;
  }): Promise<{
    success: boolean;
    cycle_tag?: string;
    error?: string;
  }> {
    return request<{
      success: boolean;
      cycle_tag?: string;
      error?: string;
    }>("/triangular-execute", {
      method: "POST",
      body: JSON.stringify(req),
    });
  },

  // ---- Scanner status + manual Run-Now (Fase 8.7) ----
  /**
   * GET /triangular/scanner-status -- snapshot of the daemon's run
   * state (iteration count, last_iteration_at, scan_interval_seconds).
   * Dashboard polls this every second to render the countdown badge.
   */
  getTriangularScannerStatus(): Promise<TriangularScannerStatusOut> {
    return request<TriangularScannerStatusOut>("/triangular/scanner-status");
  },
  /**
   * POST /triangular/run-now -- poke the daemon to run an extra
   * scan iteration. Returns the timestamp we wrote; polling
   * getTriangularScannerStatus lets the operator watch the
   * iteration_count increment.
   */
  runTriangularScannerNow(): Promise<TriangularRunNowOut> {
    return request<TriangularRunNowOut>("/triangular/run-now", {
      method: "POST",
    });
  },

  /**
   * Fetch public mark/last prices for both legs of an opportunity.
   * Returns nulls if a venue is unreachable — the UI must let the user
   * type the entry price manually in that case.
   */
  async getMarkPrices(input: {
    long_venue: string;
    short_venue: string;
    symbol: string;
  }): Promise<MarkPricesResponse> {
    const qs = new URLSearchParams({
      long_venue: input.long_venue,
      short_venue: input.short_venue,
      symbol: input.symbol,
    });
    return request<MarkPricesResponse>(`/mark-prices?${qs.toString()}`, { method: "GET" });
  },

  // ---- Settings CRUD (Fase 8.7 -- configurable settings in DB) --------
  /** List all setting rows; filter by category on the backend. */
  listSettings(category?: AppSettingCategory): Promise<AppSettingOut[]> {
    const q = new URLSearchParams(
      category ? { category } : {},
    );
    const path = q.toString() ? `/settings?${q}` : "/settings";
    return request<AppSettingOut[]>(path);
  },
  /** Fetch one row by key. */
  getSetting(key: string): Promise<AppSettingOut> {
    return request<AppSettingOut>(`/settings/${encodeURIComponent(key)}`);
  },
  /** Upsert (create or update) one row. Returns the persisted row. */
  upsertSetting(key: string, payload: AppSettingUpdatePayload): Promise<AppSettingOut> {
    return request<AppSettingOut>(`/settings/${encodeURIComponent(key)}`, {
      method: "PUT",
      body: JSON.stringify(payload),
    });
  },
  /** Drop a row from the DB. Returns undefined on 204. */
  async deleteSetting(key: string): Promise<void> {
    const res = await fetch(`${BASE}/settings/${encodeURIComponent(key)}`, {
      method: "DELETE",
      headers: { "Content-Type": "application/json" },
    });
    if (res.status === 204) return;
    const text = await res.text().catch(() => "");
    throw new ApiError(res.status, res.statusText, text);
  },
  /** Force cache re-read of one key. */
  reloadSetting(key: string): Promise<AppSettingOut> {
    return request<AppSettingOut>(
      `/settings/${encodeURIComponent(key)}/reload`,
      { method: "POST" },
    );
  },
  /** Drop every cached setting; cheap bulk invalidation. */
  async reloadAllSettings(): Promise<void> {
    const res = await fetch(`${BASE}/settings/reload-all`, { method: "POST" });
    if (res.status === 204) return;
    const text = await res.text().catch(() => "");
    throw new ApiError(res.status, res.statusText, text);
  },
  /** Audit trail for one key, newest first. */
  getSettingHistory(key: string, limit = 50): Promise<AppSettingHistoryOut[]> {
    return request<AppSettingHistoryOut[]>(
      `/settings/${encodeURIComponent(key)}/history?limit=${limit}`,
    );
  },
};
