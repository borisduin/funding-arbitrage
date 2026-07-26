# Funding Arbitrage v1

Crypto funding-rate arbitrage tool. CryptoFundingArb (hamood1337) core + BrokeBot risk
manager + rustjesty Hyperliquid native connector + FastAPI backend + PostgreSQL +
Redis. See `docs/ARCHITECTURE.md` for the design.

## Status

**Fase 0+1 (this commit):** project skeleton, DB schema, migrations, FastAPI
backend with health/exchanges/opportunities/orders/positions/history/WS endpoints,
ccxt scanner stub, BrokeBot risk manager ported and unit-tested, Hyperliquid
connector scaffolded.

**Fase 2:** port the full CryptoFundingArb scanner (frozen dataclasses, fees math,
symbol normalization, bulk endpoints).
**Fase 3:** port the full BrokeBot risk gate (ATR sizing, kill-switches, JSONL audit).
**Fase 4:** execution engine, manual-mode endpoints, position tracker.
**Fase 5:** frontend dashboard (React + Vite + Tailwind).
**Fase 6:** deployment polish, CI, observability.

## Quickstart

```bash
cd /home/borisduin/docker/sandbox/workspace/arbitraje/funding-arbitrage

# 1. Copy env template and fill in (the defaults already work for local docker).
cp backend/.env.example backend/.env

# 2. Generate a master Fernet key for the API key vault (Fase 4 will use it).
python3 -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
# Paste it into backend/.env as FERNET_MASTER_KEY=...

# 3. Build and start the stack.
docker compose up -d --build

# 4. Wait for backend healthcheck, then run migrations + smoke test.
docker compose exec backend alembic upgrade head
curl http://localhost:8000/health
curl http://localhost:8000/exchanges

# 5. Run the scanner in DRY_RUN.
docker compose run --rm scanner
```

## Layout

```
funding-arbitrage/
+-- backend/
|   +-- alembic/                # migrations
|   |   +-- env.py
|   |   +-- versions/
|   |       +-- 0001_initial_schema.py
|   +-- app/
|   |   +-- core/               # CryptoFundingArb core (Fase 2: ported here)
|   |   |   +-- config.py
|   |   +-- risk/               # BrokeBot risk manager (Fase 3: full port)
|   |   |   +-- risk_manager.py
|   |   +-- connectors/         # exchange connectors
|   |   |   +-- hyperliquid_connector.py
|   |   +-- models/             # SQLAlchemy models
|   |   +-- api/                # FastAPI routes
|   |   |   +-- opportunities.py
|   |   |   +-- orders.py
|   |   |   +-- positions.py
|   |   |   +-- websocket.py
|   |   +-- services/           # business logic
|   |   |   +-- scanner.py
|   |   +-- utils/              # logger, config helpers
|   |   +-- main.py             # FastAPI app factory
|   +-- tests/                  # pytest
|   |   +-- unit/
|   |       +-- test_risk_manager.py
|   |       +-- test_config.py
|   +-- requirements.txt
|   +-- Dockerfile
|   +-- alembic.ini
|   +-- .env.example
+-- scripts/
|   +-- run_scanner.py           # one-shot scanner run
+-- docs/                        # ARCHITECTURE.md, ROADMAP.md
+-- docker-compose.yml           # db + redis + backend + scanner
+-- .env.example
+-- README.md
```

## Safety defaults

- `DRY_RUN=true` is the default in every profile. Live mode requires Boris
  explicit confirmation and an additional env var override.
- API keys are NEVER committed. Live keys are stored Fernet-encrypted in
  PostgreSQL (Fase 4), decrypted in memory only, never logged.
- Risk manager enforces BrokeBot's defaults: 1% per trade, -2% daily loss,
  -15% drawdown, 2 consecutive losses, 4 trades/day, 2 entries/funding interval.
- All endpoints require either a session cookie or an internal service token.
  No public API for trading in Fase 1.

## Testing

```bash
cd backend
pytest tests/unit/ -v
```

## License

MIT.
