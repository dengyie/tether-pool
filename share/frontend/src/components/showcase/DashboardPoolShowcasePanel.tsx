// Source: awesome-ui v3.19.0 llms.txt #11 StatusIndicator, #70 Tag, #77 MetricStrip,
// #87 SegmentBreakdownBars, #88 TargetGauge, #218 SpotlightGlareCard
import React, { useMemo } from "react";
import { SegmentBreakdownBars, type SegmentBreakdownItem } from "../awesome-ui/SegmentBreakdownBars";
import { MetricStrip, type MetricStripItem } from "../awesome-ui/MetricStrip";
import { SpotlightGlareCard } from "../awesome-ui/SpotlightGlareCard";
import { StatusIndicator } from "../awesome-ui/StatusIndicator";
import { Tag } from "../awesome-ui/Tag";
import { TargetGauge } from "../awesome-ui/TargetGauge";
import { UiIcon } from "../awesome-ui/UiIcon";
import { fmtLatencyMs, resolveShowcaseLatency } from "../../lib/format";
import type { UserRole } from "../../types/bootstrap";
import type { PublicPoolShowcase } from "../../types/ippool";

export interface DashboardPoolShowcasePanelProps {
  showcase?: PublicPoolShowcase | null;
  role: UserRole;
  className?: string;
}

const REGION_TONES: NonNullable<SegmentBreakdownItem["tone"]>[] = [
  "accent",
  "emerald",
  "amber",
  "sky",
  "indigo",
];

const CORE_STRENGTHS = [
  { icon: "activity" as const, text: "千级全局双栈出口底池与 24/7 自动探活自愈" },
  { icon: "sliders" as const, text: "全量达标 Clash 精选出口 + 全球地区 url-test 自动测速分组" },
  { icon: "code" as const, text: "五格式统一订阅 ?fmt= (Clash / Sing-Box / Surge / QX / URI)" },
  { icon: "shield" as const, text: "零凭据隔离与 3x-ui 逐字节流量校准" },
] as const;

export const DashboardPoolShowcasePanel: React.FC<DashboardPoolShowcasePanelProps> = ({
  showcase,
  role,
  className = "",
}) => {
  const reachable = Boolean(showcase?.pool_reachable);
  const latencyMeta = useMemo(() => resolveShowcaseLatency(showcase), [showcase]);
  const showcaseHref = role === "admin" ? "/admin?tab=showcase" : "/ippool";

  const stripMetrics = useMemo<MetricStripItem[]>(() => {
    if (!showcase || !reachable) return [];
    return [
      {
        label: "健康可用节点",
        value: `${showcase.pool_health.healthy_nodes} / ${showcase.pool_health.total_nodes}`,
        deltaLabel: `健康率 ${Math.round(showcase.pool_health.health_rate_pct)}%`,
        icon: "activity",
      },
      {
        label: "Clash 精选出口",
        value:
          showcase.share_export.limit > 0
            ? `${showcase.share_export.count} / ${showcase.share_export.limit}`
            : `${showcase.share_export.count} 条`,
        deltaLabel:
          showcase.share_export.limit > 0
            ? `合格 ${showcase.share_export.qualified}`
            : `合格 ${showcase.share_export.qualified} · 全量达标`,
        icon: "layers",
      },
      {
        label: "覆盖地区",
        value: `${showcase.region_count} 地区`,
        deltaLabel: `精选 ${showcase.share_export.region_count} 区`,
        icon: "globe",
      },
      latencyMeta.hasCurated
        ? {
            label: "精选 P50 中位延迟",
            value: fmtLatencyMs(latencyMeta.p50),
            deltaLabel: `P90 ${fmtLatencyMs(latencyMeta.p90)} · 均值 ${fmtLatencyMs(latencyMeta.avg)}`,
            icon: "zap",
          }
        : {
            label: "平均延迟",
            value: fmtLatencyMs(latencyMeta.avg),
            deltaLabel: "实时探测均值",
            icon: "zap",
          },
    ];
  }, [showcase, reachable, latencyMeta]);

  const topShareRegions = useMemo<SegmentBreakdownItem[]>(() => {
    if (!showcase || !reachable) return [];
    return [...(showcase.share_export.regions || [])]
      .sort((a, b) => b.count - a.count)
      .slice(0, 5)
      .map((r, idx) => ({
        label: r.label || r.code.toUpperCase(),
        value: r.count,
        unit: " 条",
        tone: REGION_TONES[idx % REGION_TONES.length],
      }));
  }, [showcase, reachable]);

  return (
    <section
      data-dashboard-pool-showcase
      aria-label="全局 IP-Pool 引擎实时态势"
      className={`mc-glass-card space-y-4 rounded-2xl border border-[var(--line)] bg-[var(--surface)] p-5 shadow-[var(--shadow)] sm:p-6 ${className}`}
    >
      {/* Panel Header */}
      <div className="flex flex-wrap items-center justify-between gap-3 border-b border-[var(--line)] pb-3.5">
        <div className="flex flex-wrap items-center gap-2.5">
          <StatusIndicator
            status={reachable ? "online" : "offline"}
            label={reachable ? "引擎在线" : "观测待机"}
            pingMs={
              reachable && latencyMeta.headline != null
                ? Math.round(latencyMeta.headline)
                : undefined
            }
          />
          <Tag label="全局 IP-Pool 引擎" tone="accent" icon="layers" />
          <span className="text-xs text-[var(--ink-3)]">
            聚合展示全站共享底池可用性与地区优选分布
          </span>
        </div>

        <div className="flex flex-wrap items-center gap-2">
          <a
            href={showcaseHref}
            className="inline-flex items-center gap-1.5 rounded-xl border border-[var(--line-2)] bg-[var(--paper)] px-3 py-1.5 text-xs font-semibold text-[var(--ink)] transition-colors hover:border-[var(--accent)] hover:bg-[var(--surface-2)] hover:no-underline"
          >
            <UiIcon name="activity" size={13} className="text-[var(--accent)]" />
            <span>完整数据看板</span>
          </a>
          {role === "admin" ? (
            <a
              href="/admin?tab=overview"
              className="inline-flex items-center gap-1.5 rounded-xl bg-[var(--accent)] px-3 py-1.5 text-xs font-semibold text-[var(--accent-fg)] transition-colors hover:bg-[var(--accent-hover)] hover:no-underline"
            >
              <UiIcon name="sliders" size={13} />
              <span>IP-Pool 运维台</span>
            </a>
          ) : null}
        </div>
      </div>

      {reachable && showcase ? (
        <>
          <MetricStrip
            metrics={stripMetrics}
            onMetricClick={() => window.location.assign(showcaseHref)}
          />

          <div className="grid grid-cols-1 gap-4 lg:grid-cols-2">
            <SpotlightGlareCard glareOpacity={0.2} className="!rounded-2xl">
              <div className="select-text flex h-full flex-col justify-between gap-4 p-5">
                <div className="space-y-2.5">
                  <div className="flex items-center justify-between gap-2">
                    <h3 className="text-sm font-semibold text-[var(--ink)]">站点核心架构保障</h3>
                    <Tag size="sm" tone="emerald" label="自动巡检对齐" />
                  </div>
                  <ul className="space-y-2">
                    {CORE_STRENGTHS.map((item) => (
                      <li
                        key={item.text}
                        className="flex items-start gap-2 text-xs leading-relaxed text-[var(--ink-2)]"
                      >
                        <UiIcon
                          name={item.icon}
                          size={14}
                          className="mt-0.5 shrink-0 text-[var(--accent)]"
                        />
                        <span>{item.text}</span>
                      </li>
                    ))}
                  </ul>
                </div>

                <div className="flex items-center justify-between border-t border-[var(--line)] pt-3 text-xs">
                  <span className="text-[var(--ink-3)]">
                    {showcase.local_sync.limit > 0
                      ? `本地共享同步：${showcase.local_sync.count} / ${showcase.local_sync.limit}`
                      : `本地共享同步：${showcase.local_sync.count} 条（全量达标）`}
                  </span>
                  <a
                    href={showcaseHref}
                    className="inline-flex items-center gap-1 font-semibold text-[var(--accent)] hover:underline"
                  >
                    <span>查看实时趋势</span>
                    <UiIcon name="arrow-right" size={12} />
                  </a>
                </div>
              </div>
            </SpotlightGlareCard>

            <div className="grid grid-cols-1 gap-4 sm:grid-cols-2">
              <TargetGauge
                label="全局探活健康率"
                value={Math.round(showcase.pool_health.health_rate_pct)}
                target={100}
                valueSuffix="%"
                zones={[
                  { from: 0, tone: "rose" },
                  { from: 60, tone: "amber" },
                  { from: 85, tone: "emerald" },
                ]}
                remainingLabel={`在线 ${showcase.pool_health.healthy_nodes} / ${showcase.pool_health.total_nodes} 出口`}
              />

              {topShareRegions.length > 0 ? (
                <SegmentBreakdownBars
                  headline={showcase.share_export.count}
                  headlineUnit="条精选"
                  caption="Clash 精选 Top 地区"
                  unit=" 条"
                  compact
                  items={topShareRegions}
                />
              ) : (
                <div className="flex flex-col justify-center rounded-2xl border border-[var(--line)] bg-[var(--surface)] p-4 text-center shadow-[var(--shadow)]">
                  <p className="text-xs font-semibold text-[var(--ink)]">暂无精选地区分布</p>
                  <p className="mt-1 text-[11px] text-[var(--ink-3)]">
                    等待共享导出完成地区归类统计
                  </p>
                </div>
              )}
            </div>
          </div>
        </>
      ) : (
        <div
          data-showcase-standby
          className="flex flex-col gap-3 rounded-xl border border-dashed border-[var(--line-2)] bg-[var(--paper)]/70 p-4 sm:flex-row sm:items-center sm:justify-between"
        >
          <div className="flex items-start gap-3">
            <span className="flex h-9 w-9 shrink-0 items-center justify-center rounded-xl bg-[var(--surface-2)] text-[var(--ink-2)]">
              <UiIcon name="activity" size={16} />
            </span>
            <div>
              <p className="text-xs font-semibold text-[var(--ink)]">全局 IP-Pool 引擎处于待机观测状态</p>
              <p className="mt-0.5 text-xs text-[var(--ink-2)]">
                当前未附带实时池遥测快照，你仍可随时查看当前分配节点的即时连通状态或打开完整看板。
              </p>
            </div>
          </div>
          <div className="flex shrink-0 flex-wrap items-center gap-2">
            <a
              href="/nodes"
              className="inline-flex items-center gap-1 rounded-xl border border-[var(--line-2)] bg-[var(--surface)] px-3 py-1.5 text-xs font-semibold text-[var(--ink)] hover:bg-[var(--surface-2)] hover:no-underline"
            >
              <UiIcon name="globe" size={13} className="text-[var(--accent)]" />
              <span>节点现状</span>
            </a>
            <a
              href={showcaseHref}
              className="inline-flex items-center gap-1 rounded-xl bg-[var(--accent)] px-3 py-1.5 text-xs font-semibold text-[var(--accent-fg)] hover:bg-[var(--accent-hover)] hover:no-underline"
            >
              <UiIcon name="activity" size={13} />
              <span>打开数据看板</span>
            </a>
          </div>
        </div>
      )}
    </section>
  );
};

export default DashboardPoolShowcasePanel;
