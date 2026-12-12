// Source: awesome-ui v3.19.0 llms.txt #234
/**
 * StatsBand - Marketing metrics band: 2-4 column big-number stats with
 * labels and optional trend footnotes in a single band section.
 */
import React from "react";

export interface StatItem {
  value: React.ReactNode;
  label: string;
  note?: string;
}

export interface StatsBandProps {
  stats?: StatItem[];
  className?: string;
}

const columnsFor = (count: number) => {
  if (count >= 4) return "sm:grid-cols-4";
  if (count === 3) return "sm:grid-cols-3";
  if (count === 2) return "sm:grid-cols-2";
  return "";
};

export const StatsBand: React.FC<StatsBandProps> = ({
  stats = [],
  className = "",
}) => {
  const list = Array.isArray(stats) ? stats : [];
  if (list.length === 0) return null;

  return (
    <div
      data-stats-band
      className={`w-full rounded-2xl border border-[var(--line)] bg-[var(--surface)] mc-glass-card shadow-[var(--shadow)] ${className}`}
    >
      <div
        data-stats-grid
        className={`grid grid-cols-1 divide-y divide-[var(--line)] ${columnsFor(list.length)} sm:divide-x sm:divide-y-0`}
      >
        {list.map((stat, index) => (
          <div
            key={index}
            data-stats-cell={index}
            className="flex flex-col items-center gap-1 px-4 py-5 text-center"
          >
            <span
              data-stats-value={
                typeof stat.value === "string" || typeof stat.value === "number"
                  ? String(stat.value)
                  : undefined
              }
              className="tabular text-2xl font-bold tracking-tight text-[var(--ink)] sm:text-3xl"
            >
              {stat.value}
            </span>
            <span
              data-stats-label={stat.label}
              className="text-xs font-semibold text-[var(--ink-2)] sm:text-sm"
            >
              {stat.label}
            </span>
            {stat.note ? (
              <p data-stats-note={index} className="mt-0.5 text-[11px] text-[var(--ink-3)]">
                {stat.note}
              </p>
            ) : null}
          </div>
        ))}
      </div>
    </div>
  );
};

export default StatsBand;
