import { act, render, screen, waitFor } from "@testing-library/react";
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
  delegation.mockReset();
  status.mockReset();
  vi.useRealTimers();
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

it("polls ERP revocation status and enables a new authorization after confirmation", async () => {
  vi.useFakeTimers();
  status.mockResolvedValue({ enabled: true, cost_centers: [], requests: [] });
  delegation
    .mockResolvedValueOnce({ state: "REVOKED", provider_revocation: "PENDING" })
    .mockRejectedValueOnce(new Error("temporary gateway outage"))
    .mockResolvedValueOnce({
      state: "REVOKED",
      provider_revocation: "CONFIRMED",
    });

  await act(async () => {
    render(<ProcurementPanel />);
  });
  const authorize = screen.getByRole("button", {
    name: "procurement.delegation.authorize",
  });
  expect(authorize).toBeDisabled();
  expect(
    screen.getByText("procurement.delegation.revocation.PENDING"),
  ).toBeVisible();
  await act(() => vi.advanceTimersByTimeAsync(5000));
  expect(authorize).toBeDisabled();
  await act(() => vi.advanceTimersByTimeAsync(5000));
  expect(
    screen.getByText("procurement.delegation.revocation.CONFIRMED"),
  ).toBeVisible();
  expect(authorize).toBeEnabled();
  await act(() => vi.advanceTimersByTimeAsync(5000));
  expect(delegation).toHaveBeenCalledTimes(3);
});
