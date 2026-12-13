// Source: awesome-ui v3.19.0 llms.txt #96
import React from "react";
import { UiIcon, type UiIconName } from "./UiIcon";

export interface FilterChip {
  label: string;
  value?: string;
  /** Value tone pill for highlighted filter values. */
  valueTone?: "rose" | "emerald" | "amber" | "indigo" | "accent";
  removable?: boolean;
}

export interface FilterToolbarProps {
  chips: FilterChip[];
  searchValue?: string;
  searchPlaceholder?: string;
  view?: "list" | "grid";
  viewOnChange?: (view: "list" | "grid") => void;
  actionLabel?: string;
  actionIcon?: UiIconName;
  onChipRemove?: (index: number, chip: FilterChip) => void;
  onSearch?: (value: string) => void;
  onAction?: () => void;
  className?: string;
}

const VALUE_TONE: Record<NonNullable<FilterChip["valueTone"]>, string> = {
  rose: "bg-[var(--bad-wash)] text-[var(--bad)]",
  emerald: "bg-[var(--ok-wash)] text-[var(--ok)]",
  amber: "bg-[var(--warn-wash)] text-[var(--warn)]",
  indigo: "bg-[var(--accent-wash)] text-[var(--accent-ink)]",
  accent: "bg-[var(--accent-wash)] text-[var(--accent-ink)]",
};

export const FilterToolbar: React.FC<FilterToolbarProps> = ({
  chips,
  searchValue,
  searchPlaceholder = "搜索…",
  view = "list",
  viewOnChange,
  actionLabel,
  actionIcon = "search",
  onChipRemove,
  onSearch,
  onAction,
  className = "",
}) => (
  <div
    data-filter-toolbar
    role="toolbar"
    aria-label="列表筛选"
    className={`flex flex-wrap items-center gap-2 rounded-2xl border border-[var(--line)] bg-[var(--surface)] p-3 shadow-[var(--shadow)] ${className}`}
  >
    {chips.map((chip, index) => (
      <span
        key={`${chip.label}-${index}`}
        data-filter-chip={index}
        className="flex items-center gap-1.5 rounded-full border border-[var(--line-2)] bg-[var(--paper)] px-3 py-1.5 text-xs font-medium text-[var(--ink)]"
      >
        {chip.label}
        {chip.value ? (
          <span
            className={`rounded-full px-2 py-0.5 text-[10px] font-semibold ${
              VALUE_TONE[chip.valueTone || "accent"]
            }`}
          >
            {chip.value}
          </span>
        ) : (
          <UiIcon name="chevron-down" size={12} className="text-[var(--ink-3)]" />
        )}
        {chip.removable && chip.value ? (
          <button
            type="button"
            data-chip-remove={index}
            aria-label={`移除 ${chip.label} 筛选`}
            onClick={() => onChipRemove?.(index, chip)}
            className="ml-0.5 rounded-full p-0.5 text-[var(--ink-3)] transition-colors hover:bg-[var(--surface-2)] hover:text-[var(--ink)] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--accent)]"
          >
            <UiIcon name="x" size={11} />
          </button>
        ) : null}
      </span>
    ))}
    <span className="relative ml-auto min-w-[160px] flex-1 sm:max-w-xs">
      <UiIcon
        name="search"
        size={13}
        className="pointer-events-none absolute left-2.5 top-1/2 -translate-y-1/2 text-[var(--ink-3)]"
      />
      <input
        type="search"
        data-toolbar-search
        value={searchValue}
        placeholder={searchPlaceholder}
        onChange={(event) => onSearch?.(event.target.value)}
        className="w-full rounded-xl border border-[var(--line-2)] bg-[var(--paper)] py-1.5 pl-8 pr-3 text-xs text-[var(--ink)] placeholder:text-[var(--ink-3)] focus-visible:border-[var(--accent)] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--accent)]/30"
      />
    </span>
    {viewOnChange ? (
      <span
        data-view-toggle
        role="group"
        aria-label="视图切换"
        className="flex overflow-hidden rounded-xl border border-[var(--line-2)] bg-[var(--surface-2)]"
      >
        {(["list", "grid"] as const).map((mode) => (
          <button
            key={mode}
            type="button"
            data-view-mode={mode}
            aria-label={mode === "list" ? "列表视图" : "网格视图"}
            aria-pressed={view === mode}
            onClick={() => viewOnChange?.(mode)}
            className={`flex h-8 w-8 items-center justify-center transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-inset focus-visible:ring-[var(--accent)] ${
              view === mode
                ? "bg-[var(--accent)] text-[var(--accent-fg)]"
                : "text-[var(--ink-2)] hover:bg-[var(--surface)] hover:text-[var(--ink)]"
            }`}
          >
            <UiIcon name={mode === "list" ? "list" : "layout-grid"} size={14} />
          </button>
        ))}
      </span>
    ) : null}
    {actionLabel ? (
      <button
        type="button"
        data-toolbar-action
        onClick={onAction}
        className="flex items-center gap-1.5 rounded-xl bg-[var(--accent)] px-3.5 py-1.5 text-xs font-semibold text-[var(--accent-fg)] transition-colors hover:bg-[var(--accent-hover)] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--accent)]"
      >
        <UiIcon name={actionIcon} size={12} />
        {actionLabel}
      </button>
    ) : null}
  </div>
);

export default FilterToolbar;
