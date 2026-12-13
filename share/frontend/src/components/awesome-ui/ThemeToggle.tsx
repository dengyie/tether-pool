// Source: awesome-ui v3.19.0 llms.txt #10
import React, { useCallback, useEffect, useState } from "react";
import { Sun, Moon, Monitor } from "./UiIcon";
import {
  THEME_STORAGE_KEY,
  applyThemeMode,
  readSavedThemeMode,
  resolveThemeMode,
  type ThemeMode,
} from "../../lib/theme";

export type { ThemeMode };

export interface ThemeToggleProps {
  storageKey?: string;
  compact?: boolean;
  onChange?: (mode: ThemeMode, resolved: "light" | "dark") => void;
  className?: string;
}

export const ThemeToggle: React.FC<ThemeToggleProps> = ({
  storageKey = THEME_STORAGE_KEY,
  compact = false,
  onChange,
  className = "",
}) => {
  const [mode, setMode] = useState<ThemeMode>("auto");

  const syncDom = useCallback(
    (nextMode: ThemeMode, persist: boolean) => {
      const resolved = applyThemeMode(nextMode, storageKey, persist);
      setMode(nextMode);
      onChange?.(nextMode, resolved);
    },
    [onChange, storageKey]
  );

  const applyTheme = useCallback(
    (nextMode: ThemeMode) => {
      syncDom(nextMode, true);
    },
    [syncDom]
  );

  useEffect(() => {
    const saved = readSavedThemeMode(storageKey);
    const resolved = resolveThemeMode(saved);
    setMode(saved);
    if (document.documentElement.dataset.theme !== saved) {
      applyThemeMode(saved, storageKey, false);
    } else {
      onChange?.(saved, resolved);
    }

    const onThemeChange = (event: Event) => {
      const detail = (event as CustomEvent<{ mode?: ThemeMode }>).detail;
      if (detail?.mode) {
        setMode(detail.mode);
      }
    };
    window.addEventListener("mango-connect-theme-change", onThemeChange);
    return () => window.removeEventListener("mango-connect-theme-change", onThemeChange);
  }, [onChange, storageKey]);

  const options: { id: ThemeMode; label: string; title: string; Icon: typeof Monitor }[] = [
    { id: "auto", label: "自动", title: "跟随系统", Icon: Monitor },
    { id: "light", label: "浅色", title: "浅色主题", Icon: Sun },
    { id: "dark", label: "深色", title: "深色主题", Icon: Moon },
  ];

  return (
    <div
      className={`inline-flex items-center rounded-xl border border-[var(--line)] bg-[var(--surface-2)] mc-glass p-0.5 text-xs font-medium text-[var(--ink-2)] select-none ${className}`}
      role="group"
      aria-label="主题切换"
    >
      {options.map(({ id, label, title, Icon }) => {
        const active = mode === id;
        return (
          <button
            key={id}
            type="button"
            data-mode={id}
            aria-pressed={active}
            aria-label={title}
            title={title}
            onClick={() => applyTheme(id)}
            className={`flex items-center justify-center gap-1.5 rounded-lg transition-all ${
              compact ? "px-2 py-1" : "px-2.5 py-1"
            } ${
              active
                ? "bg-[var(--surface)] text-[var(--ink)] shadow-xs font-semibold"
                : "text-[var(--ink-2)] hover:text-[var(--ink)]"
            }`}
          >
            <Icon className="h-3.5 w-3.5 shrink-0" />
            {!compact && <span>{label}</span>}
          </button>
        );
      })}
    </div>
  );
};

export default ThemeToggle;
