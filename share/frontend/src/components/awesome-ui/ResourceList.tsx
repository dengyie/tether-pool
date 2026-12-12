// Source: awesome-ui v3.19.0 llms.txt #86
import React from "react";
import { UiIcon, type UiIconName } from "./UiIcon";

export interface ResourceItem {
  name: string;
  path?: string;
  href?: string;
  download?: boolean;
  kind?: string;
  kindTone?: "zinc" | "indigo" | "emerald" | "amber";
  timeLabel?: string;
  icon?: UiIconName;
}

export interface ResourceListProps {
  items: ResourceItem[];
  title?: string;
  emptyText?: string;
  maxItems?: number;
  onSelect?: (item: ResourceItem, index: number) => void;
  className?: string;
}

const KIND_TONE: Record<string, string> = {
  zinc: "bg-[var(--surface-2)] text-[var(--ink-2)]",
  indigo: "bg-[var(--accent-wash)] text-[var(--accent-ink)]",
  emerald: "bg-[var(--ok-wash)] text-[var(--ok)]",
  amber: "bg-[var(--warn-wash)] text-[var(--warn)]",
};

export const ResourceList: React.FC<ResourceListProps> = ({
  items,
  title,
  emptyText = "暂无资源",
  maxItems,
  onSelect,
  className = "",
}) => {
  const visible = typeof maxItems === "number" ? items.slice(0, maxItems) : items;

  const renderInner = (item: ResourceItem) => (
    <>
      <span className="flex h-7 w-7 shrink-0 items-center justify-center rounded-lg bg-[var(--surface-2)] text-[var(--ink-2)]">
        <UiIcon name={item.icon || "layers"} size={14} />
      </span>
      <span className="min-w-0 flex-1">
        <span className="block truncate font-medium text-[var(--ink)]">{item.name}</span>
        {item.path ? (
          <span className="font-mono-code block truncate text-[10px] text-[var(--ink-3)]">{item.path}</span>
        ) : null}
      </span>
      {item.timeLabel ? (
        <span className="shrink-0 text-[10px] text-[var(--ink-3)]">{item.timeLabel}</span>
      ) : null}
      {item.kind ? (
        <span
          className={`shrink-0 rounded-full px-2 py-px text-[10px] font-medium ${
            KIND_TONE[item.kindTone || "zinc"]
          }`}
        >
          {item.kind}
        </span>
      ) : null}
    </>
  );

  return (
    <section
      data-resource-list
      className={`overflow-hidden rounded-2xl border border-[var(--line)] bg-[var(--surface)] mc-glass-card shadow-[var(--shadow)] ${className}`}
    >
      {title ? (
        <header className="flex items-center justify-between border-b border-[var(--line)] px-4 py-3">
          <h3 className="text-xs font-semibold text-[var(--ink)]">{title}</h3>
          <span className="font-mono-code tabular text-[10px] font-medium text-[var(--ink-3)]">{items.length}</span>
        </header>
      ) : null}
      {visible.length === 0 ? (
        <p className="px-4 py-6 text-center text-xs text-[var(--ink-3)]">{emptyText}</p>
      ) : (
        <ul className="divide-y divide-[var(--line)]/60">
          {visible.map((item, index) => {
            if (!onSelect && item.href) {
              return (
                <li key={`${item.name}-${index}`} data-resource-index={index}>
                  <a
                    href={item.href}
                    download={item.download}
                    className="flex items-center gap-3 px-4 py-2.5 text-xs transition-colors hover:bg-[var(--surface-2)]/50 hover:no-underline focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-inset focus-visible:ring-[var(--accent)]"
                  >
                    {renderInner(item)}
                  </a>
                </li>
              );
            }
            return (
              <li
                key={`${item.name}-${index}`}
                role={onSelect ? "button" : undefined}
                tabIndex={onSelect ? 0 : undefined}
                data-resource-index={index}
                onClick={() => onSelect?.(item, index)}
                onKeyDown={(event) => {
                  if (onSelect && (event.key === "Enter" || event.key === " ")) {
                    event.preventDefault();
                    onSelect(item, index);
                  }
                }}
                className={`flex items-center gap-3 px-4 py-2.5 text-xs transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-inset focus-visible:ring-[var(--accent)] ${
                  onSelect ? "cursor-pointer hover:bg-[var(--surface-2)]/50" : ""
                }`}
              >
                {renderInner(item)}
              </li>
            );
          })}
        </ul>
      )}
    </section>
  );
};

export default ResourceList;
