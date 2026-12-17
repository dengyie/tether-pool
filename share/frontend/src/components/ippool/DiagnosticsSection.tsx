import React from "react";
import { AlertBanner } from "../awesome-ui/AlertBanner";
import { Tag } from "../awesome-ui/Tag";
import { UiIcon } from "../awesome-ui/UiIcon";
import { fmtBytes, fmtIsoLocal } from "../../lib/format";
import type {
  PoolAdminOverview,
  PoolHealthEventRecord,
  PoolObservabilitySummary,
  QuarantineRecord,
  QuarantinesPayload,
} from "../../types/ippool";
import { labelRegion, statusTone, type PendingConfirm } from "./shared";

export interface DiagnosticsSectionProps {
  overview: PoolAdminOverview;
  summary: PoolObservabilitySummary | null;
  canManage: boolean;
  quarantines: QuarantinesPayload | null;
  quarantinesLoading: boolean;
  quarantinesError: string;
  revivingNode: string | null;
  eventSourceFilter: "" | "pool" | "share" | "entry";
  filteredHealthEvents: PoolHealthEventRecord[];
  onReloadQuarantines: () => Promise<void>;
  onReleaseQuarantine: (rec: QuarantineRecord) => Promise<void>;
  onReviveNode: (nodeName: string) => Promise<void>;
  onEventSourceFilterChange: (src: "" | "pool" | "share" | "entry") => void;
  onRequestConfirm: (confirm: PendingConfirm) => void;
}

export const DiagnosticsSection: React.FC<DiagnosticsSectionProps> = ({
  overview,
  summary,
  canManage,
  quarantines,
  quarantinesLoading,
  quarantinesError,
  revivingNode,
  eventSourceFilter,
  filteredHealthEvents,
  onReloadQuarantines,
  onReleaseQuarantine,
  onReviveNode,
  onEventSourceFilterChange,
  onRequestConfirm,
}) => {
  const outbox = overview.local?.usage_outbox;
  const outboxEnabled = Boolean(outbox?.enabled);
  const outboxPending = Number(outbox?.pending ?? outbox?.pending_events ?? 0);
  const outboxQuarantined = Number(outbox?.quarantined ?? outbox?.failed_events ?? 0);
  const uptimeS = overview.local?.uptime_s;
  const uptimeHours = uptimeS !== undefined ? uptimeS / 3600 : null;
  const cutoverPct = uptimeHours !== null ? Math.min(100, (uptimeHours / 48) * 100) : 0;
  const reconcile = summary?.backbone.reconcile;
  const minDriftBytes =
    typeof reconcile?.min_drift_bytes === "number" && Number.isFinite(reconcile.min_drift_bytes)
      ? Math.max(0, Math.floor(reconcile.min_drift_bytes))
      : null;
  const minDriftLabel =
    minDriftBytes !== null
      ? minDriftBytes >= 1024
        ? `${minDriftBytes % 1024 === 0 ? minDriftBytes / 1024 : (minDriftBytes / 1024).toFixed(1)} KiB`
        : `${minDriftBytes} B`
      : null;
  const belowNoiseFloor = Boolean(
    reconcile && minDriftBytes !== null && Math.abs(reconcile.drift_bytes) < minDriftBytes
  );
  const reconcileAlert = Boolean(reconcile?.alert) && !belowNoiseFloor;
  const cutoverReady =
    outboxEnabled &&
    outboxPending === 0 &&
    outboxQuarantined === 0 &&
    !reconcileAlert &&
    (uptimeS ?? 0) >= 48 * 3600;

  const backboneEntries = summary?.backbone.entries || [];
  const topLatencyPairs = summary?.backbone.top_latency || [];
  const tombstones = summary?.tombstones;
  const recentTombstones = tombstones?.recent || [];
  const totalTombstones = tombstones?.total ?? recentTombstones.length;

  return (
    <div className="space-y-4">
      {/* Phase 2 Outbox Cutover Readiness Board */}
      <section
        data-outbox-cutover-board
        className="space-y-3 rounded-2xl border border-[var(--line)] bg-[var(--surface)] mc-glass p-4 shadow-[var(--shadow)]"
      >
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div>
            <h3 className="text-sm font-semibold text-[var(--ink)]">Phase 2 Outbox 切桥就绪看板</h3>
            <p className="mt-0.5 text-[11px] text-[var(--ink-2)]">
              要求：Outbox 已开启、pending=0、quarantined=0、无对账异常且连续运行 ≥ 48.0h
            </p>
          </div>
          <Tag
            tone={cutoverReady ? "emerald" : "amber"}
            label={cutoverReady ? "满足切桥门禁" : "观察窗口中"}
          />
        </div>

        <div className="grid grid-cols-2 gap-3 text-xs sm:grid-cols-4">
          <div className="rounded-xl border border-[var(--line)] bg-[var(--paper)]/60 p-3">
            <span className="block text-[11px] text-[var(--ink-3)]">Outbox 双写开关</span>
            <span className="mt-1 inline-block font-semibold text-[var(--ink)]">
              {outboxEnabled ? "已开启 (enabled)" : "未开启"}
            </span>
          </div>
          <div className="rounded-xl border border-[var(--line)] bg-[var(--paper)]/60 p-3">
            <span className="block text-[11px] text-[var(--ink-3)]">待投递 / 隔离批次</span>
            <span className="tabular mt-1 inline-block font-semibold text-[var(--ink)]">
              pending={outboxPending} · quarantined={outboxQuarantined}
            </span>
          </div>
          <div className="rounded-xl border border-[var(--line)] bg-[var(--paper)]/60 p-3">
            <span className="block text-[11px] text-[var(--ink-3)]">48h 连续运行窗口</span>
            <span className="tabular mt-1 inline-block font-semibold text-[var(--ink)]">
              {uptimeHours !== null ? `${uptimeHours.toFixed(1)}h / 48.0h` : "— / 48.0h"}
            </span>
            <div className="mt-1.5 h-1.5 overflow-hidden rounded-full bg-[var(--sunken)]">
              <div
                className={`h-full rounded-full ${
                  cutoverPct >= 100 ? "bg-[var(--ok)]" : "bg-[var(--accent)]"
                }`}
                style={{ width: `${cutoverPct.toFixed(1)}%` }}
              />
            </div>
          </div>
          <div className="rounded-xl border border-[var(--line)] bg-[var(--paper)]/60 p-3">
            <span className="block text-[11px] text-[var(--ink-3)]">Backbone 日度对账</span>
            <span className="mt-1 inline-block font-semibold text-[var(--ink)]">
              {reconcile
                ? `${reconcileAlert ? "告警" : "正常"} · ${(reconcile.drift_ratio * 100).toFixed(2)}%`
                : "暂无对账样本"}
            </span>
            {minDriftLabel ? (
              <span className="mt-0.5 block text-[10px] text-[var(--ink-3)]">
                噪底门槛 &gt;= {minDriftLabel}
              </span>
            ) : null}
          </div>
        </div>
      </section>

      <div className="grid grid-cols-1 gap-3 md:grid-cols-3">
        <div className="rounded-2xl border border-[var(--line)] bg-[var(--surface)] mc-glass p-4">
          <p className="text-xs font-semibold text-[var(--ink)]">Backbone 入口与对账</p>
          <div className="mt-2 space-y-1 text-xs text-[var(--ink-2)]">
            <div>
              已发布入口：{summary?.backbone.entries_published || 0} /{" "}
              {summary?.backbone.entries_total || 0}
            </div>
            <div>延迟矩阵对：{summary?.backbone.latency_pairs || 0}</div>
            {reconcile ? (
              <>
                <div>对账周期：{reconcile.date_utc || "—"}</div>
                <div>
                  Ingress / Exit：{fmtBytes(reconcile.ingress_total_bytes)} /{" "}
                  {fmtBytes(reconcile.exit_total_bytes)} (漂移 {reconcile.drift_bytes} B)
                </div>
                {minDriftLabel ? (
                  <div>
                    噪底门槛：&gt;= {minDriftLabel} ({minDriftBytes} B)
                  </div>
                ) : null}
              </>
            ) : (
              <div>暂未产生日度对账样本</div>
            )}
          </div>
        </div>

        <div className="rounded-2xl border border-[var(--line)] bg-[var(--surface)] mc-glass p-4">
          <p className="text-xs font-semibold text-[var(--ink)]">本地 Clash pool_feed 状态</p>
          <div className="mt-2 space-y-1 text-xs text-[var(--ink-2)]">
            <div>缓存状态：{String(overview.local?.pool_feed?.status || "unknown")}</div>
            <div>已载入节点：{Number(overview.local?.pool_feed?.count || 0)}</div>
            <div>契约版本：{String(overview.local?.pool_feed?.contract || "—")}</div>
          </div>
        </div>

        <div className="rounded-2xl border border-[var(--line)] bg-[var(--surface)] mc-glass p-4">
          <p className="text-xs font-semibold text-[var(--ink)]">Usage Outbox 双写明细</p>
          <div className="mt-2 space-y-1 text-xs text-[var(--ink-2)]">
            <div>待发送批次：{outboxPending}</div>
            <div>隔离坏批次：{outboxQuarantined}</div>
            <div>累计已冲刷：{Number(outbox?.sent_events || 0)}</div>
          </div>
        </div>
      </div>

      {/* Wave 5 Backbone Entries & Top Latency Matrix */}
      <section data-backbone-topology className="grid grid-cols-1 gap-4 lg:grid-cols-2">
        <div className="overflow-hidden rounded-2xl border border-[var(--line)] bg-[var(--surface)] mc-glass shadow-[var(--shadow)]">
          <header className="flex items-center justify-between border-b border-[var(--line)] px-4 py-3">
            <h3 className="text-xs font-semibold text-[var(--ink)]">Backbone 入口状态明细</h3>
            <Tag tone="neutral" label={`${backboneEntries.length} 个入口`} />
          </header>
          <div className="overflow-x-auto">
            <table className="w-full border-collapse text-left text-xs">
              <thead>
                <tr className="border-b border-[var(--line)] bg-[var(--surface-2)]/60 text-[11px] font-semibold text-[var(--ink-2)]">
                  <th className="px-4 py-2">入口标识</th>
                  <th className="px-3 py-2">地区 / 协议</th>
                  <th className="px-3 py-2">健康 / 发布</th>
                  <th className="px-4 py-2 text-right">最近心跳</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-[var(--line)]/60">
                {backboneEntries.length === 0 ? (
                  <tr>
                    <td colSpan={4} className="px-4 py-6 text-center text-xs text-[var(--ink-3)]">
                      暂无 Backbone 入口拓扑明细
                    </td>
                  </tr>
                ) : (
                  backboneEntries.map((entry) => (
                    <tr key={entry.entry_id}>
                      <td className="font-mono-code px-4 py-2 font-medium text-[var(--ink)]">
                        {entry.entry_id}
                      </td>
                      <td className="px-3 py-2">
                        <div className="flex flex-wrap items-center gap-1">
                          <Tag tone="neutral" size="sm" label={labelRegion(entry.region || "global")} />
                          {entry.protocol ? (
                            <Tag tone="accent" size="sm" label={entry.protocol} />
                          ) : null}
                        </div>
                      </td>
                      <td className="px-3 py-2">
                        <div className="flex flex-wrap items-center gap-1.5">
                          <Tag
                            tone={statusTone(entry.health || (entry.enabled === false ? "disabled" : "healthy"))}
                            size="sm"
                            label={entry.health || (entry.enabled === false ? "disabled" : "active")}
                          />
                          {entry.published !== undefined ? (
                            <Tag
                              tone={entry.published ? "emerald" : "neutral"}
                              size="sm"
                              label={entry.published ? "已发布" : "未发布"}
                            />
                          ) : null}
                          {entry.enabled === false ? <Tag tone="neutral" size="sm" label="停用" /> : null}
                        </div>
                      </td>
                      <td className="font-mono-code tabular px-4 py-2 text-right text-[var(--ink-2)]">
                        {entry.health_checked_at
                          ? fmtIsoLocal(entry.health_checked_at) || entry.health_checked_at
                          : entry.latency_ms != null
                            ? `${Math.round(entry.latency_ms)} ms`
                            : "—"}
                      </td>
                    </tr>
                  ))
                )}
              </tbody>
            </table>
          </div>
        </div>

        <div className="overflow-hidden rounded-2xl border border-[var(--line)] bg-[var(--surface)] mc-glass shadow-[var(--shadow)]">
          <header className="flex items-center justify-between border-b border-[var(--line)] px-4 py-3">
            <h3 className="text-xs font-semibold text-[var(--ink)]">Backbone Top 延迟矩阵 (top_latency)</h3>
            <Tag tone="neutral" label={`${topLatencyPairs.length} 链路`} />
          </header>
          <div className="overflow-x-auto">
            <table className="w-full border-collapse text-left text-xs">
              <thead>
                <tr className="border-b border-[var(--line)] bg-[var(--surface-2)]/60 text-[11px] font-semibold text-[var(--ink-2)]">
                  <th className="px-4 py-2">入口</th>
                  <th className="px-3 py-2">目标 / 出口</th>
                  <th className="px-3 py-2">丢包率</th>
                  <th className="px-4 py-2 text-right">RTT 延迟</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-[var(--line)]/60">
                {topLatencyPairs.length === 0 ? (
                  <tr>
                    <td colSpan={4} className="px-4 py-6 text-center text-xs text-[var(--ink-3)]">
                      暂无延迟矩阵探测样本
                    </td>
                  </tr>
                ) : (
                  topLatencyPairs.map((pair, idx) => {
                    const rtt = pair.rtt_ms ?? pair.latency_ms;
                    return (
                      <tr key={`${pair.entry_id}-${pair.exit_node || pair.target || idx}`}>
                        <td className="font-mono-code px-4 py-2 font-medium text-[var(--ink)]">
                          {pair.entry_id}
                        </td>
                        <td className="font-mono-code px-3 py-2 text-[var(--ink-2)]">
                          {pair.exit_node || pair.target || "—"}
                        </td>
                        <td className="tabular px-3 py-2 text-[var(--ink-2)]">
                          {typeof pair.loss_rate === "number"
                            ? `${(pair.loss_rate * 100).toFixed(1)}%`
                            : pair.region
                              ? labelRegion(pair.region)
                              : "—"}
                        </td>
                        <td className="font-mono-code tabular px-4 py-2 text-right font-semibold text-[var(--ink)]">
                          {rtt != null ? `${Math.round(rtt)} ms` : "—"}
                        </td>
                      </tr>
                    );
                  })
                )}
              </tbody>
            </table>
          </div>
        </div>
      </section>

      {/* Active Quarantines Panel */}
      <section
        data-quarantines-panel
        className="overflow-hidden rounded-2xl border border-[var(--line)] bg-[var(--surface)] mc-glass shadow-[var(--shadow)]"
      >
        <header className="flex flex-wrap items-center justify-between gap-2 border-b border-[var(--line)] px-4 py-3">
          <div className="flex items-center gap-2">
            <h3 className="text-xs font-semibold text-[var(--ink)]">
              服务级封禁隔离 (Active Quarantines)
            </h3>
            <Tag
              tone={(quarantines?.total_active || 0) > 0 ? "amber" : "emerald"}
              label={`活跃 ${quarantines?.total_active ?? summary?.quarantines.active_nodes ?? 0}`}
            />
            {quarantines ? (
              <span className="text-[11px] text-[var(--ink-3)]">
                历史已解除/过期 {quarantines.history.length} 条
              </span>
            ) : null}
          </div>
          <button
            type="button"
            disabled={quarantinesLoading}
            onClick={() => void onReloadQuarantines()}
            className="inline-flex items-center gap-1 rounded-xl border border-[var(--line)] bg-[var(--paper)] px-2.5 py-1 text-[11px] font-semibold text-[var(--ink)] hover:bg-[var(--surface-2)] disabled:opacity-50"
          >
            <UiIcon name={quarantinesLoading ? "loader" : "refresh"} size={11} />
            刷新隔离列表
          </button>
        </header>

        {quarantinesError ? (
          <div className="p-3">
            <AlertBanner tone="warning" title="获取隔离记录失败" description={quarantinesError} />
          </div>
        ) : null}

        <div className="overflow-x-auto">
          <table className="w-full min-w-[640px] border-collapse text-left text-xs">
            <thead>
              <tr className="border-b border-[var(--line)] bg-[var(--surface-2)]/60 text-[11px] font-semibold text-[var(--ink-2)]">
                <th className="px-4 py-2">业务线 (service)</th>
                <th className="px-3 py-2">隔离节点</th>
                <th className="px-3 py-2">出口 IP / ISP</th>
                <th className="px-3 py-2">封禁原因</th>
                <th className="px-3 py-2">隔离截止</th>
                <th className="px-4 py-2 text-right">操作</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-[var(--line)]/60">
              {quarantinesLoading && !quarantines ? (
                <tr>
                  <td colSpan={6} className="px-4 py-6 text-center text-xs text-[var(--ink-3)]">
                    正在加载隔离记录…
                  </td>
                </tr>
              ) : (quarantines?.active || []).length === 0 ? (
                <tr>
                  <td colSpan={6} className="px-4 py-6 text-center text-xs text-[var(--ink-3)]">
                    当前无活跃服务级封禁隔离节点
                  </td>
                </tr>
              ) : (
                (quarantines?.active || []).map((rec) => (
                  <tr key={rec.ban_id || `${rec.service}-${rec.node_name}`}>
                    <td className="px-4 py-2">
                      <Tag tone="accent" label={rec.service} />
                    </td>
                    <td className="font-mono-code px-3 py-2 font-medium text-[var(--ink)]">
                      {rec.node_name}
                    </td>
                    <td className="font-mono-code px-3 py-2 text-[11px] text-[var(--ink-2)]">
                      {rec.exit_ip || "—"} {rec.isp ? `(${rec.isp})` : ""}
                    </td>
                    <td className="px-3 py-2 text-[var(--ink-2)]">{rec.reason}</td>
                    <td className="font-mono-code px-3 py-2 text-[11px] text-[var(--ink-3)]">
                      {rec.quarantined_until || "—"}
                    </td>
                    <td className="px-4 py-2 text-right">
                      <button
                        type="button"
                        disabled={!canManage}
                        onClick={() =>
                          onRequestConfirm({
                            title: `解除隔离 · ${rec.node_name}`,
                            description: `确定提前解除业务线「${rec.service}」对节点「${rec.node_name}」的封禁隔离吗？`,
                            confirmText: "确认解除",
                            tone: "warning",
                            run: async () => {
                              await onReleaseQuarantine(rec);
                            },
                          })
                        }
                        className="rounded-lg border border-[var(--line-2)] bg-[var(--surface)] px-2.5 py-1 text-[11px] font-semibold text-[var(--warn)] hover:bg-[var(--warn-wash)] disabled:opacity-50"
                      >
                        解除隔离
                      </button>
                    </td>
                  </tr>
                ))
              )}
            </tbody>
          </table>
        </div>
      </section>

      {/* Wave 5 Node Tombstones Panel */}
      <section
        data-tombstones-panel
        className="overflow-hidden rounded-2xl border border-[var(--line)] bg-[var(--surface)] mc-glass shadow-[var(--shadow)]"
      >
        <header className="flex flex-wrap items-center justify-between gap-2 border-b border-[var(--line)] px-4 py-3">
          <div className="flex items-center gap-2">
            <h3 className="text-xs font-semibold text-[var(--ink)]">
              节点驱逐墓碑 (Node Tombstones)
            </h3>
            <Tag
              tone={totalTombstones > 0 ? "amber" : "neutral"}
              label={`共 ${totalTombstones} 条`}
            />
          </div>
          <span className="text-[11px] text-[var(--ink-3)]">
            保护被 Janitor 7d 驱逐的节点不被配置重载无声复活；人工确认后可尝试复活
          </span>
        </header>
        <div className="overflow-x-auto">
          <table className="w-full min-w-[560px] border-collapse text-left text-xs">
            <thead>
              <tr className="border-b border-[var(--line)] bg-[var(--surface-2)]/60 text-[11px] font-semibold text-[var(--ink-2)]">
                <th className="px-4 py-2">节点名称</th>
                <th className="px-3 py-2">驱逐原因</th>
                <th className="px-3 py-2">记录时间</th>
                <th className="px-4 py-2 text-right">操作</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-[var(--line)]/60">
              {recentTombstones.length === 0 ? (
                <tr>
                  <td colSpan={4} className="px-4 py-6 text-center text-xs text-[var(--ink-3)]">
                    当前无节点墓碑记录
                  </td>
                </tr>
              ) : (
                recentTombstones.map((rec) => {
                  const tName = rec.name || rec.node_name || "";
                  const tAt = rec.evicted_at || rec.created_at || "";
                  return (
                    <tr key={tName}>
                      <td className="font-mono-code px-4 py-2 font-medium text-[var(--ink)]">
                        {tName}
                      </td>
                      <td className="px-3 py-2 text-[var(--ink-2)]">{rec.reason || "janitor_evicted"}</td>
                      <td className="font-mono-code px-3 py-2 text-[11px] text-[var(--ink-3)]">
                        {tAt ? fmtIsoLocal(tAt) || tAt : "—"}
                      </td>
                      <td className="px-4 py-2 text-right">
                        <button
                          type="button"
                          disabled={!canManage || revivingNode === tName}
                          onClick={() =>
                            onRequestConfirm({
                              title: `复活墓碑节点 · ${tName}`,
                              description: `确认清除节点「${tName}」的墓碑护栏，并从配置恢复为 unprobed 进入下一轮探活吗？若节点已从配置文件删除，墓碑将被保留。`,
                              confirmText: "确认复活",
                              tone: "warning",
                              run: async () => {
                                await onReviveNode(tName);
                              },
                            })
                          }
                          className="inline-flex items-center gap-1 rounded-lg border border-[var(--line-2)] bg-[var(--surface)] px-2.5 py-1 text-[11px] font-semibold text-[var(--accent-ink)] hover:bg-[var(--accent-wash)] disabled:opacity-50"
                        >
                          <UiIcon
                            name={revivingNode === tName ? "loader" : "refresh"}
                            size={11}
                          />
                          {revivingNode === tName ? "复活中…" : "尝试复活"}
                        </button>
                      </td>
                    </tr>
                  );
                })
              )}
            </tbody>
          </table>
        </div>
      </section>

      {/* Health Events Timeline */}
      <div className="overflow-hidden rounded-2xl border border-[var(--line)] bg-[var(--surface)] mc-glass shadow-[var(--shadow)]">
        <header className="flex flex-wrap items-center justify-between gap-2 border-b border-[var(--line)] px-4 py-3">
          <div className="flex flex-wrap items-center gap-2">
            <h3 className="text-xs font-semibold text-[var(--ink)]">最近健康事件流 (health-events.v1)</h3>
            <div className="flex items-center gap-1" role="group" aria-label="按来源筛选健康事件">
              {(
                [
                  { id: "", label: "全部" },
                  { id: "pool", label: "pool" },
                  { id: "share", label: "share" },
                  { id: "entry", label: "entry" },
                ] as const
              ).map((pill) => {
                const active = eventSourceFilter === pill.id;
                return (
                  <button
                    key={pill.id || "all"}
                    type="button"
                    aria-pressed={active}
                    onClick={() => onEventSourceFilterChange(pill.id)}
                    className={`rounded-full px-2.5 py-0.5 text-[11px] font-semibold transition-colors ${
                      active
                        ? "bg-[var(--accent)] text-[var(--accent-fg)]"
                        : "border border-[var(--line)] bg-[var(--paper)] text-[var(--ink-2)] hover:text-[var(--ink)]"
                    }`}
                  >
                    {pill.label}
                  </button>
                );
              })}
            </div>
          </div>
          <span className="text-[11px] text-[var(--ink-3)]">
            缓冲 {summary?.health_events.buffered || 0} / {summary?.health_events.capacity || 500}
          </span>
        </header>
        <div className="overflow-x-auto">
          <table className="w-full min-w-[600px] border-collapse text-left text-xs">
            <thead>
              <tr className="border-b border-[var(--line)] bg-[var(--surface-2)]/60 text-[11px] font-semibold text-[var(--ink-2)]">
                <th className="px-4 py-2">时间</th>
                <th className="px-3 py-2">来源</th>
                <th className="px-3 py-2">节点</th>
                <th className="px-3 py-2">状态 → Share 映射</th>
                <th className="px-3 py-2">延迟</th>
                <th className="px-4 py-2">原因</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-[var(--line)]/60">
              {filteredHealthEvents.length === 0 ? (
                <tr>
                  <td colSpan={6} className="px-4 py-6 text-center text-xs text-[var(--ink-3)]">
                    暂无健康事件记录
                  </td>
                </tr>
              ) : (
                filteredHealthEvents.map((ev, idx) => (
                  <tr key={`${ev.name}-${ev.at}-${idx}`}>
                    <td className="font-mono-code px-4 py-2 text-[11px] text-[var(--ink-3)]">{ev.at}</td>
                    <td className="px-3 py-2">
                      <Tag tone="neutral" label={ev.source} />
                    </td>
                    <td className="font-mono-code px-3 py-2 font-medium text-[var(--ink)]">{ev.name}</td>
                    <td className="px-3 py-2">
                      <Tag tone={statusTone(ev.share_status)} label={`${ev.status} → ${ev.share_status}`} />
                    </td>
                    <td className="tabular px-3 py-2 text-[var(--ink-2)]">
                      {ev.latency_ms != null ? `${Math.round(ev.latency_ms)} ms` : "—"}
                    </td>
                    <td className="px-4 py-2 text-[var(--ink-2)]">{ev.reason || "—"}</td>
                  </tr>
                ))
              )}
            </tbody>
          </table>
        </div>
      </div>
    </div>
  );
};
