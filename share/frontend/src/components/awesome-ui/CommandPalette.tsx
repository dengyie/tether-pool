// Source: awesome-ui v3.19.0 llms.txt #20
import React, { useState, useEffect, useMemo, useRef } from "react";
import { UiIcon, UiIconName } from "./UiIcon";

export interface CommandItem {
  id: string;
  label: string;
  hint?: string;
  icon?: UiIconName;
  group?: string;
  shortcut?: string;
}

export interface CommandPaletteProps {
  items: CommandItem[];
  isOpen: boolean;
  onClose?: () => void;
  onSelect?: (item: CommandItem) => void;
  placeholder?: string;
  className?: string;
}

export const CommandPalette: React.FC<CommandPaletteProps> = ({
  items = [],
  isOpen,
  onClose,
  onSelect,
  placeholder = "搜索页面或快捷操作...",
  className = "",
}) => {
  const [query, setQuery] = useState("");
  const [activeIndex, setActiveIndex] = useState(0);
  const inputRef = useRef<HTMLInputElement>(null);

  const filtered = useMemo(() => {
    if (!query.trim()) return items;
    const q = query.toLowerCase();
    return items.filter(
      (i) =>
        i.label.toLowerCase().includes(q) ||
        (i.hint && i.hint.toLowerCase().includes(q)) ||
        (i.group && i.group.toLowerCase().includes(q))
    );
  }, [items, query]);

  useEffect(() => {
    if (isOpen) {
      setQuery("");
      setActiveIndex(0);
      setTimeout(() => inputRef.current?.focus(), 0);
    }
  }, [isOpen]);

  useEffect(() => setActiveIndex(0), [query]);

  useEffect(() => {
    if (!isOpen) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") {
        e.preventDefault();
        onClose?.();
      } else if (e.key === "ArrowDown") {
        e.preventDefault();
        setActiveIndex((i) => Math.min(filtered.length - 1, i + 1));
      } else if (e.key === "ArrowUp") {
        e.preventDefault();
        setActiveIndex((i) => Math.max(0, i - 1));
      } else if (e.key === "Enter") {
        e.preventDefault();
        const item = filtered[activeIndex];
        if (item) {
          onSelect?.(item);
          onClose?.();
        }
      }
    };
    document.addEventListener("keydown", onKey);
    return () => document.removeEventListener("keydown", onKey);
  }, [isOpen, filtered, activeIndex, onClose, onSelect]);

  if (!isOpen) return null;

  let lastGroup: string | undefined;

  return (
    <div
      className="fixed inset-0 z-50 flex items-start justify-center pt-[15vh] bg-black/40 backdrop-blur-sm"
      onClick={onClose}
      role="dialog"
      aria-modal="true"
      aria-label="命令面板"
    >
      <div
        className={`mx-4 w-full max-w-lg overflow-hidden rounded-2xl border border-[var(--line)] bg-[var(--surface-opaque)] mc-glass-strong shadow-[var(--shadow-lift)] animate-in fade-in zoom-in-95 duration-150 ${className}`}
        onClick={(e) => e.stopPropagation()}
      >
        <div className="flex items-center gap-2.5 border-b border-[var(--line)] px-4 py-3">
          <UiIcon name="search" size={16} className="shrink-0 text-[var(--ink-3)]" />
          <input
            ref={inputRef}
            type="text"
            value={query}
            onChange={(e) => setQuery(e.target.value)}
            placeholder={placeholder}
            className="w-full border-none bg-transparent text-sm text-[var(--ink)] placeholder:text-[var(--ink-3)] focus:outline-none"
          />
          <kbd className="font-mono-code hidden rounded border border-[var(--line)] bg-[var(--surface-2)] px-1.5 py-0.5 text-[10px] text-[var(--ink-3)] sm:inline-block">
            ESC
          </kbd>
        </div>

        <div className="max-h-72 overflow-y-auto p-1.5" role="listbox">
          {filtered.length === 0 ? (
            <div className="p-6 text-center text-sm text-[var(--ink-3)]">无匹配结果</div>
          ) : (
            filtered.map((item, idx) => {
              const showGroup = item.group && item.group !== lastGroup;
              lastGroup = item.group;
              const isActive = idx === activeIndex;
              return (
                <React.Fragment key={item.id}>
                  {showGroup && (
                    <div className="px-2.5 pt-2.5 pb-1 text-[10px] font-semibold uppercase tracking-wider text-[var(--ink-3)]">
                      {item.group}
                    </div>
                  )}
                  <button
                    type="button"
                    role="option"
                    aria-selected={isActive}
                    onClick={() => {
                      onSelect?.(item);
                      onClose?.();
                    }}
                    onMouseEnter={() => setActiveIndex(idx)}
                    className={`flex w-full items-center gap-3 rounded-xl px-2.5 py-2 text-left text-sm transition-colors ${
                      isActive
                        ? "bg-[var(--accent-wash)] text-[var(--ink)]"
                        : "text-[var(--ink-2)] hover:text-[var(--ink)]"
                    }`}
                  >
                    {item.icon && (
                      <span
                        className={`shrink-0 rounded-lg p-1.5 ${
                          isActive
                            ? "bg-[var(--surface)] text-[var(--accent)]"
                            : "bg-[var(--surface-2)] text-[var(--ink-2)]"
                        }`}
                      >
                        <UiIcon name={item.icon} size={14} />
                      </span>
                    )}
                    <span className="min-w-0 flex-1">
                      <span className="block truncate font-medium text-[var(--ink)]">{item.label}</span>
                      {item.hint && (
                        <span className="block truncate text-[11px] text-[var(--ink-3)]">{item.hint}</span>
                      )}
                    </span>
                    {item.shortcut && (
                      <kbd className="font-mono-code shrink-0 rounded border border-[var(--line)] bg-[var(--surface-2)] px-1.5 py-0.5 text-[10px] text-[var(--ink-3)]">
                        {item.shortcut}
                      </kbd>
                    )}
                  </button>
                </React.Fragment>
              );
            })
          )}
        </div>

        {/* Shortcut hint bar */}
        <div className="flex items-center justify-end gap-3 border-t border-[var(--line)] bg-[var(--surface-2)]/50 px-4 py-2 text-[10px] text-[var(--ink-3)]">
          {[
            { keys: ["↑", "↓"], label: "选择" },
            { keys: ["↵"], label: "确认" },
            { keys: ["esc"], label: "关闭" },
          ].map(({ keys, label }) => (
            <span key={label} className="flex items-center gap-1">
              {keys.map((k) => (
                <kbd
                  key={k}
                  className="font-mono-code inline-flex min-w-[1.25rem] justify-center rounded border border-[var(--line)] bg-[var(--surface)] px-1 py-0.5"
                >
                  {k}
                </kbd>
              ))}
              <span>{label}</span>
            </span>
          ))}
        </div>
      </div>
    </div>
  );
};
export default CommandPalette;
