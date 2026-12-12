// Source: awesome-ui v3.19.0 llms.txt #66
import React from "react";
import { UiIcon } from "./UiIcon";

export type UsageMeterTone = "ok" | "warning" | "danger";

export interface UsageMeterProps {
  label: string;
  used: number;
  limit: number;
  unit?: string;
  showLegend?: boolean;
  className?: string;
}

export const usageTone = (used: number, limit: number): UsageMeterTone => {
  if (limit <= 0) return "danger";
  const ratio = used / limit;
  if (ratio >= 0.9) return "danger";
  if (ratio >= 0.7) return "warning";
  return "ok";
};

const TONE = {
  ok: { bar: "bg-[var(--accent)]", text: "text-[var(--accent-ink)]" },
  warning: { bar: "bg-[var(--warn)]", text: "text-[var(--warn)]" },
  danger: { bar: "bg-[var(--bad)]", text: "text-[var(--bad)]" },
};

export const UsageMeter: React.FC<UsageMeterProps> = ({
  label,
  used,
  limit,
  unit = "",
  showLegend = true,
  className = "",
}) => {
  const tone = usageTone(used, limit);
  const ratio = limit > 0 ? Math.min(1, Math.max(0, used / limit)) : 1;
  const percent = Math.round(ratio * 100);
  const remaining = Math.max(0, limit - used);
  const styles = TONE[tone];

  return (
    <div className={`rounded-2xl border border-[var(--line)] bg-[var(--surface)] mc-glass p-4 shadow-[var(--shadow)] ${className}`}>
      <div className="flex items-baseline justify-between gap-2">
        <p className="text-xs font-semibold text-[var(--ink)]">{label}</p>
        <p className={`tabular text-xs font-bold ${styles.text}`}>{percent}%</p>
      </div>
      <div className="mt-2 h-2 overflow-hidden rounded-full bg-[var(--surface-2)]">
        <div className={`h-full rounded-full transition-[width] duration-500 ${styles.bar}`} style={{ width: `${ratio * 100}%` }} />
      </div>
      <div className="tabular mt-2 flex items-center justify-between text-[11px] text-[var(--ink-2)]">
        <span>
          {used.toLocaleString()} / {limit.toLocaleString()}
          {unit && ` ${unit}`}
        </span>
        {showLegend && remaining > 0 && (
          <span className="inline-flex items-center gap-1 text-[var(--ink-3)]">
            <UiIcon name="clock" size={11} />
            剩余 {remaining.toLocaleString()}
            {unit ? ` ${unit}` : ""}
          </span>
        )}
        {showLegend && remaining <= 0 && <span className="font-semibold text-[var(--bad)]">已达上限</span>}
      </div>
    </div>
  );
};

export default UsageMeter;
