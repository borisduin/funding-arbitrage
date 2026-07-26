# Workletter Fase 9.0 — Refactor del `db` engine singleton

**Status**: **DONE** 2026-07-25 (sesión 20260725_043535_31bde7)
**Autor**: Hermes Agent (arbitraje-dev profile)
**Fecha de apertura**: 2026-07-25
**Fecha de cierre**: 2026-07-25
**Prioridad**: media (P-1 flake en suite, no bloqueante pero indeseable)
**Workletter anterior relacionado**: cierre-de-ciclo 2026-07-25

## Contexto

El `db` engine en `app/models/__init__.py:601-633` es un **lazy singleton
async** que se ata al primer event loop que llame `db.session_factory()`.
Esta decisión arquitectónica tiene una consecuencia que se manifiesta
como flake en tests (P-1): cuando pytest-asyncio crea un loop per-test
por default, el primer test inicializa el engine en su loop, y todos
los tests posteriores encuentran el engine atado a un loop cerrado.

Tres intentos de fix se documentaron en `PENDING.md § P-1`:

1. **Substituir el `event_loop` legacy por `loop_scope="session"`** (en
   `test_risk_state_repository.py` + markers per-test): funcionó en
   aislamiento pero no en suite (otros tests siguen function-scoped).
2. **Fixture session-scoped autouse en `conftest.py` que pre-inicializa
   el engine en el session-scoped loop**: no resolvió el problema
   (otros tests siguen rompiendo el engine).
3. **`pytest_collection_modifyitems` que sobreescribe todos los markers
   a `loop_scope="session"`**: regresión masiva (128 failed), la API
   `item.own_markers` no preserva los markers de pytest-asyncio.

El root cause es arquitectónico: cualquier intento de mantener el
engine compartido entre tests con loops diferentes es frágil. La única
solución robusta es **romper el singleton compartido**.

## Goal

Eliminar la flake P-1 sin tocar el código de producción (FastAPI
async), mediante:

1. **Tests usan un engine sync (psycopg2)** con `NullPool`, NO el
   async engine lazy.
2. **Producción sigue usando el async engine lazy** sin cambios.
3. El fixture `db` en tests provee sesiones sync; los tests que
   usan `db.session_factory()` obtienen un wrapper async-compatible
   que delega a la sync session via `asyncio.to_thread`.

## Acceptance criteria

- `pytest tests/` corre la suite completa con **0 errores y 0 flakes
  sobre 5 corridas consecutivas** (criterio de cierre de P-1).
- Cero cambios en `app/api/**` o `app/services/**` (código de
  producción).
- Cero cambios en Dockerfile, docker-compose*.yml, alembic env.py
  (la migración sigue usando sync engine como hoy).
- Coverage de tests no baja.
- Documentación actualizada (`docs/technical/ARCHITECTURE.md`,
  `docs/technical/TESTING.md`).

## Out of scope

- Refactor del `db` engine async a sync **en producción** (cambio
  mucho más invasivo que requeriría workletter dedicado separado).
- Reemplazar asyncpg por psycopg2 en producción.
- Cambiar la arquitectura del lifespan de FastAPI.

## Approach — 3 sub-fases

### Fase 9.0 — Setup sync engine para tests

**Objetivo**: que los tests puedan usar `db.session_factory()` y
obtengan sesiones sync sin tocar el engine async de producción.

**Archivos a tocar** (3):
- `app/models/__init__.py`: añadir `db.sync_engine` (lazy) y
  `db.sync_session_factory` (property).
- `tests/conftest.py`: hook `pytest_configure` que sustituye
  `db.session_factory` (la property del proxy) por un callable
  que retorna un wrapper `AsyncSession`-compatible sobre una
  sync session. El wrapper usa `asyncio.to_thread` para delegar
  cada método async a su contraparte sync.
- `tests/unit/conftest.py`: documentar que las fixtures existentes
  (`in_memory_db`, `repo_factory`, `svc_factory`, etc.) deben
  seguir usando el path async si necesitan un engine local, o el
  path sync para tests que usan el `db` global.

**Verificación**:
- `pytest tests/unit/test_risk_state_repository.py -v` → 10/10
- `pytest tests/ -q --ignore=tests/integration` → suite verde

**Riesgos**:
- El wrapper async-sync es propenso a errores sutiles si no se
  wrappean TODOS los métodos de `AsyncSession`. Mitigación:
  usar `unittest.mock.AsyncMock` con `wraps=session` para los
  tests que mockean la sesión.
- Si pytest-asyncio trata el wrapper como session, los tests
  que hacen `async with db.session_factory() as session:`
  deben funcionar sin cambios.

### Fase 9.1 — Limpiar `event_loop` legacy

**Objetivo**: eliminar el `event_loop` fixture legacy deprecation
que sigue en `test_risk_state_repository.py`.

**Archivos a tocar** (1):
- `tests/unit/test_risk_state_repository.py`: una vez que 9.0
  provee sync sessions, el engine lazy async ya no es problema
  (los tests no lo tocan). Quitar el `event_loop` fixture.

**Verificación**:
- `pytest tests/ -q --ignore=tests/integration` → 0 warnings de
  `DeprecationWarning: Replacing the event_loop fixture`.
- Mover P-5 a Resolved en PENDING.md.

### Fase 9.2 — Verificación final + cleanup

**Objetivo**: validar el fix con 5 corridas consecutivas de suite
completa, cerrar P-1, cerrar P-5, actualizar docs.

**Acciones**:
1. `for i in 1..5; do pytest tests/ -q --ignore=tests/integration; done`
   → todos verde.
2. Actualizar `docs/technical/ARCHITECTURE.md` § "Data flow" para
   reflejar el dual engine (async en prod, sync en tests).
3. Actualizar `docs/technical/TESTING.md` § "End-to-end smoke" +
   nuevo § "Test database engine".
4. Mover P-1 y P-5 a `PENDING.md § Resolved`.
5. Append a `CHANGELOG.md` con los cambios.

**Cierre**: este workletter se marca como `done` en
`PROJECT_STATE.md`.

## Riesgos

| Riesgo | Mitigación |
|---|---|
| Wrapper async-sync introduce bugs sutiles (commit/rollback edge cases) | Fase 9.0 en pasos chicos: primero wrapper, luego verificar test_risk_state_repository aislado, luego suite. |
| Otros tests que usan `db.session_factory()` (9 archivos) requieren cambios mínimos | El wrapper es drop-in; la API no cambia. Si un test falla por el wrapper, es un bug del wrapper, no del test. |
| Coverage baja porque algunos tests se mockean encima del wrapper | Los tests que mockean `db.session_factory` directamente siguen funcionando; el wrapper hereda el mock. |
| 9.1 elimina el `event_loop` legacy antes de tiempo y rompe `test_risk_state_repository` | 9.1 se hace DESPUÉS de que 9.0 esté verde en suite completa, no antes. |

## Tests strategy

- **Per subfase (digit)**: targeted test file (`pytest tests/unit/test_risk_state_repository.py -v`) + bounded subset.
- **End of letter (9.2)**: full suite 5 veces consecutivas + ruff + coverage.
- **Regression guard**: añadir un test `tests/unit/test_models_async_sync_bridge.py` que verifique:
  - `db.sync_engine` se inicializa lazy en primer uso.
  - El wrapper async-sync pasa `commit()` / `rollback()` correctamente.
  - `db.session_factory` retorna el wrapper (en modo test) o el engine async (en prod).

## Documentación a actualizar

- `docs/technical/ARCHITECTURE.md` — añadir § "Dual engine pattern
  (prod async, tests sync)" + diagrama.
- `docs/technical/TESTING.md` — añadir § "Test database engine" +
  nota sobre el wrapper.
- `docs/technical/DEPENDENCIES.md` — verificar que `psycopg2-binary`
  sigue en requirements.txt (ya está, lo confirmamos).
- `PENDING.md` — mover P-1 y P-5 a § Resolved al cerrar.
- `CHANGELOG.md` — append de cada subfase.

## Estimación

- 9.0: 2-3 horas (incluye debug del wrapper).
- 9.1: 15 min (un archivo, ~10 líneas).
- 9.2: 30 min (verificación + docs + PENDING).

**Total**: ~3-4 horas de trabajo concentrado.

## Pre-requisitos

- Ninguno técnico (la infra está lista).
- **Confirmación del operador** de que este workletter se prioriza
  sobre otras tareas pendientes (P-3, P-8).

## Si no se quiere hacer este workletter

**Opción B — Aceptar P-1 como flake permanente**:

1. Documentar P-1 como "accepted, no fix planned" en `PENDING.md`.
2. Añadir pytest `--ignore-glob="*_flake.py"` o marker
   `@pytest.mark.flaky` para saltarse los tests afectados en CI.
3. Actualizar CI para que el suite mode reporte la flake pero
   no falle el build (warning en vez de error).
4. Trade-off: la confianza en CI baja; los tests flake pueden
   esconder regresiones reales.

Esta opción es válida si P-1 no bloquea features futuras. Pero
para un proyecto de trading, **la flake en la persistencia de
risk_state es un agujero de seguridad** — debe cerrarse.

## Decisión

**Recomendación**: ejecutar este workletter (9.0 → 9.1 → 9.2) en
una sesión dedicada. Si no se puede en este turno, abrirlo y
dejar Fase 9.0 parcialmente hecha con la suite en verde para
que el siguiente agente la cierre.

## Historia

- 2026-07-25 — abierto tras 3 intentos fallidos de cerrar P-1 con
  parches en test files. Root cause arquitectónico confirmado.
- 2026-07-25 — **DONE** (Fases 9.0, 9.1, 9.2). Wrapper sync
  (`tests/_support/sync_session.py`) + autouse fixture scoped
  to `test_risk_state_repository.py` que monkeypatchea
  `_DBProxy.session_factory`. Fixture legacy `event_loop`
  removida. Verificación: 5/5 corridas consecutivas con 365
  passed, 0 errores. Cierre formal: P-1 y P-5 movidos a
  `PENDING.md § Resolved`.
