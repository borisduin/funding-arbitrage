"""
Centralized configuration. Pydantic Settings reads from .env and validates types.

URL auto-construction: if you set POSTGRES_HOST/POSTGRES_PORT/POSTGRES_USER/
POSTGRES_PASSWORD/POSTGRES_DB individually, the DATABASE_URL and DATABASE_URL_SYNC
are derived automatically. You can still override DATABASE_URL explicitly if you
need a different driver or a non-standard DSN.

The order of precedence (highest first):
    1. Environment variables passed at runtime (e.g. `DATABASE_URL=... uvicorn ...`)
    2. .env file at backend/.env
    3. Default values derived from POSTGRES_* / REDIS_*

Secrets are NEVER logged. Use `config.REDIS_URL.get_secret_value()` or just
read the attribute -- pydantic masks it in __repr__.

Reference: pydantic-settings docs (https://docs.pydantic.dev/latest/concepts/pydantic_settings/)
"""

from functools import lru_cache
from pathlib import Path

from pydantic import Field, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

# Path: backend/.env (one level up from this file)
ENV_FILE = Path(__file__).resolve().parents[2] / ".env"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=str(ENV_FILE),
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
    )

    # ---- Network (compose) ----
    NETWORK_NAME: str = Field(default="infra_global", description="External docker network name.")

    # ---- PostgreSQL components (preferred) ----
    # Set these individually; DATABASE_URL/DATABASE_URL_SYNC are derived automatically.
    POSTGRES_HOST: str = Field(default="postgres", description="postgres hostname (DNS inside infra_global).")
    POSTGRES_PORT: int = Field(default=5432, ge=1, le=65535)
    POSTGRES_USER: str = Field(default="arbitrage")
    POSTGRES_PASSWORD: str = Field(default="arbitrage")
    POSTGRES_DB: str = Field(default="arbitrage")

    # ---- PostgreSQL URLs (override only if you need a non-standard DSN) ----
    DATABASE_URL: str | None = Field(
        default=None,
        description="Async URL (asyncpg). If unset, derived from POSTGRES_* above.",
    )
    DATABASE_URL_SYNC: str | None = Field(
        default=None,
        description="Sync URL (psycopg2). Used by alembic. If unset, derived from POSTGRES_* above.",
    )

    # ---- Redis components (preferred) ----
    REDIS_HOST: str = Field(default="redis-cache")
    REDIS_PORT: int = Field(default=6379, ge=1, le=65535)

    # ---- Redis URL (override only if needed) ----
    REDIS_URL: str | None = Field(
        default=None,
        description="Full Redis URL. If unset, derived from REDIS_HOST/REDIS_PORT.",
    )
    REDIS_OPPORTUNITY_TTL: int = Field(default=30, description="TTL in seconds for cached opportunities.")

    # ---- Secrets vault ----
    FERNET_MASTER_KEY: str = Field(default="", description="Master key for the API key vault (Fernet).")

    # ---- Runtime ----
    APP_ENV: str = Field(default="development", description="development|testing|production")
    LOG_LEVEL: str = Field(default="INFO")
    DRY_RUN: bool = Field(default=True, description="Paper-trading default. Live mode requires Boris explicit confirmation.")
    API_HOST: str = Field(default="0.0.0.0")
    API_PORT: int = Field(default=8000)

    # ---- Risk parameters (defaults from BrokeBot) ----
    MAX_DAILY_LOSS_PCT: float = Field(default=2.0)
    MAX_DRAWDOWN_PCT: float = Field(default=15.0)
    MAX_CONSECUTIVE_LOSSES: int = Field(default=2)
    RISK_PER_TRADE_PCT: float = Field(default=1.0)
    ATR_STOP_MULTIPLIER: float = Field(default=0.8)
    ATR_TP_MULTIPLIER: float = Field(default=0.4)
    MAX_TRADES_PER_DAY: int = Field(default=4)
    MAX_ENTRIES_PER_FUNDING: int = Field(default=2)

    # ---- Scanner parameters (defaults from CryptoFundingArb) ----
    SCANNER_HOLDING_DAYS: int = Field(default=30)
    SCANNER_MIN_VOLUME_USD: int = Field(default=1_000_000)
    SCANNER_MIN_SPREAD_PCT: float = Field(default=5.0)
    SCANNER_INTERVAL_SECONDS: int = Field(default=60)

    # ---- Funding-bot orchestrator (Fase 8.8) ----
    # When BOT_ENABLED is true the lifespan spawns two background tasks: the
    # scan+execute loop (every SCANNER_INTERVAL_SECONDS) and the position
    # monitor loop (every POSITION_MONITOR_INTERVAL_SECONDS). Disable in prod
    # until the live exchange connectors are wired and reviewed.
    BOT_ENABLED: bool = Field(default=True, description="Run the funding-bot loop in the lifespan (DRY_RUN default true).")
    BOT_MAX_NEW_PER_TICK: int = Field(default=10, ge=1, le=50)
    POSITION_MONITOR_ENABLED: bool = Field(default=True)
    POSITION_MONITOR_INTERVAL_SECONDS: int = Field(default=30, ge=5, le=600)

    # ---- Triangular scanner parameters (Fase 8.2 + Fase 9.1) ----
    # Triangular cycles capture edge in basis points one-shot, not APR.
    # 30 bps (0.3%) is realistic for production exchanges after fees;
    # DRY_RUN validation uses the same default and the supervisor can
    # dial it up/down via .env without code change.
    TRIANGULAR_MIN_EDGE_BPS: float = Field(default=30.0)
    # 30s is the production cadence Boris chose (2026-07-19). The
    # scanner executes approved cycles synchronously within the same
    # scan so the WS feed stays near-real-time.
    TRIANGULAR_INTERVAL_SECONDS: int = Field(default=30)
    TRIANGULAR_FEE_BPS: int = Field(default=10)

    # ---- Triangular execution gates (Fase 9.4) ----
    # When True, the daemon auto-executes cycles that clear the risk
    # gate. When False, cycles are persisted with status=NEW and the
    # human clicks Execute in the dashboard. Default False (manual).
    TRIANGULAR_AUTO_EXECUTE: bool = Field(default=False)

    # ---- Exchanges ----
    ENABLED_EXCHANGES: str = Field(
        default="binanceusdm,bybit,okx,kucoin,kraken,hyperliquid",
        description="Comma-separated exchange ids.",
    )
    HYPERLIQUID_WS_URL: str = Field(default="wss://api.hyperliquid.xyz/ws")

    # ---- CORS ----
    CORS_ORIGINS: str = Field(default="http://localhost:5173,http://localhost:3000")

    # ---- Validators ----
    @field_validator("LOG_LEVEL")
    @classmethod
    def _validate_log_level(cls, v: str) -> str:
        allowed = {"DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"}
        v_upper = v.upper()
        if v_upper not in allowed:
            raise ValueError(f"LOG_LEVEL must be one of {allowed}, got {v!r}")
        return v_upper

    @field_validator("ENABLED_EXCHANGES")
    @classmethod
    def _validate_exchanges(cls, v: str) -> str:
        parts = [e.strip().lower() for e in v.split(",") if e.strip()]
        if not parts:
            raise ValueError("ENABLED_EXCHANGES cannot be empty")
        return ",".join(parts)

    @model_validator(mode="after")
    def _build_urls(self) -> "Settings":
        """Derive DATABASE_URL and REDIS_URL from component vars if not set."""
        if self.DATABASE_URL is None:
            self.DATABASE_URL = (
                f"postgresql+asyncpg://{self.POSTGRES_USER}:{self.POSTGRES_PASSWORD}"
                f"@{self.POSTGRES_HOST}:{self.POSTGRES_PORT}/{self.POSTGRES_DB}"
            )
        if self.DATABASE_URL_SYNC is None:
            self.DATABASE_URL_SYNC = (
                f"postgresql+psycopg2://{self.POSTGRES_USER}:{self.POSTGRES_PASSWORD}"
                f"@{self.POSTGRES_HOST}:{self.POSTGRES_PORT}/{self.POSTGRES_DB}"
            )
        if self.REDIS_URL is None:
            self.REDIS_URL = f"redis://{self.REDIS_HOST}:{self.REDIS_PORT}/0"
        return self

    # ---- Convenience properties ----
    @property
    def exchange_list(self) -> list[str]:
        return self.ENABLED_EXCHANGES.split(",")

    @property
    def cors_origins_list(self) -> list[str]:
        return [o.strip() for o in self.CORS_ORIGINS.split(",") if o.strip()]

    @property
    def is_production(self) -> bool:
        return self.APP_ENV.lower() == "production"

    @property
    def is_paper_trading(self) -> bool:
        return self.DRY_RUN


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Cached singleton. Safe to call from anywhere."""
    return Settings()


settings = get_settings()
