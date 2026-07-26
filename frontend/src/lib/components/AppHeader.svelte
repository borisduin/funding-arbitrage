<script lang="ts">
  import { Activity, Wifi, WifiOff, RefreshCw, Languages } from "lucide-svelte";
  import { getI18n, useT, locale } from "$lib/i18n";
  import type { ConnectionState } from "$lib/stores/opportunities";

  export let connection: ConnectionState = "idle";
  export let onRefresh: () => void = () => {};
  const t = useT();
  $: tick = $locale;
  const i18n = getI18n();

  function toggleLocale(): void {
    const next = $locale === "en" ? "es" : "en";
    i18n.setLocale(next);
  }
</script>

<header class="flex items-center justify-between px-6 py-4 border-b border-border bg-surface/60 backdrop-blur sticky top-0 z-10">
  <div class="flex items-center gap-3">
    <div class="w-9 h-9 rounded-lg bg-accent flex items-center justify-center">
      <Activity size={20} class="text-white" />
    </div>
    <div>
      <h1 class="text-base font-semibold leading-tight text-text">{$t("app.title")}</h1>
      <p class="text-xs text-text-muted leading-tight">{$t("app.subtitle")}</p>
    </div>
  </div>
  <div class="flex items-center gap-3">
    <button on:click={onRefresh} class="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-md border border-border text-text-muted hover:text-text hover:border-white/15 text-xs transition-colors" title="Refresh">
      <RefreshCw size={14} /> {$t("app.refresh")}
    </button>
    <button on:click={toggleLocale} data-testid="lang-toggle"
            class="inline-flex items-center gap-1.5 px-2.5 py-1 rounded-md border border-border text-xs text-text-muted hover:text-text hover:border-white/15 transition-colors"
            title="Toggle language">
      <Languages size={12} /> {$locale.toUpperCase()}
    </button>
    <span class="inline-flex items-center gap-1.5 px-2.5 py-1 rounded-full text-xs border" class:bg-success={connection === "open"} class:bg-warning={connection === "retrying"} class:bg-danger={connection === "error"} class:text-white={connection === "open" || connection === "retrying" || connection === "error"} class:text-text-muted={connection === "connecting" || connection === "closed" || connection === "idle"} class:border-success={connection === "open"} class:border-warning={connection === "retrying"} class:border-danger={connection === "error"} class:border-border={connection !== "open" && connection !== "retrying" && connection !== "error"}>
      {#if connection === "open"}<Wifi size={12} />{:else}<WifiOff size={12} />{/if}
      {$t(`connection.${connection}`)}
    </span>
  </div>
</header>
