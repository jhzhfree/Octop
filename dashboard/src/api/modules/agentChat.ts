import { request } from "../request";
import type { LocalizedText } from "../../utils/localizedText";

export interface ChatWelcomeResponse {
  welcome_message?: LocalizedText;
  jira_configured?: boolean;
  quick_prompts?: Array<{
    title: LocalizedText;
    description: LocalizedText;
    prompt: LocalizedText;
    color?: string;
    icon_name?: string | null;
    expert?: string;
    agent_id?: string;
  }>;
  task_examples?: { zh?: string[]; en?: string[] } | null;
}

export interface JiraProjectGrant {
  project_key: string;
  issue_lookup: boolean;
  project_listing: boolean;
}

export interface JiraProjectDirectory {
  status: "ready" | "unsupported" | "unbound" | "unavailable";
  projects: JiraProjectGrant[];
}

export const agentChatApi = {
  welcome: (agentId: string) =>
    request<ChatWelcomeResponse>(
      `/agents/${encodeURIComponent(agentId)}/chat/welcome`,
    ),

  jiraProjects: (agentId: string, signal: AbortSignal) =>
    request<JiraProjectDirectory>(
      `/agents/${encodeURIComponent(agentId)}/chat/jira-projects`,
      { signal, cache: "no-store" },
    ),

  polish: (agentId: string, text: string, defaultModel?: string | null) =>
    request<{ text: string }>(
      `/agents/${encodeURIComponent(agentId)}/chat/polish`,
      {
        method: "POST",
        body: JSON.stringify({
          text,
          ...(defaultModel ? { default_model: defaultModel } : {}),
        }),
      },
    ),
};
