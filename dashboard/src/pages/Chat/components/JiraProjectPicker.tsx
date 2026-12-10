import { useEffect, useState } from "react";
import { Alert, Button, Input, Modal, Select, Space, Spin } from "antd";
import { useTranslation } from "react-i18next";
import {
  agentChatApi,
  type JiraProjectDirectory,
} from "../../../api/modules/agentChat";
import { captureAuthSession, isCurrentAuthSession } from "../../../api/request";

interface JiraProjectPickerProps {
  agentId: string;
  onDraft: (draft: string) => void;
  disabled?: boolean;
}

export default function JiraProjectPicker({
  agentId,
  onDraft,
  disabled,
}: JiraProjectPickerProps) {
  const { t } = useTranslation();
  const [open, setOpen] = useState(false);

  return (
    <>
      <Button
        size="small"
        type="text"
        disabled={disabled}
        onClick={() => setOpen(true)}
      >
        {t("chat.jiraPicker.open")}
      </Button>
      {open && (
        <JiraProjectDialog
          agentId={agentId}
          onDraft={onDraft}
          disabled={disabled}
          onClose={() => setOpen(false)}
        />
      )}
    </>
  );
}

function JiraProjectDialog({
  agentId,
  onDraft,
  disabled,
  onClose,
}: JiraProjectPickerProps & { onClose: () => void }) {
  const { t } = useTranslation();
  const [directory, setDirectory] = useState<JiraProjectDirectory>();
  const [selected, setSelected] = useState<string>();
  const [number, setNumber] = useState("");
  const [reload, setReload] = useState(0);
  const [auth] = useState(captureAuthSession);

  useEffect(() => {
    const abort = new AbortController();
    const current = () => !abort.signal.aborted && isCurrentAuthSession(auth);
    agentChatApi.jiraProjects(agentId, abort.signal).then(
      (result) => {
        if (current()) setDirectory(result);
      },
      () => {
        if (current()) setDirectory({ status: "unavailable", projects: [] });
      },
    );
    return () => abort.abort();
  }, [agentId, auth, reload]);

  const project =
    directory?.projects.find((entry) => entry.project_key === selected) ??
    directory?.projects[0];
  const validIssue = /^[1-9][0-9]{0,17}$/.test(number.trim());
  function draft(text: string) {
    if (disabled || !isCurrentAuthSession(auth)) return;
    onDraft(text);
    onClose();
  }

  return (
    <Modal
      open
      title={t("chat.jiraResult.directory")}
      onCancel={onClose}
      focusTriggerAfterClose={false}
      footer={
        <Button
          disabled={!directory}
          onClick={() => {
            setDirectory(undefined);
            setSelected(undefined);
            setNumber("");
            setReload((value) => value + 1);
          }}
        >
          {t("chat.jiraPicker.refresh")}
        </Button>
      }
    >
      {!directory ? (
        <Spin delay={100} />
      ) : directory.status !== "ready" ? (
        <Alert
          showIcon
          type="info"
          message={t(`chat.jiraPicker.${directory.status}`)}
        />
      ) : !project ? (
        <Alert showIcon type="info" message={t("chat.jiraResult.noProjects")} />
      ) : (
        <Space direction="vertical" size="middle" style={{ width: "100%" }}>
          <Select
            aria-label={t("chat.jiraPicker.project")}
            showSearch
            value={project.project_key}
            options={directory.projects.map(({ project_key }) => ({
              label: project_key,
              value: project_key,
            }))}
            style={{ width: "100%" }}
            onChange={(key) => {
              setSelected(key);
              setNumber("");
            }}
          />
          {project.project_listing && (
            <Button
              disabled={disabled}
              onClick={() =>
                draft(
                  t("chat.jiraPicker.listDraft", {
                    project: project.project_key,
                  }),
                )
              }
            >
              {t("chat.jiraPicker.listAction")}
            </Button>
          )}
          {project.issue_lookup && (
            <Space wrap>
              <Input
                aria-label={t("chat.jiraPicker.issueNumber")}
                placeholder={t("chat.jiraPicker.issueNumber")}
                addonBefore={`${project.project_key}-`}
                inputMode="numeric"
                value={number}
                maxLength={18}
                onChange={(event) => setNumber(event.target.value)}
              />
              <Button
                disabled={disabled || !validIssue}
                onClick={() =>
                  draft(
                    t("chat.jiraPicker.issueDraft", {
                      project: project.project_key,
                      issue: `${project.project_key}-${number.trim()}`,
                    }),
                  )
                }
              >
                {t("chat.jiraPicker.issueAction")}
              </Button>
            </Space>
          )}
        </Space>
      )}
    </Modal>
  );
}
