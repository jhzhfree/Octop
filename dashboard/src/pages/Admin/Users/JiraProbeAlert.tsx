import { Alert, Space, Typography } from "antd";
import { useTranslation } from "react-i18next";
import type {
  JiraIssueProbe,
  JiraProbe,
  JiraProbeResult,
  JiraProjectProbe,
} from "../../../api/modules/adminJira";

export default function JiraProbeAlert({
  result,
  message,
}: {
  result: JiraProbeResult<JiraProbe | JiraIssueProbe | JiraProjectProbe>;
  message: string;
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
        (diagnostic || requestId) && (
          <Space direction="vertical" size={4}>
            {diagnostic && t(`adminJira.diagnostic.${diagnostic}`)}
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
