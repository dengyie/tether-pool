// Source: awesome-ui v3.19.0 llms.txt #79
import React from "react";
import { UiIcon, type UiIconName } from "./UiIcon";

export interface SideNavEntry {
  id: string;
  label: string;
  icon?: UiIconName;
  count?: number;
}

export interface SideNavGroup {
  title?: string;
  items: SideNavEntry[];
}

export interface SideNavProps {
  groups: SideNavGroup[];
  activeId?: string;
  heading?: string;
  onNavigate?: (id: string, entry: SideNavEntry) => void;
  className?: string;
}

export const SideNav: React.FC<SideNavProps> = ({
  groups,
  activeId,
  heading,
  onNavigate,
  className = "",
}) => {
  const renderEntry = (entry: SideNavEntry) => {
    const active = entry.id === activeId;
    return (
      <button
        key={entry.id}
        type="button"
        data-nav-id={entry.id}
        aria-current={active ? "page" : undefined}
        onClick={() => onNavigate?.(entry.id, entry)}
        className={`flex w-full items-center gap-2.5 rounded-xl px-2.5 py-2 text-left text-xs font-medium transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--accent)] ${
          active
            ? "bg-[var(--accent-wash)] font-semibold text-[var(--accent-ink)]"
            : "text-[var(--ink-2)] hover:bg-[var(--surface-2)]/75 hover:text-[var(--ink)]"
        }`}
      >
        {entry.icon ? (
          <UiIcon
            name={entry.icon}
            size={15}
            className={active ? "text-[var(--accent)]" : "text-[var(--ink-3)]"}
          />
        ) : null}
        <span className="min-w-0 flex-1 truncate">{entry.label}</span>
        {entry.count !== undefined ? (
          <span
            className={`font-mono-code tabular rounded-full px-1.5 py-px text-[10px] font-semibold ${
              entry.count > 0
                ? "bg-[var(--bad-wash)] text-[var(--bad)]"
                : "bg-[var(--surface-2)] text-[var(--ink-3)]"
            }`}
          >
            {entry.count}
          </span>
        ) : null}
      </button>
    );
  };

  return (
    <nav
      data-side-nav
      aria-label={heading || "侧边栏导航"}
      className={`flex flex-col gap-4 rounded-2xl border border-[var(--line)] bg-[var(--surface)] p-3 ${className}`}
    >
      {heading ? (
        <p className="px-2.5 text-[10px] font-semibold uppercase tracking-wider text-[var(--ink-3)]">{heading}</p>
      ) : null}
      {groups.map((group, groupIndex) => (
        <div key={group.title || groupIndex} className="flex flex-col gap-0.5">
          {group.title ? (
            <p className="px-2.5 pb-1 text-[10px] font-semibold uppercase tracking-wider text-[var(--ink-3)]">{group.title}</p>
          ) : null}
          {group.items.map(renderEntry)}
        </div>
      ))}
    </nav>
  );
};

export default SideNav;
