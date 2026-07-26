<script lang="ts">
  // Triangular scanner status + manual Run-Now control (Fase 8.7).
  //
  // Renders a live "next scan in Xs" countdown badge plus a "Run now"
  // button that POSTs to /triangular/run-now. Polls
  // /triangular/scanner-status every second to refresh the countdown.
  //
  // The button is intentionally isolated from the rest of the
  // triangular tab so it can be mounted as a sidebar widget if we
  // want to. Today it sits at the top of the cycles panel.
  import { onMount, onDestroy } from "svelte";
  import { PlayCircle } from "lucide-svelte";
  import { api, ApiError } from "$lib/api";
  import type { TriangularScannerStatusOut } from "$lib/types";

  let status: TriangularScannerStatusOut | null = null;
  let pollError: string | null = null;
  let running: boolean = false;
  let lastRunResult: { ts: string; ok: boolean } | null = null;
  let now: number = Date.now();

  let pollTimer: number | undefined;
  let clockTimer: number | undefined;

  onMount(() => {
    refreshStatus();
    pollTimer = window.setInterval(refreshStatus, 1000);
    clockTimer = window.setInterval(() => {
      now = Date.now();
    }, 250);
  });

  onDestroy(() => {
    if (pollTimer !== undefined) window.clearInterval(pollTimer);
    if (clockTimer !== undefined) window.clearInterval(clockTimer);
  });

  async function refreshStatus(): Promise<void> {
    try {
      status = await api.getTriangularScannerStatus();
      pollError = null;
    } catch (e) {
      pollError =
        e instanceof ApiError
          ? `${e.status}: ${e.body || e.statusText}`
          : (e instanceof Error ? e.message : String(e));
    }
  }

  async function handleRunNow(): Promise<void> {
    if (running) return;
    running = true;
    try {
      const res = await api.runTriangularScannerNow();
      lastRunResult = { ts: res.run_now_requested_at, ok: res.accepted };
      // Force a refresh after a brief delay so the user sees iteration_count
      // increment within the next tick.
      window.setTimeout(refreshStatus, 1500);
    } catch (e) {
      pollError =
        e instanceof ApiError
          ? `${e.status}: ${e.body || e.statusText}`
          : (e instanceof Error ? e.message : String(e));
    } finally {
      running = false;
    }
  }

  // Compute the remaining seconds until the next scheduled iteration.
  // ``last_iteration_at`` is null on a fresh daemon -- show the full
  // interval as "warming up" rather than a countdown.
  function remainingSeconds(): number | null {
    if (status === null) return null;
    if (status.last_iteration_at === null) return null;
    const last = Date.parse(status.last_iteration_at);
    if (Number.isNaN(last)) return null;
    const elapsed = (now - last) / 1000;
    const remaining = status.scan_interval_seconds - elapsed;
    if (remaining < 0) return 0;
    return Math.floor(remaining);
  }

  $: remaining = remainingSeconds();
  $: isOverdue = status !== null && remaining !== null && remaining === 0 &&
    (status.last_iteration_at === null ||
      (Date.now() - Date.parse(status.last_iteration_at)) / 1000 >= status.scan_interval_seconds);
</script>

<div
  class="flex items-center justify-between gap-3 px-4 py-3 border-b border-border"
  data-testid="tri-scanner-control"
>
  <div class="flex items-center gap-3 text-xs">
    <span class="text-text-muted">Triangular scanner</span>
    {#if status !== null}
      <span class="text-text" data-testid="tri-status-iterations">
        iter <span class="font-mono">#{status.iteration_count}</span>
      </span>
      <span class="text-text-muted">·</span>
      <span class="text-text" data-testid="tri-status-last">
        last: <span class="font-mono">{status.last_iteration_status}</span>
      </span>
      <span class="text-text-muted">·</span>
      <span class="text-text-muted" data-testid="tri-status-publish">
        {status.last_triangles_published} new
      </span>
    {:else}
      <span class="text-text-muted">loading…</span>
    {/if}
  </div>

  <div class="flex items-center gap-3">
    {#if status !== null && status.last_iteration_at !== null}
      <span
        class="text-xs font-mono px-2 py-0.5 rounded-md border"
        class:border-border={!isOverdue}
        class:text-text={!isOverdue}
        class:border-warning={isOverdue}
        class:text-warning={isOverdue}
        data-testid="tri-countdown"
        title="Time remaining until next iteration"
      >
        next scan in <span class="font-semibold">{remaining ?? '—'}</span>s
      </span>
    {:else if status !== null}
      <span
        class="text-xs font-mono px-2 py-0.5 rounded-md border border-warning text-warning"
        data-testid="tri-countdown"
        title="Daemon has not yet completed its first iteration (warmup phase)."
      >
        warming up…
      </span>
    {/if}

    <button
      on:click={handleRunNow}
      disabled={running || status === null}
      data-testid="tri-run-now"
      class="px-3 py-1 rounded-md text-xs bg-accent hover:bg-accent-hover text-white disabled:opacity-50 flex items-center gap-1"
    >
      <PlayCircle size={12} />Run now
    </button>
  </div>
</div>

{#if pollError}
  <div
    class="px-4 py-2 text-xs text-danger bg-danger/5 border-b border-danger/20"
    data-testid="tri-status-error"
  >
    {pollError}
  </div>
{/if}

{#if lastRunResult}
  <div
    class="px-4 py-2 text-xs text-success bg-success/5 border-b border-success/20"
    data-testid="tri-run-result"
  >
    Run queued at {lastRunResult.ts.slice(11, 19)} (daemon will pick up
    within {status?.scan_interval_seconds ?? '?'}s).
  </div>
{/if}
