import { render, screen, within } from "@testing-library/react";
import { expect, it } from "vitest";
import { ensureBuiltinToolRenderers } from "../ensureBuiltins";
import { builtinPluginHost } from "../host";
import { isPinnedToolUiMessage } from "../isPinnedToolUi";
import { jiraToolRenderer } from "./JiraToolRenderer";

const issue = {
  issue_key: "PLAT-42",
  summary: "Release checklist",
  status: "Open",
  issue_type: "Task",
};
const project = { asset_id: "PLAT", issues: [issue], has_more: true };

it("shows lookup and listing grants for each Jira project", () => {
  renderResult("list_jira_projects", {
    projects: [
      { project_key: "PLAT", issue_lookup: true, project_listing: false },
      { project_key: "VOID", issue_lookup: false, project_listing: true },
    ],
  });
  expect(screen.getByText("chat.jiraResult.directory")).toBeVisible();
  const [lookup, listing] = screen.getAllByRole("listitem");
  expect(within(lookup).getByText("PLAT")).toBeVisible();
  expect(within(lookup).getByText("chat.jiraResult.issue")).toBeVisible();
  expect(within(listing).getByText("VOID")).toBeVisible();
  expect(within(listing).getByText("chat.jiraResult.project")).toBeVisible();
});

function renderResult(name: string, data: unknown) {
  const Renderer = jiraToolRenderer.component;
  render(
    <Renderer
      pluginId="builtin"
      toolName={name}
      data={data}
      args={{}}
      status="done"
      isStreaming={false}
      host={builtinPluginHost}
    />,
  );
}

it("renders the allowlisted issue fields as ordinary text", () => {
  renderResult("get_jira_issue", {
    ...issue,
    asset_id: "PLAT",
    summary: "<b>Release checklist</b>",
    private_note: "Internal note",
  });
  expect(screen.getByText("PLAT-42")).toBeVisible();
  expect(screen.getByText("<b>Release checklist</b>")).toBeVisible();
  expect(screen.getByText("Open")).toBeVisible();
  expect(screen.getByText("Task")).toBeVisible();
  expect(screen.queryByText("Internal note")).not.toBeInTheDocument();
});

it("renders a project list and indicates more results", () => {
  renderResult("list_jira_issues", project);
  expect(screen.getByRole("listitem")).toHaveTextContent("PLAT-42");
  expect(screen.getByText("chat.jiraResult.more")).toBeVisible();
});

it("shows a successful empty result", () => {
  renderResult("list_jira_issues", { ...project, issues: [], has_more: false });
  expect(screen.getByText("chat.jiraResult.empty")).toBeVisible();
  expect(screen.queryByText("chat.jiraResult.more")).not.toBeInTheDocument();
});

it("shows a denied query without displaying internal details", () => {
  renderResult("get_jira_issue", {
    error: "JIRA_ACCESS_DENIED",
    detail: "private internal details",
  });
  expect(screen.getByRole("alert")).toHaveTextContent(
    "chat.jiraResult.errors.JIRA_ACCESS_DENIED",
  );
  expect(
    screen.queryByText("private internal details"),
  ).not.toBeInTheDocument();
});

it("pins recognized results in the conversation and leaves unexpected results folded", () => {
  ensureBuiltinToolRenderers();
  const pinned = (name: string, output?: string) =>
    isPinnedToolUiMessage({
      id: "tool",
      role: "tool",
      content: "",
      timestamp: 0,
      toolData: { name, output },
    });
  expect(pinned("list_jira_issues", JSON.stringify(project))).toBe(true);
  expect(pinned("get_jira_issue", '{"error":"JIRA_ISSUE_UNAVAILABLE"}')).toBe(
    true,
  );
  expect(pinned("get_jira_issue", JSON.stringify(project))).toBe(false);
  expect(pinned("list_jira_issues", '{"issues":[]}')).toBe(false);
  expect(pinned("list_jira_issues", '{"error":"Unknown error"}')).toBe(false);
  expect(pinned("list_jira_issues")).toBe(false);
});
