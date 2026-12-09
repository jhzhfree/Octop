import { useState } from "react";
import { Alert, Button, Form, Input, Modal } from "antd";
import { useTranslation } from "react-i18next";
import {
  adminJiraApi,
  type JiraIssueProbe,
} from "../../../api/modules/adminJira";
import { captureAuthSession, isCurrentAuthSession } from "../../../api/request";
import { apiErrorMessage } from "../../../utils/apiError";

type Values = { project_key: string; issue_key: string };

export default function JiraIssueProbeModal({
  agentId,
  clientId,
  expert,
  onClose,
}: {
  agentId: string;
  clientId: string;
  expert: string;
  onClose: () => void;
}) {
  const { t } = useTranslation();
  const [running, setRunning] = useState(false);
  const [status, setStatus] = useState<JiraIssueProbe>();
  const [error, setError] = useState<unknown>();
  const [form] = Form.useForm<Values>();

  async function verify(values: Values) {
    const session = captureAuthSession();
    setRunning(true);
    setStatus(undefined);
    setError(undefined);
    try {
      const result = await adminJiraApi.testIssue(agentId, {
        project_key: values.project_key.trim().toUpperCase(),
        issue_key: values.issue_key.trim().toUpperCase(),
        expected_client_id: clientId,
      });
      if (isCurrentAuthSession(session)) setStatus(result.status);
    } catch (cause) {
      if (isCurrentAuthSession(session)) setError(cause);
    } finally {
      if (isCurrentAuthSession(session)) setRunning(false);
    }
  }

  return (
    <Modal
      open
      title={t("adminJira.issueProbe.title", { expert })}
      onCancel={() => !running && onClose()}
      footer={null}
    >
      <Form
        form={form}
        layout="vertical"
        disabled={running}
        onFinish={(values) => void verify(values)}
        onValuesChange={() => {
          setStatus(undefined);
          setError(undefined);
        }}
      >
        <Form.Item
          name="project_key"
          label={t("adminJira.issueProbe.project")}
          rules={[
            { required: true },
            {
              pattern: /^[A-Za-z][A-Za-z0-9_]{0,31}$/,
              message: t("adminJira.issueProbe.invalidProject"),
            },
          ]}
          normalize={(value: string) => value.trim()}
        >
          <Input placeholder="PLAT" maxLength={32} autoComplete="off" />
        </Form.Item>
        <Form.Item
          name="issue_key"
          label={t("adminJira.issueProbe.issue")}
          dependencies={["project_key"]}
          rules={[
            { required: true },
            ({ getFieldValue }) => ({
              validator: (_, value: string | undefined) => {
                if (!value) return Promise.resolve();
                const key = value.toUpperCase();
                const project = String(
                  getFieldValue("project_key") ?? "",
                ).toUpperCase();
                return /^[A-Z][A-Z0-9_]{0,31}-[1-9][0-9]{0,17}$/.test(key) &&
                  key.startsWith(project + "-")
                  ? Promise.resolve()
                  : Promise.reject(
                      new Error(t("adminJira.issueProbe.invalidIssue")),
                    );
              },
            }),
          ]}
          normalize={(value: string) => value.trim()}
        >
          <Input placeholder="PLAT-42" maxLength={51} autoComplete="off" />
        </Form.Item>
        <Button type="primary" htmlType="submit" loading={running}>
          {t("adminJira.issueProbe.run")}
        </Button>
      </Form>
      {status && (
        <Alert
          style={{ marginTop: 16 }}
          showIcon
          type={status === "verified" ? "success" : "warning"}
          message={t(`adminJira.issueProbe.${status}`)}
        />
      )}
      {error != null && (
        <Alert
          style={{ marginTop: 16 }}
          showIcon
          type="error"
          message={apiErrorMessage(error, t("adminJira.error"), t)}
        />
      )}
    </Modal>
  );
}
