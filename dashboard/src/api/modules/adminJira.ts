import { request } from "../request";

export type JiraExpert = { agent_id: string; name: string; owner: string };
export type JiraBinding = {
  agent_id: string;
  client_id: string | null;
  source: "managed" | "server";
  status: "configured" | "rebind_required" | "removed";
};
export type JiraProbe = "ready" | "missing_tool" | "unavailable" | "unbound";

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
  test: (agentId: string) =>
    request<{ status: JiraProbe }>(bindingPath(agentId) + "/test", {
      method: "POST",
    }),
};
