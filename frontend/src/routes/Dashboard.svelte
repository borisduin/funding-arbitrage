<script lang="ts">
  import { onMount, onDestroy } from "svelte";
  import { Wallet, TrendingUp, Activity, Layers, Zap, History, Settings as SettingsIcon } from "lucide-svelte";
  import StatCard from "$lib/components/StatCard.svelte";
  import OpportunitiesTable from "$lib/components/OpportunitiesTable.svelte";
  import TriangularOpportunitiesTable from "$lib/components/TriangularOpportunitiesTable.svelte";
  import TriangularCyclesTable from "$lib/components/TriangularCyclesTable.svelte";
  import SettingsView from "$lib/components/SettingsView.svelte";
  import TriangularScannerControl from "$lib/components/TriangularScannerControl.svelte";
  import PositionsPanel from "$lib/components/PositionsPanel.svelte";
  import ConfirmDialog from "$lib/components/ConfirmDialog.svelte";
  import { createOpportunitiesStore } from "$lib/stores/opportunities";
  import { createTriangularOpportunitiesStore, createTriangularCyclesStore } from "$lib/stores/triangular";
  import { api } from "$lib/api";
  import { useT, locale } from "$lib/i18n";
  import type { Opportunity, Position, Trade } from "$lib/types";

  // ---- Tab state (Fase 8.6) ----
  type ActiveTab = "funding" | "triangular" | "cycles" | "settings";
  let activeTab: ActiveTab = "funding";

  function setTab(t: ActiveTab): void {
    activeTab = t;
  }

  const t = useT();
  $: tick = $locale;
  const oppStore = createOpportunitiesStore(50);
  const triOppStore = createTriangularOpportunitiesStore(50);
  const triCyclesStore = createTriangularCyclesStore();
  let positions: Position[] = [];
  let trades: Trade[] = [];
  let selectedOpp: Opportunity | null = null;
  let confirmOpen = false;
  let confirmError: string | null = null;
  let closing = false;
  let notional = 600;
  let entryPriceLong: string = "";   // user-entered mark price for the long leg
  let entryPriceShort: string = "";  // user-entered mark price for the short leg
  let lastFlash: { id: string; ts: number } | null = null;

  $: ({ items: opportunities, connection, lastEventAt } = $oppStore);
  $: ({ items: triOpps } = $triOppStore);
  $: ({ items: triCycles } = $triCyclesStore);

  onMount(() => {
    const wsProto = window.location.protocol === "https:" ? "wss:" : "ws:";
    const wsBase = `${wsProto}//${window.location.host}`;
    oppStore.start(`${wsBase}/ws/opportunities`);
    // Triangular opportunities: live WS (Fase 8.7). Cycles stay on
    // 5s polling because they're an audit-trail view, not a ticker.
    triOppStore.start(`${wsBase}/ws/triangular-opportunities`);
    triOppStore.refresh();
    triCyclesStore.refresh();
    refreshPositions();
    refreshTrades();

    const triCyclesRefresh = window.setInterval(() => {
      triCyclesStore.refresh();
    }, 5000);
    return () => window.clearInterval(triCyclesRefresh);
  });
  onDestroy(() => {
    oppStore.stop();
    triOppStore.stop();
  });

  async function refreshPositions(): Promise<void> { positions = await api.listOpenPositions(); }
  async function refreshTrades(): Promise<void> { trades = await api.listTrades(20); }

  function bestApr(): number {
    return opportunities.length ? Math.max(...opportunities.map((o) => o.net_apr_pct)) : 0;
  }
  function totalFundingCollected(): number {
    return positions.reduce((s, p) => s + p.funding_collected, 0) + trades.reduce((s, t) => s + t.funding_collected, 0);
  }
  function totalPnl(): number {
    return positions.reduce((s, p) => s + p.unrealized_pnl, 0) + trades.reduce((s, t) => s + t.realized_pnl, 0);
  }

  // FIX: open the modal on row click (was never set to true before).
  // Reset entry-price inputs each time so a fresh opp gets fresh inputs.
  function cancelConfirm(): void { confirmOpen = false; selectedOpp = null; confirmError = null; }

    let markPrices: { long: import("$lib/types").MarkPriceSnapshot | null; short: import("$lib/types").MarkPriceSnapshot | null } | null = null;

  async function onSelectOpp(opp: Opportunity): Promise<void> {
    selectedOpp = opp;
    entryPriceLong = "";
    entryPriceShort = "";
    confirmError = null;
    markPrices = null;
    confirmOpen = true;
    // Best-effort: fetch live mark prices from the venue. Never blocks the modal.
    try {
      const mp = await api.getMarkPrices({
        long_venue: opp.long_venue,
        short_venue: opp.short_venue,
        symbol: opp.long_symbol,
      });
      markPrices = { long: mp.long, short: mp.short };
      // Prefill the inputs from the live reference price:
      //   long  leg (we BUY at ask  -> conservative) -> use ask, fallback last, fallback mark.
      //   short leg (we SELL at bid -> conservative) -> use bid, fallback last, fallback mark.
      entryPriceLong = String(
        mp.long?.ask ?? mp.long?.last ?? mp.long?.mark ?? mp.long?.reference_price ?? ""
      );
      entryPriceShort = String(
        mp.short?.bid ?? mp.short?.last ?? mp.short?.mark ?? mp.short?.reference_price ?? ""
      );
    } catch (e) {
      markPrices = null;
    }
  }

  function fmtPrice(n: number | null | undefined): string {
    if (n == null || !Number.isFinite(n)) return "—";
    if (n >= 1) return n.toLocaleString("en-US", { maximumFractionDigits: 4 });
    return n.toFixed(8);
  }

  function parsePrice(s: string): number | null {
    const n = Number(s);
    if (!Number.isFinite(n) || n <= 0) return null;
    return n;
  }

  // Build the request payload from user input. Returns null + sets
  // confirmError if inputs are missing or invalid.
  function buildRequest(): {
    asset: string; long_venue: string; short_venue: string; notional_usd: number;
    entry_price_long?: number; entry_price_short?: number;
  } | null {
    if (!selectedOpp) return null;
    const long = parsePrice(entryPriceLong);
    const short = parsePrice(entryPriceShort);
    if (long === null) {
      confirmError = "Entry price (long) is required and must be > 0";
      return null;
    }
    if (short === null) {
      confirmError = "Entry price (short) is required and must be > 0";
      return null;
    }
    return {
      asset: selectedOpp.asset,
      long_venue: selectedOpp.long_venue,
      short_venue: selectedOpp.short_venue,
      notional_usd: notional,
      entry_price_long: long,
      entry_price_short: short,
    };
  }

  async function confirmAndExecute(): Promise<void> {
    if (!selectedOpp) return;
    const req = buildRequest();
    if (!req) return;  // confirmError is already set
    closing = true;
    confirmError = null;
    try {
      const preview = await api.previewOrder(req);
      if (!preview.approved) {
        confirmError = preview.reason;
        return;
      }
      const result = await api.executeOrder({ ...req, confirmation: "CONFIRM" });
      if (result.success) {
        lastFlash = { id: result.position_id ?? "ok", ts: Date.now() };
        confirmOpen = false;
        selectedOpp = null;
        await refreshPositions();
      } else {
        confirmError = result.error ?? "execution failed";
      }
    } catch (e) {
      confirmError = (e instanceof Error) ? e.message : String(e);
    } finally {
      closing = false;
    }
  }
</script>

<svelte:head>
  <title>Dashboard · Arbitrage</title>
</svelte:head>

<div class="px-6 py-5 space-y-5">
  <div class="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-4 gap-4">
    <StatCard label={$t("stat.openPositions")} value={String(positions.length)} icon={Wallet} />
    <StatCard label={$t("stat.opportunities")} value={String(opportunities.length)} icon={TrendingUp}
               delta={opportunities.length ? $t("stat.bestApr", { pct: bestApr().toFixed(1) }) : $t("stat.noDataYet")} />
    <StatCard label={$t("stat.fundingCollected")} value={"$" + totalFundingCollected().toFixed(2)} icon={Layers} />
    <StatCard label={$t("stat.totalPnl")} value={"$" + totalPnl().toFixed(2)} icon={Activity}
               trend={totalPnl() >= 0 ? "up" : "down"}
               delta={lastEventAt ? $t("stat.lastEvent", { sec: Math.max(0, Math.floor((Date.now() - lastEventAt) / 1000)) }) : $t("stat.idleLast")} />
  </div>

  <!-- Tab bar (Fase 8.6) -->
  <div role="tablist" aria-label="Opportunity types"
       class="flex items-center gap-1 border-b border-border">
    <button
      role="tab"
      data-testid="tab-funding"
      aria-selected={activeTab === "funding"}
      on:click={() => setTab("funding")}
      class="px-4 py-2 text-sm font-medium flex items-center gap-2 border-b-2 transition-colors {activeTab === 'funding' ? 'border-accent text-text' : 'border-transparent text-text-muted hover:text-text'}"
    >
      <TrendingUp size={14} />
      {$t("tabs.funding")}
    </button>
    <button
      role="tab"
      data-testid="tab-triangular"
      aria-selected={activeTab === "triangular"}
      on:click={() => setTab("triangular")}
      class="px-4 py-2 text-sm font-medium flex items-center gap-2 border-b-2 transition-colors {activeTab === 'triangular' ? 'border-accent text-text' : 'border-transparent text-text-muted hover:text-text'}"
    >
      <Zap size={14} />
      {$t("tabs.triangular")}
    </button>
    <button
      role="tab"
      data-testid="tab-cycles"
      aria-selected={activeTab === "cycles"}
      on:click={() => setTab("cycles")}
      class="px-4 py-2 text-sm font-medium flex items-center gap-2 border-b-2 transition-colors {activeTab === 'cycles' ? 'border-accent text-text' : 'border-transparent text-text-muted hover:text-text'}"
    >
      <History size={14} />
      {$t("tabs.cycles")}
    </button>
    <button
      role="tab"
      data-testid="tab-settings"
      aria-selected={activeTab === "settings"}
      on:click={() => setTab("settings")}
      class="px-4 py-2 text-sm font-medium flex items-center gap-2 border-b-2 transition-colors {activeTab === 'settings' ? 'border-accent text-text' : 'border-transparent text-text-muted hover:text-text'}"
    >
      <SettingsIcon size={14} />
      Settings
    </button>
  </div>

  <div class="grid grid-cols-1 lg:grid-cols-3 gap-4">
    <div class="lg:col-span-2">
      {#if activeTab === "funding"}
        <div data-testid="panel-funding">
          <OpportunitiesTable items={opportunities} onSelect={onSelectOpp} />
        </div>
      {:else if activeTab === "triangular"}
        <div data-testid="panel-triangular">
          <TriangularScannerControl />
          <TriangularOpportunitiesTable items={triOpps} />
        </div>
      {:else if activeTab === "settings"}
        <div data-testid="panel-settings">
          <SettingsView />
        </div>
      {:else}
        <div data-testid="panel-cycles">
          <TriangularCyclesTable items={triCycles} />
        </div>
      {/if}
    </div>
    <div>
      <PositionsPanel positions={positions} onClose={() => { /* Fase 5+: wire to reconciler */ }} />
    </div>
  </div>
</div>

{#if selectedOpp}
  <div class="fixed inset-0 z-50 flex items-center justify-center p-4 bg-black/50 backdrop-blur-sm" on:click|self={cancelConfirm} role="dialog" aria-modal="true">
    <div class="w-full max-w-md rounded-2xl border border-border bg-surface shadow-2xl">
      <div class="flex items-center justify-between px-5 py-3 border-b border-border">
        <h3 class="text-sm font-semibold text-text">{$t("confirm.title", { asset: selectedOpp.asset })}</h3>
        <button on:click={cancelConfirm} class="p-1 rounded-md text-text-muted hover:text-text" aria-label="Close">
          ✕
        </button>
      </div>
      <div class="px-5 py-4 space-y-3 text-sm text-text-muted">
        <p>{$t("confirm.body", { long: selectedOpp.long_venue, short: selectedOpp.short_venue, notional: String(notional) })}</p>
        {#if markPrices}
          <div class="rounded-md border border-border bg-bg/40 px-3 py-2 text-xs space-y-1" data-testid="mark-prices">
            <div class="text-text-muted uppercase tracking-wide">Live reference prices</div>
            <div class="flex flex-wrap gap-x-4 gap-y-1">
              <span class="text-text-muted">{selectedOpp.long_venue}</span>
              <span class="tabular text-text">last {fmtPrice(markPrices.long?.last)}</span>
              <span class="tabular text-text">bid {fmtPrice(markPrices.long?.bid)}</span>
              <span class="tabular text-text">ask {fmtPrice(markPrices.long?.ask)}</span>
              {#if markPrices.long?.mark != null}
                <span class="tabular text-accent">mark {fmtPrice(markPrices.long?.mark)}</span>
              {/if}
            </div>
            <div class="flex flex-wrap gap-x-4 gap-y-1">
              <span class="text-text-muted">{selectedOpp.short_venue}</span>
              <span class="tabular text-text">last {fmtPrice(markPrices.short?.last)}</span>
              <span class="tabular text-text">bid {fmtPrice(markPrices.short?.bid)}</span>
              <span class="tabular text-text">ask {fmtPrice(markPrices.short?.ask)}</span>
              {#if markPrices.short?.mark != null}
                <span class="tabular text-accent">mark {fmtPrice(markPrices.short?.mark)}</span>
              {/if}
            </div>
            <div class="text-[10px] text-text-muted">Inputs pre-filled from ask (long) / bid (short). Adjust if needed.</div>
          </div>
        {/if}
        <div class="grid grid-cols-2 gap-2">
          <label class="block">
            <span class="block text-xs text-text-muted mb-1">Entry price (long) — {selectedOpp.long_venue}</span>
            <input type="number" step="any" min="0" placeholder="e.g. 60000" data-testid="entry-long"
                   bind:value={entryPriceLong}
                   class="w-full px-2.5 py-1.5 rounded-md bg-bg border border-border text-text text-sm focus:border-accent focus:outline-none" />
          </label>
          <label class="block">
            <span class="block text-xs text-text-muted mb-1">Entry price (short) — {selectedOpp.short_venue}</span>
            <input type="number" step="any" min="0" placeholder="e.g. 60010" data-testid="entry-short"
                   bind:value={entryPriceShort}
                   class="w-full px-2.5 py-1.5 rounded-md bg-bg border border-border text-text text-sm focus:border-accent focus:outline-none" />
          </label>
        </div>
        <label class="block">
          <span class="block text-xs text-text-muted mb-1">Notional (USD)</span>
          <input type="number" step="any" min="0" bind:value={notional} data-testid="notional"
                 class="w-full px-2.5 py-1.5 rounded-md bg-bg border border-border text-text text-sm focus:border-accent focus:outline-none" />
        </label>
        {#if confirmError}
          <p class="text-danger text-xs" data-testid="confirm-error">{confirmError}</p>
        {/if}
      </div>
      <div class="flex items-center justify-end gap-2 px-5 py-3 border-t border-border">
        <button on:click={cancelConfirm} class="px-3 py-1.5 rounded-md text-xs text-text-muted hover:text-text">{$t("confirm.cancel")}</button>
        <button on:click={confirmAndExecute} disabled={closing} data-testid="confirm-cta"
                class="px-3 py-1.5 rounded-md text-xs font-medium bg-accent text-white disabled:opacity-50">
          {closing ? "..." : $t("confirm.confirm")}
        </button>
      </div>
    </div>
  </div>
{/if}

{#if lastFlash}
  <div class="fixed bottom-4 left-1/2 -translate-x-1/2 rounded-full border border-success/40 bg-success/10 text-success px-4 py-2 text-sm" data-testid="position-flash">
    ✓ Position {lastFlash.id.slice(0, 8)} opened
  </div>
{/if}
