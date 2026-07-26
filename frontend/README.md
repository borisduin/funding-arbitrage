# Arbitraje · Frontend

Svelte 4 + Vite 5 + TypeScript + Tailwind 3 + lucide-svelte.
Tested with Vitest + @testing-library/svelte (jsdom).

## Develop

```bash
npm install
npm run dev          # http://localhost:5173 (proxies /api + /ws to the backend)
npm run test         # vitest run
npm run typecheck    # tsc --noEmit
```

The dev server expects the backend at `http://arbitrage-backend:8000`
(see `vite.config.ts` `server.proxy`).

## Build for production

```bash
npm run build        # outputs dist/
```

Served by nginx in the Docker image (multi-stage `Dockerfile`).

## Architecture

- `lib/api.ts` — typed fetch wrappers (`/api/opportunities`, `/api/positions`,
  `/api/orders/preview`, `/api/orders/execute`).
- `lib/ws.ts` — `WsClient` reconnect-aware WebSocket client.
- `lib/stores/opportunities.ts` — Svelte store: initial `GET` + live WS
  ingestion, dedup by `id`, sorted desc, capped at `maxItems`.
- `lib/components/*` — `Pill`, `StatCard`, `AppHeader`, `OpportunitiesTable`,
  `PositionsPanel`, `ConfirmDialog`.
- `routes/Dashboard.svelte` — 4 stat cards + opportunities + positions + CONFIRM
  flow.
- `App.svelte` — header + nav + footer.

## Why lucide-svelte (not reicon)?

`reicon` is not published as an npm package, has no CDN, and no releases —
not viable for a production dashboard. `lucide-svelte@0.453.0` is MIT,
~1000 icons, tree-shakeable, geometrically consistent. Migration to
`@lucide/svelte@1.x` requires Svelte 5 (out of scope for Fase 5).
