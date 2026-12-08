import { useEffect, useState } from "react";
import {
  Alert,
  Button,
  Card,
  Form,
  Input,
  InputNumber,
  Popconfirm,
  Select,
  Space,
  Table,
  Tag,
} from "antd";
import { useTranslation } from "react-i18next";
import {
  procurementApi,
  type ProcurementDelegation,
  type ProcurementDraft,
  type ProcurementRequest,
  type ProcurementStatus,
} from "../../api/modules/enterpriseAssistant";

const advanceStates = new Set(["DRAFT", "PENDING", "APPROVED"]);
const refreshStates = new Set([
  ...advanceStates,
  "EXECUTING",
  "UNKNOWN",
  "STALE",
]);

export default function ProcurementPanel() {
  const { t, i18n } = useTranslation();
  const [form] = Form.useForm<ProcurementDraft>();
  const [data, setData] = useState<ProcurementStatus>();
  const [refresh, setRefresh] = useState(0);
  const [busy, setBusy] = useState("");
  const [error, setError] = useState(false);
  const [delegation, setDelegation] = useState<ProcurementDelegation>();
  const [delegationNotice, setDelegationNotice] = useState<
    "failed" | "unconfirmed"
  >();
  const currency = new Intl.NumberFormat(i18n.language, {
    style: "currency",
    currency: "CNY",
  });

  useEffect(() => {
    const abort = new AbortController();
    procurementApi
      .status(abort.signal)
      .then((next) => {
        if (!abort.signal.aborted) setData(next);
      })
      .catch(() => {
        if (!abort.signal.aborted) setError(true);
      });
    return () => abort.abort();
  }, [refresh]);

  useEffect(() => {
    const url = new URL(window.location.href);
    const state = url.searchParams.get("state");
    const code = url.searchParams.get("code");
    if (!state || (!code && !url.searchParams.has("error"))) return;
    for (const key of [
      "state",
      "code",
      "error",
      "error_description",
      "error_uri",
    ]) {
      url.searchParams.delete(key);
    }
    window.history.replaceState(window.history.state, "", url);
    if (!code) {
      queueMicrotask(() => setDelegationNotice("failed"));
      return;
    }
    void procurementApi.delegation("COMPLETE", { state, code }).then(
      (next) => {
        setDelegation(next);
        setRefresh((previous) => previous + 1);
      },
      () => setDelegationNotice("failed"),
    );
  }, []);

  const enabled = data?.enabled;
  const changingConsent = busy === "START" || busy === "REVOKE";
  const revocation = delegation?.provider_revocation;
  useEffect(() => {
    if (!enabled || changingConsent) return;
    const abort = new AbortController();
    void procurementApi.delegation("STATUS", undefined, abort.signal).then(
      (next) => {
        if (!abort.signal.aborted) setDelegation(next);
      },
      () => {
        if (!abort.signal.aborted) setDelegationNotice("failed");
      },
    );
    return () => abort.abort();
  }, [enabled, refresh, changingConsent]);

  useEffect(() => {
    if (!enabled || revocation !== "PENDING" || changingConsent) return;
    const abort = new AbortController();
    let timer: ReturnType<typeof setTimeout>;
    const check = async () => {
      try {
        const next = await procurementApi.delegation(
          "STATUS",
          undefined,
          abort.signal,
        );
        if (!abort.signal.aborted) setDelegation(next);
      } catch {
        // The last known status remains visible while the gateway reconnects.
      }
      if (!abort.signal.aborted) timer = setTimeout(check, 5000);
    };
    timer = setTimeout(check, 5000);
    return () => {
      abort.abort();
      clearTimeout(timer);
    };
  }, [enabled, revocation, changingConsent]);

  async function authorize(action: "START" | "REVOKE") {
    setBusy(action);
    setDelegationNotice(undefined);
    try {
      const next = await procurementApi.delegation(action);
      if (action === "START" && next.authorization_url) {
        window.location.assign(next.authorization_url);
        return;
      }
      setDelegation(next);
      if (next.provider_revoked === false && !next.provider_revocation) {
        setDelegationNotice("unconfirmed");
      }
    } catch {
      setDelegationNotice("failed");
    } finally {
      setBusy("");
    }
  }

  async function mutate(id: string, action: () => Promise<unknown>) {
    setBusy(id);
    setError(false);
    try {
      await action();
    } catch {
      setError(true);
    } finally {
      setBusy("");
      setRefresh((previous) => previous + 1);
    }
  }

  if (!data?.enabled && !error) return null;
  return (
    <Card title={t("procurement.title")}>
      {error && (
        <Alert showIcon type="error" message={t("procurement.error")} />
      )}
      {data?.enabled && (
        <>
          <p>{t("procurement.reviewHint")}</p>
          {delegationNotice && (
            <Alert
              showIcon
              type={delegationNotice === "failed" ? "error" : "warning"}
              message={t(`procurement.delegation.${delegationNotice}`)}
            />
          )}
          {revocation && (
            <Alert
              showIcon
              type={revocation === "ATTENTION" ? "warning" : "info"}
              message={t(`procurement.delegation.revocation.${revocation}`)}
            />
          )}
          {delegation && delegation.state !== "DISABLED" && (
            <Space wrap size="middle" style={{ marginBottom: 16 }}>
              <span>{t("procurement.delegation.title")}</span>
              <Tag>
                {t(`procurement.delegation.states.${delegation.state}`)}
              </Tag>
              {delegation.account && <span>{delegation.account}</span>}
              {delegation.state === "ACTIVE" ||
              delegation.state === "RENEWABLE" ? (
                <Popconfirm
                  title={t("procurement.delegation.confirmRevoke")}
                  onConfirm={() => authorize("REVOKE")}
                >
                  <Button disabled={Boolean(busy)}>
                    {t("procurement.delegation.revoke")}
                  </Button>
                </Popconfirm>
              ) : (
                delegation.state !== "BLOCKED" && (
                  <Button
                    type="primary"
                    disabled={Boolean(busy) || revocation === "PENDING"}
                    onClick={() => void authorize("START")}
                  >
                    {t("procurement.delegation.authorize")}
                  </Button>
                )
              )}
            </Space>
          )}
          <Form
            form={form}
            layout="vertical"
            onFinish={(values) =>
              void mutate("create", async () => {
                await procurementApi.save(values);
                form.resetFields();
              })
            }
          >
            <Form.Item
              name="cost_center"
              label={t("procurement.center")}
              rules={[{ required: true }]}
            >
              <Select
                options={data.cost_centers.map((center) => ({
                  label: center,
                  value: center,
                }))}
              />
            </Form.Item>
            <Form.Item
              name="item_code"
              label={t("procurement.item")}
              rules={[{ required: true }]}
            >
              <Input maxLength={64} />
            </Form.Item>
            <Form.Item
              name="quantity"
              label={t("procurement.quantity")}
              rules={[{ required: true }]}
            >
              <InputNumber min={1} max={10000} precision={0} />
            </Form.Item>
            <Form.Item
              name="amount_minor"
              label={t("procurement.amount")}
              rules={[{ required: true }]}
            >
              <InputNumber min={1} max={1000000000} precision={0} />
            </Form.Item>
            <Form.Item
              name="reason"
              label={t("procurement.reason")}
              rules={[{ required: true }]}
            >
              <Input.TextArea maxLength={256} />
            </Form.Item>
            <Button
              htmlType="submit"
              loading={busy === "create"}
              disabled={Boolean(busy)}
            >
              {t("procurement.create")}
            </Button>
          </Form>
          <Table<ProcurementRequest>
            style={{ marginTop: 16 }}
            rowKey="request_id"
            dataSource={data.requests}
            size="small"
            scroll={{ x: 780 }}
            columns={[
              { title: t("procurement.center"), dataIndex: "cost_center" },
              {
                title: t("procurement.item"),
                render: (_, row) => row.arguments.item_code,
              },
              {
                title: t("procurement.amount"),
                render: (_, row) =>
                  currency.format(row.arguments.amount_minor / 100),
              },
              {
                title: t("procurement.state"),
                render: (_, row) => (
                  <Tag>
                    {row.reconciliation
                      ? t("procurement.reconciliation." + row.reconciliation)
                      : t("procurement.states." + row.state)}
                  </Tag>
                ),
              },
              {
                title: t("procurement.reference"),
                render: (_, row) =>
                  row.receipt?.requisition_id ||
                  row.approval_id ||
                  row.request_id,
              },
              {
                key: "actions",
                render: (_, row) => (
                  <Space wrap>
                    {refreshStates.has(row.state) && (
                      <Button
                        disabled={Boolean(busy)}
                        onClick={() =>
                          void mutate(row.request_id, () =>
                            procurementApi.refresh(row.request_id),
                          )
                        }
                      >
                        {t("procurement.refresh")}
                      </Button>
                    )}
                    {advanceStates.has(row.state) && (
                      <Popconfirm
                        title={t(
                          row.state === "DRAFT"
                            ? "procurement.submitConfirm"
                            : "procurement.resumeConfirm",
                        )}
                        onConfirm={() =>
                          mutate(row.request_id, () =>
                            procurementApi.advance(row.request_id),
                          )
                        }
                        disabled={Boolean(busy)}
                      >
                        <Button type="primary" disabled={Boolean(busy)}>
                          {t(
                            row.state === "DRAFT"
                              ? "procurement.submit"
                              : "procurement.resume",
                          )}
                        </Button>
                      </Popconfirm>
                    )}
                  </Space>
                ),
              },
            ]}
          />
        </>
      )}
    </Card>
  );
}
