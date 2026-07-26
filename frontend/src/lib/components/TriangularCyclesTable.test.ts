import { describe, it, expect } from "vitest";
import { render } from "@testing-library/svelte";
import TriangularCyclesTable from "./TriangularCyclesTable.svelte";
import type { TriangularCycleOut } from "../types";

function makeCycle(overrides: Partial<TriangularCycleOut> = {}): TriangularCycleOut {
  return {
    tag: overrides.tag ?? "aabbcc",
    venue: overrides.venue ?? "binance",
    legs: overrides.legs ?? [
      { symbol: "USDT/BTC", side: "buy", quantity: 0.002, filled_at: new Date().toISOString() },
      { symbol: "BTC/ETH", side: "buy", quantity: 0.0001, filled_at: new Date().toISOString() },
      { symbol: "ETH/USDT", side: "sell", quantity: 0.0018, filled_at: new Date().toISOString() },
    ],
    total_qty: overrides.total_qty ?? 0.06,
    filled_at: overrides.filled_at ?? new Date().toISOString(),
  };
}

describe("TriangularCyclesTable", () => {
  it("renders empty state when items is empty", () => {
    const { container } = render(TriangularCyclesTable, { props: { items: [] } });
    const empty = container.querySelector('td[colspan="5"]');
    expect(empty).not.toBeNull();
  });

  it("renders a row per executed cycle with the 6hex tag and venue", () => {
    const items = [
      makeCycle({ tag: "aabbcc", venue: "binance" }),
      makeCycle({ tag: "ddeeff", venue: "okx" }),
    ];
    const { container } = render(TriangularCyclesTable, { props: { items } });
    const rows = container.querySelectorAll('[data-testid="tri-cycle-row"]');
    expect(rows.length).toBe(2);
    expect(container.textContent).toContain("aabbcc");
    expect(container.textContent).toContain("ddeeff");
    expect(container.textContent).toContain("binance");
    expect(container.textContent).toContain("okx");
  });

  it("each row carries data-tag matching the cycle tag", () => {
    const items = [
      makeCycle({ tag: "aabbcc" }),
      makeCycle({ tag: "ddeeff" }),
    ];
    const { container } = render(TriangularCyclesTable, { props: { items } });
    const tags = Array.from(container.querySelectorAll('[data-testid="tri-cycle-row"]'))
      .map((r) => (r as HTMLElement).dataset.tag);
    expect(tags).toEqual(["aabbcc", "ddeeff"]);
  });

  it("renders the 3 leg symbols with side indicator", () => {
    const items = [makeCycle()];
    const { container } = render(TriangularCyclesTable, { props: { items } });
    const legs = container.querySelector('[data-testid="tri-cycle-legs"]');
    expect(legs?.textContent).toContain("USDT/BTC");
    expect(legs?.textContent).toContain("BTC/ETH");
    expect(legs?.textContent).toContain("ETH/USDT");
    // Side pills
    expect(legs?.textContent).toMatch(/buy|sell/);
  });
});
