import { useTranslation } from "react-i18next";
import styles from "../index.module.less";

interface ChatComposerChromeProps {
  sessionUsageLabel: string | null;
  action?: ReactNode;
}

export default function ChatComposerChrome({
  sessionUsageLabel,
  action,
}: ChatComposerChromeProps) {
  const { t } = useTranslation();

  if (!sessionUsageLabel && !action) {
    return null;
  }

  return (
    <div className={styles.runUsageBar}>
      {sessionUsageLabel && (
        <span>
          {t("chatUsage.sessionTotal")}: {sessionUsageLabel}
        </span>
      )}
      {action}
    </div>
  );
}
import type { ReactNode } from "react";
