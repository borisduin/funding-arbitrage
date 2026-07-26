<script lang="ts">
  import { Wallet, X } from "lucide-svelte";
  import type { Position } from "../types";
  import Pill from "./Pill.svelte";
  import { useT, locale } from "$lib/i18n";
  export let positions: Position[] = [];
  export let onClose: (p: Position) => void = () => {};
  const t = useT();
  $: tick = $locale;

  function fmtUsd(n: number): string {
    if (!Number.isFinite(n)) return "—";
    if (Math.abs(n) >= 1e9) return "$" + (n / 1e9).toFixed(2) + "B";
    if (Math.abs(n) >= 1e6) return "$" + (n / 1e6).toFixed(2) + "M";
    if (Math.abs(n) >= 1e3) return "$" + (n / 1e3).toFixed(2) + "K";
    return "$" + n.toFixed(2);
  }
  function relTime(iso: string): string {
    if (!iso) return "—";
    const s = Math.floor((Date.now() - new Date(iso).getTime()) / 1000);
    if (s < 60) return s + "s ago";
    if (s < 3600) return Math.floor(s / 60) + "m ago";
    if (s < 86400) return Math.floor(s / 3600) + "h ago";
    return Math.floor(s / 86400) + "d ago";
  }
</script>

<div class="rounded-xl border border-border bg-surface overflow-hidden">
  <div class="flex items-center justify-between px-4 py-3 border-b border-border">
    <h2 class="text-sm font-semibold text-text flex items-center gap-2">
      <Wallet size={14} class="text-accent" /> {$t("positions.title")}
      <span class="text-xs text-text-muted font-normal">{$t("positions.count", { count: positions.length })}</span>
    </h2>
  </div>

  <div class="divide-y divide-border/50">
    {#each positions as p (p.id)}
      <div class="px-4 py-3 flex items-center gap-3 hover:bg-surface-2/30 transition-colors" data-testid="position-row">
        <div class="flex-1 min-w-0">
          <div class="flex items-center gap-2">
            <span class="font-medium text-text">{p.asset}</span>
            <Pill tone="neutral" label={p.long_venue} />
            <span class="text-text-muted text-xs">/</span>
            <Pill tone="accent" label={p.short_venue} />
          </div>
          <div class="mt-1 text-xs text-text-muted tabular" data-testid="position-subtitle">
            {$t("positions.subtitle", { qty: p.quantity.toFixed(4), when: relTime(p.opened_at), collected: fmtUsd(p.funding_collected) })}
          </div>
        </div>
        <div class="text-right">
          <div class="text-sm tabular" data-testid="position-pnl" class:text-success={p.unrealized_pnl >= 0} class:text-danger={p.unrealized_pnl < 0}>
            {p.unrealized_pnl >= 0 ? "+" : ""}{fmtUsd(p.unrealized_pnl)}
          </div>
          <Pill tone={p.status === "open" ? "success" : p.status === "closed" ? "neutral" : "warning"} label={p.status} />
        </div>
        <button on:click={() => onClose(p)} title={$t("positions.close")}
                class="p-1.5 rounded-md border border-border text-text-muted hover:text-danger hover:border-danger/40 transition-colors">
          <X size={14} />
        </button>
      </div>
    {:else}
      <div class="px-4 py-12 text-center text-text-muted text-sm">{$t("positions.empty")}</div>
    {/each}
  </div>
</div>
