// Source: awesome-ui v3.19.0 llms.txt #55
import React, { useRef, useState } from "react";
import { UiIcon, type UiIconName } from "./UiIcon";

export interface TabItem {
  id: string;
  label: string;
  icon?: UiIconName;
  badge?: string | number;
  disabled?: boolean;
}

export interface TabsProps {
  tabs: TabItem[];
  /** Controlled active tab id. Omit for uncontrolled behavior. */
  activeId?: string;
  defaultActiveId?: string;
  variant?: "underline" | "pills";
  onChange?: (id: string) => void;
  ariaLabel?: string;
  className?: string;
}

const BASE_TAB =
  "inline-flex shrink-0 items-center gap-1.5 whitespace-nowrap text-xs font-medium transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--accent)] disabled:cursor-not-allowed disabled:opacity-40";

export const Tabs: React.FC<TabsProps> = ({
  tabs,
  activeId,
  defaultActiveId,
  variant = "underline",
  onChange,
  ariaLabel = "标签切换",
  className = "",
}) => {
  const [internalId, setInternalId] = useState(defaultActiveId ?? tabs[0]?.id ?? "");
  const current = activeId ?? internalId;
  const refs = useRef<Record<string, HTMLButtonElement | null>>({});
  const isPills = variant === "pills";

  const select = (tab: TabItem) => {
    if (tab.disabled) return;
    if (activeId === undefined) setInternalId(tab.id);
    onChange?.(tab.id);
  };

  const move = (event: React.KeyboardEvent, index: number) => {
    const keys = ["ArrowRight", "ArrowLeft", "Home", "End"];
    if (!keys.includes(event.key)) return;
    event.preventDefault();
    const enabled = tabs.map((tab, i) => ({ tab, i })).filter((entry) => !entry.tab.disabled);
    if (enabled.length === 0) return;
    const position = enabled.findIndex((entry) => entry.i === index);
    let next = position;
    if (event.key === "ArrowRight") next = (position + 1) % enabled.length;
    if (event.key === "ArrowLeft") next = (position - 1 + enabled.length) % enabled.length;
    if (event.key === "Home") next = 0;
    if (event.key === "End") next = enabled.length - 1;
    const target = enabled[next];
    if (target) {
      select(target.tab);
      refs.current[target.tab.id]?.focus();
    }
  };

  return (
    <div
      role="tablist"
      aria-label={ariaLabel}
      className={
        isPills
          ? `inline-flex max-w-full flex-nowrap items-center gap-1 overflow-x-auto rounded-xl border border-[var(--line)] bg-[var(--surface-2)] p-1 ${className}`
          : `flex items-center gap-1 overflow-x-auto border-b border-[var(--line)] ${className}`
      }
    >
      {tabs.map((tab, index) => {
        const active = tab.id === current;
        const tone = isPills
          ? active
            ? "bg-[var(--surface)] text-[var(--ink)] font-semibold shadow-xs"
            : "text-[var(--ink-2)] hover:text-[var(--ink)]"
          : active
            ? "-mb-px border-[var(--accent)] text-[var(--accent-ink)] font-semibold"
            : "-mb-px border-transparent text-[var(--ink-2)] hover:text-[var(--ink)]";
        const shape = isPills ? "rounded-lg px-3 py-1.5" : "border-b-2 px-3 py-2";
        return (
          <button
            key={tab.id}
            ref={(node) => {
              refs.current[tab.id] = node;
            }}
            type="button"
            role="tab"
            id={`tab-${tab.id}`}
            aria-selected={active}
            aria-controls={`panel-${tab.id}`}
            tabIndex={active ? 0 : -1}
            disabled={tab.disabled}
            onClick={() => select(tab)}
            onKeyDown={(event) => move(event, index)}
            className={`${BASE_TAB} ${shape} ${tone}`}
          >
            {tab.icon && <UiIcon name={tab.icon} size={13} />}
            <span>{tab.label}</span>
            {tab.badge !== undefined && (
              <span className="tabular rounded-full bg-[var(--surface-2)] px-1.5 text-[10px] text-[var(--ink-2)]">
                {tab.badge}
              </span>
            )}
          </button>
        );
      })}
    </div>
  );
};

export default Tabs;
