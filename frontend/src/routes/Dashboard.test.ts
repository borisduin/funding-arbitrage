import { describe, it, expect, vi, beforeEach, afterEach } from "vitest";
import { render } from "@testing-library/svelte";
import Dashboard from "./Dashboard.svelte";

// Mock the WS-backed opportunities store globally so the test does
// not touch a real WebSocket. The mock keeps the same shape as the
// production store.
vi.mock("$lib/stores/opportunities", async () => {
  const actual = await vi.importActual<typeof import("$lib/stores/opportunities")>("$lib/stores/opportunities");
  return {
    ...actual,
    createOpportunitiesStore: () => ({
      subscribe: (run: (s: { items: unknown[]; connection: string; lastEventAt: number | null; lastError: null }) => void) => {
        run({ items: [], connection: "idle", lastEventAt: null, lastError: null });
        return () => {};
      },
      start: vi.fn().mockResolvedValue(undefined),
      stop: vi.fn(),
      refresh: vi.fn().mockResolvedValue(undefined),
    }),
  };
});

vi.mock("$lib/api", async () => {
  const actual = await vi.importActual<typeof import("$lib/api")>("$lib/api");
  return {
    ...actual,
    api: {
      ...actual.api,
      listOpportunities: vi.fn().mockResolvedValue([]),
      listOpenPositions: vi.fn().mockResolvedValue([]),
      listTrades: vi.fn().mockResolvedValue([]),
      listTriangularOpportunities: vi.fn().mockResolvedValue([]),
      listTriangularCycles: vi.fn().mockResolvedValue([]),
      executeTriangular: vi.fn().mockResolvedValue({ success: true, cycle_tag: "test01" }),
      listSettings: vi.fn().mockResolvedValue([]),
      getSetting: vi.fn(),
      upsertSetting: vi.fn(),
      deleteSetting: vi.fn(),
      reloadSetting: vi.fn(),
      reloadAllSettings: vi.fn(),
      getSettingHistory: vi.fn(),
    },
  };
});

describe("Dashboard", () => {
  beforeEach(() => {
    // Don't let the dashboard's WebSocket URL actually try to dial out;
    // the mocked stores don't use it.
  });
  afterEach(() => { vi.restoreAllMocks(); });

  it("renders the top-level tabs (funding, triangular, cycles, settings)", () => {
    const { container } = render(Dashboard);
    const tabs = container.querySelectorAll('[data-testid^="tab-"]');
    expect(tabs.length).toBe(4);
    expect(container.querySelector('[data-testid="tab-funding"]')).not.toBeNull();
    expect(container.querySelector('[data-testid="tab-triangular"]')).not.toBeNull();
    expect(container.querySelector('[data-testid="tab-cycles"]')).not.toBeNull();
    expect(container.querySelector('[data-testid="tab-settings"]')).not.toBeNull();
  });

  it("the funding tab is active by default", () => {
    const { container } = render(Dashboard);
    const funding = container.querySelector('[data-testid="tab-funding"]');
    // The active tab carries the active-state aria attribute or class.
    expect(funding?.getAttribute("aria-selected")).toBe("true");
    const triangular = container.querySelector('[data-testid="tab-triangular"]');
    expect(triangular?.getAttribute("aria-selected")).toBe("false");
  });

  it("renders the funding panel when no tab is switched", () => {
    const { container } = render(Dashboard);
    // The funding panel contains OpportunitiesTable, which has the funding
    // i18n heading under our setup.
    expect(container.querySelector('[data-testid="panel-funding"]')).not.toBeNull();
    // Triangular panels exist but are hidden by the tab state.
    expect(container.querySelector('[data-testid="panel-triangular"]')).toBeNull();
  });

  it("click on a tab switches the active panel", async () => {
    const { container } = render(Dashboard);
    const tab = container.querySelector('[data-testid="tab-triangular"]') as HTMLElement | null;
    expect(tab).not.toBeNull();
    // Click triggers the Svelte click handler.
    tab?.dispatchEvent(new MouseEvent("click", { bubbles: true }));
    // After Svelte reacts, the triangular panel mounts and the funding
    // panel unmounts. Wait one microtask.
    await Promise.resolve();
    expect(container.querySelector('[data-testid="panel-triangular"]')).not.toBeNull();
    expect(container.querySelector('[data-testid="panel-funding"]')).toBeNull();
  });

  it("the triangular tab panel renders", async () => {
    // Smoke check: switching to the triangular tab shows the panel.
    // End-to-end click-through is covered in api.execute.test.ts and
    // the manual smoke test (Fase 9.6).
    const { container } = render(Dashboard);
    const tab = container.querySelector('[data-testid="tab-triangular"]') as HTMLElement;
    tab.dispatchEvent(new MouseEvent("click", { bubbles: true }));
    await Promise.resolve();
    expect(container.querySelector('[data-testid="panel-triangular"]')).not.toBeNull();
  });
});
