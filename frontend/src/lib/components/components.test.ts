import { describe, it, expect, vi } from "vitest";
import { render, fireEvent, screen } from "@testing-library/svelte";
import OpportunitiesTable from "./OpportunitiesTable.svelte";
import PositionsPanel from "./PositionsPanel.svelte";
import ConfirmDialog from "./ConfirmDialog.svelte";
import type { Opportunity, Position } from "../types";

const baseOpp = (overrides: Partial<Opportunity> = {}): Opportunity => ({
  id: "1", asset: "BTC", long_venue: "binanceusdm", short_venue: "bybit",
  long_symbol: "BTC/USDT:USDT", short_symbol: "BTC/USDT:USDT",
  long_funding_rate: 0.0001, short_funding_rate: 0.0009,
  spread_pct: 5, net_apr_pct: 4.5, min_volume_usd: 1_500_000,
  status: "new", detected_at: new Date().toISOString(), expires_at: new Date().toISOString(),
  ...overrides,
});

describe("OpportunitiesTable", () => {
  it("renders a row per opportunity with formatted APR and volume", () => {
    render(OpportunitiesTable, { items: [baseOpp({ asset: "BTC", net_apr_pct: 12.345, min_volume_usd: 2_500_000 })] });
    const row = screen.getByTestId("op-row");
    expect(row).toBeInTheDocument();
    expect(row).toHaveAttribute("data-asset", "BTC");
    expect(screen.getByText("12.35%")).toBeInTheDocument();
    expect(screen.getByText("$2.50M")).toBeInTheDocument();
    expect(screen.getByText("new")).toBeInTheDocument();
  });

  it("formats very large min_volume_usd as $XB", () => {
    render(OpportunitiesTable, { items: [baseOpp({ min_volume_usd: 3_200_000_000 })] });
    expect(screen.getByText("$3.20B")).toBeInTheDocument();
  });

  it("formats very small min_volume_usd as $X.YY", () => {
    render(OpportunitiesTable, { items: [baseOpp({ min_volume_usd: 1234 })] });
    expect(screen.getByText("$1.23K")).toBeInTheDocument();
  });

  it("formats large APR as integer percent", () => {
    render(OpportunitiesTable, { items: [baseOpp({ net_apr_pct: 1500 })] });
    expect(screen.getByText("1500%")).toBeInTheDocument();
  });

  it("renders empty state when items is empty", () => {
    render(OpportunitiesTable, { items: [] });
    expect(screen.getByText(/no opportunities yet/i)).toBeInTheDocument();
  });

  it("invokes onSelect with the opportunity when a row is clicked", async () => {
    const onSelect = vi.fn();
    const opp = baseOpp({ id: "xyz", asset: "ETH" });
    render(OpportunitiesTable, { items: [opp], onSelect });
    const row = screen.getByTestId("op-row");
    await fireEvent.click(row);
    expect(onSelect).toHaveBeenCalledWith(opp);
  });
});

describe("PositionsPanel", () => {
  const basePos = (overrides: Partial<Position> = {}): Position => ({
    id: "p1", asset: "ETH", long_venue: "bybit", short_venue: "binanceusdm",
    quantity: 0.5, entry_spread_pct: 0.5, funding_collected: 12.5,
    unrealized_pnl: 3.4, opened_at: new Date().toISOString(), status: "open",
    ...overrides,
  });

  it("renders position asset, venues, qty and pnl", () => {
    render(PositionsPanel, { positions: [basePos()] });
    expect(screen.getByText("ETH")).toBeInTheDocument();
    expect(screen.getByText("bybit")).toBeInTheDocument();
    expect(screen.getByText("binanceusdm")).toBeInTheDocument();
    expect(screen.getByTestId("position-subtitle")).toHaveTextContent(/qty 0\.5000/);
    expect(screen.getByTestId("position-pnl")).toHaveTextContent(/\+\$3\.40/);
    expect(screen.getByText("open")).toBeInTheDocument();
  });

  it("shows negative pnl in danger tone", () => {
    render(PositionsPanel, { positions: [basePos({ unrealized_pnl: -1.5 })] });
    const el = screen.getByTestId("position-pnl");
    expect(el).toBeInTheDocument();
    expect(el.textContent ?? "").toContain("1.50");
    expect(el).toHaveClass("text-danger");
    expect(el).toHaveClass("text-danger");
  });

  it("invokes onClose with the position when X is clicked", async () => {
    const onClose = vi.fn();
    const pos = basePos({ id: "abc" });
    render(PositionsPanel, { positions: [pos], onClose });
    const row = screen.getByTestId("position-row");
    const button = row.querySelector("button")!;
    await fireEvent.click(button);
    expect(onClose).toHaveBeenCalledWith(pos);
  });

  it("renders empty state when positions is empty", () => {
    render(PositionsPanel, { positions: [] });
    expect(screen.getByText(/no open positions/i)).toBeInTheDocument();
  });
});

describe("ConfirmDialog", () => {
  it("does not render when open is false", () => {
    render(ConfirmDialog, { open: false, title: "X", body: "y" });
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
  });

  it("renders title and body when open", () => {
    render(ConfirmDialog, { open: true, title: "Confirm?", body: "Are you sure?" });
    expect(screen.getByRole("dialog")).toBeInTheDocument();
    expect(screen.getByText("Confirm?")).toBeInTheDocument();
    expect(screen.getByText("Are you sure?")).toBeInTheDocument();
  });

  it("invokes onConfirm when CTA is clicked", async () => {
    const onConfirm = vi.fn();
    render(ConfirmDialog, { open: true, title: "X", body: "y", onConfirm });
    await fireEvent.click(screen.getByTestId("confirm-cta"));
    expect(onConfirm).toHaveBeenCalledOnce();
  });

  it("invokes onCancel when Cancel button is clicked", async () => {
    const onCancel = vi.fn();
    render(ConfirmDialog, { open: true, title: "X", body: "y", onCancel });
    await fireEvent.click(screen.getByText("Cancel"));
    expect(onCancel).toHaveBeenCalledOnce();
  });
});
