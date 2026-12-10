import { useEffect, useState } from "react";
import { Alert, Button, List, Modal, Space, Tag, Typography } from "antd";
import { useTranslation } from "react-i18next";
import {
  adminJiraApi,
  type JiraProbeHistory,
} from "../../../api/modules/adminJira";
import { captureAuthSession, isCurrentAuthSession } from "../../../api/request";
import { useServerTimezone } from "../../../hooks/useServerTimezone";
import { apiErrorMessage } from "../../../utils/apiError";
import { formatServerDateTime } from "../../../utils/formatMessageTime";
import JiraToolPermissionList from "./JiraToolPermissionList";

export default function JiraProbeHistoryModal({
  agentId,
  expert,
  onClose,
}: {
  agentId: string;
  expert: string;
  onClose: () => void;
}) {
  const { t } = useTranslation();
  const timeZone = useServerTimezone();
  const [page, setPage] = useState<{ before?: string }>({});
  const [items, setItems] = useState<JiraProbeHistory["items"]>([]);
  const [currentClientId, setCurrentClientId] = useState<string | null>();
  const [next, setNext] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<unknown>();

  useEffect(() => {
    const abort = new AbortController();
    const session = captureAuthSession();
    const current = () =>
      !abort.signal.aborted && isCurrentAuthSession(session);
    adminJiraApi.history(agentId, page.before, abort.signal).then(
      (result) => {
        if (!current()) return;
        setItems((previous) =>
          page.before ? [...previous, ...result.items] : result.items,
        );
        setNext(result.next_before);
        setCurrentClientId(result.current_client_id);
        setLoading(false);
      },
      (cause) => {
        if (!current()) return;
        setError(cause);
        setLoading(false);
      },
    );
    return () => abort.abort();
  }, [agentId, page]);

  function requestPage(before?: string) {
    setLoading(true);
    setError(undefined);
    setPage({ before });
  }

  return (
    <Modal
      open
      title={t("adminJira.history.title", { expert })}
      onCancel={onClose}
      footer={null}
    >
      {error != null && (
        <Alert
          showIcon
          type="error"
          message={apiErrorMessage(error, t("adminJira.error"), t)}
        />
      )}
      {(items.length > 0 || error == null) && (
        <List
          loading={loading}
          locale={{ emptyText: t("adminJira.history.empty") }}
          dataSource={items}
          rowKey="id"
          renderItem={(entry) => (
            <List.Item>
              <Space direction="vertical" size={4}>
                <Space wrap>
                  <Typography.Text strong>
                    {t(`adminJira.history.kind.${entry.kind}`)}
                  </Typography.Text>
                  <Tag
                    color={
                      ["ready", "verified", "empty"].includes(entry.status)
                        ? "success"
                        : entry.status === "unknown"
                        ? "default"
                        : "warning"
                    }
                  >
                    {t(`adminJira.history.status.${entry.status}`)}
                  </Tag>
                </Space>
                <Typography.Text type="secondary">
                  {formatServerDateTime(entry.created_at, timeZone)}
                  {entry.actor && ` · ${entry.actor}`}
                </Typography.Text>
                {entry.client_id ? (
                  <Space wrap>
                    {t("adminJira.history.testedClient")}
                    <Typography.Text copyable code>
                      {entry.client_id}
                    </Typography.Text>
                    {currentClientId !== undefined && (
                      <Tag>
                        {t(
                          entry.client_id === currentClientId
                            ? "adminJira.history.currentClient"
                            : "adminJira.history.previousClient",
                        )}
                      </Tag>
                    )}
                  </Space>
                ) : (
                  <Typography.Text type="secondary">
                    {t("adminJira.history.unknownClient")}
                  </Typography.Text>
                )}
                {entry.diagnostic && (
                  <Typography.Text>
                    {t(`adminJira.diagnostic.${entry.diagnostic}`)}
                  </Typography.Text>
                )}
                {entry.tools && <JiraToolPermissionList tools={entry.tools} />}
                {entry.gateway_request_id && (
                  <div>
                    {t("adminJira.gatewayRequestId")}{" "}
                    <Typography.Text copyable code>
                      {entry.gateway_request_id}
                    </Typography.Text>
                  </div>
                )}
              </Space>
            </List.Item>
          )}
        />
      )}
      {(error != null || next) && (
        <Button
          style={{ marginTop: 12 }}
          loading={loading}
          onClick={() =>
            requestPage(error != null ? page.before : next ?? undefined)
          }
        >
          {t(
            error != null
              ? "adminJira.history.retry"
              : "adminJira.history.more",
          )}
        </Button>
      )}
    </Modal>
  );
}
