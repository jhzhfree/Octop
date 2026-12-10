import { Space, Tag } from "antd";
import { useTranslation } from "react-i18next";
import type { JiraToolPermissions } from "../../../api/modules/adminJira";

const TOOLS = ["get_jira_issue", "list_jira_issues"] as const;

export default function JiraToolPermissionList({
  tools,
}: {
  tools: JiraToolPermissions;
}) {
  const { t } = useTranslation();
  return (
    <Space
      direction="vertical"
      size={4}
      role="group"
      aria-label={t("adminJira.toolPermissions.label")}
    >
      {TOOLS.map((name) => (
        <Space key={name} wrap>
          {t(`adminJira.toolPermissions.tool.${name}`)}
          <Tag color={tools[name] === "available" ? "success" : "default"}>
            {t(`adminJira.toolPermissions.status.${tools[name]}`)}
          </Tag>
        </Space>
      ))}
    </Space>
  );
}
