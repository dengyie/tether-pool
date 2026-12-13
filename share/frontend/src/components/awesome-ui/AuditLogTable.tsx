// Source: awesome-ui v3.19.0 llms.txt #190
/**
 * AuditLogTable - 审计日志面板：支持趋势柱状小图、分类标签、视图切换与四列表格。
 */
import React from "react";
import { UiIcon } from "./UiIcon";

export type AuditEventStatus = "success" | "failure" | "pending";

export interface AuditEvent {
  id: string;
  time: string;
  actor: string;
  event: string;
  status: AuditEventStatus;
  target: string;
}

export interface AuditFilterTab {
  id: string;
  label: string;
  count?: number;
}

export interface AuditTrendPoint {
  label: string;
  value: number;
}

export interface AuditLogTableProps {
  title?: string;
  filters?: { label: string; value: string }[];
  filterTabs?: AuditFilterTab[];
  activeFilterTab?: string;
  trend?: AuditTrendPoint[];
  views?: string[];
  activeView?: string;
  events?: AuditEvent[];
  /** Total matched records across all pages (when events is a page slice). */
  totalCount?: number;
  emptyText?: string;
  className?: string;
  onEventClick?: (event: AuditEvent) => void;
  onViewChange?: (view: string) => void;
  onFilterClick?: (filter: { label: string; value: string }) => void;
  onFilterTabChange?: (tabId: string) => void;
  onTrendClick?: (point: AuditTrendPoint) => void;
}

const STATUS_STYLES: Record<AuditEventStatus, { label: string; cls: string }> = {
  success: { label: "成功", cls: "bg-[var(--ok-wash)] text-[var(--ok)]" },
  failure: { label: "失败", cls: "bg-[var(--bad-wash)] text-[var(--bad)]" },
  pending: { label: "变更", cls: "bg-[var(--warn-wash)] text-[var(--warn)]" },
};

export default function AuditLogTable({
  title = "审计日志",
  filters = [],
  filterTabs = [],
  activeFilterTab,
  trend = [],
  views = ["事件明细", "摘要视图"],
  activeView = "事件明细",
  events = [],
  totalCount,
  emptyText = "当前筛选条件下暂无审计记录",
  className = "",
  onEventClick,
  onViewChange,
  onFilterClick,
  onFilterTabChange,
  onTrendClick,
}: AuditLogTableProps) {
  const max = Math.max(...trend.map((t) => t.value), 1);

  return (
    <div
      data-audit-log
      className={`w-full overflow-hidden rounded-2xl border border-[var(--line)] bg-[var(--surface)] mc-glass shadow-[var(--shadow)] ${className}`}
    >
      <div
        data-audit-header
        className="flex flex-wrap items-center justify-between gap-3 border-b border-[var(--line)] px-4 py-3.5"
      >
        <p data-audit-title className="text-sm font-semibold text-[var(--ink)]">
          {title}
        </p>

        {filters.length > 0 && (
          <div data-audit-filters className="flex flex-wrap items-center gap-2">
            {filters.map((f) => (
              <button
                key={f.label}
                data-audit-filter={f.label}
                type="button"
                onClick={() => onFilterClick?.(f)}
                className="inline-flex items-center gap-1.5 rounded-lg border border-[var(--line)] bg-[var(--paper)] px-2.5 py-1.5 text-xs text-[var(--ink-2)] transition-colors hover:border-[var(--line-2)] hover:text-[var(--ink)]"
              >
                <UiIcon name="clock" size={12} className="text-[var(--ink-3)]" />
                <span className="font-medium text-[var(--ink)]">{f.label}:</span>
                <span>{f.value}</span>
                <UiIcon name="chevron-down" size={12} className="text-[var(--ink-3)]" />
              </button>
            ))}
          </div>
        )}
      </div>

      {filterTabs.length > 0 && (
        <div className="flex flex-wrap items-center gap-1.5 border-b border-[var(--line)] bg-[var(--surface-2)]/40 px-4 py-2.5">
          {filterTabs.map((tab) => {
            const active = tab.id === activeFilterTab;
            return (
              <button
                key={tab.id}
                type="button"
                aria-pressed={active}
                onClick={() => onFilterTabChange?.(tab.id)}
                className={`inline-flex items-center gap-1.5 rounded-lg px-2.5 py-1 text-xs font-medium transition-colors ${
                  active
                    ? "bg-[var(--accent)] text-[var(--accent-fg)] shadow-xs"
                    : "bg-[var(--surface)] text-[var(--ink-2)] border border-[var(--line)] hover:text-[var(--ink)]"
                }`}
              >
                <span>{tab.label}</span>
                {tab.count !== undefined && (
                  <span
                    className={`tabular rounded-full px-1.5 text-[10px] ${
                      active
                        ? "bg-white/20 text-[var(--accent-fg)]"
                        : "bg-[var(--surface-2)] text-[var(--ink-3)]"
                    }`}
                  >
                    {tab.count}
                  </span>
                )}
              </button>
            );
          })}
        </div>
      )}

      <div
        data-audit-overview
        className="flex flex-wrap items-end justify-between gap-4 border-b border-[var(--line)] px-4 py-3"
      >
        {trend.length > 0 ? (
          <div data-audit-trend className="flex items-end gap-1.5">
            {trend.map((t) => (
              <button
                key={t.label}
                type="button"
                data-audit-trend-bar={t.label}
                onClick={() => onTrendClick?.(t)}
                title={`${t.label}: ${t.value} 条`}
                className="group flex w-6 flex-col items-center gap-1 focus-visible:outline-none"
              >
                <span
                  className="w-full rounded-sm bg-[var(--accent)]/75 transition-colors group-hover:bg-[var(--accent)]"
                  style={{ height: `${Math.round((t.value / max) * 32) + 4}px` }}
                />
                <span className="tabular text-[9px] text-[var(--ink-3)]">{t.label}</span>
              </button>
            ))}
          </div>
        ) : (
          <span />
        )}

        <div className="flex items-center gap-3">
          <p data-audit-count className="tabular text-xs text-[var(--ink-2)]">
            {typeof totalCount === "number" && totalCount !== events.length ? (
              <>
                本页 {events.length} / 共 <span className="font-semibold text-[var(--ink)]">{totalCount}</span> 条事件
              </>
            ) : (
              <>
                共 <span className="font-semibold text-[var(--ink)]">{events.length}</span> 条事件
              </>
            )}
          </p>
          {views.length > 0 && (
            <div
              data-audit-views
              className="inline-flex items-center gap-0.5 rounded-lg border border-[var(--line)] bg-[var(--surface-2)] p-0.5"
            >
              {views.map((v) => (
                <button
                  key={v}
                  type="button"
                  data-audit-view={v}
                  aria-pressed={v === activeView}
                  onClick={() => onViewChange?.(v)}
                  className={
                    v === activeView
                      ? "rounded-md bg-[var(--surface)] px-2.5 py-1 text-[11px] font-semibold text-[var(--ink)] shadow-xs"
                      : "rounded-md px-2.5 py-1 text-[11px] font-medium text-[var(--ink-2)] transition-colors hover:text-[var(--ink)]"
                  }
                >
                  {v}
                </button>
              ))}
            </div>
          )}
        </div>
      </div>

      {events.length === 0 ? (
        <div className="px-4 py-10 text-center text-xs text-[var(--ink-3)]">{emptyText}</div>
      ) : (
        <div className="table-wrap">
          <table data-audit-table className="w-full min-w-[540px] text-left text-xs">
            <thead>
              <tr className="border-b border-[var(--line)] bg-[var(--surface-2)]/50 text-[11px] font-medium text-[var(--ink-3)]">
                <th className="whitespace-nowrap px-4 py-2.5 font-medium">时间</th>
                <th className="whitespace-nowrap px-3 py-2.5 font-medium">操作者</th>
                <th className="whitespace-nowrap px-3 py-2.5 font-medium">事件与状态</th>
                <th className="whitespace-nowrap px-4 py-2.5 font-medium">目标</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-[var(--line)]">
              {events.map((event) => {
                const style = STATUS_STYLES[event.status] ?? STATUS_STYLES.pending;
                return (
                  <tr
                    key={event.id}
                    data-audit-row={event.id}
                    tabIndex={0}
                    onClick={() => onEventClick?.(event)}
                    onKeyDown={(e) => {
                      if (e.key === "Enter" || e.key === " ") {
                        e.preventDefault();
                        onEventClick?.(event);
                      }
                    }}
                    className="cursor-pointer align-middle transition-colors hover:bg-[var(--surface-2)]/45 focus-visible:bg-[var(--surface-2)]/45 focus-visible:outline-none"
                  >
                    <td
                      data-audit-row-time
                      className="tabular whitespace-nowrap px-4 py-2.5 text-[11px] text-[var(--ink-2)]"
                    >
                      {event.time}
                    </td>
                    <td data-audit-row-actor className="whitespace-nowrap px-3 py-2.5 font-medium text-[var(--ink)]">
                      {event.actor}
                    </td>
                    <td data-audit-row-event className="whitespace-nowrap px-3 py-2.5">
                      <span className="font-mono-code text-[11px] text-[var(--ink)]">{event.event}</span>
                      <span
                        className={`ml-2 inline-block rounded-full px-2 py-0.5 text-[10px] font-semibold ${style.cls}`}
                        data-audit-row-status={event.status}
                      >
                        {style.label}
                      </span>
                    </td>
                    <td
                      data-audit-row-target
                      className="max-w-[18rem] truncate px-4 py-2.5 text-[var(--ink-2)]"
                      title={event.target}
                    >
                      {event.target}
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      )}
    </div>
  );
}

export { AuditLogTable };
