import { request } from "../request";

export type JiraExpert = { agent_id: string; name: string; owner: string };
export type JiraBinding = {
  agent_id: string;
  client_id: string | null;
  source: "managed" | "server";
  status: "configured" | "rebind_required" | "removed";
  identity_status?:
    | "active"
    | "pending"
    | "expired"
    | "revoked"
    | "missing"
    | "scope_mismatch"
    | "expert_unavailable"
    | "directory_blocked"
    | "unavailable"
    | null;
};
export type JiraProbe = "ready" | "missing_tool" | "unavailable" | "unbound";

export type JiraIssueProbe =
  | "verified"
  | "issue_unavailable"
  | "unavailable"
  | "unbound";

export type JiraProjectProbe =
  | "verified"
  | "empty"
  | "project_unavailable"
  | "unavailable"
  | "unbound";

type JiraProbeStatus = JiraProbe | JiraIssueProbe | JiraProjectProbe;
type JiraDiagnostic =
  | "configuration_error"
  | "identity_rejected"
  | "identity_unavailable"
  | "gateway_denied"
  | "gateway_unavailable"
  | "jira_upstream_unavailable";

export type JiraProbeResult<Status extends JiraProbeStatus> = {
  status: Status;
  diagnostic?: JiraDiagnostic;
  gateway_request_id?: string;
};

export type JiraToolStatus =
  | "available"
  | "discover_only"
  | "not_discovered"
  | "legacy_discovery"
  | "not_read_only"
  | "invalid_metadata";

export type JiraToolPermissions = Record<
  "get_jira_issue" | "list_jira_issues",
  JiraToolStatus
>;

export type JiraConnectionProbe = JiraProbeResult<JiraProbe> & {
  tools?: JiraToolPermissions;
};

type JiraProbeHistoryEntry = {
  id: string;
  created_at: number;
  actor: string | null;
  kind: "connection" | "issue" | "project";
  status: JiraProbeStatus | "unknown";
  diagnostic: JiraDiagnostic | null;
  gateway_request_id: string | null;
  client_id?: string | null;
  tools?: JiraToolPermissions | null;
};

export type JiraProbeHistory = {
  items: JiraProbeHistoryEntry[];
  next_before: string | null;
  current_client_id?: string | null;
};

export interface JiraAdminConfig {
  identity_enabled: boolean;
  endpoint: string | null;
  server_endpoint: string | null;
  server_error: boolean;
  experts: JiraExpert[];
  bindings: JiraBinding[];
}

const PATH = "/admin/jira";
const bindingPath = (agentId: string) =>
  PATH + "/bindings/" + encodeURIComponent(agentId);

type ProjectProbeInput = { project_key: string; expected_client_id: string };

export const adminJiraApi = {
  config: (signal?: AbortSignal) => request<JiraAdminConfig>(PATH, { signal }),
  save: (endpoint: string) =>
    request<void>(PATH, { method: "PUT", body: JSON.stringify({ endpoint }) }),
  bind: (agentId: string, clientId: string | null) =>
    request<JiraBinding>(bindingPath(agentId), {
      method: "PUT",
      body: JSON.stringify({ expected_client_id: clientId }),
    }),
  remove: (agentId: string, clientId: string) =>
    request<void>(
      bindingPath(agentId) + "?client_id=" + encodeURIComponent(clientId),
      { method: "DELETE" },
    ),
  testIssue: (
    agentId: string,
    values: ProjectProbeInput & { issue_key: string },
  ) =>
    request<JiraProbeResult<JiraIssueProbe>>(
      bindingPath(agentId) + "/test-issue",
      { method: "POST", body: JSON.stringify(values) },
    ),
  testProject: (agentId: string, values: ProjectProbeInput) =>
    request<JiraProbeResult<JiraProjectProbe>>(
      bindingPath(agentId) + "/test-project",
      { method: "POST", body: JSON.stringify(values) },
    ),
  test: (agentId: string, clientId: string) =>
    request<JiraConnectionProbe>(
      bindingPath(agentId) +
        "/test?include_tools=true&expected_client_id=" +
        encodeURIComponent(clientId),
      { method: "POST" },
    ),
  history: (agentId: string, before?: string, signal?: AbortSignal) =>
    request<JiraProbeHistory>(
      bindingPath(agentId) +
        "/test-history" +
        (before ? "?before=" + encodeURIComponent(before) : ""),
      { signal },
    ),
};
