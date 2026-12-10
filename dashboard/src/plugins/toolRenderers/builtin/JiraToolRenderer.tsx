import { Alert, Card, List, Space, Tag, Typography } from "antd";
import { useTranslation } from "react-i18next";
import type { ToolRendererRegistration, ToolRenderProps } from "../types";
import { DefaultToolRenderer } from "./DefaultToolRenderer";

const ISSUE_TOOL = "get_jira_issue";
const PROJECT_TOOL = "list_jira_issues";
const DIRECTORY_TOOL = "list_jira_projects";
const ERRORS = [
  "JIRA_ACCESS_DENIED",
  "JIRA_ISSUE_UNAVAILABLE",
  "JIRA_PROJECT_UNAVAILABLE",
  "JIRA_GATEWAY_UNAVAILABLE",
  "JIRA_PROJECT_DIRECTORY_UNAVAILABLE",
] as const;
type JiraError = (typeof ERRORS)[number];

interface JiraIssue {
  issue_key: string;
  summary: string;
  status: string;
  issue_type: string;
}

interface JiraProject {
  project_key: string;
  issue_lookup: boolean;
  project_listing: boolean;
}

type JiraResult =
  | { kind: "error"; code: JiraError }
  | { kind: "issue"; issue: JiraIssue }
  | { kind: "project"; project: string; issues: JiraIssue[]; hasMore: boolean }
  | { kind: "directory"; projects: JiraProject[] };

function isRecord(value: unknown): value is Record<string, unknown> {
  return value !== null && typeof value === "object" && !Array.isArray(value);
}

function isIssue(value: unknown): value is JiraIssue {
  return (
    isRecord(value) &&
    typeof value.issue_key === "string" &&
    typeof value.summary === "string" &&
    typeof value.status === "string" &&
    typeof value.issue_type === "string"
  );
}

function isProject(value: unknown): value is JiraProject {
  return (
    isRecord(value) &&
    typeof value.project_key === "string" &&
    typeof value.issue_lookup === "boolean" &&
    typeof value.project_listing === "boolean"
  );
}

function readJiraResult(
  toolName: string,
  data: unknown,
): JiraResult | undefined {
  if (
    ![ISSUE_TOOL, PROJECT_TOOL, DIRECTORY_TOOL].includes(toolName) ||
    !isRecord(data)
  ) {
    return undefined;
  }
  if ("error" in data) {
    const code = ERRORS.find((error) => error === data.error);
    return code ? { kind: "error", code } : undefined;
  }
  if (toolName === DIRECTORY_TOOL) {
    return Array.isArray(data.projects) &&
      data.projects.length <= 200 &&
      data.projects.every(isProject)
      ? { kind: "directory", projects: data.projects }
      : undefined;
  }
  if (typeof data.asset_id !== "string") return undefined;
  if (toolName === ISSUE_TOOL && isIssue(data)) {
    return { kind: "issue", issue: data };
  }
  if (
    toolName === PROJECT_TOOL &&
    typeof data.has_more === "boolean" &&
    Array.isArray(data.issues) &&
    data.issues.length <= 10 &&
    data.issues.every(isIssue)
  ) {
    return {
      kind: "project",
      project: data.asset_id,
      issues: data.issues,
      hasMore: data.has_more,
    };
  }
  return undefined;
}

function IssueFields({ issue }: { issue: JiraIssue }) {
  return (
    <Space direction="vertical" size={4}>
      <Typography.Text code>{issue.issue_key}</Typography.Text>
      <Typography.Text strong>{issue.summary}</Typography.Text>
      <Space wrap size={4}>
        <Tag>{issue.status}</Tag>
        <Tag>{issue.issue_type}</Tag>
      </Space>
    </Space>
  );
}

function JiraToolRenderer(props: ToolRenderProps) {
  const { t } = useTranslation();
  const result = readJiraResult(props.toolName, props.data);
  if (!result) return <DefaultToolRenderer {...props} />;

  const title = t(
    props.toolName === ISSUE_TOOL
      ? "chat.jiraResult.issue"
      : props.toolName === DIRECTORY_TOOL
      ? "chat.jiraResult.directory"
      : "chat.jiraResult.project",
  );
  if (result.kind === "error") {
    return (
      <Alert
        showIcon
        type="warning"
        message={title}
        description={t(`chat.jiraResult.errors.${result.code}`)}
      />
    );
  }
  if (result.kind === "issue") {
    return (
      <Card size="small" title={title}>
        <IssueFields issue={result.issue} />
      </Card>
    );
  }

  if (result.kind === "directory") {
    return (
      <Card size="small" title={title}>
        <List
          size="small"
          dataSource={result.projects}
          rowKey="project_key"
          locale={{ emptyText: t("chat.jiraResult.noProjects") }}
          pagination={
            result.projects.length > 10
              ? { pageSize: 10, size: "small", showSizeChanger: false }
              : false
          }
          renderItem={(project) => (
            <List.Item>
              <Space wrap>
                <Typography.Text code>{project.project_key}</Typography.Text>
                {project.issue_lookup && (
                  <Tag>{t("chat.jiraResult.issue")}</Tag>
                )}
                {project.project_listing && (
                  <Tag>{t("chat.jiraResult.project")}</Tag>
                )}
              </Space>
            </List.Item>
          )}
        />
      </Card>
    );
  }

  return (
    <Card
      size="small"
      title={t("chat.jiraResult.projectTitle", { project: result.project })}
    >
      {result.issues.length === 0 ? (
        <Typography.Text>{t("chat.jiraResult.empty")}</Typography.Text>
      ) : (
        <List
          size="small"
          dataSource={result.issues}
          rowKey="issue_key"
          renderItem={(issue) => (
            <List.Item>
              <IssueFields issue={issue} />
            </List.Item>
          )}
        />
      )}
      {result.hasMore && (
        <Typography.Text type="secondary">
          {t("chat.jiraResult.more")}
        </Typography.Text>
      )}
    </Card>
  );
}

export const jiraToolRenderer: ToolRendererRegistration = {
  id: "jira-read-result",
  pluginId: "builtin",
  tools: [ISSUE_TOOL, PROJECT_TOOL, DIRECTORY_TOOL],
  pinResult: (tool, result) => readJiraResult(tool, result) !== undefined,
  component: JiraToolRenderer,
};
