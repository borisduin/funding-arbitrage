<script lang="ts">
  /**
   * Backtest viewer (Fase 9.7).
   * Renders a synthetic backtest replay against persisted Opportunities.
   * Knobs: since/until/hold_hours/slippage/fee/notional.
   */
  import { onMount } from "svelte";
  import { useT, locale } from "$lib/i18n";

  type Summary = {
    total_pnl_usd: number;
    n_trades: number;
    n_wins: number;
    n_losses: number;
    win_rate: number;
    avg_pnl_usd: number;
    max_drawdown_usd: number;
  };

  type Trade = {
    id: string;
    asset: string;
    long_venue: string;
    short_venue: string;
    entered_at: string;
    exited_at: string;
    notional_usd: number;
    net_apr_pct: number;
    synthetic_pnl_usd: number;
    exit_reason: string;
  };

  type Result = {
    since: string;
    until: string;
    hold_hours: number;
    slippage_pct: number;
    fee_pct: number;
    n_trades: number;
    summary: Summary;
    trades: Trade[];
  };

  const t = useT();
  $: tick = $locale;

  // Defaults: last 7 days, 8h hold, 0.05% slippage, 0.10% fee, $100 notional.
  let days = 7;
  let holdHours = 8;
  let slippagePct = 0.05;
  let feePct = 0.10;
  let notionalUsd = 100;

  let result: Result | null = null;
  let loading = false;
  let error: string | null = null;

  function isoDaysAgo(n: number): string {
    const d = new Date();
    d.setUTCDate(d.getUTCDate() - n);
    return d.toISOString();
  }

  function isoNow(): string {
    return new Date().toISOString();
  }

  async function loadBacktest(): Promise<void> {
    loading = true;
    error = null;
    try {
      const params = new URLSearchParams({
        since: isoDaysAgo(days),
        until: isoNow(),
        hold_hours: String(holdHours),
        slippage_pct: String(slippagePct),
        fee_pct: String(feePct),
        notional_usd: String(notionalUsd),
      });
      const res = await fetch(`/backtest/synthetic?${params.toString()}`);
      if (!res.ok) {
        throw new Error(`HTTP ${res.status}`);
      }
      result = (await res.json()) as Result;
    } catch (e) {
      error = e instanceof Error ? e.message : String(e);
      result = null;
    } finally {
      loading = false;
    }
  }

  onMount(loadBacktest);

  function fmtUsd(n: number): string {
    const sign = n < 0 ? "-" : "";
    const abs = Math.abs(n);
    return `${sign}$${abs.toFixed(2)}`;
  }
  function fmtPct(n: number): string {
    return `${(n * 100).toFixed(1)}%`;
  }
</script>

<div class="p-6 space-y-6">
  <header class="flex items-center justify-between">
    <h2 class="text-xl font-semibold">{$t("backtest.title")}</h2>
    <button
      class="px-3 py-2 text-sm rounded bg-accent text-bg hover:opacity-90 disabled:opacity-50"
      disabled={loading}
      on:click={loadBacktest}
      data-testid="backtest-refresh"
    >
      {loading ? $t("common.loading") : $t("common.refresh")}
    </button>
  </header>

  <p class="text-sm text-text-muted">{$t("backtest.disclaimer")}</p>

  <!-- Knobs -->
  <div class="grid grid-cols-2 md:grid-cols-5 gap-3" data-testid="backtest-knobs">
    <label class="flex flex-col text-xs">
      <span class="mb-1 text-text-muted">{$t("backtest.days")}</span>
      <input
        type="number"
        bind:value={days}
        min="1"
        max="365"
        class="bg-bg-elev border border-border rounded px-2 py-1 text-text"
      />
    </label>
    <label class="flex flex-col text-xs">
      <span class="mb-1 text-text-muted">{$t("backtest.hold_hours")}</span>
      <input
        type="number"
        bind:value={holdHours}
        min="1"
        max="168"
        class="bg-bg-elev border border-border rounded px-2 py-1 text-text"
      />
    </label>
    <label class="flex flex-col text-xs">
      <span class="mb-1 text-text-muted">{$t("backtest.slippage_pct")}</span>
      <input
        type="number"
        step="0.01"
        bind:value={slippagePct}
        min="0"
        max="5"
        class="bg-bg-elev border border-border rounded px-2 py-1 text-text"
      />
    </label>
    <label class="flex flex-col text-xs">
      <span class="mb-1 text-text-muted">{$t("backtest.fee_pct")}</span>
      <input
        type="number"
        step="0.01"
        bind:value={feePct}
        min="0"
        max="5"
        class="bg-bg-elev border border-border rounded px-2 py-1 text-text"
      />
    </label>
    <label class="flex flex-col text-xs">
      <span class="mb-1 text-text-muted">{$t("backtest.notional_usd")}</span>
      <input
        type="number"
        bind:value={notionalUsd}
        min="1"
        step="1"
        class="bg-bg-elev border border-border rounded px-2 py-1 text-text"
      />
    </label>
  </div>

  {#if error}
    <div class="border border-danger/40 bg-danger/10 text-danger rounded p-3 text-sm" data-testid="backtest-error">
      {error}
    </div>
  {/if}

  {#if result}
    <!-- Summary cards -->
    <div class="grid grid-cols-2 md:grid-cols-4 gap-3" data-testid="backtest-summary">
      <div class="bg-bg-elev border border-border rounded p-3">
        <div class="text-xs text-text-muted">{$t("backtest.total_pnl")}</div>
        <div class="text-2xl font-semibold" class:text-success={result.summary.total_pnl_usd > 0} class:text-danger={result.summary.total_pnl_usd < 0}>
          {fmtUsd(result.summary.total_pnl_usd)}
        </div>
      </div>
      <div class="bg-bg-elev border border-border rounded p-3">
        <div class="text-xs text-text-muted">{$t("backtest.trades")}</div>
        <div class="text-2xl font-semibold">{result.summary.n_trades}</div>
        <div class="text-xs text-text-muted">
          {result.summary.n_wins}W / {result.summary.n_losses}L · WR {fmtPct(result.summary.win_rate)}
        </div>
      </div>
      <div class="bg-bg-elev border border-border rounded p-3">
        <div class="text-xs text-text-muted">{$t("backtest.avg_pnl")}</div>
        <div class="text-2xl font-semibold">{fmtUsd(result.summary.avg_pnl_usd)}</div>
      </div>
      <div class="bg-bg-elev border border-border rounded p-3">
        <div class="text-xs text-text-muted">{$t("backtest.max_dd")}</div>
        <div class="text-2xl font-semibold" class:text-danger={result.summary.max_drawdown_usd < 0}>
          {fmtUsd(result.summary.max_drawdown_usd)}
        </div>
      </div>
    </div>

    <!-- Trades table (capped at 100 to keep render light) -->
    <div class="overflow-auto border border-border rounded" data-testid="backtest-trades">
      <table class="w-full text-sm">
        <thead class="bg-bg-elev sticky top-0">
          <tr class="text-left">
            <th class="px-3 py-2">{$t("backtest.col.asset")}</th>
            <th class="px-3 py-2">{$t("backtest.col.venues")}</th>
            <th class="px-3 py-2">{$t("backtest.col.entered")}</th>
            <th class="px-3 py-2 text-right">{$t("backtest.col.net_apr")}</th>
            <th class="px-3 py-2 text-right">{$t("backtest.col.pnl")}</th>
          </tr>
        </thead>
        <tbody>
          {#each result.trades.slice(0, 100) as trade (trade.id)}
            <tr class="border-t border-border">
              <td class="px-3 py-2 font-mono">{trade.asset}</td>
              <td class="px-3 py-2 text-text-muted">{trade.long_venue} / {trade.short_venue}</td>
              <td class="px-3 py-2 text-text-muted">{new Date(trade.entered_at).toLocaleString()}</td>
              <td class="px-3 py-2 text-right">{trade.net_apr_pct.toFixed(1)}%</td>
              <td class="px-3 py-2 text-right" class:text-success={trade.synthetic_pnl_usd > 0} class:text-danger={trade.synthetic_pnl_usd < 0}>
                {fmtUsd(trade.synthetic_pnl_usd)}
              </td>
            </tr>
          {/each}
        </tbody>
      </table>
      {#if result.trades.length > 100}
        <div class="px-3 py-2 text-xs text-text-muted">
          {$t("backtest.truncated", { shown: 100, total: result.trades.length })}
        </div>
      {/if}
    </div>
  {:else if !loading}
    <div class="text-text-muted text-sm">{$t("backtest.empty")}</div>
  {/if}
</div>
