/**
 * Tiny i18n store. EN/ES, persisted to localStorage. No external dep.
 *
 * Use: const t = getT(); t("opportunities.title") -> "Live Opportunities" (en) or "Oportunidades en vivo" (es)
 *      t("greeting", { name: "Ana" }) -> "Hola, Ana"
 *      const { locale, setLocale } = getI18n(); setLocale("en").
 */

import { writable, get, type Readable } from "svelte/store";

export type Locale = "en" | "es";
export const AVAILABLE_LOCALES: ReadonlyArray<Locale> = ["en", "es"];

const STORAGE_KEY = "arbitraje.locale";

type Dict = Record<string, string>;

const en: Dict = {
  "app.title": "Arbitrage Console",
  "app.subtitle": "Funding-rate delta-neutral strategy",
  "app.refresh": "Refresh",
  "app.dryRunBadge": "DRY_RUN=true · paper trading only",
  "app.footerTag": "funding-arbitrage · Fase 5",

  "nav.dashboard": "Dashboard",

  "backtest.title": "Backtest",
  "backtest.disclaimer": "Synthetic replay of persisted opportunities. Numbers are NOT live PnL; they reflect what the system WOULD have earned if every signal was entered at detection and held for the configured window.",
  "backtest.days": "Days back",
  "backtest.hold_hours": "Hold (h)",
  "backtest.slippage_pct": "Slippage %",
  "backtest.fee_pct": "Fee %",
  "backtest.notional_usd": "Notional USD",
  "backtest.total_pnl": "Total PnL",
  "backtest.trades": "Trades",
  "backtest.avg_pnl": "Avg PnL / trade",
  "backtest.max_dd": "Max drawdown",
  "backtest.empty": "No backtest loaded yet.",
  "backtest.truncated": "Showing first {shown} of {total} trades.",
  "backtest.col.asset": "Asset",
  "backtest.col.venues": "Long / Short",
  "backtest.col.entered": "Entered",
  "backtest.col.net_apr": "Net APR",
  "backtest.col.pnl": "Synthetic PnL",

  "connection.idle": "offline",
  "connection.connecting": "connecting",
  "connection.open": "live",
  "connection.retrying": "reconnecting",
  "connection.error": "error",

  "stat.openPositions": "Open positions",
  "stat.opportunities": "Opportunities",
  "stat.fundingCollected": "Funding collected",
  "stat.totalPnl": "Total PnL",
  "stat.bestApr": "best {pct}% APR",
  "stat.noDataYet": "no data yet",
  "stat.lastEvent": "last event {sec}s ago",
  "stat.idleLast": "idle",

  "opportunities.title": "Live Opportunities",
  "opportunities.count": "({count})",
  "opportunities.hint": "click row for details",
  "opportunities.empty": "no opportunities yet",
  "opportunities.col.asset": "Asset",
  "opportunities.col.long": "Long",
  "opportunities.col.short": "Short",
  "opportunities.col.netApr": "Net APR",
  "opportunities.col.spread": "Spread",
  "opportunities.col.minVol": "Min Vol",
  "opportunities.col.status": "Status",
  "opportunities.col.detected": "Detected",

  "triOpportunities.title": "Triangular Cycles",
  "triOpportunities.count": "({count})",
  "triOpportunities.hint": "<1s execution · leg-break protected",
  "triOpportunities.empty": "no cycles yet",
  "triOpportunities.col.legs": "Legs (same venue)",
  "triOpportunities.col.venue": "Venue",
  "triOpportunities.col.edge": "Edge",
  "triOpportunities.col.size": "Size",
  "triOpportunities.col.status": "Status",
  "triOpportunities.col.detected": "Detected",

  "triCycles.title": "Executed Triangular Cycles",
  "triCycles.count": "({count})",
  "triCycles.hint": "3 legs grouped by cycle tag",
  "triCycles.empty": "no executed cycles yet",
  "triCycles.col.tag": "Cycle",
  "triCycles.col.venue": "Venue",
  "triCycles.col.legs": "Legs",
  "triCycles.col.totalQty": "Total Qty",
  "triCycles.col.filledAt": "Filled",

  "tabs.funding": "Funding spread",
  "tabs.triangular": "Triangular (sub-second)",
  "tabs.cycles": "Cycles (filled)",

  "positions.title": "Open Positions",
  "positions.count": "({count})",
  "positions.empty": "no open positions",
  "positions.subtitle": "qty {qty} · opened {when} · collected {collected}",
  "positions.close": "Close position",

  "confirm.title": "Execute {asset} delta-neutral",
  "confirm.body": "This will open a paper {long} LONG and {short} SHORT for ${notional} notional. Type CONFIRM to proceed (or click Cancel).",
  "confirm.confirm": "CONFIRM",
  "confirm.cancel": "Cancel",

  "lang.en": "EN",
  "lang.es": "ES",
};

const es: Dict = {
  "app.title": "Consola de Arbitraje",
  "app.subtitle": "Estrategia delta-neutral con funding-rate",
  "app.refresh": "Recargar",
  "app.dryRunBadge": "DRY_RUN=true · solo paper trading",
  "app.footerTag": "funding-arbitrage · Fase 5",

  "nav.dashboard": "Panel",

  "backtest.title": "Backtest",
  "backtest.disclaimer": "Replay sintético de oportunidades persistidas. Los números NO son PnL real; reflejan lo que el sistema HABRÍA ganado si cada señal se hubiese ejecutado al detectarla y mantenido la ventana configurada.",
  "backtest.days": "Días atrás",
  "backtest.hold_hours": "Hold (h)",
  "backtest.slippage_pct": "Slippage %",
  "backtest.fee_pct": "Comisión %",
  "backtest.notional_usd": "Notional USD",
  "backtest.total_pnl": "PnL total",
  "backtest.trades": "Trades",
  "backtest.avg_pnl": "PnL prom. / trade",
  "backtest.max_dd": "Drawdown máx.",
  "backtest.empty": "Sin backtest cargado.",
  "backtest.truncated": "Mostrando primeros {shown} de {total} trades.",
  "backtest.col.asset": "Asset",
  "backtest.col.venues": "Long / Short",
  "backtest.col.entered": "Entrada",
  "backtest.col.net_apr": "Net APR",
  "backtest.col.pnl": "PnL sintético",

  "connection.idle": "sin conexión",
  "connection.connecting": "conectando",
  "connection.open": "en vivo",
  "connection.retrying": "reconectando",
  "connection.error": "error",

  "stat.openPositions": "Posiciones abiertas",
  "stat.opportunities": "Oportunidades",
  "stat.fundingCollected": "Funding acumulado",
  "stat.totalPnl": "PnL total",
  "stat.bestApr": "mejor {pct}% APR",
  "stat.noDataYet": "sin datos",
  "stat.lastEvent": "último evento hace {sec}s",
  "stat.idleLast": "inactivo",

  "opportunities.title": "Oportunidades en vivo",
  "opportunities.count": "({count})",
  "opportunities.hint": "clic en la fila para detalles",
  "opportunities.empty": "sin oportunidades aún",
  "opportunities.col.asset": "Activo",
  "opportunities.col.long": "Largo",
  "opportunities.col.short": "Corto",
  "opportunities.col.netApr": "APR neto",
  "opportunities.col.spread": "Spread",
  "opportunities.col.minVol": "Vol mín",
  "opportunities.col.status": "Estado",
  "opportunities.col.detected": "Detectado",

  "triOpportunities.title": "Ciclos triangulares",
  "triOpportunities.count": "({count})",
  "triOpportunities.hint": "ejecución <1s · leg-break protegido",
  "triOpportunities.empty": "sin ciclos aún",
  "triOpportunities.col.legs": "Tramos (mismo venue)",
  "triOpportunities.col.venue": "Venue",
  "triOpportunities.col.edge": "Edge",
  "triOpportunities.col.size": "Tamaño",
  "triOpportunities.col.status": "Estado",
  "triOpportunities.col.detected": "Detectado",

  "triCycles.title": "Ciclos triangulares ejecutados",
  "triCycles.count": "({count})",
  "triCycles.hint": "3 tramos agrupados por tag de ciclo",
  "triCycles.empty": "sin ciclos ejecutados aún",
  "triCycles.col.tag": "Ciclo",
  "triCycles.col.venue": "Venue",
  "triCycles.col.legs": "Tramos",
  "triCycles.col.totalQty": "Cant total",
  "triCycles.col.filledAt": "Ejecutado",

  "tabs.funding": "Funding spread",
  "tabs.triangular": "Triangular (sub-segundo)",
  "tabs.cycles": "Ciclos (ejecutados)",

  "positions.title": "Posiciones abiertas",
  "positions.count": "({count})",
  "positions.empty": "sin posiciones abiertas",
  "positions.subtitle": "cant {qty} · abierta {when} · acumulado {collected}",
  "positions.close": "Cerrar posición",

  "confirm.title": "Ejecutar {asset} delta-neutral",
  "confirm.body": "Esto abrirá un LONG paper en {long} y un SHORT paper en {short} por ${notional} nominal. Escribe CONFIRM para continuar (o clic en Cancelar).",
  "confirm.confirm": "CONFIRM",
  "confirm.cancel": "Cancelar",

  "lang.en": "EN",
  "lang.es": "ES",
};

const DICTS: Record<Locale, Dict> = { en, es };

function isLocale(s: string | null): s is Locale {
  return s === "en" || s === "es";
}

function detectInitial(): Locale {
  if (typeof window === "undefined") return "en";
  const saved = window.localStorage?.getItem(STORAGE_KEY);
  if (isLocale(saved)) return saved;
  const nav = window.navigator?.language?.toLowerCase() ?? "en";
  return nav.startsWith("es") ? "es" : "en";
}

export interface I18n {
  locale: Readable<Locale>;
  setLocale: (l: Locale) => void;
  t: (key: string, vars?: Record<string, string | number>) => string;
  available: ReadonlyArray<Locale>;
}

export function createI18n(initial: Locale = detectInitial()): I18n {
  const locale = writable<Locale>(initial);
  function setLocale(l: Locale): void {
    locale.set(l);
    if (typeof window !== "undefined") {
      try { window.localStorage?.setItem(STORAGE_KEY, l); } catch { /* ignore */ }
    }
  }
  function t(key: string, vars?: Record<string, string | number>): string {
    const dict = DICTS[get(locale)];
    let template = dict[key] ?? DICTS.en[key] ?? key;
    if (vars) {
      for (const [k, v] of Object.entries(vars)) {
        template = template.split("{" + k + "}").join(String(v));
      }
    }
    return template;
  }
  return { locale: { subscribe: locale.subscribe }, setLocale, t, available: AVAILABLE_LOCALES };
}

// Module-level singleton for the typical "one i18n per app" case.
let singleton: I18n | null = null;
export function getI18n(): I18n {
  if (!singleton) singleton = createI18n();
  return singleton;
}

/** Reactive locale store. Components can use `$locale` directly. */
export const locale: Readable<Locale> = { subscribe: (run) => getI18n().locale.subscribe(run) };


/**
 * Returns a Svelte `Readable<(key, vars?) => string>` so that templates
 * using `$t("foo")` re-render when the locale changes. Each call to the
 * yielded function reads the locale *captured at derivation time*, which
 * is fresh on every locale change.
 */
import { derived } from "svelte/store";

export function useT(): Readable<(key: string, vars?: Record<string, string | number>) => string> {
  return derived(locale, ($current) => (key: string, vars?: Record<string, string | number>): string => {
    const dict = DICTS[$current];
    let template = dict[key] ?? DICTS.en[key] ?? key;
    if (vars) {
      for (const [k, v] of Object.entries(vars)) {
        template = template.split("{" + k + "}").join(String(v));
      }
    }
    return template;
  });
}
