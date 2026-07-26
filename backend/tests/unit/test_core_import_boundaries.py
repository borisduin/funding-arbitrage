"""Regression tests for the scanner-core configuration boundary."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

BACKEND_ROOT = Path(__file__).resolve().parents[2]
CORE_IMPORT_PROBE = """
from app.core.arbitrage import find_opportunities
from app.core.fees import HOURS_PER_YEAR
from app.core.funding import annualise
from app.core.scan_config import ScanConfig

assert HOURS_PER_YEAR == 24 * 365
assert annualise(0.0001, 8) == 10.95
assert find_opportunities is not None
assert ScanConfig().exchanges
"""


def test_scanner_core_imports_without_deployment_dependencies() -> None:
    """Pure scanner modules must not require Pydantic deployment settings."""
    environment = os.environ.copy()
    environment["PYTHONPATH"] = str(BACKEND_ROOT)

    result = subprocess.run(
        [sys.executable, "-S", "-c", CORE_IMPORT_PROBE],
        capture_output=True,
        check=False,
        env=environment,
        text=True,
    )

    assert result.returncode == 0, result.stderr


if __name__ == "__main__":
    test_scanner_core_imports_without_deployment_dependencies()
