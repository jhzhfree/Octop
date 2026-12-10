import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { expect, it, vi } from "vitest";
import type { JiraAdminConfig } from "../../../api/modules/adminJira";

const { config, save, bind, test, testIssue } = vi.hoisted(() => ({
  config: vi.fn(),
  save: vi.fn(),
  bind: vi.fn(),
  test: vi.fn(),
  testIssue: vi.fn(),
}));
vi.mock("../../../api/modules/adminJira", () => ({
  adminJiraApi: { config, save, bind, test, testIssue },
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
        identity_status: "active",
      },
    ];
    return state.bindings[0];
  });
  test.mockResolvedValue({
    status: "ready",
    tools: { get_jira_issue: "available", list_jira_issues: "discover_only" },
  });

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
  expect(screen.getByText("adminJira.identityStatus.active")).toBeVisible();

  fireEvent.click(screen.getByRole("button", { name: "adminJira.test" }));
  expect(await screen.findByText("adminJira.probe.ready")).toBeVisible();
  expect(test).toHaveBeenCalledWith("expert-1", "octop-managed");
  expect(
    screen.getByText("adminJira.toolPermissions.tool.get_jira_issue"),
  ).toBeVisible();
  expect(
    screen.getByText("adminJira.toolPermissions.status.available"),
  ).toBeVisible();
  expect(
    screen.getByText("adminJira.toolPermissions.tool.list_jira_issues"),
  ).toBeVisible();
  expect(
    screen.getByText("adminJira.toolPermissions.status.discover_only"),
  ).toBeVisible();

  state.bindings = [{ ...state.bindings[0], identity_status: "revoked" }];
  fireEvent.click(
    screen.getByRole("button", { name: "adminJira.refreshBindings" }),
  );
  expect(
    await screen.findByText("adminJira.identityStatus.revoked"),
  ).toBeVisible();
  expect(screen.queryByText("adminJira.probe.ready")).not.toBeInTheDocument();

  testIssue.mockResolvedValue({ status: "verified" });
  fireEvent.click(
    screen.getByRole("button", { name: "adminJira.issueProbe.open" }),
  );
  const project = await screen.findByLabelText("adminJira.issueProbe.project");
  const issue = screen.getByLabelText("adminJira.issueProbe.issue");
  const run = screen.getByRole("button", { name: "adminJira.issueProbe.run" });
  fireEvent.change(project, { target: { value: "plat" } });
  fireEvent.change(issue, { target: { value: "fin-42" } });
  fireEvent.click(run);
  await waitFor(() =>
    expect(screen.getByText("adminJira.issueProbe.invalidIssue")).toBeVisible(),
  );
  expect(testIssue).not.toHaveBeenCalled();
  fireEvent.change(issue, { target: { value: "plat-42" } });
  fireEvent.click(run);
  expect(
    await screen.findByText("adminJira.issueProbe.verified"),
  ).toBeVisible();
  expect(testIssue).toHaveBeenCalledWith("expert-1", {
    project_key: "PLAT",
    issue_key: "PLAT-42",
    expected_client_id: "octop-managed",
  });
});
