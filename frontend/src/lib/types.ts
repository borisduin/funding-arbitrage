/**
 * Shared TS types for the API contract. Mirrors the Pydantic models in the
 * FastAPI backend. Keep this file in sync with backend/app/api/*.
 */

export interface Opportunity {
  id: string;
  asset: string;
  long_venue: string;
  short_venue: string;
  long_symbol: string;
  short_symbol: string;
  long_funding_rate: number;
  short_funding_rate: number;
  spread_pct: number;
  net_apr_pct: number;
  min_volume_usd: number;
  status: "new" | "executed" | "expired" | "rejected" | string;
  detected_at: string;
  expires_at: string;
}

export interface Position {
  id: string;
  asset: string;
  long_venue: string;
  short_venue: string;
  quantity: number;
  entry_spread_pct: number;
  funding_collected: number;
  unrealized_pnl: number;
  opened_at: string;
  status: "open" | "closed" | "liquidated" | string;
}

export interface Trade {
  id: string;
  asset: string;
  long_venue: string;
  short_venue: string;
  quantity: number;
  realized_pnl: number;
  funding_collected: number;
  closed_at: string;
  hold_duration_hours: number;
  is_paper: boolean;
}

export interface OrderPreview {
  asset: string;
  long_venue: string;
  short_venue: string;
  notional_usd: number;
  entry_price_long?: number;
  entry_price_short?: number;
  atr_15m?: number;
}

export interface OrderExecution extends OrderPreview {
  confirmation: string;
}

export interface OrderPreviewResponse {
  approved: boolean;
  reason: string;
  opportunity_id?: string;
  long_size_asset?: number;
  short_size_asset?: number;
  estimated_entry_long?: number;
  estimated_entry_short?: number;
  stop_loss?: number;
  take_profit?: number;
  expected_net_apr_pct?: number;
}

export interface OrderExecutionResponse {
  success: boolean;
  position_id?: string;
  long_order_id?: string;
  short_order_id?: string;
  error?: string;
}


export interface MarkPriceSnapshot {
  venue: string;
  ccxt_id: string;
  symbol: string;
  last: number | null;
  bid: number | null;
  ask: number | null;
  mark: number | null;
  reference_price: number | null;
  ts: number;
}

export interface MarkPricesResponse {
  symbol: string;
  long: MarkPriceSnapshot | null;
  short: MarkPriceSnapshot | null;
}


// ---- Triangular arbitrage (Fase 8.4+) ------------------------------------
export interface TriangularOpportunityOut {
  id: string;
  venue: string;
  legs: string[];
  edge_bps: number;
  gross_edge_bps: number;
  suggested_size_usdt: number;
  status: string;
  detected_at: string;
}

export interface TriangularCycleLegOut {
  symbol: string;
  side: string;
  quantity: number;
  filled_at: string;
}

export interface TriangularCycleOut {
  tag: string;
  venue: string;
  legs: TriangularCycleLegOut[];
  total_qty: number;
  filled_at: string;
}


// ---- App settings (Fase 8.7 -- configurable settings in DB) -------------
//
// Mirror of the Pydantic schemas in ``app/schemas/settings.py``.
// ``value`` is whatever Python value the row carries -- the dashboard
// treats it as opaque (display raw + format on demand).

export type AppSettingValueType = "int" | "float" | "bool" | "string" | "list" | "json";

export type AppSettingCategory =
  | "system"
  | "triangular"
  | "funding"
  | "risk";

export interface TriangularRunNowOut {
  accepted: boolean;
  run_now_requested_at: string;
  message: string;
}

export interface TriangularScannerStatusOut {
  iteration_count: number;
  last_iteration_at: string | null;
  last_iteration_status: string;
  last_triangles_published: number;
  triangles_published_total: number;
  run_now_requested_at: string | null;
  scan_interval_seconds: number;
}

export interface AppSettingOut {
  key: string;
  value: unknown;
  value_type: AppSettingValueType;
  category: AppSettingCategory;
  description: string | null;
  is_sensitive: boolean;
  version: number;
  updated_by: string | null;
  updated_at: string;
  created_at: string;
}

export interface AppSettingUpdatePayload {
  value: unknown;
  value_type: AppSettingValueType;
  category: AppSettingCategory;
  description?: string | null;
  actor?: string;
  reason?: string | null;
}

export interface AppSettingHistoryOut {
  id: string;
  key: string;
  old_value: unknown;
  new_value: unknown;
  actor: string;
  reason: string | null;
  changed_at: string;
}
