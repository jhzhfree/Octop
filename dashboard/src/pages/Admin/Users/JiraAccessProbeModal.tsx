import { useState } from "react";
import { Alert, Button, Form, Input, Modal } from "antd";
import { useTranslation } from "react-i18next";
import {
  adminJiraApi,
  type JiraIssueProbe,
  type JiraProbeResult,
  type JiraProjectProbe,
} from "../../../api/modules/adminJira";
import { captureAuthSession, isCurrentAuthSession } from "../../../api/request";
import { apiErrorMessage } from "../../../utils/apiError";
import JiraProbeAlert from "./JiraProbeAlert";

type Values = { project_key: string; issue_key?: string };

export default function JiraAccessProbeModal({
  agentId,
  clientId,
  expert,
  kind,
  onClose,
}: {
  agentId: string;
  clientId: string;
  expert: string;
  kind: "issue" | "project";
  onClose: () => void;
}) {
  const { t } = useTranslation();
  const [running, setRunning] = useState(false);
  const [result, setResult] =
    useState<JiraProbeResult<JiraIssueProbe | JiraProjectProbe>>();
  const [error, setError] = useState<unknown>();
  const [form] = Form.useForm<Values>();
  const labels =
    kind === "issue" ? "adminJira.issueProbe" : "adminJira.projectProbe";

  async function verify(values: Values) {
    const session = captureAuthSession();
    setRunning(true);
    setResult(undefined);
    setError(undefined);
    try {
      const input = {
        project_key: values.project_key.trim().toUpperCase(),
        expected_client_id: clientId,
      };
      const result =
        kind === "project"
          ? await adminJiraApi.testProject(agentId, input)
          : await adminJiraApi.testIssue(agentId, {
              ...input,
              issue_key: (values.issue_key ?? "").trim().toUpperCase(),
            });
      if (isCurrentAuthSession(session)) setResult(result);
    } catch (cause) {
      if (isCurrentAuthSession(session)) setError(cause);
    } finally {
      if (isCurrentAuthSession(session)) setRunning(false);
    }
  }

  return (
    <Modal
      open
      title={t(`${labels}.title`, { expert })}
      onCancel={() => !running && onClose()}
      footer={null}
    >
      <Form
        form={form}
        layout="vertical"
        disabled={running}
        onFinish={(values) => void verify(values)}
        onValuesChange={() => {
          setResult(undefined);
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
        {kind === "issue" && (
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
        )}
        <Button type="primary" htmlType="submit" loading={running}>
          {t(`${labels}.run`)}
        </Button>
      </Form>
      {result && (
        <div style={{ marginTop: 16 }}>
          <JiraProbeAlert
            result={result}
            message={t(`${labels}.${result.status}`)}
          />
        </div>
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
