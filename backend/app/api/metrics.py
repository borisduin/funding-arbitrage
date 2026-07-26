"""GET /metrics - Prometheus exposition format scrape endpoint (Fase 6.2).

Scraped by Prometheus at /metrics. The endpoint is intentionally cheap
(no DB / no Redis): it just walks the in-process Counter / Gauge /
Histogram registry and emits the text format that Prometheus expects.

This endpoint MUST NOT require the lifespan to be running (no DB). It
is safe to scrape during boot or while Postgres is unreachable.
"""
from __future__ import annotations

from fastapi import APIRouter, HTTPException
from fastapi.responses import Response
from prometheus_client import CONTENT_TYPE_LATEST, generate_latest

router = APIRouter()


@router.get("/metrics", include_in_schema=True, tags=["ops"])
async def metrics() -> Response:
    """Emit metrics in Prometheus text exposition format.

    Scraped by Prometheus. The body is the in-memory registry's text dump;
    no DB / Redis required, so this endpoint works at all times including
    during partial outages.
    """
    try:
        body = generate_latest()
        return Response(content=body, media_type=CONTENT_TYPE_LATEST)

    except Exception as exc:
        raise HTTPException(
            status_code=500,
            detail=f"metrics failed: {exc}",
        ) from exc
