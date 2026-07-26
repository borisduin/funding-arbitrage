"""ASGI middleware that records HTTP request metrics (Fase 6.2).

Implements:
- HTTP_REQUESTS_TOTAL counter (labels: path template + method + status)
- HTTP_REQUEST_DURATION_SECONDS histogram (labels: path template + method)

Why a custom middleware (not FastAPI's @app.middleware decorator)?
Pure ASGI middleware sits at the lowest layer: it sees the raw request
before any FastAPI routing/instrumentation, which means even 404s and
static-file responses get counted. That's what you want for a
Prometheus scrape.

The path label uses the FastAPI route template (e.g. "/positions/{id}")
NOT the raw URL (e.g. "/positions/abc123") to keep label cardinality
bounded.
"""
from __future__ import annotations

import time

from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import Response

from app.metrics import HTTP_REQUEST_DURATION_SECONDS, HTTP_REQUESTS_TOTAL


class PrometheusHTTPMiddleware(BaseHTTPMiddleware):
    """Record every HTTP request into Prometheus metrics.

    Counter label schema:
      - path:    FastAPI route template (e.g. "/positions"), or "unknown"
                 for unmatched routes (404s)
      - method:  HTTP verb
      - status:  numeric HTTP status code

    Histogram labels (path, method) match the counter.
    """

    async def dispatch(self, request: Request, call_next):
        # NOTE: the actual route match (and therefore the template) only
        # becomes available AFTER call_next runs (we need the response
        # to inspect request.scope["route"]. We approximate "unknown"
        # upfront and fix it post-call when we know better.
        method = request.method
        start = time.perf_counter()
        try:
            response: Response = await call_next(request)
        except Exception:
            duration = time.perf_counter() - start
            HTTP_REQUESTS_TOTAL.labels(
                path="unknown", method=method, status="500"
            ).inc()
            HTTP_REQUEST_DURATION_SECONDS.labels(
                path="unknown", method=method
            ).observe(duration)
            raise

        duration = time.perf_counter() - start

        # The matched route is stored at request.scope["route"] after
        # routing. For 404 (no matched route) this stays absent.
        route = request.scope.get("route")
        path = getattr(route, "path", None) or "unknown"
        # Status stays a string label (small cardinality)
        status = str(response.status_code)

        HTTP_REQUESTS_TOTAL.labels(path=path, method=method, status=status).inc()
        HTTP_REQUEST_DURATION_SECONDS.labels(path=path, method=method).observe(duration)
        return response
