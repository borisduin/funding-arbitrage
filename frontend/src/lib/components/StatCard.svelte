<script lang="ts">
  import type { ComponentType, SvelteComponent } from "svelte";
  // `label` is the already-translated text (e.g. "Open positions").
  export let label: string;
  export let value: string;
  export let delta: string | null = null;
  export let trend: "up" | "down" | "flat" | null = null;
  export let icon: ComponentType<SvelteComponent> | null = null;
</script>
<div class="rounded-xl border border-border bg-surface p-4 flex flex-col gap-1 hover:border-white/10 transition-colors">
  <div class="flex items-center gap-2 text-text-muted text-xs uppercase tracking-wide">
    {#if icon}<svelte:component this={icon} size={14} />{/if}
    <span>{label}</span>
  </div>
  <div class="text-2xl font-semibold tabular text-text">{value}</div>
  {#if delta}
    <div class="text-xs tabular" class:text-success={trend === "up"} class:text-danger={trend === "down"} class:text-text-muted={trend === "flat" || trend === null}>{delta}</div>
  {/if}
</div>
