# PROJECT STATE

> **ESTADO VIVO** — este archivo cambia CADA turno.
> Léelo antes de tocar código. Actualízalo al cerrar el turno.
> Append-only para el histórico: `git log -- PROJECT_STATE.md`.
>
> Para el "por qué" de cada cambio: [`CHANGELOG.md`](CHANGELOG.md).
> Para la deuda pendiente: [`PENDING.md`](PENDING.md).

---

## Estado al cierre del turno de workflow (2026-07-25)

**Fecha**: 2026-07-25
**Sesión ID**: 20260725_043535_31bde7
**Turno**: workflow-reforzado (tras cierre-de-ciclo del mismo día)
**Operador**: Boris (sesión vía Hermes TUI, profile `arbitraje-dev`)

### Resumen ejecutivo

El cierre-de-ciclo del mismo día dejó el proyecto en estado operativo
pero el operador detectó un patrón problemático: bugs reintroducidos,
archivos borrados sin verificar, código que se rompía en lote. Pedido
explícito: "fortalece el proceso de desarrollo, manteniendo un hilo
conductivo, una documentación exacta del status del proyecto, que
permita controlar el impacto de los cambios."

Plan A ejecutado: 4 workflow docs (SOUL.md, PROJECT_STATE.md,
CHANGELOG.md, PENDING.md) + 1 skill (`funding-arbitrage-edit-protocol`)
+ 1 hard rule en el SOUL.md del profile. Sin duplicación, sin código
nuevo tocado.

### Lo que ESTÁ hecho y verificado

- [x] **Workflow docs del proyecto** — 4 archivos en `funding-arbitrage/`
      raíz: `SOUL.md` (índice), `PROJECT_STATE.md` (estado vivo), `CHANGELOG.md`
      (histórico), `PENDING.md` (deuda, 8 issues).
- [x] **Skill** — `funding-arbitrage-edit-protocol` en
      `~/.hermes/profiles/arbitraje-dev/skills/arbitraje/`,
      268 líneas, codifica los 4 anti-patrones + procedimiento de 7 pasos.
- [x] **Hard rule en SOUL.md del profile** — sección
      "Hard rule: project-level SOUL.md is MANDATORY for code-touching
      turns" añadida al final. Apunta a los 4 workflow docs del
      proyecto sin duplicar contenido.
- [x] **Pointer table actualizado** — Bootstrap quick-reference del
      SOUL.md del profile ahora incluye la fila del project-level
      SOUL.md (drift menor corregido en este turno).
- [x] **CHANGELOG append** — nueva entrada para este turno de workflow
      (cambios no-código).
- [x] **PROJECT_STATE reescrito** — este archivo.

### Lo que está ABIERTO (deuda heredada, sin cambios)

| ID | Severidad | Descripción | Estado |
|---|---|---|---|
| P-1 | media | Flake asyncpg en suite completa | open (fix propuesto listo) |
| P-2 | baja | Live triangular connector (Fase 9+) | roadmap |
| P-3 | baja | `funding_service.py` stub 0% coverage | open |
| P-4 | baja | mypy no en CI | accepted |
| P-5 | media | `event_loop` fixture deprecation | open (relacionado P-1) |
| P-6 | aceptada | live_providers 32% (testnet-only) | accepted |
| P-7 | baja | docker-compose.dev.yml no en repo | open |
| P-8 | baja | REDIS_OPPORTUNITY_TTL=30 puede ser corto | open |

### Archivos modificados en este turno de workflow

- `opt/data/profiles/arbitraje-dev/SOUL.md` — añadidos:
  1. Fila en el pointer table (línea 16): "Project-level SOUL.md
     (funding-arbitrage) — CANONICAL source of truth for that project".
  2. Sección `## Hard rule: project-level SOUL.md is MANDATORY for
     code-touching turns` al final del archivo, con procedimiento
     de 7 pasos y receta de verificación.

### Verificación final de este turno

- `test -f funding-arbitrage/SOUL.md` → ✓ (152 líneas)
- `test -f funding-arbitrage/PROJECT_STATE.md` → ✓ (155 → 158 líneas,
  este turno)
- `test -f funding-arbitrage/CHANGELOG.md` → ✓ (132 → 142 líneas,
  append este turno)
- 2026-07-25 — P-1-attempt-2-and-3 (turno anterior): dos intentos más de
  opción (c) refactor, ambos revertidos. Estado de código idéntico
  al inicio del día. P-1 sigue abierto, confirmado como requiere
  workletter dedicado (Fase 9.0+).
- 2026-07-25 — P-7-confirmed + Workletter-9.0 (turno anterior): P-7 cerrado
  (docker-compose.dev.yml ya estaba en el árbol), workletter Fase 9.0
  abierto en `docs/technical/WORKLETTER-9.0-models-refactor.md` con
  3 sub-fases (9.0/9.1/9.2). Estimación 3-4h para cerrar P-1 y P-5.
- 2026-07-25 — Fase-9.0-partial (turno anterior): implementado sync
  wrapper + fixture autouse en conftest. test_risk_state_repository
  10/10 aislado, suite 364 passed + 1 error (de 9 failed + 1 error).
  Progreso 90%; el error residual cierra con Fase 9.1.
- 2026-07-25 — Fase-9.1-cierre (turno anterior): eliminado event_loop
  legacy de test_risk_state_repository.py. **365 passed, 0 errors,
  0 flakes, 0 deprecation warnings** en 5 corridas consecutivas
  del suite completa. **P-1 + P-5 oficialmente cerrados**.
  Workletter Fase 9.0 cerrado completo (9.0 + 9.1 + 9.2).
  PENDINGS abiertos restantes: P-2, P-3, P-4, P-6, P-8, P-9.
- 2026-07-25 — live-ready-funding (este turno): A1 (funding_service
  eliminado, P-3 cerrado) + A2 (live_executor retorna position.id) +
  A3 (reconciler propaga fees_paid de Order rows). Docs D1+D2+D3
  actualizados. Suite sigue 365/365 verde. Quedan P-11 (ATR live
  en live_providers) y P-12 (testnet real validation) como gaps
  para llevar a mainnet.

### Próximo paso recomendado (al retomar)

**Orden de prioridad**:

1. **Fase 9.0** (workletter dedicado, ~3-4h). Cierra P-1 y P-5
   definitivamente. **Es la única forma robusta** de cerrar P-1;
   los 3 intentos de parches en tests están revertidos y
   documentados en PENDING.md.
2. P-3 (`funding_service.py` implementar o eliminar).
3. P-8 (decidir `REDIS_OPPORTUNITY_TTL`).
4. P-4, P-2, P-6: roadmap, no urgentes.
5. **P-9 (nuevo)**: indent error en `docker-compose.dev.yml:167`
   (`tri-scanner:` está dentro de `frontend` service). Solo
   afecta `--profile tri-scanner up`. Fix: 2 espacios de
   indent en la línea 167.

**Si la próxima tarea NO es continuar código** (ej: spec, research,
o solo consultas), se puede saltar este orden de prioridad y
responder a lo pedido.

### Contexto del entorno (para el próximo agente)

- **Host del proyecto**: `server03` (192.168.1.66) — Docker daemon,
  NFS export del workspace, contenedores `arbitrage-backend` y
  `arbitrage-frontend` corriendo (healthy).
- **Postgres**: `server02` (192.168.1.65) en container `postgres`,
  DB `arbitrage`.
- **Redis**: `server03` container `redis-cache`, port 6379.
- **Hermes container**: el LLM runtime. NO tiene Docker daemon.
  SIEMPRE docker via `ssh borisduin@server03 'docker ...'`.
- **Topología completa**: skill `arbitraje-server-topology` (carga
  obligatoria si se va a tocar Docker).

### Convenciones de este proyecto (recordatorio)

- **DRY_RUN=true default.** Live mode requiere confirmación
  explícita del operador.
- **R1-R9 risk rules** inmutables (BrokeBot port). Ver `SOUL.md` §
  Project facts.
- **Test battery**: suite completa solo al cierre de workletter,
  NO por subfase. Targeted tests por subfase.
- **No git repo** confirmado: el proyecto se versiona por timestamp
  del `PROJECT_STATE.md` y diff manual.
- **Workflow docs son contratos**: el SOUL.md del profile obliga a
  leerlos. El edit-protocol skill obliga a seguirlos.

### Historial de turnos (este archivo, append por turno)

- 2026-07-25 — cierre-de-ciclo (ver CHANGELOG.md § cierre-de-ciclo):
  14 fixes + 1 archivo eliminado + 9 docs + 1 .env corregido.
- 2026-07-25 — workflow-reforzado (turno anterior): 4 workflow docs
  + 1 skill + 1 hard rule en SOUL.md del profile.
- 2026-07-25 — P-1-failed (turno anterior): intento de cerrar P-1 con
  modern pytest-asyncio API falló; rollback completo.
- 2026-07-25 — P-1-attempt-2-and-3 (este turno): dos intentos más de
  opción (c) refactor, ambos revertidos. Estado de código idéntico
  al inicio del día. P-1 sigue abierto, confirmado como requiere
  workletter dedicado (Fase 9.0+).
