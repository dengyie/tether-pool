import React from "react";
import StatusCountTabs from "../awesome-ui/StatusCountTabs";
import { Tag } from "../awesome-ui/Tag";
import { ToggleSwitch } from "../awesome-ui/ToggleSwitch";
import { AlertBanner } from "../awesome-ui/AlertBanner";
import { EmptyState } from "../awesome-ui/EmptyState";
import { UiIcon } from "../awesome-ui/UiIcon";
import { fmtBytes, fmtDate } from "../../lib/format";
import type { SubscriptionRegistryData, SubscriptionSource } from "../../types/ippool";
import type { BatchProbeSummary, PendingConfirm, SubFilterBucket } from "./shared";

export interface SubscriptionsSectionProps {
  subsData: SubscriptionRegistryData | null;
  filteredSources: SubscriptionSource[];
  subBucket: SubFilterBucket;
  subQuery: string;
  subWarningCount: number;
  canManage: boolean;
  runningJobFlag: boolean;
  batchProbing: boolean;
  batchReport: BatchProbeSummary | null;
  probingSlot: number | null;
  refreshingSlot: number | null;
  onSubBucketChange: (bucket: SubFilterBucket) => void;
  onSubQueryChange: (q: string) => void;
  onRunProbeAll: (autoDisableDead: boolean) => Promise<void>;
  onOpenHygiene: () => void;
  onOpenImport: () => void;
  onToggleEnabled: (src: SubscriptionSource, nextEnabled: boolean) => Promise<void>;
  onProbeSlot: (src: SubscriptionSource) => Promise<void>;
  onTriggerSlotRefresh: (src: SubscriptionSource) => Promise<void>;
  onEditSource: (src: SubscriptionSource) => void;
  onDeleteSource: (src: SubscriptionSource) => Promise<void>;
  onRequestConfirm: (confirm: PendingConfirm) => void;
}

export const SubscriptionsSection: React.FC<SubscriptionsSectionProps> = ({
  subsData,
  filteredSources,
  subBucket,
  subQuery,
  subWarningCount,
  canManage,
  runningJobFlag,
  batchProbing,
  batchReport,
  probingSlot,
  refreshingSlot,
  onSubBucketChange,
  onSubQueryChange,
  onRunProbeAll,
  onOpenHygiene,
  onOpenImport,
  onToggleEnabled,
  onProbeSlot,
  onTriggerSlotRefresh,
  onEditSource,
  onDeleteSource,
  onRequestConfirm,
}) => {
  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-center justify-between gap-2 rounded-2xl border border-[var(--line)] bg-[var(--surface)] mc-glass p-4 shadow-[var(--shadow)]">
        <div className="min-w-0">
          <h3 className="text-sm font-semibold text-[var(--ink)]">订阅源列表与自动运维</h3>
          <p className="mt-0.5 text-xs text-[var(--ink-2)]">
            单调槽位序号永不复用已有 region override；所有订阅 URL 按凭据级脱敏展示。
          </p>
        </div>
        <div className="flex flex-wrap items-center gap-2">
          <button
            type="button"
            disabled={!canManage || batchProbing}
            onClick={() => void onRunProbeAll(false)}
            className="inline-flex items-center gap-1.5 rounded-xl border border-[var(--line-2)] bg-[var(--surface)] px-3 py-1.5 text-xs font-semibold text-[var(--ink)] hover:bg-[var(--surface-2)] disabled:opacity-50"
          >
            <UiIcon name={batchProbing ? "loader" : "activity"} size={13} className="text-[var(--accent)]" />
            {batchProbing ? "巡检中…" : "全量巡检"}
          </button>
          <button
            type="button"
            disabled={!canManage || batchProbing}
            onClick={() =>
              onRequestConfirm({
                title: "全量巡检并自动清理死链",
                description:
                  "将并发探测所有已启用的订阅源，并将返回 401/403/404/410、Token 失效或已过期的源自动软停用 (DISABLED_AUTO)。",
                confirmText: "开始清理巡检",
                tone: "warning",
                run: async () => {
                  await onRunProbeAll(true);
                },
              })
            }
            className="inline-flex items-center gap-1.5 rounded-xl border border-[var(--line-2)] bg-[var(--warn-wash)] px-3 py-1.5 text-xs font-semibold text-[var(--warn)] hover:opacity-90 disabled:opacity-50"
          >
            <UiIcon name="shield" size={13} />
            巡检并清理死链
          </button>
          <button
            type="button"
            disabled={!canManage}
            onClick={onOpenHygiene}
            className="inline-flex items-center gap-1.5 rounded-xl border border-[var(--line-2)] bg-[var(--surface)] px-3 py-1.5 text-xs font-semibold text-[var(--ink)] hover:bg-[var(--surface-2)] disabled:opacity-50"
          >
            <UiIcon name="filter" size={13} className="text-[var(--warn)]" />
            死源体检 / 批量清理
          </button>
          <button
            type="button"
            disabled={!canManage}
            onClick={onOpenImport}
            className="inline-flex items-center gap-1.5 rounded-xl bg-[var(--accent)] px-3.5 py-1.5 text-xs font-semibold text-[var(--accent-fg)] hover:opacity-90 disabled:opacity-50"
          >
            <UiIcon name="plus" size={13} />
            导入订阅
          </button>
        </div>
      </div>

      {batchReport ? (
        <AlertBanner
          tone={batchReport.failed_count > 0 ? "warning" : "success"}
          title={`全量巡检完成：共检测 ${batchReport.probed} 源 · 正常 ${batchReport.ok_count} · 异常 ${batchReport.failed_count}`}
          description={
            batchReport.auto_disabled_slots.length
              ? `已自动停用过期/永久失效槽位：${batchReport.auto_disabled_slots.map((s) => `SUB${s}`).join(", ")}`
              : batchReport.dead_slots.length || batchReport.expired_slots.length
                ? `发现异常槽位：死链 [${batchReport.dead_slots.map((s) => `SUB${s}`).join(", ") || "无"}] · 过期 [${batchReport.expired_slots.map((s) => `SUB${s}`).join(", ") || "无"}]`
                : "全部活跃订阅源解析与可用性正常。"
          }
        />
      ) : null}

      <div>
        <StatusCountTabs
          value={subBucket}
          onChange={(id) => onSubBucketChange(id as SubFilterBucket)}
          tabs={[
            { id: "all", label: "全部", count: subsData?.summary.total_sources || 0 },
            { id: "enabled", label: "运行中", count: subsData?.summary.enabled_sources || 0 },
            { id: "warning", label: "告警", count: subWarningCount },
            { id: "disabled", label: "已停用", count: subsData?.summary.disabled_sources || 0 },
          ]}
        />
        <div className="space-y-3 rounded-b-2xl border border-[var(--line)] bg-[var(--surface)] mc-glass p-4 shadow-[var(--shadow)]">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div className="relative min-w-[200px] flex-1 sm:max-w-xs">
              <UiIcon
                name="search"
                size={13}
                className="pointer-events-none absolute left-3 top-1/2 -translate-y-1/2 text-[var(--ink-3)]"
              />
              <input
                type="text"
                value={subQuery}
                onChange={(e) => onSubQueryChange(e.target.value)}
                placeholder="按槽位 / 标签 / 域名指纹 / 备注搜索…"
                className="w-full rounded-xl border border-[var(--line)] bg-[var(--paper)] py-1.5 pl-8 pr-3 text-xs text-[var(--ink)] placeholder:text-[var(--ink-3)] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--accent)]"
              />
            </div>
            <span className="text-xs text-[var(--ink-3)]">显示 {filteredSources.length} 个订阅源</span>
          </div>

          {filteredSources.length === 0 ? (
            <EmptyState
              icon="layers"
              title="没有匹配的订阅源"
              description="尝试切换状态标签、清空搜索词，或点击上方「导入订阅」添加新源。"
            />
          ) : (
            <div className="space-y-2.5">
              {filteredSources.map((src) => {
                const lp = src.last_probe;
                const uinfo = lp?.userinfo;
                return (
                  <article
                    key={src.slot}
                    data-sub-slot={src.slot}
                    className="flex flex-col gap-3 rounded-2xl border border-[var(--line)] bg-[var(--paper)]/55 p-3.5 transition-colors hover:border-[var(--line-2)] sm:flex-row sm:items-center sm:justify-between"
                  >
                    <div className="min-w-0 flex-1 space-y-1.5">
                      <div className="flex flex-wrap items-center gap-2">
                        <span className="font-mono-code rounded-lg bg-[var(--accent-wash)] px-2 py-0.5 text-[11px] font-bold text-[var(--accent-ink)]">
                          SUB{src.slot}
                        </span>
                        <span className="truncate text-sm font-semibold text-[var(--ink)]">{src.label}</span>
                        <Tag
                          tone={src.enabled ? "emerald" : "neutral"}
                          label={src.enabled ? "运行中" : src.disabled_reason || "已停用"}
                        />
                        {src.fail_streak > 0 ? (
                          <Tag tone="rose" label={`连续失败 ${src.fail_streak}`} />
                        ) : null}
                        {(src.zero_healthy_streak ?? 0) >= 1 ? (
                          <Tag tone="amber" label={`连续零健康 ${src.zero_healthy_streak} 轮`} />
                        ) : null}
                        {src.region_override ? (
                          <Tag tone="accent" label={`纠偏 ${src.region_override.toUpperCase()}`} />
                        ) : null}
                        {src.relay ? <Tag tone="amber" label={`中转 ${src.relay}`} /> : null}
                      </div>

                      <div className="flex flex-wrap items-center gap-x-4 gap-y-1 text-[11px] text-[var(--ink-2)]">
                        <span className="font-mono-code">{src.url_masked}</span>
                        <span>
                          实时健康{" "}
                          <strong className="tabular text-[var(--ink)]">
                            {src.live_nodes.healthy}/{src.live_nodes.total}
                          </strong>
                        </span>
                        <span>
                          平均延迟{" "}
                          <strong className="tabular text-[var(--ink)]">
                            {src.live_nodes.avg_latency_ms != null
                              ? `${Math.round(src.live_nodes.avg_latency_ms)} ms`
                              : "—"}
                          </strong>
                        </span>
                        <span>粘性槽位 {src.slot_count}</span>
                      </div>

                      {uinfo || lp?.error || src.notes ? (
                        <div className="flex flex-wrap items-center gap-x-3 gap-y-1 text-[11px] text-[var(--ink-3)]">
                          {uinfo ? (
                            <span>
                              配额：已用 {fmtBytes(uinfo.used_bytes)}
                              {uinfo.total_bytes > 0 ? ` / ${fmtBytes(uinfo.total_bytes)}` : ""}
                              {uinfo.expire_ts ? ` · 到期 ${fmtDate(uinfo.expire_ts)}` : ""}
                            </span>
                          ) : null}
                          {lp?.error ? <span className="text-[var(--bad)]">最近探测：{lp.error}</span> : null}
                          {src.notes ? <span>备注：{src.notes}</span> : null}
                        </div>
                      ) : null}
                    </div>

                    <div className="flex shrink-0 flex-wrap items-center gap-2">
                      <ToggleSwitch
                        size="sm"
                        checked={src.enabled}
                        disabled={!canManage}
                        aria-label={`切换 ${src.env_key}`}
                        onChange={(val) => void onToggleEnabled(src, val)}
                      />
                      <button
                        type="button"
                        disabled={!canManage || probingSlot === src.slot}
                        onClick={() => void onProbeSlot(src)}
                        className="inline-flex items-center gap-1 rounded-xl border border-[var(--line)] bg-[var(--surface)] px-2.5 py-1.5 text-xs font-medium text-[var(--ink)] hover:bg-[var(--surface-2)] disabled:opacity-50"
                      >
                        <UiIcon name={probingSlot === src.slot ? "loader" : "activity"} size={12} />
                        探测
                      </button>
                      <button
                        type="button"
                        disabled={
                          !canManage || !src.enabled || runningJobFlag || refreshingSlot === src.slot
                        }
                        onClick={() => void onTriggerSlotRefresh(src)}
                        className="inline-flex items-center gap-1 rounded-xl border border-[var(--line)] bg-[var(--surface)] px-2.5 py-1.5 text-xs font-medium text-[var(--ink)] hover:bg-[var(--surface-2)] disabled:opacity-50"
                      >
                        <UiIcon
                          name={refreshingSlot === src.slot ? "loader" : "zap"}
                          size={12}
                          className="text-[var(--accent)]"
                        />
                        仅刷新
                      </button>
                      <button
                        type="button"
                        disabled={!canManage}
                        onClick={() => onEditSource(src)}
                        className="inline-flex items-center gap-1 rounded-xl border border-[var(--line)] bg-[var(--surface)] px-2.5 py-1.5 text-xs font-medium text-[var(--ink)] hover:bg-[var(--surface-2)] disabled:opacity-50"
                      >
                        <UiIcon name="sliders" size={12} />
                        编辑
                      </button>
                      <button
                        type="button"
                        disabled={!canManage}
                        onClick={() =>
                          onRequestConfirm({
                            title: `删除订阅源 ${src.env_key}`,
                            description: `确认将 ${src.label} (${src.env_key}) 从环境配置彻底移除并清除其备注元数据吗？槽位序号不会被重用。`,
                            confirmText: "确认删除",
                            tone: "danger",
                            requireText: `SUB${src.slot}`,
                            run: async () => {
                              await onDeleteSource(src);
                            },
                          })
                        }
                        aria-label={`删除 ${src.env_key}`}
                        className="inline-flex items-center justify-center rounded-xl border border-[var(--line)] bg-[var(--surface)] p-1.5 text-[var(--bad)] hover:bg-[var(--bad-wash)] disabled:opacity-50"
                      >
                        <UiIcon name="trash" size={13} />
                      </button>
                    </div>
                  </article>
                );
              })}
            </div>
          )}
        </div>
      </div>
    </div>
  );
};
