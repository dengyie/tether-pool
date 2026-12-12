// Source: awesome-ui v3.19.0 llms.txt #231
/**
 * BottomTabBar - Mobile-style bottom navigation bar: icon + label tabs,
 * active indicator, optional badge count and safe-area padding
 * (mobile web navigation pattern).
 */
import React, { useState } from "react";
import { UiIcon, isUiIconName, type UiIconName } from "./UiIcon";

export interface BottomTab {
  id: string;
  label: string;
  icon?: UiIconName | string;
  badge?: number;
}

export interface BottomTabBarProps {
  tabs?: BottomTab[];
  active?: string;
  label?: string;
  className?: string;
  onChange?: (id: string) => void;
}

export const BottomTabBar: React.FC<BottomTabBarProps> = ({
  tabs = [],
  active: activeProp,
  label = "底部导航",
  className = "",
  onChange,
}) => {
  const list = Array.isArray(tabs) ? tabs : [];
  const [internalActive, setInternalActive] = useState(activeProp || list[0]?.id || "");
  const active = activeProp ?? internalActive;
  if (list.length === 0) return null;

  return (
    <nav data-bottomtab-bar aria-label={label} className={`w-full rounded-2xl border border-[var(--line)] bg-[var(--surface)] mc-glass shadow-[var(--shadow-lift)] ${className}`}>
      <div data-bottomtab-items className="flex items-stretch px-2 pb-[env(safe-area-inset-bottom)]">
        {list.map((tab) => {
          const isActive = tab.id === active;
          return (
            <button
              key={tab.id}
              type="button"
              data-bottomtab-item={tab.id}
              aria-current={isActive ? "page" : "false"}
              onClick={() => { setInternalActive(tab.id); onChange?.(tab.id); }}
              className={`relative flex flex-1 flex-col items-center gap-0.5 py-2.5 transition-colors ${
                isActive
                  ? "text-[var(--accent)] font-semibold"
                  : "text-[var(--ink-3)] hover:text-[var(--ink)]"
              }`}
            >
              {tab.icon ? (
                <span data-bottomtab-icon={tab.id} aria-hidden="true" className="leading-5">
                  {isUiIconName(tab.icon) ? <UiIcon name={tab.icon} size={16} /> : <span className="text-base">{tab.icon}</span>}
                </span>
              ) : null}
              <span data-bottomtab-label={tab.id} className="text-[11px] font-medium">{tab.label}</span>
              {tab.badge ? (
                <span data-bottomtab-badge={tab.id} className="absolute -right-2 -top-1.5 rounded-full bg-[var(--bad)] px-1.5 text-[10px] font-bold leading-4 text-white">{tab.badge}</span>
              ) : null}
              <span data-bottomtab-indicator={tab.id} aria-hidden="true" className={`${isActive ? "block" : "hidden"} absolute -top-px inset-x-4 h-0.5 rounded-full bg-[var(--accent)]`}></span>
            </button>
          );
        })}
      </div>
    </nav>
  );
};

export default BottomTabBar;
