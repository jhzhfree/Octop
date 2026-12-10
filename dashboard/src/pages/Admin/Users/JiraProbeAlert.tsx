import { Alert, Space, Typography } from "antd";
import { useTranslation } from "react-i18next";
import type {
  JiraIssueProbe,
  JiraProbe,
  JiraProbeResult,
  JiraProjectProbe,
  JiraToolPermissions,
} from "../../../api/modules/adminJira";
import JiraToolPermissionList from "./JiraToolPermissionList";

export default function JiraProbeAlert({
  result,
  message,
  tools,
}: {
  result: JiraProbeResult<JiraProbe | JiraIssueProbe | JiraProjectProbe>;
  message: string;
  tools?: JiraToolPermissions;
}) {
  const { t } = useTranslation();
  const { diagnostic, gateway_request_id: requestId, status } = result;
  return (
    <Alert
      showIcon
      type={
        ["ready", "verified", "empty"].includes(status) ? "success" : "warning"
      }
      message={message}
      description={
        (diagnostic || requestId || tools) && (
          <Space direction="vertical" size={4}>
            {diagnostic && t(`adminJira.diagnostic.${diagnostic}`)}
            {tools && <JiraToolPermissionList tools={tools} />}
            {requestId && (
              <div>
                {t("adminJira.gatewayRequestId")}{" "}
                <Typography.Text copyable code>
                  {requestId}
                </Typography.Text>
              </div>
            )}
          </Space>
        )
      }
    />
  );
}
