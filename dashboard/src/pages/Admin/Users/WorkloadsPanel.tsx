import { useEffect, useState } from "react";
import {
  Alert,
  Button,
  Form,
  Input,
  Modal,
  Popconfirm,
  Select,
  Space,
  Table,
  Tag,
} from "antd";
import { useTranslation } from "react-i18next";
import {
  captureAuthSession,
  isCurrentAuthSession,
  request,
} from "../../../api/request";
import { message } from "../../../utils/antdMessage";
import { apiErrorMessage } from "../../../utils/apiError";
import { copyText } from "../../../utils/copyText";

type Agent = { agent_id: string; name: string };
type Approval = { agent_id: string; audience: string };
type Ticket = { client_id: string; ticket: string; expires_in: number };
type Workload = Approval & { client_id: string; status: string };

const API = "/identity/v1";
const PAGE_SIZE = 25;

export default function WorkloadsPanel() {
  const { t } = useTranslation();
  const [enabled, setEnabled] = useState<boolean>();
  const [agents, setAgents] = useState<Agent[]>([]);
  const [workloads, setWorkloads] = useState<Workload[]>([]);
  const [page, setPage] = useState(0);
  const [revision, setRevision] = useState(0);
  const [loading, setLoading] = useState(true);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<unknown>();
  const [ticket, setTicket] = useState<Ticket>();

  useEffect(() => {
    const abort = new AbortController();
    const session = captureAuthSession();
    const options = { signal: abort.signal };
    const current = () =>
      !abort.signal.aborted && isCurrentAuthSession(session);
    async function load() {
      setLoading(true);
      setError(undefined);
      try {
        const config = await request<{ enabled: boolean }>(
          API + "/config",
          options,
        );
        if (!current()) return;
        setEnabled(config.enabled);
        if (!config.enabled) return;
        const [rows, choices] = await Promise.all([
          request<Workload[]>(
            API +
              "/workloads?limit=" +
              PAGE_SIZE +
              "&offset=" +
              page * PAGE_SIZE,
            options,
          ),
          request<Agent[]>("/agents?scope=all", options),
        ]);
        if (!current()) return;
        setWorkloads(rows);
        setAgents(choices);
      } catch (cause) {
        if (current()) setError(cause);
      } finally {
        if (current()) setLoading(false);
      }
    }
    void load();
    return () => abort.abort();
  }, [page, revision]);

  async function approve(values: Approval) {
    const session = captureAuthSession();
    setSaving(true);
    try {
      const result = await request<Ticket>(API + "/agent-enrollment-tickets", {
        method: "POST",
        body: JSON.stringify({ ...values, audience: values.audience.trim() }),
      });
      if (isCurrentAuthSession(session)) {
        setTicket(result);
        setPage(0);
        setRevision((previous) => previous + 1);
      }
    } catch (cause) {
      if (isCurrentAuthSession(session))
        message.error(apiErrorMessage(cause, t("adminWorkload.error"), t));
    } finally {
      setSaving(false);
    }
  }

  async function revoke(clientId: string) {
    const session = captureAuthSession();
    try {
      await request(API + "/workloads/" + encodeURIComponent(clientId), {
        method: "DELETE",
      });
      if (isCurrentAuthSession(session))
        setRevision((previous) => previous + 1);
    } catch (cause) {
      if (isCurrentAuthSession(session))
        message.error(apiErrorMessage(cause, t("adminWorkload.error"), t));
    }
  }

  return (
    <Space direction="vertical" size="large" style={{ width: "100%" }}>
      {error != null && (
        <Alert
          type="error"
          showIcon
          message={apiErrorMessage(error, t("adminWorkload.error"), t)}
        />
      )}
      {enabled === false && (
        <Alert type="info" showIcon message={t("adminWorkload.disabled")} />
      )}
      {enabled && (
        <>
          <Form
            layout="vertical"
            onFinish={approve}
            disabled={saving || loading}
          >
            <Form.Item
              name="agent_id"
              label={t("adminWorkload.agent")}
              rules={[{ required: true }]}
            >
              <Select
                showSearch
                optionFilterProp="label"
                options={agents.map((agent) => ({
                  value: agent.agent_id,
                  label: agent.name + " · " + agent.agent_id,
                }))}
              />
            </Form.Item>
            <Form.Item
              name="audience"
              label={t("adminWorkload.audience")}
              rules={[{ required: true }]}
            >
              <Input
                placeholder="https://mcp.example.com/mcp/acme/procurement/legacy"
                maxLength={512}
              />
            </Form.Item>
            <Button type="primary" htmlType="submit" loading={saving}>
              {t("adminWorkload.approve")}
            </Button>
          </Form>
          <Button
            onClick={() => setRevision((previous) => previous + 1)}
            loading={loading}
          >
            {t("adminWorkload.refresh")}
          </Button>
          <Table<Workload>
            size="small"
            rowKey="client_id"
            loading={loading}
            dataSource={workloads}
            pagination={false}
            scroll={{ x: 780 }}
            columns={[
              { title: t("adminWorkload.clientId"), dataIndex: "client_id" },
              { title: t("adminWorkload.agent"), dataIndex: "agent_id" },
              { title: t("adminWorkload.audience"), dataIndex: "audience" },
              {
                title: t("adminWorkload.status"),
                render: (_, row) => (
                  <Tag color={row.status === "active" ? "success" : "default"}>
                    {t("adminWorkload.statuses." + row.status)}
                  </Tag>
                ),
              },
              {
                key: "revoke",
                render: (_, row) =>
                  row.status !== "revoked" &&
                  row.status !== "expired" && (
                    <Popconfirm
                      title={t("adminWorkload.confirmRevoke")}
                      onConfirm={() => revoke(row.client_id)}
                    >
                      <Button type="link" danger>
                        {t("adminWorkload.revoke")}
                      </Button>
                    </Popconfirm>
                  ),
              },
            ]}
          />
          <Space>
            <Button
              disabled={page === 0 || loading}
              onClick={() => setPage(page - 1)}
            >
              {t("adminWorkload.previous")}
            </Button>
            <Button
              disabled={workloads.length < PAGE_SIZE || loading}
              onClick={() => setPage(page + 1)}
            >
              {t("adminWorkload.next")}
            </Button>
          </Space>
        </>
      )}
      <Modal
        open={ticket !== undefined}
        title={t("adminWorkload.ticketTitle")}
        onCancel={() => setTicket(undefined)}
        onOk={async () => {
          if (ticket && (await copyText(JSON.stringify(ticket, null, 2)))) {
            message.success(t("adminWorkload.copied"));
          } else {
            message.error(t("adminWorkload.copyFailed"));
          }
        }}
        okText={t("adminWorkload.copy")}
        cancelText={t("adminWorkload.close")}
      >
        <p>{t("adminWorkload.ticketHint")}</p>
        {ticket && (
          <Input.TextArea
            readOnly
            value={JSON.stringify(ticket, null, 2)}
            rows={7}
          />
        )}
      </Modal>
    </Space>
  );
}
