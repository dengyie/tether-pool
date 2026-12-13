// Source: awesome-ui v3.19.0 llms.txt #56
import React, { useState } from "react";
import { UiIcon, type UiIconName } from "./UiIcon";

export interface AccordionItem {
  id: string;
  title: string;
  description?: string;
  content: string;
  icon?: UiIconName;
  defaultOpen?: boolean;
}

export interface AccordionProps {
  items: AccordionItem[];
  /** Allow several panels open at once. Defaults to false (single-open). */
  allowMultiple?: boolean;
  defaultOpenIds?: string[];
  onToggle?: (id: string, open: boolean) => void;
  className?: string;
}

export const Accordion: React.FC<AccordionProps> = ({
  items,
  allowMultiple = false,
  defaultOpenIds,
  onToggle,
  className = "",
}) => {
  const [openIds, setOpenIds] = useState<string[]>(
    defaultOpenIds ?? items.filter((item) => item.defaultOpen).map((item) => item.id)
  );
  if (items.length === 0) return null;

  const toggle = (id: string) => {
    const isOpen = openIds.includes(id);
    const next = isOpen
      ? openIds.filter((entry) => entry !== id)
      : allowMultiple
        ? [...openIds, id]
        : [id];
    setOpenIds(next);
    onToggle?.(id, !isOpen);
  };

  return (
    <div
      className={`divide-y divide-[var(--line)] overflow-hidden rounded-2xl border border-[var(--line)] bg-[var(--surface)] mc-glass shadow-[var(--shadow)] ${className}`}
    >
      {items.map((item) => {
        const open = openIds.includes(item.id);
        return (
          <div key={item.id}>
            <h3>
              <button
                type="button"
                id={`accordion-trigger-${item.id}`}
                aria-expanded={open}
                aria-controls={`accordion-panel-${item.id}`}
                onClick={() => toggle(item.id)}
                className="flex w-full items-center gap-2.5 px-4 py-3 text-left transition-colors hover:bg-[var(--surface-2)]/50 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-inset focus-visible:ring-[var(--accent)]"
              >
                {item.icon && (
                  <span className="shrink-0 text-[var(--accent)]">
                    <UiIcon name={item.icon} size={14} />
                  </span>
                )}
                <span className="min-w-0 flex-1">
                  <span className="block text-xs font-medium text-[var(--ink)]">
                    {item.title}
                  </span>
                  {item.description && (
                    <span className="mt-0.5 block text-[11px] text-[var(--ink-2)]">
                      {item.description}
                    </span>
                  )}
                </span>
                <span
                  className={`shrink-0 text-[var(--ink-3)] transition-transform duration-200 ${
                    open ? "rotate-180" : ""
                  }`}
                >
                  <UiIcon name="chevron-down" size={14} />
                </span>
              </button>
            </h3>
            {open && (
              <div
                id={`accordion-panel-${item.id}`}
                role="region"
                aria-labelledby={`accordion-trigger-${item.id}`}
                className="px-4 pb-3.5 text-xs leading-relaxed text-[var(--ink-2)]"
              >
                {item.content}
              </div>
            )}
          </div>
        );
      })}
    </div>
  );
};

export default Accordion;
