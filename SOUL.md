# Funding Arbitrage — Master Index

This is the canonical root-level entry point. If you found this
file first, you are looking at the right project: a self-hosted
crypto funding-rate + triangular arbitrage tool. Start with the
[user README](docs/user/README.md) for the install + first-run
flow, or the [architecture overview](docs/technical/ARCHITECTURE.md)
if you want to understand the code.

## Documentation

### User docs (project output)
- [`docs/user/README.md`](docs/user/README.md) — install, configure,
  first scan.
- [`docs/user/USAGE.md`](docs/user/USAGE.md) — every operational
  flow: health, positions, orders, bot control, settings,
  WebSockets, going live.
- [`docs/user/FAQ.md`](docs/user/FAQ.md) — common questions and
  troubleshooting.

### Technical docs (project output)
- [`docs/technical/ARCHITECTURE.md`](docs/technical/ARCHITECTURE.md) —
  module map, data flow, design decisions, sources of truth.
- [`docs/technical/API.md`](docs/technical/API.md) — REST + WS
  contract, error codes, schemas.
- [`docs/technical/DEPENDENCIES.md`](docs/technical/DEPENDENCIES.md) —
  every library, why it's pinned, upgrade risks.
- [`docs/technical/TESTING.md`](docs/technical/TESTING.md) — how
  to run, write, and extend tests.
- [`docs/technical/WORKLETTER-9.0-models-refactor.md`](docs/technical/WORKLETTER-9.0-models-refactor.md) —
  workletter abierto tras 3 intentos fallidos de cerrar P-1.
  Cubre refactor del `db` engine singleton async a un dual
  engine pattern (sync para tests, async para prod). 3 sub-fases:
  9.0 (sync engine + wrapper), 9.1 (cleanup event_loop legacy),
  9.2 (verificación final + cierre P-1/P-5). Estimación 3-4h.

### Workflow docs (process layer — see "Workflow" section below)
- [`PROJECT_STATE.md`](PROJECT_STATE.md) — estado vivo del proyecto.
- [`CHANGELOG.md`](CHANGELOG.md) — histórico append-only.
- [`PENDING.md`](PENDING.md) — known issues and follow-up work.
- Skill `funding-arbitrage-edit-protocol` — procedimiento de edit.

### Other
- [`README.md`](README.md) — short intro (legacy, see docs/user/ for
  the full quickstart).
- `docs/ARCHITECTURE.md`, `docs/ROADMAP.md`, `docs/RUNBOOK.md` —
  in-flight legacy docs (Fase 8.6+ rewrites the new ones in
  `docs/technical/` and `docs/user/`).
- `docs/triangular-design.md` — design notes for the triangular
  pipeline.

## Project facts (TL;DR)

- **Stack**: Python 3.11, FastAPI 0.115, SQLAlchemy 2.0 async,
  ccxt 4.4, Pydantic 2.10, PostgreSQL 14+, Redis 5+.
- **Live in**: Docker on `server03` (production compose) and
  optionally `docker-compose.dev.yml` for hot-reload.
- **External infra**: Postgres on `server02`, Redis on `server03`.
- **Three scanners + one bot**: funding-rate, triangular, plus
  the funding-bot (scanner + risk gate + executor) and the
  position monitor. All in the backend lifespan.
- **Risk gate**: BrokeBot defaults — 1% per trade, -2% daily,
  -15% drawdown, 2 consecutive losses, 4 trades/day, 2
  entries/funding interval.
- **DRY_RUN=true** is the default. Live mode requires explicit
  operator confirmation.
- **Tests**: 365+ unit tests, ~80% coverage, run via
  `bash backend/scripts/ci.sh fast`. The full battery is run at
  the end of a complete workletter, NOT per subphase (see the
  memory note on the SOUL.md hard rule).

## Workflow (process docs)

These four files at the project root form the **process layer** —
they govern how changes are made, not what the project does. Read
them at the start of every turn that touches code.

- [`PROJECT_STATE.md`](PROJECT_STATE.md) — **estado vivo**. Re-rewritten
  per turn. Answers "¿en qué andamos ahora mismo?". MANDATORY
  read at the start of every code-touching turn.
- [`CHANGELOG.md`](CHANGELOG.md) — **histórico append-only**. Answers
  "¿qué se hizo y por qué?". MANDATORY append at the close of
  every code-touching turn.
- [`PENDING.md`](PENDING.md) — **deuda**. Open issues (P-1 to P-N)
  with acceptance criteria. MANDATORY read at the start of every
  turn (don't reopen a resolved P-N).
- Skill **`funding-arbitrage-edit-protocol`** (in
  `~/.hermes/profiles/arbitraje-dev/skills/`) — **procedimiento**.
  Codifies the 4 anti-patterns that the 2026-07-25 cierre-de-ciclo
  detonó. MANDATORY load before any `patch` / `write_file` / `rm`
  in this project.

The 4 anti-patterns the skill prevents (see the skill for the
full procedure):

1. `ruff --fix` in batch without diff review.
2. Deleting a file without 3 orthogonal searches.
3. Crossing the codebase without first reading PENDING /
   PROJECT_STATE.
4. Declaring "done" without re-reading the modified file.

The relationship between the four workflow docs:

```
   PROJECT_STATE.md   ←  estado vivo (¿dónde estamos?)
         │
         │  feeds into
         ▼
   edit-protocol      ←  procedimiento (¿cómo NO romper?)
         │
         │  enforces
         ▼
   PENDING.md         ←  deuda (¿qué está abierto?)
         │
         │  closed by
         ▼
   CHANGELOG.md       ←  histórico (¿qué se hizo y por qué?)
```

## Operational cheat sheet

```bash
# Health
ssh borisduin@server03 'curl -fsS http://localhost:8000/health'

# Full local CI
ssh borisduin@server03 'cd <project> && bash backend/scripts/ci.sh fast'

# One file, verbose
ssh borisduin@server03 'cd <project> && \
  docker compose run --rm backend pytest tests/unit/test_X.py -v'

# Tail backend logs
ssh borisduin@server03 'docker logs -f arbitrage-backend'

# Run funding scanner one-shot
ssh borisduin@server03 'cd <project> && \
  docker compose run --rm scanner'

# Run triangular scanner daemon
ssh borisduin@server03 'cd <project> && \
  docker compose run --rm tri-scanner --loop'
```

The 4-host topology (Hermes / server02 / server03 / internet
exchanges) is documented in the `arbitraje-server-topology` skill.
Load it BEFORE any docker / alembic / scanner command.

## Where to start

- **First time here?** → [docs/user/README.md](docs/user/README.md).
- **Operator / on-call?** → [docs/user/USAGE.md](docs/user/USAGE.md)
  + [docs/user/FAQ.md](docs/user/FAQ.md).
- **Developer?** → [docs/technical/ARCHITECTURE.md](docs/technical/ARCHITECTURE.md)
  + [docs/technical/TESTING.md](docs/technical/TESTING.md).
- **Going live?** → [docs/user/USAGE.md § Going live](docs/user/USAGE.md).
- **Stuck?** → [PENDING.md](PENDING.md) (known issues) and the
  `arbitraje-runtime-ops` skill.
