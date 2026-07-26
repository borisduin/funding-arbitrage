<script lang="ts">
  // Triangular cycles table (Fase 8.6).
  //
  // Displays executed cycles grouped by tag (3 filled legs per cycle).
  // Each row has cycle tag, venue, the 3 leg symbols with side, total
  // quantity, and the fill timestamp.
  import { History } from "lucide-svelte";
  import type { TriangularCycleOut } from "../types";
  import Pill from "./Pill.svelte";
  import { useT, locale } from "$lib/i18n";

  export let items: TriangularCycleOut[] = [];
  const t = useT();
  $: tick = $locale;

  function fmtRel(iso: string): string {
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
      <History size={14} class="text-accent" />
      {$t("triCycles.title")}
      <span class="text-xs text-text-muted font-normal">
        {$t("triCycles.count", { count: items.length })}
      </span>
    </h2>
    <span class="text-xs text-text-muted">{$t("triCycles.hint")}</span>
  </div>

  <div class="overflow-x-auto max-h-[60vh]">
    <table class="w-full text-sm">
      <thead class="sticky top-0 bg-surface-2/80 backdrop-blur z-[1]">
        <tr class="text-text-muted text-xs uppercase tracking-wide">
          <th class="text-left px-4 py-2 font-medium">{$t("triCycles.col.tag")}</th>
          <th class="text-left px-3 py-2 font-medium">{$t("triCycles.col.venue")}</th>
          <th class="text-left px-3 py-2 font-medium">{$t("triCycles.col.legs")}</th>
          <th class="text-right px-3 py-2 font-medium">{$t("triCycles.col.totalQty")}</th>
          <th class="text-right px-4 py-2 font-medium">{$t("triCycles.col.filledAt")}</th>
        </tr>
      </thead>
      <tbody>
        {#each items as cycle (cycle.tag)}
          <tr data-testid="tri-cycle-row" data-tag={cycle.tag}
              class="border-t border-border/50 hover:bg-surface-2/40 transition-colors">
            <td class="px-4 py-2.5">
              <span class="font-mono text-xs text-text">{cycle.tag}</span>
            </td>
            <td class="px-3 py-2.5">
              <Pill tone="neutral" label={cycle.venue} />
            </td>
            <td class="px-3 py-2.5" data-testid="tri-cycle-legs">
              <div class="flex flex-wrap gap-x-1 gap-y-1 items-center">
                {#each cycle.legs as leg}
                  <span class="inline-flex items-center gap-1 px-1.5 py-0.5 rounded bg-bg/40 font-mono text-xs">
                    <span class="text-text">{leg.symbol}</span>
                    <Pill tone={leg.side === "buy" ? "success" : "danger"} label={leg.side} />
                  </span>
                {/each}
              </div>
            </td>
            <td class="px-3 py-2.5 text-right tabular text-text-muted">
              {cycle.total_qty.toFixed(6)}
            </td>
            <td class="px-4 py-2.5 text-right text-text-muted text-xs tabular">
              {fmtRel(cycle.filled_at)}
            </td>
          </tr>
        {:else}
          <tr>
            <td colspan="5" class="text-center text-text-muted text-sm py-12">
              {$t("triCycles.empty")}
            </td>
          </tr>
        {/each}
      </tbody>
    </table>
  </div>
</div>
