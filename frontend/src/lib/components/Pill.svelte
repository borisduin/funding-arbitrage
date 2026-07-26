<script lang="ts">
  export let tone: "neutral" | "success" | "warning" | "danger" | "accent" = "neutral";
  export let label: string;
  const toneClasses: Record<typeof tone, string> = {
    neutral: "bg-surface-2 text-text-muted border-border",
    success: "bg-success/10 text-success border-success/30",
    warning: "bg-warning/10 text-warning border-warning/30",
    danger:  "bg-danger/10 text-danger border-danger/30",
    accent:  "bg-accent/15 text-accent border-accent/30",
  };
</script>
<span class="inline-flex items-center gap-1 px-2 py-0.5 rounded-md border text-xs font-medium {toneClasses[tone]}">
  {label}
</span>
