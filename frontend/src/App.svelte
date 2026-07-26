<script lang="ts">
  import AppHeader from "$lib/components/AppHeader.svelte";
  import Dashboard from "./routes/Dashboard.svelte";
  import BacktestViewer from "./routes/BacktestViewer.svelte";
  import { useT, locale } from "$lib/i18n";
  import type { ConnectionState } from "$lib/stores/opportunities";

  type Route = "dashboard" | "backtest";
  let route: Route = "dashboard";
  let connection: ConnectionState = "idle";
  const t = useT();
  $: tick = $locale;
  // No need to subscribe: $locale is auto-tracked.
</script>

<div class="min-h-screen flex flex-col">
  <AppHeader {connection} onRefresh={() => window.location.reload()} />
  <nav class="px-6 pt-3 flex items-center gap-1 border-b border-border">
    <button on:click={() => (route = "dashboard")}
            class="px-3 py-2 text-sm rounded-t-md border-b-2 transition-colors"
            class:text-text={route === "dashboard"}
            class:text-text-muted={route !== "dashboard"}
            class:border-accent={route === "dashboard"}
            class:border-transparent={route !== "dashboard"}
            class:hover:text-text={route !== "dashboard"}
            data-testid="nav-dashboard">
      {$t("nav.dashboard")}
    </button>
    <button on:click={() => (route = "backtest")}
            class="px-3 py-2 text-sm rounded-t-md border-b-2 transition-colors"
            class:text-text={route === "backtest"}
            class:text-text-muted={route !== "backtest"}
            class:border-accent={route === "backtest"}
            class:border-transparent={route !== "backtest"}
            class:hover:text-text={route !== "backtest"}
            data-testid="nav-backtest">
      {$t("nav.backtest")}
    </button>
  </nav>
  <main class="flex-1">
    {#if route === "dashboard"}
      <Dashboard />
    {:else if route === "backtest"}
      <BacktestViewer />
    {/if}
  </main>
  <footer class="px-6 py-3 border-t border-border text-[11px] text-text-muted flex items-center justify-between">
    <span>{$t("app.dryRunBadge")}</span>
    <span class="font-mono">{$t("app.footerTag")}</span>
  </footer>
</div>
