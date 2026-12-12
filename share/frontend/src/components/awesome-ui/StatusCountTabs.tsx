// Source: awesome-ui v3.19.0 llms.txt #114
import React from "react";

export interface StatusCountTab {
  id: string;
  label: string;
  count?: number;
  disabled?: boolean;
}

export interface StatusCountTabsProps {
  tabs: StatusCountTab[];
  value: string;
  size?: "sm" | "md";
  fullWidth?: boolean;
  onChange?: (id: string) => void;
}

/**
 * StatusCountTabs - segmented tab strip with live counts that docks flush onto a table card.
 */
export default function StatusCountTabs({
  tabs,
  value,
  size = "md",
  fullWidth = false,
  onChange,
}: StatusCountTabsProps) {
  return (
    <div
      data-status-count-tabs
      role="tablist"
      className={`flex items-stretch overflow-x-auto rounded-t-xl border border-b-0 border-[var(--line)] bg-[var(--surface-2)]/70 ${
        fullWidth ? "w-full" : "inline-flex max-w-full"
      }`}
    >
      {tabs.map((tab) => {
        const active = tab.id === value;
        return (
          <button
            key={tab.id}
            type="button"
            role="tab"
            aria-selected={active}
            data-status-tab={tab.id}
            disabled={tab.disabled}
            onClick={() => onChange?.(tab.id)}
            className={`flex items-center gap-1.5 whitespace-nowrap border-r border-[var(--line)] font-semibold transition-colors last:border-r-0 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-inset focus-visible:ring-[var(--accent)] disabled:cursor-not-allowed disabled:opacity-40 ${
              size === "sm" ? "px-3 py-1.5 text-xs" : "px-4 py-2.5 text-xs sm:text-sm"
            } ${
              active
                ? "bg-[var(--surface)] text-[var(--ink)] shadow-[inset_0_-2px_0_0_var(--accent)]"
                : "text-[var(--ink-2)] hover:bg-[var(--surface-2)] hover:text-[var(--ink)]"
            }`}
          >
            <span>{tab.label}</span>
            {tab.count != null ? (
              <span
                className={`tabular rounded-full px-1.5 py-0.5 text-[10px] font-medium ${
                  active
                    ? "bg-[var(--accent-wash)] text-[var(--accent-ink)]"
                    : "bg-[var(--surface)]/70 text-[var(--ink-3)]"
                }`}
              >
                ({tab.count})
              </span>
            ) : null}
          </button>
        );
      })}
    </div>
  );
}
