<script lang="ts">
  import { AlertTriangle, X } from "lucide-svelte";
  import { useT, locale } from "$lib/i18n";
  export let open = false;
  export let title: string;
  export let body: string;
  export let confirmTone: "primary" | "danger" = "primary";
  export let onConfirm: () => void = () => {};
  export let onCancel: () => void = () => {};
  const t = useT();
  $: tick = $locale;
</script>

{#if open}
  <div class="fixed inset-0 z-50 flex items-center justify-center p-4 bg-black/50 backdrop-blur-sm" on:click|self={onCancel} role="dialog" aria-modal="true">
    <div class="w-full max-w-md rounded-2xl border border-border bg-surface shadow-2xl">
      <div class="flex items-center justify-between px-5 py-3 border-b border-border">
        <h3 class="text-sm font-semibold text-text flex items-center gap-2">
          <span class:text-warning={confirmTone === "danger"} class:text-accent={confirmTone === "primary"}>
            <AlertTriangle size={14} />
          </span>
          {title}
        </h3>
        <button on:click={onCancel} class="p-1 rounded-md text-text-muted hover:text-text" aria-label="Close">
          <X size={14} />
        </button>
      </div>
      <div class="px-5 py-4 text-sm text-text-muted">{body}</div>
      <div class="flex items-center justify-end gap-2 px-5 py-3 border-t border-border">
        <button on:click={onCancel} class="px-3 py-1.5 rounded-md text-xs text-text-muted hover:text-text">{$t("confirm.cancel")}</button>
        <button on:click={onConfirm} data-testid="confirm-cta"
                class="px-3 py-1.5 rounded-md text-xs font-medium"
                class:bg-accent={confirmTone === "primary"}
                class:hover:bg-accent-hover={confirmTone === "primary"}
                class:bg-danger={confirmTone === "danger"}
                class:text-white={true}>
          {$t("confirm.confirm")}
        </button>
      </div>
    </div>
  </div>
{/if}
