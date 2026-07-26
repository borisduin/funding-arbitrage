from datetime import datetime, timezone
from decimal import Decimal

import pytest

from app.models import Opportunity, OpportunityStatus
from app.services.scanner import opportunity_to_publish_dict


def _opp():
    return Opportunity(
        id="abc", asset="BTC", long_venue="bybit", short_venue="binanceusdm",
        long_symbol="BTC/USDT:USDT", short_symbol="BTC/USDT:USDT",
        long_funding_rate=Decimal("0.0001"),
        short_funding_rate=Decimal("0.0009"),
        spread_pct=Decimal("5"),
        net_apr_pct=Decimal("4.5"),
        min_volume_usd=Decimal("1000000"),
        status=OpportunityStatus.NEW,
        expires_at=datetime.now(timezone.utc),
    )

def test_publish_dict_emits_floats_for_numeric_fields():
    d = opportunity_to_publish_dict(_opp())
    for k in ("long_funding_rate", "short_funding_rate", "spread_pct", "net_apr_pct", "min_volume_usd"):
        assert isinstance(d[k], float), f"{k} should be float, got {type(d[k]).__name__}"
    assert d["long_funding_rate"] == pytest.approx(0.0001)
    assert d["net_apr_pct"] == pytest.approx(4.5)
    assert d["min_volume_usd"] == pytest.approx(1_000_000.0)
    assert d["asset"] == "BTC"
    assert d["id"] == "abc"
