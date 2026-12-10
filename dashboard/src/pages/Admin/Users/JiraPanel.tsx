import { useEffect, useState } from "react";
import {
  Alert,
  Button,
  Card,
  Form,
  Input,
  Popconfirm,
  Select,
  Space,
  Table,
  Tag,
  Typography,
} from "antd";
import { useTranslation } from "react-i18next";
import {
  adminJiraApi,
  type JiraAdminConfig,
  type JiraBinding,
  type JiraConnectionProbe,
} from "../../../api/modules/adminJira";
import { captureAuthSession, isCurrentAuthSession } from "../../../api/request";
import { apiErrorMessage } from "../../../utils/apiError";
import JiraAccessProbeModal from "./JiraAccessProbeModal";
import JiraProbeAlert from "./JiraProbeAlert";
import JiraProbeHistoryModal from "./JiraProbeHistoryModal";

export default function JiraPanel() {
  const { t } = useTranslation();
  const [form] = Form.useForm<{ endpoint: string }>();
  const [data, setData] = useState<JiraAdminConfig>();
  const [agentId, setAgentId] = useState<string>();
  const [busy, setBusy] = useState("");
  const [loading, setLoading] = useState(true);
  const [revision, setRevision] = useState(0);
  const [error, setError] = useState<unknown>();
  const [historyAgentId, setHistoryAgentId] = useState<string>();
  const [accessProbe, setAccessProbe] = useState<{
    agentId: string;
    clientId: string;
    kind: "issue" | "project";
  }>();
  const [probe, setProbe] = useState<
    JiraConnectionProbe & { agentId: string }
  >();

  useEffect(() => {
    const abort = new AbortController();
    const session = captureAuthSession();
    const current = () =>
      !abort.signal.aborted && isCurrentAuthSession(session);
    adminJiraApi.config(abort.signal).then(
      (state) => {
        if (!current()) return;
        setData(state);
        setLoading(false);
      },
      (cause) => {
        if (!current()) return;
        setError(cause);
        setLoading(false);
      },
    );
    return () => abort.abort();
  }, [revision]);

  const endpoint = data?.endpoint ?? data?.server_endpoint;
  useEffect(() => {
    form.setFieldsValue({ endpoint: endpoint ?? "" });
  }, [endpoint, form]);

  const bindings = data?.bindings ?? [];
  const labels = new Map(
    data?.experts.map((expert) => [
      expert.agent_id,
      expert.name + " · " + expert.owner,
    ]),
  );
  const busyOrLoading = Boolean(busy) || loading;

  async function action(name: string, run: () => Promise<unknown>) {
    const session = captureAuthSession();
    setBusy(name);
    setError(undefined);
    setProbe(undefined);
    try {
      const result = await run();
      if (!isCurrentAuthSession(session)) return;
      if (name.startsWith("test:")) {
        setProbe({
          agentId: name.slice(5),
          ...(result as JiraConnectionProbe),
        });
      } else {
        setAgentId(undefined);
        setRevision((value) => value + 1);
      }
    } catch (cause) {
      if (isCurrentAuthSession(session)) setError(cause);
    } finally {
      if (isCurrentAuthSession(session)) setBusy("");
    }
  }

  return (
    <Space direction="vertical" size="large" style={{ width: "100%" }}>
      {error != null && (
        <Alert
          showIcon
          type="error"
          message={apiErrorMessage(error, t("adminJira.error"), t)}
        />
      )}
      {data && !data.identity_enabled && (
        <Alert
          showIcon
          type="warning"
          message={t("adminJira.identityRequired")}
        />
      )}
      {data?.server_error && (
        <Alert showIcon type="warning" message={t("adminJira.legacyError")} />
      )}
      <Card title={t("adminJira.gateway")}>
        <Form
          layout="vertical"
          form={form}
          disabled={busyOrLoading}
          onFinish={(values) =>
            void action("save", () => adminJiraApi.save(values.endpoint.trim()))
          }
        >
          <Form.Item
            name="endpoint"
            label={t("adminJira.endpoint")}
            rules={[{ required: true, whitespace: true }]}
          >
            <Input
              placeholder="https://mcp.example.com/mcp/acme/jira/modern"
              maxLength={512}
              autoComplete="off"
            />
          </Form.Item>
          <Button type="primary" htmlType="submit" loading={busy === "save"}>
            {t("adminJira.save")}
          </Button>
        </Form>
        {data?.server_endpoint && (
          <Typography.Paragraph type="secondary" style={{ margin: "12px 0 0" }}>
            {t("adminJira.legacyEndpoint")} <code>{data.server_endpoint}</code>
          </Typography.Paragraph>
        )}
      </Card>
      <Card title={t("adminJira.bindings")}>
        <Typography.Paragraph type="secondary">
          {t("adminJira.gatewayGrantHint")}
        </Typography.Paragraph>
        <Space wrap style={{ marginBottom: 16 }}>
          <Select
            aria-label={t("adminJira.expert")}
            placeholder={t("adminJira.expert")}
            showSearch
            optionFilterProp="label"
            value={agentId}
            onChange={setAgentId}
            disabled={
              busyOrLoading || !data?.endpoint || !data.identity_enabled
            }
            style={{ minWidth: 260 }}
            options={data?.experts
              .filter(
                (expert) =>
                  !bindings.some(
                    (binding) =>
                      binding.agent_id === expert.agent_id &&
                      binding.source === "managed" &&
                      binding.status !== "removed",
                  ),
              )
              .map((expert) => ({
                value: expert.agent_id,
                label: labels.get(expert.agent_id),
              }))}
          />
          <Button
            type="primary"
            disabled={
              busyOrLoading ||
              !agentId ||
              !data?.endpoint ||
              !data.identity_enabled
            }
            onClick={() =>
              agentId &&
              void action("bind", () => adminJiraApi.bind(agentId, null))
            }
          >
            {t("adminJira.bind")}
          </Button>
          <Button
            disabled={busyOrLoading}
            onClick={() => {
              setError(undefined);
              setProbe(undefined);
              setLoading(true);
              setRevision((value) => value + 1);
            }}
          >
            {t("adminJira.refreshBindings")}
          </Button>
        </Space>
        {probe && (
          <div style={{ marginBottom: 16 }}>
            <JiraProbeAlert
              result={probe}
              tools={probe.tools}
              message={t(`adminJira.probe.${probe.status}`, {
                expert: labels.get(probe.agentId) ?? probe.agentId,
              })}
            />
          </div>
        )}
        <Table<JiraBinding>
          loading={loading}
          rowKey="agent_id"
          dataSource={bindings}
          pagination={{ pageSize: 10, hideOnSinglePage: true }}
          scroll={{ x: "max-content" }}
          columns={[
            {
              title: t("adminJira.expert"),
              render: (_, row) => labels.get(row.agent_id) ?? row.agent_id,
            },
            {
              title: t("adminJira.source"),
              render: (_, row) => (
                <Tag
                  color={
                    row.status === "rebind_required" ? "warning" : "default"
                  }
                >
                  {t(`adminJira.source_${row.source}`)}
                  {row.status === "rebind_required" &&
                    " · " + t("adminJira.rebindRequired")}
                  {row.status === "removed" &&
                    " · " + t("adminJira.bindingRemoved")}
                </Tag>
              ),
            },
            {
              title: t("adminJira.clientId"),
              render: (_, row) =>
                row.client_id && (
                  <Typography.Text copyable code>
                    {row.client_id}
                  </Typography.Text>
                ),
            },
            {
              title: t("adminJira.identityStatus.title"),
              render: (_, row) =>
                row.identity_status ? (
                  <Tag
                    color={
                      row.identity_status === "active" ? "success" : "warning"
                    }
                  >
                    {t(`adminJira.identityStatus.${row.identity_status}`)}
                  </Tag>
                ) : (
                  "—"
                ),
            },
            {
              title: t("adminJira.actions"),
              render: (_, row) => {
                const history = (
                  <Button
                    type="link"
                    onClick={() => setHistoryAgentId(row.agent_id)}
                  >
                    {t("adminJira.history.open")}
                  </Button>
                );
                if (row.status === "removed") return history;
                return (
                  <Space>
                    <Button
                      disabled={
                        busyOrLoading ||
                        !data?.identity_enabled ||
                        !labels.has(row.agent_id) ||
                        row.status !== "configured" ||
                        !row.client_id
                      }
                      loading={busy === "test:" + row.agent_id}
                      onClick={() => {
                        const clientId = row.client_id;
                        if (clientId)
                          void action("test:" + row.agent_id, () =>
                            adminJiraApi.test(row.agent_id, clientId),
                          );
                      }}
                    >
                      {t("adminJira.test")}
                    </Button>
                    {(["issue", "project"] as const).map((kind) => (
                      <Button
                        key={kind}
                        disabled={
                          busyOrLoading ||
                          !data?.identity_enabled ||
                          !labels.has(row.agent_id) ||
                          row.status !== "configured" ||
                          !row.client_id
                        }
                        onClick={() =>
                          row.client_id &&
                          setAccessProbe({
                            agentId: row.agent_id,
                            clientId: row.client_id,
                            kind,
                          })
                        }
                      >
                        {t(`adminJira.${kind}Probe.open`)}
                      </Button>
                    ))}
                    {row.source === "managed" && row.client_id && (
                      <>
                        <Popconfirm
                          title={t("adminJira.confirmRebind")}
                          disabled={
                            busyOrLoading ||
                            !data?.identity_enabled ||
                            !labels.has(row.agent_id)
                          }
                          onConfirm={() =>
                            action("rebind", () =>
                              adminJiraApi.bind(row.agent_id, row.client_id),
                            )
                          }
                        >
                          <Button
                            disabled={
                              busyOrLoading ||
                              !data?.identity_enabled ||
                              !labels.has(row.agent_id)
                            }
                          >
                            {t("adminJira.rebind")}
                          </Button>
                        </Popconfirm>
                        <Popconfirm
                          title={t("adminJira.confirmRemove")}
                          disabled={busyOrLoading || !data?.identity_enabled}
                          onConfirm={() =>
                            action("remove", () =>
                              adminJiraApi.remove(
                                row.agent_id,
                                row.client_id ?? "",
                              ),
                            )
                          }
                        >
                          <Button
                            danger
                            disabled={busyOrLoading || !data?.identity_enabled}
                          >
                            {t("adminJira.remove")}
                          </Button>
                        </Popconfirm>
                      </>
                    )}
                    {history}
                  </Space>
                );
              },
            },
          ]}
        />
      </Card>
      {accessProbe && (
        <JiraAccessProbeModal
          agentId={accessProbe.agentId}
          clientId={accessProbe.clientId}
          kind={accessProbe.kind}
          expert={labels.get(accessProbe.agentId) ?? accessProbe.agentId}
          onClose={() => setAccessProbe(undefined)}
        />
      )}
      {historyAgentId && (
        <JiraProbeHistoryModal
          key={historyAgentId}
          agentId={historyAgentId}
          expert={labels.get(historyAgentId) ?? historyAgentId}
          onClose={() => setHistoryAgentId(undefined)}
        />
      )}
    </Space>
  );
}
