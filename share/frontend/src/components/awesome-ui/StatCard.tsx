// Source: awesome-ui v3.19.0 llms.txt #32
import React from "react";
import { UiIcon, UiIconName } from "./UiIcon";

export interface StatCardProps {
  label: string;
  value: React.ReactNode;
  subtitle?: React.ReactNode;
  delta?: number;
  deltaLabel?: string;
  trend?: number[];
  icon?: UiIconName;
  className?: string;
}

const Sparkline: React.FC<{ data: number[]; positive: boolean }> = ({ data, positive }) => {
  if (data.length < 2) return null;
  const width = 96;
  const height = 28;
  const min = Math.min(...data);
  const max = Math.max(...data);
  const span = max - min || 1;
  const points = data
    .map((value, index) => {
      const x = (index / (data.length - 1)) * width;
      const y = height - ((value - min) / span) * (height - 4) - 2;
      return `${x.toFixed(2)},${y.toFixed(2)}`;
    })
    .join(" ");
  return (
    <svg viewBox={`0 0 ${width} ${height}`} className="h-7 w-24 shrink-0" fill="none" aria-hidden="true">
      <polyline
        points={points}
        strokeWidth="1.75"
        strokeLinecap="round"
        strokeLinejoin="round"
        stroke={positive ? "var(--ok)" : "var(--bad)"}
      />
    </svg>
  );
};

export const StatCard: React.FC<StatCardProps> = ({
  label,
  value,
  subtitle,
  delta,
  deltaLabel,
  trend,
  icon,
  className = "",
}) => {
  const positive = (delta ?? 0) >= 0;
  return (
    <div
      className={`rounded-2xl border border-[var(--line)] bg-[var(--surface)] mc-glass-card p-4 shadow-[var(--shadow)] sm:p-5 ${className}`}
    >
      <div className="flex items-center justify-between gap-2">
        <span className="text-xs font-medium text-[var(--ink-2)]">{label}</span>
        {icon && (
          <span className="flex h-7 w-7 items-center justify-center rounded-lg bg-[var(--accent-wash)] text-[var(--accent)]">
            <UiIcon name={icon} size={15} />
          </span>
        )}
      </div>

      <div className="mt-2.5 flex items-end justify-between gap-3">
        <div className="min-w-0">
          <div className="tabular text-2xl font-semibold tracking-tight text-[var(--ink)]">{value}</div>
          {subtitle && (
            <div className="mt-1 text-xs leading-snug text-[var(--ink-3)]">{subtitle}</div>
          )}
          {typeof delta === "number" && (
            <div className="mt-1.5 flex items-center gap-1">
              <UiIcon
                name={positive ? "trending-up" : "trending-down"}
                size={13}
                className={positive ? "text-[var(--ok)]" : "text-[var(--bad)]"}
              />
              <span
                className={`tabular text-[11px] font-semibold ${
                  positive ? "text-[var(--ok)]" : "text-[var(--bad)]"
                }`}
              >
                {positive ? "+" : ""}
                {delta}%
              </span>
              {deltaLabel && <span className="text-[11px] text-[var(--ink-3)]">{deltaLabel}</span>}
            </div>
          )}
        </div>
        {trend && trend.length > 1 && <Sparkline data={trend} positive={positive} />}
      </div>
    </div>
  );
};

export default StatCard;
