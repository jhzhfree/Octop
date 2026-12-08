import { render, screen, waitFor } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";

const { delegation, status } = vi.hoisted(() => ({
  delegation: vi.fn(),
  status: vi.fn(),
}));

vi.mock("../../api/modules/enterpriseAssistant", () => ({
  procurementApi: { delegation, status },
}));

import ProcurementPanel from "./ProcurementPanel";

afterEach(() => {
  window.history.replaceState(null, "", "/");
  vi.clearAllMocks();
});

it("removes callback credentials and completes consent once for the signed-in employee", async () => {
  window.history.replaceState(
    null,
    "",
    "/tasks/enterprise-assistant?code=one-time-code&state=erp-state",
  );
  status.mockResolvedValue({
    enabled: true,
    cost_centers: ["CC-OPS"],
    requests: [],
  });
  delegation.mockResolvedValue({
    state: "ACTIVE",
    account: "ERP_ALICE",
    authorization_url: null,
  });

  render(<ProcurementPanel />);

  expect(await screen.findByText("ERP_ALICE")).toBeVisible();
  await waitFor(() =>
    expect(delegation).toHaveBeenCalledWith("COMPLETE", {
      state: "erp-state",
      code: "one-time-code",
    }),
  );
  expect(
    delegation.mock.calls.filter(([action]) => action === "COMPLETE"),
  ).toHaveLength(1);
  expect(window.location.search).toBe("");
  expect(
    screen.getByText("procurement.delegation.states.ACTIVE"),
  ).toBeVisible();
});
