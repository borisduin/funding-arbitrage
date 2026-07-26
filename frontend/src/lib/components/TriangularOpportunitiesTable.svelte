<script lang="ts">
  // Triangular opportunities table (Fase 8.6).
  //
  // Mirrors OpportunitiesTable.svelte structurally. The data shape is
  // different: venue is single (same exchange for all 3 legs), the
  // "asset" column is replaced by "legs" (USDT/BTC, BTC/ETH, ETH/USDT),
  // and edge is shown in basis-points rather than APR.
  import { Zap } from "lucide-svelte";
  import type { TriangularOpportunityOut } from "../types";
  import Pill from "./Pill.svelte";
  import { useT, locale } from "$lib/i18n";

  export let items: TriangularOpportunityOut[] = [];
  const t = useT();
  $: tick = $locale;

  function fmtBps(n: number): string {
    if (!Number.isFinite(n)) return "—";
    return n.toFixed(1) + " bps";
  }
  function fmtUsd(n: number): string {
    if (!Number.isFinite(n)) return "—";
    if (n >= 1000) return "$" + n.toLocaleString("en-US", { minimumFractionDigits: 2, maximumFractionDigits: 2 });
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
      <Zap size={14} class="text-accent" />
      {$t("triOpportunities.title")}
      <span class="text-xs text-text-muted font-normal">
        {$t("triOpportunities.count", { count: items.length })}
      </span>
    </h2>
    <span class="text-xs text-text-muted">{$t("triOpportunities.hint")}</span>
  </div>

  <div class="overflow-x-auto max-h-[60vh]">
    <table class="w-full text-sm">
      <thead class="sticky top-0 bg-surface-2/80 backdrop-blur z-[1]">
        <tr class="text-text-muted text-xs uppercase tracking-wide">
          <th class="text-left px-4 py-2 font-medium">{$t("triOpportunities.col.legs")}</th>
          <th class="text-left px-3 py-2 font-medium">{$t("triOpportunities.col.venue")}</th>
          <th class="text-right px-3 py-2 font-medium">{$t("triOpportunities.col.edge")}</th>
          <th class="text-right px-3 py-2 font-medium">{$t("triOpportunities.col.size")}</th>
          <th class="text-left px-3 py-2 font-medium">{$t("triOpportunities.col.status")}</th>
          <th class="text-right px-4 py-2 font-medium">{$t("triOpportunities.col.detected")}</th>
        </tr>
      </thead>
      <tbody>
        {#each items as opp (opp.id)}
          <tr data-testid="tri-row" data-venue={opp.venue}
              class="border-t border-border/50 hover:bg-surface-2/40 transition-colors">
            <td class="px-4 py-2.5" data-testid="tri-legs">
              {#each opp.legs as leg, i}
                {#if i > 0}<span class="text-text-muted mx-1">→</span>{/if}
                <span class="font-mono text-xs text-text">{leg}</span>
              {/each}
            </td>
            <td class="px-3 py-2.5">
              <Pill tone="accent" label={opp.venue} />
            </td>
            <td class="px-3 py-2.5 text-right tabular text-success font-semibold">
              {fmtBps(opp.edge_bps)}
            </td>
            <td class="px-3 py-2.5 text-right tabular text-text-muted">
              {fmtUsd(opp.suggested_size_usdt)}
            </td>
            <td class="px-3 py-2.5">
              <Pill
                tone={opp.status === "new" ? "success" : opp.status === "executed" ? "accent" : "neutral"}
                label={opp.status}
              />
            </td>
            <td class="px-4 py-2.5 text-right text-text-muted text-xs tabular">
              {relTime(opp.detected_at)}
            </td>
          </tr>
        {:else}
          <tr>
            <td colspan="6" class="text-center text-text-muted text-sm py-12">
              {$t("triOpportunities.empty")}
            </td>
          </tr>
        {/each}
      </tbody>
    </table>
  </div>
</div>
