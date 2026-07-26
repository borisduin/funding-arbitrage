<script lang="ts">
  import { ArrowDownUp, TrendingUp } from "lucide-svelte";
  import type { Opportunity } from "../types";
  import Pill from "./Pill.svelte";
  import { useT, locale } from "$lib/i18n";
  export let items: Opportunity[] = [];
  export let onSelect: (opp: Opportunity) => void = () => {};
  const t = useT();
  $: tick = $locale;

  function fmtPct(n: number): string {
    if (!Number.isFinite(n)) return "—";
    if (Math.abs(n) >= 100) return n.toFixed(0) + "%";
    return n.toFixed(2) + "%";
  }
  function fmtUsd(n: number): string {
    if (!Number.isFinite(n)) return "—";
    if (n >= 1e9) return "$" + (n / 1e9).toFixed(2) + "B";
    if (n >= 1e6) return "$" + (n / 1e6).toFixed(2) + "M";
    if (n >= 1e3) return "$" + (n / 1e3).toFixed(2) + "K";
    return "$" + n.toFixed(2);
  }
  function relTime(iso: string): string {
    if (!iso) return "—";
    const t = new Date(iso).getTime();
    const s = Math.floor((Date.now() - t) / 1000);
    if (s < 60) return s + "s ago";
    if (s < 3600) return Math.floor(s / 60) + "m ago";
    if (s < 86400) return Math.floor(s / 3600) + "h ago";
    return Math.floor(s / 86400) + "d ago";
  }
</script>

<div class="rounded-xl border border-border bg-surface overflow-hidden">
  <div class="flex items-center justify-between px-4 py-3 border-b border-border">
    <h2 class="text-sm font-semibold text-text flex items-center gap-2">
      <TrendingUp size={14} class="text-accent" /> {$t("opportunities.title")}
      <span class="text-xs text-text-muted font-normal">{$t("opportunities.count", { count: items.length })}</span>
    </h2>
    <span class="text-xs text-text-muted">{$t("opportunities.hint")}</span>
  </div>

  <div class="overflow-x-auto max-h-[60vh]">
    <table class="w-full text-sm">
      <thead class="sticky top-0 bg-surface-2/80 backdrop-blur z-[1]">
        <tr class="text-text-muted text-xs uppercase tracking-wide">
          <th class="text-left px-4 py-2 font-medium">{$t("opportunities.col.asset")}</th>
          <th class="text-left px-3 py-2 font-medium">{$t("opportunities.col.long")}</th>
          <th class="text-left px-3 py-2 font-medium">{$t("opportunities.col.short")}</th>
          <th class="text-right px-3 py-2 font-medium">{$t("opportunities.col.netApr")}</th>
          <th class="text-right px-3 py-2 font-medium">{$t("opportunities.col.spread")}</th>
          <th class="text-right px-3 py-2 font-medium">{$t("opportunities.col.minVol")}</th>
          <th class="text-left px-3 py-2 font-medium">{$t("opportunities.col.status")}</th>
          <th class="text-right px-4 py-2 font-medium">{$t("opportunities.col.detected")}</th>
        </tr>
      </thead>
      <tbody>
        {#each items as opp (opp.id)}
          <tr on:click={() => onSelect(opp)} on:keydown={(e) => { if (e.key === "Enter") onSelect(opp); }} data-testid="op-row" data-asset={opp.asset}
              class="border-t border-border/50 hover:bg-surface-2/40 cursor-pointer transition-colors" tabindex="0" role="button">
            <td class="px-4 py-2.5">
              <div class="font-medium text-text">{opp.asset}</div>
              <div class="text-[10px] text-text-muted font-mono mt-0.5">{opp.long_symbol}</div>
            </td>
            <td class="px-3 py-2.5">
              <Pill tone="neutral" label={opp.long_venue} />
            </td>
            <td class="px-3 py-2.5">
              <Pill tone="accent" label={opp.short_venue} />
            </td>
            <td class="px-3 py-2.5 text-right tabular text-success font-semibold">{fmtPct(opp.net_apr_pct)}</td>
            <td class="px-3 py-2.5 text-right tabular text-text-muted">{fmtPct(opp.spread_pct)}</td>
            <td class="px-3 py-2.5 text-right tabular text-text-muted">{fmtUsd(opp.min_volume_usd)}</td>
            <td class="px-3 py-2.5">
              <Pill tone={opp.status === "new" ? "success" : opp.status === "executed" ? "accent" : "neutral"} label={opp.status} />
            </td>
            <td class="px-4 py-2.5 text-right text-text-muted text-xs tabular">{relTime(opp.detected_at)}</td>
          </tr>
        {:else}
          <tr><td colspan="8" class="text-center text-text-muted text-sm py-12">{$t("opportunities.empty")}</td></tr>
        {/each}
      </tbody>
    </table>
  </div>
</div>
