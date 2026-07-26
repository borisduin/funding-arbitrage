import { describe, it, expect } from "vitest";
import { render } from "@testing-library/svelte";
import TriangularOpportunitiesTable from "./TriangularOpportunitiesTable.svelte";
import type { TriangularOpportunityOut } from "../types";

function makeOpp(overrides: Partial<TriangularOpportunityOut> = {}): TriangularOpportunityOut {
  return {
    id: overrides.id ?? "opp-1",
    venue: overrides.venue ?? "binance",
    legs: overrides.legs ?? ["USDT/BTC", "BTC/ETH", "ETH/USDT"],
    edge_bps: overrides.edge_bps ?? 612.5,
    gross_edge_bps: overrides.gross_edge_bps ?? 627.5,
    suggested_size_usdt: overrides.suggested_size_usdt ?? 100,
    status: overrides.status ?? "new",
    detected_at: overrides.detected_at ?? new Date().toISOString(),
  };
}

describe("TriangularOpportunitiesTable", () => {
  it("renders empty state when items is empty", () => {
    // The empty-state row's colspan uses the i18n key, which renders as
    // a translated string in the test env (EN default). We assert the
    // rendered row exists with the right colspan shape.
    const { container } = render(TriangularOpportunitiesTable, { props: { items: [] } });
    const empty = container.querySelector('td[colspan="6"]');
    expect(empty).not.toBeNull();
  });

  it("renders a row per opportunity with venue and legs", () => {
    const items = [
      makeOpp({ id: "a", venue: "binance", edge_bps: 612.5 }),
      makeOpp({ id: "b", venue: "okx", edge_bps: 720 }),
    ];
    const { container } = render(TriangularOpportunitiesTable, { props: { items } });
    // 2 data rows (rendered as <tr data-testid="tri-row">)
    const rows = container.querySelectorAll('[data-testid="tri-row"]');
    expect(rows.length).toBe(2);
    // Venue pill appears for each row.
    expect(container.textContent).toContain("binance");
    expect(container.textContent).toContain("okx");
    // Edge column shows the bps formatted.
    expect(container.textContent).toContain("612.5");
    expect(container.textContent).toContain("720");
  });

  it("renders the three leg symbols concatenated with separator", () => {
    const items = [makeOpp({ legs: ["USDT/BTC", "BTC/ETH", "ETH/USDT"] })];
    const { container } = render(TriangularOpportunitiesTable, { props: { items } });
    const cell = container.querySelector('[data-testid="tri-legs"]');
    expect(cell?.textContent).toContain("USDT/BTC");
    expect(cell?.textContent).toContain("BTC/ETH");
    expect(cell?.textContent).toContain("ETH/USDT");
    // The arrow separator between legs (we use → or › between them)
    expect(cell?.textContent).toMatch(/[→›]/);
  });

  it("formats suggested_size_usdt as USD with 2 decimals", () => {
    const items = [makeOpp({ suggested_size_usdt: 1234.56 })];
    const { container } = render(TriangularOpportunitiesTable, { props: { items } });
    expect(container.textContent).toContain("$1,234.56");
  });

  it("the row carries data-venue matching the venue id", () => {
    const items = [
      makeOpp({ id: "x", venue: "binance" }),
      makeOpp({ id: "y", venue: "okx" }),
    ];
    const { container } = render(TriangularOpportunitiesTable, { props: { items } });
    const venues = Array.from(container.querySelectorAll('[data-testid="tri-row"]'))
      .map((r) => (r as HTMLElement).dataset.venue);
    expect(venues).toEqual(["binance", "okx"]);
  });
});
