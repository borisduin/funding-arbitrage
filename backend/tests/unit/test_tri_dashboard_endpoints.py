"""Tests for triangular dashboard endpoints (Fase 8.4).

Covers:
- GET /triangular-opportunities: paginated list of detected triangles.
- GET /triangular-cycles: aggregate executed cycles grouped by cycle tag.

Pattern follows test_orders_endpoints / test_mark_prices_endpoint:
in-memory DB + AsyncClient(transport=ASGITransport(app=app)).
"""

from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal
from uuid import uuid4

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.core.models import Triangle
from app.main import app
from app.models import (
    Base,
    Exchange,
    Order,
    OrderSide,
    OrderStatus,
    OrderType,
    Pair,
    TriangularOpportunity,
    TriangularOpportunityStatus,
)

# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest_asyncio.fixture
async def in_memory_db(monkeypatch: pytest.MonkeyPatch):
    """Swap db.session_factory for an in-memory SQLite engine, isolated per test."""
    engine = create_async_engine("sqlite+aiosqlite:///:memory:", future=True)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, expire_on_commit=False)

    class _Stub:
        def __init__(self, f):
            self._f = f
        @property
        def session_factory(self):
            return self._f

    import app.api.triangular as tri_api_mod
    monkeypatch.setattr(tri_api_mod, "db", _Stub(factory))
    import app.services.tri_scanner as tri_scan_mod
    monkeypatch.setattr(tri_scan_mod, "db", _Stub(factory))
    import app.services.tri_executor as tri_exec_mod
    monkeypatch.setattr(tri_exec_mod, "db", _Stub(factory))

    yield factory
    await engine.dispose()


def _triangle(
    venue: str = "binance",
    legs: tuple[str, str, str] = ("USDT/BTC", "BTC/ETH", "ETH/USDT"),
    edge_bps: float = 600.0,
) -> Triangle:
    return Triangle(
        venue=venue,
        legs=legs,
        gross_edge_bps=edge_bps + 15.0,
        edge_bps=edge_bps,
        suggested_size_usdt=Decimal("100"),
    )


async def _persist_triangle(
    session, triangle: Triangle,
    status: str = TriangularOpportunityStatus.NEW.value,
) -> TriangularOpportunity:
    """Insert one triangular opportunity row directly (bypass the scanner)."""
    row = TriangularOpportunity(
        venue=triangle.venue,
        leg0_symbol=triangle.legs[0],
        leg1_symbol=triangle.legs[1],
        leg2_symbol=triangle.legs[2],
        edge_bps=Decimal(str(triangle.edge_bps)),
        gross_edge_bps=Decimal(str(triangle.gross_edge_bps)),
        suggested_size_usdt=triangle.suggested_size_usdt,
        status=status,
        detected_at=datetime.now(timezone.utc),
    )
    session.add(row)
    await session.commit()
    await session.refresh(row)
    return row


async def _seed_exchange_and_pairs(session, venue_ccxt: str = "binance") -> Exchange:
    """Create one Exchange row plus the standard 3 Pairs for USDT/BTC/ETH."""
    exchange = Exchange(ccxt_id=venue_ccxt, display_name=venue_ccxt)
    session.add(exchange)
    await session.flush()
    for sym in ("USDT/BTC", "BTC/ETH", "ETH/USDT"):
        base, quote = sym.split("/", 1)
        session.add(Pair(
            exchange_id=exchange.id, symbol=sym,
            base=base, quote=quote,
        ))
    await session.flush()
    return exchange


def _make_order(exchange_id, pair_id, cycle_tag: str, sym: str):
    """Insert one Order row with the canonical ``tri-<6hex>-<12hex>`` format.

    Each leg of a cycle has a DIFFERENT 12-hex suffix (so the UNIQUE
    constraint on ``client_order_id`` holds) but the SAME 6-hex tag
    (so the grouping endpoint can identify the cycle).
    """
    return Order(
        exchange_id=exchange_id,
        pair_id=pair_id,
        client_order_id=f"tri-{cycle_tag}-{uuid4().hex[:12]}",
        symbol=sym,
        side=OrderSide.BUY if sym != "ETH/USDT" else OrderSide.SELL,
        type=OrderType.MARKET,
        quantity=Decimal("0.002"),
        price=Decimal("50000"),
        filled_quantity=Decimal("0.002"),
        avg_fill_price=Decimal("50000"),
        status=OrderStatus.FILLED,
        is_paper=True,
    )


# ---------------------------------------------------------------------------
# 1. GET /triangular-opportunities
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_list_triangular_opportunities_returns_empty_when_no_data(
    in_memory_db,
) -> None:
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as ac:
        r = await ac.get("/triangular-opportunities")
    assert r.status_code == 200
    assert r.json() == []


@pytest.mark.asyncio
async def test_list_triangular_opportunities_returns_persisted_rows(
    in_memory_db,
) -> None:
    async with in_memory_db() as session:
        await _persist_triangle(session, _triangle(venue="binance", edge_bps=800))
        await _persist_triangle(session, _triangle(venue="okx", edge_bps=620))

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as ac:
        r = await ac.get("/triangular-opportunities")
    assert r.status_code == 200
    items = r.json()
    assert len(items) == 2
    venues = {i["venue"] for i in items}
    assert venues == {"binance", "okx"}


@pytest.mark.asyncio
async def test_list_triangular_opportunities_filters_by_status(
    in_memory_db,
) -> None:
    async with in_memory_db() as session:
        await _persist_triangle(
            session, _triangle(venue="binance"),
            status=TriangularOpportunityStatus.NEW.value,
        )
        await _persist_triangle(
            session, _triangle(venue="okx"),
            status=TriangularOpportunityStatus.EXECUTED.value,
        )

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as ac:
        r = await ac.get("/triangular-opportunities", params={"status": "executed"})
    items = r.json()
    assert len(items) == 1
    assert items[0]["venue"] == "okx"
    assert items[0]["status"] == "executed"


@pytest.mark.asyncio
async def test_triangular_opportunity_payload_shape(in_memory_db) -> None:
    async with in_memory_db() as session:
        row = await _persist_triangle(
            session, _triangle(
                venue="binance",
                legs=("USDT/BTC", "BTC/ETH", "ETH/USDT"),
                edge_bps=750.5,
            ),
        )

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as ac:
        r = await ac.get("/triangular-opportunities")
    items = r.json()
    assert len(items) == 1
    item = items[0]
    expected_keys = {
        "id", "venue", "legs", "edge_bps", "gross_edge_bps",
        "suggested_size_usdt", "status", "detected_at",
    }
    assert expected_keys.issubset(item.keys())
    assert item["venue"] == "binance"
    assert item["legs"] == ["USDT/BTC", "BTC/ETH", "ETH/USDT"]
    assert item["edge_bps"] == 750.5
    assert item["suggested_size_usdt"] == 100.0
    assert item["status"] == "new"
    assert item["id"] == row.id


@pytest.mark.asyncio
async def test_list_triangular_opportunities_respects_limit(
    in_memory_db,
) -> None:
    async with in_memory_db() as session:
        for i in range(5):
            await _persist_triangle(
                session, _triangle(
                    venue=f"v{i}",
                    legs=(f"A{i}/B", f"B/C{i}", f"C{i}/A{i}"),
                    edge_bps=600.0 + i,
                ),
            )

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as ac:
        r = await ac.get("/triangular-opportunities", params={"limit": 3})
    assert len(r.json()) == 3


# ---------------------------------------------------------------------------
# 2. GET /triangular-cycles (executed cycles grouped by 6-hex cycle tag)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_list_triangular_cycles_ignores_legacy_non_matching_ids(
    in_memory_db,
) -> None:
    """An order whose client_order_id does NOT match the canonical
    'tri-<6hex>-<12hex>' format (legacy IDs from older schema versions)
    is silently ignored."""
    async with in_memory_db() as session:
        exchange = await _seed_exchange_and_pairs(session)

        # A single non-canonical order (legacy ID format).
        pair = (await session.execute(
            select(Pair).where(Pair.symbol == "USDT/BTC")
        )).scalar_one()
        session.add(Order(
            exchange_id=exchange.id,
            pair_id=pair.id,
            client_order_id="tri-LEGACY-no-match",
            symbol="USDT/BTC",
            side=OrderSide.BUY,
            type=OrderType.MARKET,
            quantity=Decimal("0.002"),
            price=Decimal("50000"),
            filled_quantity=Decimal("0.002"),
            avg_fill_price=Decimal("50000"),
            status=OrderStatus.FILLED,
            is_paper=True,
        ))
        await session.commit()

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as ac:
        r = await ac.get("/triangular-cycles")
    assert r.status_code == 200
    assert r.json() == []


@pytest.mark.asyncio
async def test_list_triangular_cycles_handles_partial_fill_gracefully(
    in_memory_db,
) -> None:
    """A cycle with only 2 legs filled (mid-flight unwind) does NOT show
    as a complete cycle. The endpoint requires all 3 legs."""
    async with in_memory_db() as session:
        exchange = await _seed_exchange_and_pairs(session)
        # Only 2 of 3 legs persisted.
        for sym in ("USDT/BTC", "BTC/ETH"):
            pair = (await session.execute(
                select(Pair).where(Pair.symbol == sym)
            )).scalar_one()
            session.add(_make_order(exchange.id, pair.id, "cccccc", sym))
        await session.commit()

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as ac:
        r = await ac.get("/triangular-cycles")
    assert r.status_code == 200
    assert r.json() == []  # partial fill NOT shown as a cycle


@pytest.mark.asyncio
async def test_list_triangular_cycles_groups_real_executor_output(
    in_memory_db,
) -> None:
    """When the TriangularExecutor persists orders with the canonical
    'tri-<6hex>-<12hex>' client_order_id format, the grouping endpoint
    returns one row per cycle."""
    async with in_memory_db() as session:
        exchange = await _seed_exchange_and_pairs(session)

        # Two cycles, distinguishable by their 6-hex tag.
        for cycle_tag in ("aaaaaa", "bbbbbb"):
            for sym in ("USDT/BTC", "BTC/ETH", "ETH/USDT"):
                pair = (await session.execute(
                    select(Pair).where(Pair.symbol == sym)
                )).scalar_one()
                session.add(_make_order(exchange.id, pair.id, cycle_tag, sym))
        await session.commit()

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as ac:
        r = await ac.get("/triangular-cycles")
    assert r.status_code == 200
    cycles = r.json()
    assert len(cycles) == 2
    tags = {c["tag"] for c in cycles}
    assert tags == {"aaaaaa", "bbbbbb"}
    assert all(len(c["legs"]) == 3 for c in cycles)


@pytest.mark.asyncio
async def test_triangular_cycle_payload_shape(in_memory_db) -> None:
    async with in_memory_db() as session:
        exchange = await _seed_exchange_and_pairs(session)
        for sym in ("USDT/BTC", "BTC/ETH", "ETH/USDT"):
            pair = (await session.execute(
                select(Pair).where(Pair.symbol == sym)
            )).scalar_one()
            session.add(_make_order(exchange.id, pair.id, "cccccc", sym))
        await session.commit()

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as ac:
        r = await ac.get("/triangular-cycles")
    cycle = r.json()[0]
    expected = {"tag", "venue", "legs", "total_qty", "filled_at"}
    assert expected.issubset(cycle.keys())
    assert cycle["venue"] == "binance"
    assert cycle["tag"] == "cccccc"
    assert sorted(leg["symbol"] for leg in cycle["legs"]) == [
        "BTC/ETH", "ETH/USDT", "USDT/BTC",
    ]
