// Smoke tests for TriangularScannerControl. The component polls the
// scanner-status endpoint once per second and exposes a "Run now"
// button. The full async data-path is verified end-to-end via curl
// against the live backend (the jsdom event loop doesn't reliably
// flush Svelte's onMount-async chains in time for assertions here).

import { describe, it, expect } from "vitest";
import { render } from "@testing-library/svelte";

import TriangularScannerControl from "./TriangularScannerControl.svelte";

describe("TriangularScannerControl", () => {
  it("renders the toolbar with the Run-now button even before the first polling response arrives", () => {
    const { container } = render(TriangularScannerControl);
    expect(
      container.querySelector('[data-testid="tri-scanner-control"]'),
    ).not.toBeNull();
    expect(
      container.querySelector('[data-testid="tri-run-now"]'),
    ).not.toBeNull();
  });
});
