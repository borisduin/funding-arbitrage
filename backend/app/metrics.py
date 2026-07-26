"""Prometheus metrics for funding-arbitrage (Fase 6.2).

Defines the eight core metrics wired into the application. The actual
exposition is handled by the prometheus_client library (default
content-type `text/plain; version=0.0.4; charset=utf-8`).

Design choices:
- Counters and gauges only - no histograms for v1 (the histogram in the
  metrics module is a stub that records latency in seconds via
  prometheus_client.Histogram; exposed but unused for now, future
  requests can opt into it).
- Label cardinality is bounded: every label set has <= ~10 distinct
  values, so the /metrics output stays small and the Prometheus server
  never explodes in cardinality.
- The module is import-safe: no module-level I/O. The router in
  app/api/metrics.py calls `prometheus_client.generate_latest()` at
  scrape time, not at import time.

To use a metric from elsewhere in the codebase:

    from app.metrics import OPPORTUNITIES_SCANNED_TOTAL

    OPPORTUNITIES_SCANNED_TOTAL.labels(venue="binanceusdm").inc()
"""
from __future__ import annotations

from prometheus_client import Counter, Gauge, Histogram

# Scanner --------------------------------------------------------------

# How many funding snapshots fetched, per venue (exchanges adapter).
OPPORTUNITIES_SCANNED_TOTAL = Counter(
    "opportunities_scanned_total",
    "Funding scans issued to a venue, labeled by venue.",
    labelnames=["venue"],
)

# How many cross-venue opportunities published to Redis + persisted.
OPPORTUNITIES_PUBLISHED_TOTAL = Counter(
    "opportunities_published_total",
    "Opportunities published to Redis + persisted to DB, labeled by asset.",
    labelnames=["asset"],
)

# Triangular arbitrage (Fase 8.2). All triangles detected, per venue scan,
# regardless of risk verdict. Lets us plot detection rate vs published rate.
TRIANGLES_DETECTED_TOTAL = Counter(
    "triangles_detected_total",
    "Triangles detected by detect_triangles(), labeled by venue.",
    labelnames=["venue"],
)

# Triangles that PASSED the risk gate and were published to Redis.
TRIANGLES_PUBLISHED_TOTAL = Counter(
    "triangles_published_total",
    "Triangles published to Redis + WS, labeled by venue.",
    labelnames=["venue"],
)

# Triangles REJECTED by the risk gate, labeled by venue + reason bucket.
TRIANGLES_REJECTED_TOTAL = Counter(
    "triangles_rejected_total",
    "Triangles rejected by the risk gate, labeled by venue and reason.",
    labelnames=["venue", "reason"],
)


# Positions + Orders ---------------------------------------------------

# Number of currently OPEN positions, labeled by long venue.
POSITIONS_OPEN = Gauge(
    "positions_open",
    "Open positions, labeled by long venue.",
    labelnames=["long_venue"],
)

# Orders placed (real or paper), labeled by venue and side.
ORDERS_PLACED_TOTAL = Counter(
    "orders_placed_total",
    "Orders placed, labeled by venue and side.",
    labelnames=["venue", "side"],
)


# HTTP ----------------------------------------------------------------

# HTTP requests, labeled by path template + method + status class.
# path is the FastAPI route pattern, NOT the raw URL (to keep cardinality low).
HTTP_REQUESTS_TOTAL = Counter(
    "http_requests_total",
    "HTTP requests handled, labeled by route path template, method, and status.",
    labelnames=["path", "method", "status"],
)

# HTTP latency. Buckets cover 5ms -> 10s which is enough for the
# current internal-only API.
HTTP_REQUEST_DURATION_SECONDS = Histogram(
    "http_request_duration_seconds",
    "HTTP request latency in seconds.",
    labelnames=["path", "method"],
    buckets=(0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1.0, 2.5, 5.0, 10.0),
)


# Risk + Execution ----------------------------------------------------

# Risk gate evaluations, labeled by approved+reason.
RISK_EVALUATIONS_TOTAL = Counter(
    "risk_evaluations_total",
    "Risk gate evaluations, labeled by outcome (approved bool + reason).",
    labelnames=["approved", "reason"],
)


# WebSocket -----------------------------------------------------------

# Live count of /ws/opportunities clients.
WS_CLIENTS_CONNECTED = Gauge(
    "ws_clients_connected",
    "Number of active WebSocket clients on /ws/opportunities.",
)

# Triangular WS (Fase 8.7). Cardinality stays bounded: the dashboard
# holds at most ~5 clients (tabs + a few tests).
WS_TRI_CLIENTS_CONNECTED = Gauge(
    "ws_tri_clients_connected",
    "Number of active WebSocket clients on /ws/triangular-opportunities.",
)


# Signal filter chain (Fase 8.6.A) ------------------------------------------
# Per-reason rejection counts for the entry-filter chain. Labelled by
# the BrokeBot reason tag (``funding_not_extreme``, ``outside_funding_window``,
# ``spread_too_wide``, ``volatility_not_calm``, ``trend_filter_blocked``).
# Cardinality stays bounded: 5 reasons, no per-asset label.
SIGNAL_FILTER_REJECTED_TOTAL = Counter(
    "signal_filter_rejected_total",
    "Opportunities rejected by the entry-filter chain, labeled by reason.",
    labelnames=["reason"],
)

# Opportunities that survived every filter and were persisted + published.
# Labelled by venue pair (``"<long>-<short>"``) so the dashboard can show
# per-pair pass-through rates.
SIGNAL_FILTER_ACCEPTED_TOTAL = Counter(
    "signal_filter_accepted_total",
    "Opportunities that passed every filter, labeled by venue pair.",
    labelnames=["venue_pair"],
)


__all__ = [
    "OPPORTUNITIES_SCANNED_TOTAL",
    "OPPORTUNITIES_PUBLISHED_TOTAL",
    "TRIANGLES_DETECTED_TOTAL",
    "TRIANGLES_PUBLISHED_TOTAL",
    "TRIANGLES_REJECTED_TOTAL",
    "POSITIONS_OPEN",
    "ORDERS_PLACED_TOTAL",
    "HTTP_REQUESTS_TOTAL",
    "HTTP_REQUEST_DURATION_SECONDS",
    "RISK_EVALUATIONS_TOTAL",
    "WS_CLIENTS_CONNECTED",
    "WS_TRI_CLIENTS_CONNECTED",
    "SIGNAL_FILTER_REJECTED_TOTAL",
    "SIGNAL_FILTER_ACCEPTED_TOTAL",
]  # noqa: F401
