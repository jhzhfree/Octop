import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { expect, it, vi } from "vitest";
import type { JiraAdminConfig } from "../../../api/modules/adminJira";

const { config, save, bind, test } = vi.hoisted(() => ({
  config: vi.fn(),
  save: vi.fn(),
  bind: vi.fn(),
  test: vi.fn(),
}));
vi.mock("../../../api/modules/adminJira", () => ({
  adminJiraApi: { config, save, bind, test },
}));
vi.mock("../../../api/request", () => ({
  captureAuthSession: () => ({ token: "admin", generation: 1 }),
  isCurrentAuthSession: () => true,
}));

import JiraPanel from "./JiraPanel";

it("saves a gateway, binds a private expert, and tests the bound identity", async () => {
  const endpoint = "https://mcp.example/mcp/acme/jira/modern";
  const state: JiraAdminConfig = {
    identity_enabled: true,
    endpoint: null,
    server_endpoint: null,
    server_error: false,
    experts: [{ agent_id: "expert-1", name: "Project expert", owner: "alice" }],
    bindings: [],
  };
  config.mockImplementation(async () => ({ ...state }));
  save.mockImplementation(async (value: string) => {
    state.endpoint = value;
  });
  bind.mockImplementation(async (value: string) => {
    state.bindings = [
      {
        agent_id: value,
        client_id: "octop-managed",
        source: "managed",
        status: "configured",
      },
    ];
    return state.bindings[0];
  });
  test.mockResolvedValue({ status: "ready" });

  render(<JiraPanel />);
  const input = await screen.findByLabelText("adminJira.endpoint");
  await waitFor(() => expect(input).toBeEnabled());
  fireEvent.change(input, { target: { value: endpoint } });
  fireEvent.click(screen.getByRole("button", { name: "adminJira.save" }));
  await waitFor(() => expect(save).toHaveBeenCalledWith(endpoint));

  const select = screen.getByRole("combobox", { name: "adminJira.expert" });
  await waitFor(() => expect(select).toBeEnabled());
  fireEvent.mouseDown(select);
  const option = await screen.findByText("Project expert · alice");
  fireEvent.click(option);
  fireEvent.click(screen.getByRole("button", { name: "adminJira.bind" }));
  await waitFor(() => expect(bind).toHaveBeenCalledWith("expert-1", null));
  expect(await screen.findByText("octop-managed")).toBeVisible();

  fireEvent.click(screen.getByRole("button", { name: "adminJira.test" }));
  expect(await screen.findByText("adminJira.probe.ready")).toBeVisible();
  expect(test).toHaveBeenCalledWith("expert-1");
});
