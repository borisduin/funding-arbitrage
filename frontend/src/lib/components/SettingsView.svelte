<script lang="ts">
  // Settings admin view (Fase 8.7 -- configurable settings in DB).
  //
  // Displays every AppSetting row grouped by category, with inline
  // edit, save, delete, history. Mirrors the existing
  // TriangularOpportunitiesTable visual style (Pill, tabular numbers,
  // rounded-xl border).
  import { onMount } from "svelte";
  import { Save, Trash2, History, RefreshCw } from "lucide-svelte";
  import type {
    AppSettingOut,
    AppSettingCategory,
    AppSettingValueType,
    AppSettingUpdatePayload,
    AppSettingHistoryOut,
  } from "$lib/types";
  import { api } from "$lib/api";

  // ---- State ----
  let items: AppSettingOut[] = [];
  let loading = true;
  let error: string | null = null;
  let activeCategory: AppSettingCategory | "all" = "all";

  // Edit state: key -> pending value as a string for the input box
  let editing: Record<string, string> = {};
  let saving: Record<string, boolean> = {};
  let saveError: Record<string, string | null> = {};

  // History modal state
  let historyKey: string | null = null;
  let history: AppSettingHistoryOut[] = [];
  let historyLoading = false;

  // ---- Lifecycle ----
  onMount(refresh);

  async function refresh(): Promise<void> {
    loading = true;
    error = null;
    try {
      items = await api.listSettings();
      loading = false;
    } catch (err) {
      error = err instanceof Error ? err.message : String(err);
      loading = false;
    }
  }

  // ---- Filtering ----
  $: filtered =
    activeCategory === "all"
      ? items
      : items.filter((r) => r.category === activeCategory);

  $: byCategory = filtered.reduce(
    (acc, r) => {
      (acc[r.category] ||= []).push(r);
      return acc;
    },
    {} as Record<string, AppSettingOut[]>,
  );

  $: categoryKeys = Object.keys(byCategory).sort();

  // ---- Edit handlers ----
  function startEdit(row: AppSettingOut): void {
    editing[row.key] = formatForInput(row.value, row.value_type);
  }
  function cancelEdit(row: AppSettingOut): void {
    delete editing[row.key];
    saveError[row.key] = null;
  }
  async function saveEdit(row: AppSettingOut): Promise<void> {
    if (!(row.key in editing)) return;
    saving[row.key] = true;
    saveError[row.key] = null;
    try {
      const value = parseInput(editing[row.key], row.value_type);
      const payload: AppSettingUpdatePayload = {
        value,
        value_type: row.value_type,
        category: row.category,
        description: row.description,
        actor: "operator",
        reason: "edit from /settings panel",
      };
      const updated = await api.upsertSetting(row.key, payload);
      // Replace the row in the local list with the server's view.
      items = items.map((r) => (r.key === row.key ? updated : r));
      delete editing[row.key];
    } catch (err) {
      saveError[row.key] =
        err instanceof Error ? err.message : String(err);
    } finally {
      saving[row.key] = false;
    }
  }
  async function deleteRow(row: AppSettingOut): Promise<void> {
    if (!confirm(`Delete setting "${row.key}"?`)) return;
    try {
      await api.deleteSetting(row.key);
      items = items.filter((r) => r.key !== row.key);
    } catch (err) {
      error = err instanceof Error ? err.message : String(err);
    }
  }
  async function reloadRow(row: AppSettingOut): Promise<void> {
    try {
      const updated = await api.reloadSetting(row.key);
      items = items.map((r) => (r.key === row.key ? updated : r));
    } catch (err) {
      error = err instanceof Error ? err.message : String(err);
    }
  }
  async function reloadAll(): Promise<void> {
    try {
      await api.reloadAllSettings();
    } catch (err) {
      error = err instanceof Error ? err.message : String(err);
    }
  }

  async function openHistory(row: AppSettingOut): Promise<void> {
    historyKey = row.key;
    historyLoading = true;
    history = [];
    try {
      history = await api.getSettingHistory(row.key);
    } catch (err) {
      error = err instanceof Error ? err.message : String(err);
    } finally {
      historyLoading = false;
    }
  }
  function closeHistory(): void {
    historyKey = null;
    history = [];
  }

  // ---- Formatting helpers ----
  function formatForInput(v: unknown, t: AppSettingValueType): string {
    if (v === null || v === undefined) return "";
    if (t === "json" || t === "list") return JSON.stringify(v, null, 2);
    return String(v);
  }
  function parseInput(
    raw: string,
    t: AppSettingValueType,
  ): unknown {
    if (t === "int") return parseInt(raw, 10);
    if (t === "float") return parseFloat(raw);
    if (t === "bool") return raw === "true";
    if (t === "string") return raw;
    if (t === "list" || t === "json") return JSON.parse(raw);
    return raw;
  }
  function displayValue(
    v: unknown,
    t?: AppSettingValueType,
  ): string {
    if (v === null || v === undefined) return "—";
    if (typeof v === "string" || typeof v === "number" || typeof v === "boolean") {
      return String(v);
    }
    return JSON.stringify(v, null, 2);
  }
  /**
   * List of "chips" derived from the value. Only used when the
   * value_type is `list` or when the value is an array. We flatten
   * one level (e.g. {venue: [symbols]} -> venue:BTC/USDT, ETH/USDT, ...)
   * so every individual pair gets its own chip and the actions
   * column stays compact.
   */
  function valueToChips(
    v: unknown,
    t: AppSettingValueType,
  ): Array<{ label: string; tone?: "accent" | "neutral" }> {
    const chips: Array<{ label: string; tone?: "accent" | "neutral" }> = [];
    if (t !== "list" && t !== "json") return chips;
    if (v === null || v === undefined) return chips;

    if (Array.isArray(v)) {
      for (const item of v) {
        if (typeof item === "string") {
          chips.push({ label: item });
        } else {
          chips.push({ label: JSON.stringify(item) });
        }
      }
      return chips;
    }
    if (typeof v === "object") {
      // Per-venue dict shape (TRIANGULAR_SYMBOLS_PER_VENUE):
      //   { venue: [symbols...] }
      // Emit one chip per symbol prefixed with the venue tag.
      for (const [k, val] of Object.entries(v as Record<string, unknown>)) {
        if (Array.isArray(val)) {
          for (const sym of val) {
            if (typeof sym === "string") {
              chips.push({ label: `${k}:${sym}`, tone: "accent" });
            }
          }
        } else if (val !== null && val !== undefined) {
          chips.push({ label: `${k}:${String(val)}` });
        }
      }
    }
    return chips;
  }
  function isCompactable(t: AppSettingValueType): boolean {
    return t === "list" || t === "json";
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
    <h2 class="text-sm font-semibold text-text">Settings</h2>
    <div class="flex items-center gap-2">
      <select
        data-testid="settings-category-filter"
        bind:value={activeCategory}
        class="bg-surface-2 border border-border rounded-md px-2 py-1 text-xs text-text"
      >
        <option value="all">All categories</option>
        <option value="system">System</option>
        <option value="triangular">Triangular</option>
        <option value="funding">Funding</option>
        <option value="risk">Risk</option>
      </select>
      <button
        on:click={reloadAll}
        data-testid="settings-reload-all"
        class="px-2 py-1 rounded-md text-xs text-text-muted hover:text-text flex items-center gap-1"
      >
        <RefreshCw size={12} />Reload cache
      </button>
      <button
        on:click={refresh}
        data-testid="settings-refresh"
        class="px-2 py-1 rounded-md text-xs bg-accent hover:bg-accent-hover text-white"
      >
        Refresh
      </button>
    </div>
  </div>

  {#if error}
    <div data-testid="settings-error" class="px-4 py-3 text-xs text-danger bg-danger/5 border-b border-danger/20">
      {error}
    </div>
  {/if}

  {#if loading}
    <div class="px-4 py-12 text-center text-text-muted text-sm">
      Loading settings…
    </div>
  {:else}
    {#each categoryKeys as cat (cat)}
      <div data-testid="settings-section" data-category={cat} class="border-b border-border last:border-b-0">
        <div class="px-4 py-2 text-xs uppercase tracking-wide text-text-muted bg-surface-2/40">
          {cat}
        </div>
        <table class="w-full text-sm">
          <thead class="bg-surface-2/60">
            <tr class="text-text-muted text-xs uppercase tracking-wide">
              <th class="text-left px-4 py-2 font-medium">Key</th>
              <th class="text-left px-3 py-2 font-medium">Value</th>
              <th class="text-left px-3 py-2 font-medium">Type</th>
              <th class="text-left px-3 py-2 font-medium">Version</th>
              <th class="text-left px-3 py-2 font-medium">Updated</th>
              <th class="text-right px-4 py-2 font-medium">Actions</th>
            </tr>
          </thead>
          <tbody>
            {#each byCategory[cat] as row (row.key)}
              <tr data-testid="settings-row" data-key={row.key} class="border-t border-border/50">
                <td class="px-4 py-2.5">
                  <div class="font-mono text-xs text-text">{row.key}</div>
                  {#if row.description}
                    <div class="text-xs text-text-muted mt-0.5">{row.description}</div>
                  {/if}
                </td>
                <td class="px-3 py-2.5 align-top">
                  {#if editing[row.key] !== undefined}
                    <textarea
                      data-testid="settings-edit-input"
                      data-key={row.key}
                      bind:value={editing[row.key]}
                      rows="3"
                      class="w-full bg-surface border border-border rounded px-2 py-1 text-xs font-mono text-text break-words"
                    ></textarea>
                  {:else if isCompactable(row.value_type)}
                    <div class="flex flex-wrap gap-1 max-w-md" data-testid="settings-chips" data-key={row.key}>
                      {#each valueToChips(row.value, row.value_type) as chip, i (i)}
                        <span
                          class="inline-flex items-center gap-1 px-2 py-0.5 rounded-md text-xs font-mono whitespace-nowrap"
                          class:bg-accent={chip.tone === "accent"}
                          class:text-accent-foreground={chip.tone === "accent"}
                          class:bg-surface-2={chip.tone !== "accent"}
                          class:text-text={chip.tone !== "accent"}
                        >
                          {chip.label}
                        </span>
                      {:else}
                        <span class="text-xs text-text-muted">{displayValue(row.value, row.value_type)}</span>
                      {/each}
                    </div>
                  {:else}
                    <span class="font-mono text-xs text-text break-words" data-testid="settings-value-display" data-key={row.key}>
                      {displayValue(row.value, row.value_type)}
                    </span>
                  {/if}
                  {#if saveError[row.key]}
                    <div class="text-xs text-danger mt-1" data-testid="settings-save-error" data-key={row.key}>
                      {saveError[row.key]}
                    </div>
                  {/if}
                </td>
                <td class="px-3 py-2.5 text-xs text-text-muted">{row.value_type}</td>
                <td class="px-3 py-2.5 text-xs tabular text-text-muted">v{row.version}</td>
                <td class="px-3 py-2.5 text-xs text-text-muted">
                  <div>{relTime(row.updated_at)}</div>
                  {#if row.updated_by}
                    <div class="text-text-muted">by {row.updated_by}</div>
                  {/if}
                </td>
                <td class="px-4 py-2.5 text-right align-top whitespace-nowrap">
                  <div class="flex items-center justify-end gap-1">
                    {#if editing[row.key] !== undefined}
                      <button
                        on:click={() => saveEdit(row)}
                        data-testid="settings-save"
                        data-key={row.key}
                        disabled={saving[row.key]}
                        class="px-2 py-1 rounded-md text-xs bg-accent text-white hover:bg-accent-hover disabled:opacity-50 flex items-center gap-1"
                      >
                        <Save size={12} />Save
                      </button>
                      <button
                        on:click={() => cancelEdit(row)}
                        class="px-2 py-1 rounded-md text-xs text-text-muted hover:text-text"
                      >
                        Cancel
                      </button>
                    {:else}
                      <button
                        on:click={() => startEdit(row)}
                        data-testid="settings-edit"
                        data-key={row.key}
                        class="px-2 py-1 rounded-md text-xs text-text-muted hover:text-text"
                      >
                        Edit
                      </button>
                    {/if}
                    <button
                      on:click={() => reloadRow(row)}
                      data-testid="settings-reload"
                      data-key={row.key}
                      class="px-2 py-1 rounded-md text-xs text-text-muted hover:text-text"
                      title="Reload from DB"
                    >
                      <RefreshCw size={12} />
                    </button>
                    <button
                      on:click={() => openHistory(row)}
                      data-testid="settings-history"
                      data-key={row.key}
                      class="px-2 py-1 rounded-md text-xs text-text-muted hover:text-text"
                      title="View audit history"
                    >
                      <History size={12} />
                    </button>
                    <button
                      on:click={() => deleteRow(row)}
                      data-testid="settings-delete"
                      data-key={row.key}
                      class="px-2 py-1 rounded-md text-xs text-text-muted hover:text-danger"
                      title="Delete this row"
                    >
                      <Trash2 size={12} />
                    </button>
                  </div>
                </td>
              </tr>
            {/each}
          </tbody>
        </table>
      </div>
    {/each}
    {#if filtered.length === 0}
      <div class="px-4 py-12 text-center text-text-muted text-sm">No settings in this category.</div>
    {/if}
  {/if}
</div>

{#if historyKey}
  <div
    class="fixed inset-0 z-50 flex items-center justify-center p-4 bg-black/50 backdrop-blur-sm"
    on:click|self={closeHistory}
    role="dialog"
    aria-modal="true"
    data-testid="settings-history-modal"
  >
    <div class="w-full max-w-2xl rounded-2xl border border-border bg-surface shadow-2xl">
      <div class="flex items-center justify-between px-5 py-3 border-b border-border">
        <h3 class="text-sm font-semibold text-text">
          History: {historyKey}
        </h3>
        <button
          on:click={closeHistory}
          class="p-1 rounded-md text-text-muted hover:text-text"
          aria-label="Close"
        >×</button>
      </div>
      <div class="px-5 py-4 max-h-[60vh] overflow-y-auto">
        {#if historyLoading}
          <div class="text-text-muted text-sm py-8 text-center">Loading history…</div>
        {:else if history.length === 0}
          <div class="text-text-muted text-sm py-8 text-center">No history yet.</div>
        {:else}
          <table data-testid="settings-history-table" class="w-full text-sm">
            <thead>
              <tr class="text-text-muted text-xs uppercase tracking-wide">
                <th class="text-left py-2 font-medium">When</th>
                <th class="text-left py-2 font-medium">Actor</th>
                <th class="text-left py-2 font-medium">Old</th>
                <th class="text-left py-2 font-medium">New</th>
                <th class="text-left py-2 font-medium">Reason</th>
              </tr>
            </thead>
            <tbody>
              {#each history as h (h.id)}
                <tr class="border-t border-border/50" data-testid="settings-history-row">
                  <td class="py-2 text-xs text-text-muted">{relTime(h.changed_at)}</td>
                  <td class="py-2 text-xs text-text">{h.actor}</td>
                  <td class="py-2 text-xs font-mono text-text-muted">{displayValue(h.old_value)}</td>
                  <td class="py-2 text-xs font-mono text-text">{displayValue(h.new_value)}</td>
                  <td class="py-2 text-xs text-text-muted">{h.reason ?? ""}</td>
                </tr>
              {/each}
            </tbody>
          </table>
        {/if}
      </div>
    </div>
  </div>
{/if}
