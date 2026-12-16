import React, { useMemo } from "react";
import { HealthDonutStats, type HealthDonutStatsProps } from "../awesome-ui/HealthDonutStats";
import { MetricStrip } from "../awesome-ui/MetricStrip";
import MetricLineChart from "../awesome-ui/MetricLineChart";
import { SegmentBreakdownBars, type SegmentBreakdownItem } from "../awesome-ui/SegmentBreakdownBars";
import { RankList } from "../awesome-ui/RankList";
import { AlertBanner } from "../awesome-ui/AlertBanner";
import { EmptyState } from "../awesome-ui/EmptyState";
import { Tag } from "../awesome-ui/Tag";
import type { PoolAdminOverview, PoolObservabilitySummary, PoolTrendsPayload } from "../../types/ippool";
import { labelRegion } from "./shared";

export type TrendRangeKey = "24h" | "72h" | "7d";

export interface OverviewSectionProps {
  summary: PoolObservabilitySummary | null;
  local: PoolAdminOverview["local"];
  donutCards: HealthDonutStatsProps["cards"];
  trends: PoolTrendsPayload | null;
  trendsLoading: boolean;
  trendsError: string;
  trendRange: TrendRangeKey;
  onTrendRangeChange: (next: TrendRangeKey) => void;
}

const SERVICE_TONES: SegmentBreakdownItem["tone"][] = [
  "accent",
  "emerald",
  "amber",
  "sky",
  "indigo",
];

export const OverviewSection: React.FC<OverviewSectionProps> = ({
  summary,
  local,
  donutCards,
  trends,
  trendsLoading,
  trendsError,
  trendRange,
  onTrendRangeChange,
}) => {
  const regionEntries = useMemo(
    () => Object.entries(summary?.regions || {}).sort((a, b) => b[1].total - a[1].total),
    [summary]
  );

  const regionBars = useMemo(
    () =>
      regionEntries.slice(0, 10).map(([reg, stat]) => ({
        label: labelRegion(reg),
        value: stat.total,
        unit: "个",
        tone: (stat.healthy > 0 ? "indigo" : "amber") as "indigo" | "amber",
      })),
    [regionEntries]
  );

  const regionRank = useMemo(
    () =>
      regionEntries
        .filter(([, s]) => s.healthy > 0)
        .sort((a, b) => b[1].healthy - a[1].healthy)
        .slice(0, 10)
        .map(([reg, stat]) => ({
          label: `${labelRegion(reg)} · ${stat.healthy}/${stat.total} 健康`,
          value: stat.avg_latency_ms != null ? `${Math.round(stat.avg_latency_ms)} ms` : "—",
          ratio: stat.healthy,
          icon: "globe" as const,
        })),
    [regionEntries]
  );

  const serviceEntries = useMemo(
    () =>
      Object.entries(summary?.bindings.by_service || {}).sort((a, b) => b[1] - a[1]),
    [summary]
  );

  const serviceBars = useMemo<SegmentBreakdownItem[]>(
    () =>
      serviceEntries.map(([svc, count], idx) => ({
        label: svc,
        value: count,
        unit: " 条",
        tone: SERVICE_TONES[idx % SERVICE_TONES.length],
      })),
    [serviceEntries]
  );

  const trendLabels = Array.isArray(trends?.labels) ? trends.labels : [];
  const healthValues = Array.isArray(trends?.health_rate_pct) ? trends.health_rate_pct : [];
  const latencyValues = Array.isArray(trends?.avg_latency_ms)
    ? trends.avg_latency_ms.map((v) => (typeof v === "number" && Number.isFinite(v) ? Math.round(v) : 0))
    : [];
  const circuitOpenValues = Array.isArray(trends?.circuit_opens) ? trends.circuit_opens : [];
  const circuitTransitionValues = Array.isArray(trends?.circuit_transitions)
    ? trends.circuit_transitions
    : [];

  const latestHealthVal =
    typeof trends?.summary?.current_health_rate_pct === "number"
      ? `${Math.round(trends.summary.current_health_rate_pct)}%`
      : healthValues.length
        ? `${Math.round(healthValues[healthValues.length - 1])}%`
        : typeof trends?.summary?.avg_health_rate_pct === "number"
          ? `${Math.round(trends.summary.avg_health_rate_pct)}%`
          : "—";

  const deltaPct = trends?.summary?.delta_health_rate_pct;
  const healthDelta =
    typeof deltaPct === "number" && Number.isFinite(deltaPct)
      ? `${deltaPct > 0 ? "+" : ""}${deltaPct.toFixed(1)}% (${trends?.summary?.total_probes ?? 0} 次探活)`
      : trends?.summary?.total_probes != null
        ? `${trends.summary.ok_probes ?? 0}/${trends.summary.total_probes} 次通过`
        : undefined;
  const healthDeltaTone: "up" | "down" | "flat" =
    typeof deltaPct === "number"
      ? deltaPct > 0
        ? "up"
        : deltaPct < 0
          ? "down"
          : "flat"
      : healthValues.length
        ? "up"
        : "flat";

  const nonZeroLatencies = (trends?.avg_latency_ms || []).filter(
    (v): v is number => typeof v === "number" && Number.isFinite(v) && v > 0
  );
  const latestLatencyVal =
    typeof trends?.summary?.current_avg_latency_ms === "number" &&
    trends.summary.current_avg_latency_ms > 0
      ? `${Math.round(trends.summary.current_avg_latency_ms)} ms`
      : nonZeroLatencies.length
        ? `${Math.round(nonZeroLatencies[nonZeroLatencies.length - 1])} ms`
        : typeof trends?.summary?.avg_latency_ms === "number"
          ? `${Math.round(trends.summary.avg_latency_ms)} ms`
          : "—";

  const totalOpens =
    typeof trends?.summary?.total_circuit_opens === "number"
      ? trends.summary.total_circuit_opens
      : circuitOpenValues.reduce((acc, v) => acc + (Number(v) || 0), 0);
  const totalTransitions =
    typeof trends?.summary?.total_circuit_transitions === "number"
      ? trends.summary.total_circuit_transitions
      : circuitTransitionValues.reduce((acc, v) => acc + (Number(v) || 0), 0);

  const bucketMinutes = trends?.bucket_minutes ?? trends?.summary?.bucket_minutes;

  const handleRangeChange = (next: string) => {
    if (next === "24h" || next === "72h" || next === "7d") {
      onTrendRangeChange(next);
    }
  };

  return (
    <div className="space-y-5">
      {donutCards.length > 0 ? <HealthDonutStats cards={donutCards} /> : null}

      <MetricStrip
        metrics={[
          { label: "共享候选节点", value: summary?.share_export.eligible || 0, icon: "check-circle" },
          { label: "强制放行 (allow)", value: summary?.share_export.share_allow_nodes.length || 0, icon: "thumbs-up" },
          { label: "强制屏蔽 (deny)", value: summary?.share_export.share_deny_nodes.length || 0, icon: "thumbs-down" },
          { label: "本地同步节点", value: Number(local?.pool_feed?.count || 0), icon: "refresh" },
          {
            label: "Outbox 待上报",
            value: Number(
              local?.usage_outbox?.pending ?? local?.usage_outbox?.pending_events ?? 0
            ),
            icon: "upload",
          },
        ]}
      />

      {/* Wave 5 Historical Telemetry Trends */}
      <section data-trends-panel className="space-y-3">
        {trendsError ? (
          <AlertBanner tone="warning" title="历史趋势数据拉取受限" description={trendsError} />
        ) : null}
        <div className="grid grid-cols-1 gap-4 lg:grid-cols-3">
          <div data-trend-chart="health">
            <MetricLineChart
              key={`health-${trendRange}`}
              headline="探活健康率趋势"
              value={latestHealthVal}
              delta={healthDelta}
              deltaTone={healthDeltaTone}
              ranges={["24h", "72h", "7d"]}
              defaultRange={trendRange}
              labels={trendLabels}
              unit="%"
              series={[{ name: "健康率", color: "var(--ok)", values: healthValues }]}
              emptyText={trendsLoading ? "正在加载健康趋势…" : "暂无探活趋势样本"}
              onRangeChange={handleRangeChange}
            />
          </div>
          <div data-trend-chart="latency">
            <MetricLineChart
              key={`latency-${trendRange}`}
              headline="平均探测延迟趋势"
              value={latestLatencyVal}
              delta={bucketMinutes ? `${bucketMinutes}m 粒度` : undefined}
              deltaTone="flat"
              ranges={["24h", "72h", "7d"]}
              defaultRange={trendRange}
              labels={trendLabels}
              unit=" ms"
              series={[{ name: "平均延迟", color: "var(--accent)", values: latencyValues }]}
              emptyText={trendsLoading ? "正在加载延迟趋势…" : "暂无延迟趋势样本"}
              onRangeChange={handleRangeChange}
            />
          </div>
          <div data-trend-chart="circuit">
            <MetricLineChart
              key={`circuit-${trendRange}`}
              headline="熔断开启与状态跳变"
              value={`${totalOpens} 次`}
              delta={`累计跳变 ${totalTransitions}`}
              deltaTone={totalOpens > 0 ? "down" : "flat"}
              ranges={["24h", "72h", "7d"]}
              defaultRange={trendRange}
              labels={trendLabels}
              unit=" 次"
              series={[
                { name: "熔断开启", color: "var(--bad)", values: circuitOpenValues },
                { name: "状态跳变", color: "var(--warn)", values: circuitTransitionValues },
              ]}
              emptyText={trendsLoading ? "正在加载熔断趋势…" : "暂无熔断趋势样本"}
              onRangeChange={handleRangeChange}
            />
          </div>
        </div>
      </section>

      {/* Wave 5 Bindings by Service & Region Capacity */}
      <div className="grid grid-cols-1 gap-4 lg:grid-cols-2">
        <div data-bindings-by-service>
          {serviceBars.length > 0 ? (
            <SegmentBreakdownBars
              headline={summary?.bindings.total || 0}
              headlineUnit="条绑定"
              caption="按业务线 (bindings.by_service) 统计活跃租约绑定分布"
              unit=" 条"
              items={serviceBars}
            />
          ) : (
            <RankList
              title="按业务线绑定分布 (bindings.by_service)"
              valueHeader="绑定数"
              items={[]}
              emptyText="暂无按业务线绑定明细"
            />
          )}
        </div>
        <RankList
          title="地区健康可用与平均延迟"
          valueHeader="AVG RTT"
          items={regionRank}
          showRatio
          emptyText="暂无健康地区数据"
        />
      </div>

      {/* Region Breakdown Bars & Regions Table */}
      <div className="grid grid-cols-1 gap-4 lg:grid-cols-2">
        <SegmentBreakdownBars
          headline={regionEntries.length}
          headlineUnit="个地区"
          caption="按地理地区统计 IP-Pool 容量分布 (Top 10)"
          items={regionBars}
        />

        <section
          data-regions-table
          className="overflow-hidden rounded-2xl border border-[var(--line)] bg-[var(--surface)] mc-glass shadow-[var(--shadow)]"
        >
          <header className="flex items-center justify-between border-b border-[var(--line)] px-4 py-3">
            <h3 className="text-xs font-semibold text-[var(--ink)]">地区容量与健康明细</h3>
            <span className="text-[11px] text-[var(--ink-3)]">共 {regionEntries.length} 个地区</span>
          </header>
          {regionEntries.length === 0 ? (
            <EmptyState
              icon="globe"
              title="暂无地区统计"
              description="等待控制面同步节点池地区分布数据。"
              className="py-8"
            />
          ) : (
            <div className="max-h-72 overflow-y-auto">
              <table className="w-full border-collapse text-left text-xs">
                <thead>
                  <tr className="border-b border-[var(--line)] bg-[var(--surface-2)]/60 text-[11px] font-semibold text-[var(--ink-2)]">
                    <th className="px-4 py-2">地区</th>
                    <th className="px-3 py-2 text-right">健康 / 总数</th>
                    <th className="px-3 py-2 text-right">健康率</th>
                    <th className="px-4 py-2 text-right">平均延迟</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-[var(--line)]/60">
                  {regionEntries.map(([reg, stat]) => {
                    const pct = stat.total > 0 ? Math.round((stat.healthy / stat.total) * 100) : 0;
                    return (
                      <tr key={reg} className="hover:bg-[var(--surface-2)]/35">
                        <td className="px-4 py-2 font-medium text-[var(--ink)]">{labelRegion(reg)}</td>
                        <td className="tabular px-3 py-2 text-right text-[var(--ink-2)]">
                          <strong className="text-[var(--ink)]">{stat.healthy}</strong> / {stat.total}
                        </td>
                        <td className="px-3 py-2 text-right">
                          <Tag
                            size="sm"
                            tone={pct >= 70 ? "emerald" : pct >= 35 ? "amber" : "rose"}
                            label={`${pct}%`}
                          />
                        </td>
                        <td className="font-mono-code tabular px-4 py-2 text-right text-[var(--ink-2)]">
                          {stat.avg_latency_ms != null ? `${Math.round(stat.avg_latency_ms)} ms` : "—"}
                        </td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            </div>
          )}
        </section>
      </div>
    </div>
  );
};
