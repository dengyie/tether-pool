// Source: awesome-ui v3.19.0 llms.txt #62
import React from "react";
import { UiIcon, type UiIconName } from "./UiIcon";

export type AlertBannerTone = "info" | "success" | "warning" | "danger";

export interface AlertBannerProps {
  tone?: AlertBannerTone;
  title: string;
  description?: string;
  actionText?: string;
  onAction?: () => void;
  dismissible?: boolean;
  onDismiss?: () => void;
  className?: string;
}

const TONE: Record<
  AlertBannerTone,
  {
    icon: UiIconName;
    iconClass: string;
    wrapClass: string;
    titleClass: string;
    bodyClass: string;
    actionClass: string;
    dismissClass: string;
    role: "status" | "alert";
  }
> = {
  info: {
    icon: "info",
    iconClass: "text-[var(--accent)]",
    wrapClass: "border-[var(--accent)]/25 bg-[var(--accent-wash)]",
    titleClass: "text-[var(--ink)]",
    bodyClass: "text-[var(--ink-2)]",
    actionClass: "text-[var(--accent-ink)] hover:opacity-80",
    dismissClass: "text-[var(--ink-3)] hover:text-[var(--ink)]",
    role: "status",
  },
  success: {
    icon: "check-circle",
    iconClass: "text-[var(--ok)]",
    wrapClass: "border-[var(--ok)]/25 bg-[var(--ok-wash)]",
    titleClass: "text-[var(--ink)]",
    bodyClass: "text-[var(--ink-2)]",
    actionClass: "text-[var(--ok)] hover:opacity-80",
    dismissClass: "text-[var(--ink-3)] hover:text-[var(--ink)]",
    role: "status",
  },
  warning: {
    icon: "alert-triangle",
    iconClass: "text-[var(--warn)]",
    wrapClass: "border-[var(--warn)]/30 bg-[var(--warn-wash)]",
    titleClass: "text-[var(--ink)]",
    bodyClass: "text-[var(--ink-2)]",
    actionClass: "text-[var(--warn)] hover:opacity-80",
    dismissClass: "text-[var(--ink-3)] hover:text-[var(--ink)]",
    role: "alert",
  },
  danger: {
    icon: "circle-x",
    iconClass: "text-[var(--bad)]",
    wrapClass: "border-[var(--bad)]/30 bg-[var(--bad-wash)]",
    titleClass: "text-[var(--ink)]",
    bodyClass: "text-[var(--ink-2)]",
    actionClass: "text-[var(--bad)] hover:opacity-80",
    dismissClass: "text-[var(--ink-3)] hover:text-[var(--ink)]",
    role: "alert",
  },
};

export const AlertBanner: React.FC<AlertBannerProps> = ({
  tone = "info",
  title,
  description,
  actionText,
  onAction,
  dismissible = false,
  onDismiss,
  className = "",
}) => {
  const styles = TONE[tone];

  return (
    <div
      role={styles.role}
      className={`flex items-start gap-2.5 rounded-lg border mc-glass px-3.5 py-3 ${styles.wrapClass} ${className}`}
    >
      <UiIcon name={styles.icon} size={16} className={`mt-0.5 shrink-0 ${styles.iconClass}`} />
      <div className="min-w-0 flex-1">
        <p className={`text-[13px] font-semibold ${styles.titleClass}`}>{title}</p>
        {description && <p className={`mt-0.5 text-[11.5px] leading-relaxed ${styles.bodyClass}`}>{description}</p>}
      </div>
      <div className="flex shrink-0 items-center gap-1.5">
        {actionText && (
          <button
            type="button"
            onClick={onAction}
            className={`rounded px-1.5 py-0.5 text-[11px] font-semibold transition-colors hover:underline focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--accent)] ${styles.actionClass}`}
          >
            {actionText}
          </button>
        )}
        {dismissible && (
          <button
            type="button"
            aria-label="关闭提示"
            onClick={onDismiss}
            className={`rounded p-0.5 transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--accent)] ${styles.dismissClass}`}
          >
            <UiIcon name="x" size={13} />
          </button>
        )}
      </div>
    </div>
  );
};

export default AlertBanner;
