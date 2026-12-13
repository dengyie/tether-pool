// Source: awesome-ui v3.19.0 llms.txt #27
import React from "react";
import { UiIcon, UiIconName } from "./UiIcon";

export interface EmptyStateProps {
  icon?: UiIconName;
  title?: string;
  description?: string;
  actionLabel?: string;
  onAction?: () => void;
  className?: string;
}

export const EmptyState: React.FC<EmptyStateProps> = ({
  icon = "sparkles",
  title = "暂无数据",
  description,
  actionLabel,
  onAction,
  className = "",
}) => {
  return (
    <div className={`flex flex-col items-center justify-center rounded-2xl mc-glass px-6 py-12 text-center ${className}`}>
      <div className="mb-4 rounded-2xl bg-[var(--surface-2)] p-3 text-[var(--ink-3)]">
        <UiIcon name={icon} size={24} />
      </div>
      <div className="text-sm font-semibold text-[var(--ink)]">{title}</div>
      {description && <div className="mt-1 max-w-xs text-xs text-[var(--ink-2)]">{description}</div>}
      {actionLabel && (
        <button
          type="button"
          onClick={onAction}
          className="mt-4 rounded-xl bg-[var(--accent)] px-4 py-2 text-xs font-semibold text-[var(--accent-fg)] transition-colors hover:bg-[var(--accent-hover)]"
        >
          {actionLabel}
        </button>
      )}
    </div>
  );
};
export default EmptyState;
