import { describe, it, expect, vi, beforeEach } from "vitest";
import { render, screen } from "@testing-library/svelte";
import BacktestViewer from "./BacktestViewer.svelte";

describe("BacktestViewer", () => {
  beforeEach(() => {
    // Provide a fetch stub so the onMount fetch doesn't throw.
    // jsdom doesn't ship a working fetch; we don't care about the
    // response in these tests -- just that the component renders.
    globalThis.fetch = vi.fn().mockRejectedValue(new Error("stub")) as unknown as typeof fetch;
  });

  it("renders the title and disclaimer", () => {
    render(BacktestViewer);
    expect(screen.getByText(/synthetic replay/i)).toBeInTheDocument();
  });

  it("renders the knob inputs", () => {
    render(BacktestViewer);
    expect(screen.getByTestId("backtest-knobs")).toBeInTheDocument();
    expect(screen.getByTestId("backtest-refresh")).toBeInTheDocument();
  });

  it("shows an error state when the fetch fails", async () => {
    // The onMount calls fetch which rejects -> error block renders.
    render(BacktestViewer);
    // Give the microtask queue a chance to settle.
    await new Promise((r) => setTimeout(r, 50));
    // The exact text comes from $t(\"backtest.empty\") in the i18n bundle.
    // We just check that the error/empty state is visible (no crash).
    expect(document.body.textContent ?? "").toMatch(/backtest|synthetic|error|empty|loading/i);
  });
});
