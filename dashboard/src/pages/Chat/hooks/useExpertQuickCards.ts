import { useEffect, useState } from "react";
import { useTranslation } from "react-i18next";
import { agentChatApi } from "../../../api/modules/agentChat";
import { captureAuthSession, isCurrentAuthSession } from "../../../api/request";
import type { OctopAgent } from "../../../context/AgentContext";
import { pickLocale, type LocalizedText } from "../../../utils/localizedText";
import type { WelcomeQuickCard } from "../components/WelcomeScreen";

interface WelcomePromptDto {
  title: LocalizedText;
  description: LocalizedText;
  prompt: LocalizedText;
  color?: string;
  icon_name?: string | null;
  expert?: string;
}

function mapQuickPrompts(
  prompts: WelcomePromptDto[] | undefined,
  locale: "zh" | "en",
): WelcomeQuickCard[] {
  return (prompts ?? []).map((p) => ({
    title: pickLocale(p.title, locale),
    description: pickLocale(p.description, locale),
    prompt: pickLocale(p.prompt, locale),
    color: p.color || "#e8f4ff",
    icon_name: p.icon_name ?? null,
    expertName: p.expert?.trim() || undefined,
  }));
}

export function useExpertChatWelcome(agent: OctopAgent | null): {
  quickCards: WelcomeQuickCard[];
  welcomeSuffix: string | null;
  jiraConfigured: boolean;
} {
  const { i18n } = useTranslation();
  const [fetchedCards, setFetchedCards] = useState<WelcomeQuickCard[]>([]);
  const [welcomeSuffix, setWelcomeSuffix] = useState<string | null>(null);
  const [jiraAgentId, setJiraAgentId] = useState<string | null>(null);

  useEffect(() => {
    let cancelled = false;
    const auth = captureAuthSession();
    const locale: "zh" | "en" = i18n.language.startsWith("zh") ? "zh" : "en";
    const agentId = agent?.agent_id;
    if (!agentId) {
      setFetchedCards([]);
      setWelcomeSuffix(null);
      setJiraAgentId(null);
      return;
    }

    void agentChatApi
      .welcome(agentId)
      .then((data) => {
        if (cancelled || !isCurrentAuthSession(auth)) return;
        setJiraAgentId(data.jira_configured === true ? agentId : null);
        setFetchedCards(mapQuickPrompts(data.quick_prompts, locale));
        setWelcomeSuffix(
          pickLocale(data.welcome_message, locale, { crossFallback: false }) ||
            null,
        );
      })
      .catch(() => {
        if (!cancelled && isCurrentAuthSession(auth)) {
          setFetchedCards([]);
          setWelcomeSuffix(null);
          setJiraAgentId(null);
        }
      });

    return () => {
      cancelled = true;
    };
  }, [agent?.agent_id, i18n.language]);

  return {
    quickCards: fetchedCards,
    welcomeSuffix,
    jiraConfigured: jiraAgentId !== null && jiraAgentId === agent?.agent_id,
  };
}
