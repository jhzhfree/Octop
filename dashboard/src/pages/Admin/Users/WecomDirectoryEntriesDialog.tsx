import { useEffect, useState } from "react";
import { Alert, Button, Modal, Space, Table, Tabs, Tag } from "antd";
import { useTranslation } from "react-i18next";
import { ssoApi, type WecomDirectoryEntries } from "../../../api/modules/sso";

const PAGE_SIZE = 30;

export default function WecomDirectoryEntriesDialog({
  onClose,
}: {
  onClose: () => void;
}) {
  const { t } = useTranslation();
  const [entries, setEntries] = useState<WecomDirectoryEntries>();
  const [offset, setOffset] = useState(0);
  const [loading, setLoading] = useState(true);
  const [failed, setFailed] = useState(false);

  useEffect(() => {
    const controller = new AbortController();
    void ssoApi
      .listWecomDirectoryEntries(PAGE_SIZE, offset, controller.signal)
      .then((data) => {
        if (!controller.signal.aborted) setEntries(data);
      })
      .catch(() => {
        if (!controller.signal.aborted) setFailed(true);
      })
      .finally(() => {
        if (!controller.signal.aborted) setLoading(false);
      });
    return () => controller.abort();
  }, [offset]);

  function movePage(page: number) {
    setFailed(false);
    setLoading(true);
    setOffset(page);
  }

  const labels = new Map(
    entries?.departments.map((department) => [department.id, department.name]),
  );
  return (
    <Modal
      open
      title={t("adminSso.directoryEntries")}
      onCancel={onClose}
      footer={null}
      width={720}
    >
      {failed && (
        <Alert type="error" showIcon message={t("adminSso.loadFailed")} />
      )}
      <Tabs
        items={[
          {
            key: "members",
            label: t("adminSso.directoryMembers"),
            children: (
              <>
                <Table
                  rowKey="subject"
                  size="small"
                  loading={loading}
                  dataSource={entries?.members}
                  pagination={false}
                  columns={[
                    {
                      title: t("adminSso.directoryMember"),
                      dataIndex: "subject",
                    },
                    {
                      title: t("adminSso.directoryDisplayName"),
                      dataIndex: "display_name",
                    },
                    {
                      title: t("adminSso.directoryDepartments"),
                      render: (_, member) =>
                        member.department_ids
                          .map((id) => labels.get(id) ?? String(id))
                          .join(", "),
                    },
                    {
                      title: t("adminSso.directoryStatus"),
                      render: (_, member) => (
                        <Tag color={member.enabled ? "green" : "default"}>
                          {t(
                            member.enabled
                              ? "adminSso.statusEnabled"
                              : "adminSso.statusDisabled",
                          )}
                        </Tag>
                      ),
                    },
                  ]}
                />
                <Space>
                  <Button
                    disabled={loading || offset === 0}
                    onClick={() => movePage(offset - PAGE_SIZE)}
                  >
                    {t("adminSso.directoryPrevious")}
                  </Button>
                  <Button
                    disabled={loading || !entries?.has_more}
                    onClick={() => movePage(offset + PAGE_SIZE)}
                  >
                    {t("adminSso.directoryNext")}
                  </Button>
                </Space>
              </>
            ),
          },
          {
            key: "departments",
            label: t("adminSso.directoryDepartments"),
            children: (
              <Table
                rowKey="id"
                size="small"
                loading={loading}
                dataSource={entries?.departments}
                pagination={{ pageSize: PAGE_SIZE, showSizeChanger: false }}
                columns={[
                  { title: "ID", dataIndex: "id" },
                  {
                    title: t("adminSso.directoryDisplayName"),
                    dataIndex: "name",
                  },
                  {
                    title: t("adminSso.directoryParent"),
                    render: (_, department) =>
                      labels.get(department.parent_id) ??
                      (department.parent_id || "—"),
                  },
                ]}
              />
            ),
          },
        ]}
      />
    </Modal>
  );
}
