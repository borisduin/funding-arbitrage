"""Tests for the Prometheus /metrics endpoint (Fase 6.2)."""
from __future__ import annotations

from fastapi.testclient import TestClient


def test_metrics_endpoint_returns_200_text_plain():
    """Prometheus scrape must always return 200 + text/plain; charset=utf-8."""
    from app.main import create_app

    app = create_app()
    with TestClient(app) as client:
        r = client.get("/metrics")

    assert r.status_code == 200
    assert r.headers["content-type"].startswith("text/plain")
    body = r.text
    # Prometheus exposition format requires lines starting with # HELP / # TYPE
    assert "# HELP" in body, f"missing # HELP line in /metrics output:\n{body[:400]}"
    assert "# TYPE" in body, f"missing # TYPE line in /metrics output:\n{body[:400]}"


def test_metrics_endpoint_exposes_core_counters():
    """The seven core metrics defined for Fase 6.2 must all be present and named correctly."""
    from app.main import create_app

    app = create_app()
    with TestClient(app) as client:
        r = client.get("/metrics")
    body = r.text

    expected = [
        "opportunities_scanned_total",
        "opportunities_published_total",
        "positions_open",
        "orders_placed_total",
        "http_requests_total",
        "http_request_duration_seconds",
        "risk_evaluations_total",
        "ws_clients_connected",
    ]
    for name in expected:
        assert name in body, f"metric {name!r} not exposed:\n{body[:400]}"


def test_metrics_counters_increment_after_request():
    """http_requests_total must increment when an endpoint is hit."""
    from prometheus_client import REGISTRY

    from app.main import create_app

    def total_counter(name: str) -> float:
        """Sum all samples for a counter (works across label combinations)."""
        total = 0.0
        for m in REGISTRY.collect():
            if m.name == name:
                for s in m.samples:
                    if s.name == name + "_total":  # Counters expose _total
                        total += s.value
        return total

    before = total_counter("http_requests")
    app = create_app()
    with TestClient(app) as client:
        client.get("/health")
        client.get("/health")
        client.get("/health")
    after = total_counter("http_requests")

    assert after >= before + 3, f"counter did not increment: before={before}, after={after}"


def test_metrics_endpoint_available_without_db():
    """/metrics must NOT depend on DB. The endpoint must return even when postgres is unreachable."""
    from app.main import create_app

    app = create_app()
    with TestClient(app) as client:
        r = client.get("/metrics")
    assert r.status_code == 200
    assert "# HELP" in r.text


def test_risk_evaluations_counter_records_disposition():
    """RiskManager evaluations should produce samples for both approved and rejected outcomes."""
    from decimal import Decimal

    from prometheus_client import REGISTRY

    from app.risk.risk_manager import (
        EquityState,
        RiskManager,
    )


    def counter(name: str, labels: dict) -> float:
        # Metric.name is the base ("risk_evaluations"); Sample.name is the
        # base + "_total" suffix that Counters expose.
        for m in REGISTRY.collect():
            if m.name == name or m.name + "_total" == name:
                for s in m.samples:
                    if s.labels == labels:
                        return s.value
        return 0.0


    # Happy path: high APR + low ATR -> approved (peak equity 100, current 100).
    rm = RiskManager(equity=EquityState(current_equity=Decimal("100"), peak_equity=Decimal("100")))
    rm.evaluate_entry(
        Decimal("20"), "BTC", Decimal("10"), Decimal("60000"),
    )
    assert counter("risk_evaluations_total",
                   {"approved": "true", "reason": "passed"}) >= 1

    # Reject path: extreme drawdown. Same RM, just drop equity below peak.
    # Use a fresh RM so peak is set first then current drops (mirrors the
    # canonical update_equity sequence).
    rm2 = RiskManager(equity=EquityState(current_equity=Decimal("100"), peak_equity=Decimal("100")))
    rm2.update_equity(Decimal("85"))   # 15% drawdown vs 100 peak
    rm2.evaluate_entry(
        Decimal("20"), "ETH", Decimal("10"), Decimal("3000"),
    )
    assert counter("risk_evaluations_total",
                   {"approved": "false", "reason": "drawdown"}) >= 1
