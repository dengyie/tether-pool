// Source: awesome-ui v3.19.0 llms.txt #80
import React from "react";
import { UiIcon, type UiIconName } from "./UiIcon";

export interface PageHeaderAction {
  id?: string;
  label: string;
  variant?: "primary" | "secondary" | "ghost";
  icon?: UiIconName;
  href?: string;
}

export interface PageHeaderTab {
  label: string;
  count?: number;
}

export interface PageHeaderProps {
  title: string;
  description?: string;
  statusText?: string;
  actions?: PageHeaderAction[];
  tabs?: PageHeaderTab[];
  activeTab?: string;
  onAction?: (action: PageHeaderAction) => void;
  onTabChange?: (tab: PageHeaderTab) => void;
  className?: string;
}

const ACTION_VARIANT: Record<string, string> = {
  primary:
    "bg-[var(--accent)] text-[var(--accent-fg)] hover:bg-[var(--accent-hover)] focus-visible:ring-[var(--accent)]",
  secondary:
    "border border-[var(--line-2)] bg-[var(--surface)] text-[var(--ink)] hover:bg-[var(--surface-2)] focus-visible:ring-[var(--accent)]",
  ghost:
    "text-[var(--ink-2)] hover:bg-[var(--surface-2)] hover:text-[var(--ink)] focus-visible:ring-[var(--accent)]",
};

export const PageHeader: React.FC<PageHeaderProps> = ({
  title,
  description,
  statusText,
  actions = [],
  tabs = [],
  activeTab,
  onAction,
  onTabChange,
  className = "",
}) => (
  <header data-page-header className={`flex flex-col gap-3 ${className}`}>
    <div className="flex flex-wrap items-start justify-between gap-3">
      <div className="min-w-0">
        <div className="flex items-center gap-2.5">
          <h2 className="font-serif-display truncate text-xl font-semibold tracking-tight text-[var(--ink)] sm:text-2xl">{title}</h2>
          {statusText ? (
            <span className="flex shrink-0 items-center gap-1.5 whitespace-nowrap rounded-full bg-[var(--ok-wash)] px-2.5 py-0.5 text-[11px] font-semibold text-[var(--ok)]">
              <span aria-hidden="true" className="h-1.5 w-1.5 rounded-full bg-[var(--ok)]" />
              {statusText}
            </span>
          ) : null}
        </div>
        {description ? (
          <p className="mt-1 max-w-2xl text-xs leading-relaxed text-[var(--ink-2)]">{description}</p>
        ) : null}
      </div>
      {actions.length ? (
        <div className="flex max-w-full flex-wrap items-center gap-2">
          {actions.map((action) => {
            const cls = `flex items-center gap-1.5 rounded-xl px-3.5 py-1.5 text-xs font-semibold transition-colors focus-visible:outline-none focus-visible:ring-2 ${ACTION_VARIANT[action.variant || "secondary"]}`;
            if (action.href) {
              return (
                <a
                  key={action.id || action.label}
                  href={action.href}
                  data-action-id={action.id}
                  data-action-label={action.label}
                  className={`${cls} hover:no-underline`}
                >
                  {action.icon ? <UiIcon name={action.icon} size={13} /> : null}
                  {action.label}
                </a>
              );
            }
            return (
              <button
                key={action.id || action.label}
                type="button"
                data-action-id={action.id}
                data-action-label={action.label}
                onClick={() => onAction?.(action)}
                className={cls}
              >
                {action.icon ? <UiIcon name={action.icon} size={13} /> : null}
                {action.label}
              </button>
            );
          })}
        </div>
      ) : null}
    </div>
    {tabs.length ? (
      <nav data-page-header-tabs className="flex flex-wrap items-center gap-1 border-b border-[var(--line)]">
        {tabs.map((tab) => {
          const active = tab.label === activeTab;
          return (
            <button
              key={tab.label}
              type="button"
              data-tab-label={tab.label}
              aria-current={active ? "page" : undefined}
              onClick={() => onTabChange?.(tab)}
              className={`-mb-px flex items-center gap-1.5 border-b-2 px-3 py-2 text-xs font-medium transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--accent)] ${
                active
                  ? "border-[var(--accent)] font-semibold text-[var(--accent-ink)]"
                  : "border-transparent text-[var(--ink-2)] hover:border-[var(--line-2)] hover:text-[var(--ink)]"
              }`}
            >
              {tab.label}
              {tab.count !== undefined ? (
                <span className="font-mono-code tabular rounded-full bg-[var(--surface-2)] px-1.5 py-px text-[10px] font-semibold text-[var(--ink-2)]">
                  {tab.count}
                </span>
              ) : null}
            </button>
          );
        })}
      </nav>
    ) : null}
  </header>
);

export default PageHeader;
