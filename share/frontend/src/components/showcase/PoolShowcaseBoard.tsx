// Source: awesome-ui v3.19.0 llms.txt #11 StatusIndicator, #32 StatCard, #70 Tag, #78 RankList,
// #87 SegmentBreakdownBars, #88 TargetGauge, #89 HealthDonutStats, #216 LiquidGlass,
// #217 AnimatedCounter, #218 SpotlightGlareCard, #232 BentoFeatureGrid, #251 MetricLineChart
import React, { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { AlertBanner } from "../awesome-ui/AlertBanner";
import { AnimatedCounter } from "../awesome-ui/AnimatedCounter";
import { BentoFeatureGrid, type BentoTile } from "../awesome-ui/BentoFeatureGrid";
import { EmptyState } from "../awesome-ui/EmptyState";
import { HealthDonutStats, type HealthDonutSlice } from "../awesome-ui/HealthDonutStats";
import { LiquidGlass } from "../awesome-ui/LiquidGlass";
import MetricLineChart from "../awesome-ui/MetricLineChart";
import { RankList } from "../awesome-ui/RankList";
import { SegmentBreakdownBars, type SegmentBreakdownItem } from "../awesome-ui/SegmentBreakdownBars";
import { SpotlightGlareCard } from "../awesome-ui/SpotlightGlareCard";
import { StatCard } from "../awesome-ui/StatCard";
import { StatusIndicator } from "../awesome-ui/StatusIndicator";
import { Tag } from "../awesome-ui/Tag";
import { TargetGauge } from "../awesome-ui/TargetGauge";
import { UiIcon } from "../awesome-ui/UiIcon";
import {
  fmtIsoLocal,
  fmtLatencyMs,
  resolveLatencyTrendView,
  resolveShowcaseLatency,
} from "../../lib/format";
import type { UserRole } from "../../types/bootstrap";
import type { PublicPoolShowcase, PublicPoolTrends } from "../../types/ippool";

export type PublicTrendRangeKey = "24h" | "72h" | "7d";
type RegionSortKey = "total" | "health_rate" | "latency";

const TREND_HOURS: Record<PublicTrendRangeKey, number> = {
  "24h": 24,
  "72h": 72,
  "7d": 168,
};

const EGRESS_TONES: NonNullable<SegmentBreakdownItem["tone"]>[] = [
  "accent",
  "emerald",
  "amber",
  "sky",
  "indigo",
];

const SITE_ADVANTAGE_TILES: BentoTile[] = [
  {
    id: "pool-self-heal",
    title: "千级全局双栈出口底池与 24/7 自动探活自愈",
    description:
      "持续对全局双栈出口池执行并发连通性探活与状态机熔断，异常节点自动降级隔离并在恢复后平滑回池。",
    icon: "activity",
    span: 2,
  },
  {
    id: "clash-url-test",
    title: "全量达标 Clash 精选出口 + 全球地区 url-test 自动测速分组",
    description:
      "按综合质量评分与区域配额筛选高可用出口同步至客户端，结合地区级 url-test 分组自动切换低延迟链路。",
    icon: "sliders",
    span: 1,
  },
  {
    id: "unified-formats",
    title: "五格式统一订阅 ?fmt= & 全平台客户端适配",
    description:
      "单一受邀订阅令牌通过 ?fmt=clash / singbox / surge / qx / uri 动态转换输出，覆盖桌面端与移动端主流内核。",
    icon: "code",
    span: 1,
  },
  {
    id: "zero-credential-reconcile",
    title: "零凭据隔离与 3x-ui 逐字节流量校准",
    description:
      "公开观测视图与业务订阅严格脱敏隔离，不暴露源订阅与节点凭据；成员配额与到期时间由计量控制面逐字节校准。",
    icon: "shield",
    span: 2,
  },
];

export interface PoolShowcaseBoardProps {
  initialShowcase?: PublicPoolShowcase | null;
  role: UserRole;
  /** Hide the role navigation CTA when embedded inside AdminPage's showcase tab. */
  embeddedInAdmin?: boolean;
}

const FALLBACK_OFFLINE_SHOWCASE: PublicPoolShowcase = {
  ok: false,
  pool_reachable: false,
  generated_at: "",
  pool_health: {
    total_nodes: 0,
    healthy_nodes: 0,
    degraded_nodes: 0,
    health_rate_pct: 0,
  },
  share_export: {
    count: 0,
    limit: 0,
    qualified: 0,
    eligible: 0,
    region_count: 0,
    regions: [],
  },
  region_count: 0,
  avg_latency_ms: null,
  regions: [],
  egress_mix: [],
  local_sync: {
    status: "offline",
    count: 0,
    limit: 0,
    share_node_count: 0,
  },
};

export const PoolShowcaseBoard: React.FC<PoolShowcaseBoardProps> = ({
  initialShowcase = null,
  role,
  embeddedInAdmin = false,
}) => {
  const [showcase, setShowcase] = useState<PublicPoolShowcase | null>(initialShowcase);
  const [loadingOverview, setLoadingOverview] = useState<boolean>(initialShowcase === null);
  const [refreshing, setRefreshing] = useState<boolean>(false);
  const [overviewError, setOverviewError] = useState<string>("");

  const [trendRange, setTrendRange] = useState<PublicTrendRangeKey>("24h");
  const trendRangeRef = useRef<PublicTrendRangeKey>(trendRange);
  trendRangeRef.current = trendRange;
  const [trends, setTrends] = useState<PublicPoolTrends | null>(null);
  const [trendsLoading, setTrendsLoading] = useState<boolean>(false);
  const [trendsError, setTrendsError] = useState<string>("");

  const [regionSort, setRegionSort] = useState<RegionSortKey>("total");

  const overviewAbortRef = useRef<AbortController | null>(null);
  const overviewReqIdRef = useRef(0);
  const trendsAbortRef = useRef<AbortController | null>(null);
  const trendsReqIdRef = useRef(0);

  useEffect(() => {
    if (initialShowcase) {
      setShowcase(initialShowcase);
      setLoadingOverview(false);
    }
  }, [initialShowcase]);

  const loadTrends = useCallback(async (range: PublicTrendRangeKey) => {
    const reqId = ++trendsReqIdRef.current;
    trendsAbortRef.current?.abort();
    const controller = new AbortController();
    trendsAbortRef.current = controller;

    const hours = TREND_HOURS[range];
    setTrendsLoading(true);
    setTrendsError("");
    try {
      const resp = await fetch(`/ippool/api/public/trends?hours=${hours}`, {
        credentials: "same-origin",
        headers: { Accept: "application/json" },
        signal: controller.signal,
      });
      const payload = (await resp.json()) as PublicPoolTrends & { detail?: string };
      if (reqId !== trendsReqIdRef.current || controller.signal.aborted) return;
      if (!resp.ok || payload.ok === false) {
        throw new Error(payload.error || payload.detail || `趋势数据请求失败 (${resp.status})`);
      }
      setTrends(payload);
    } catch (err) {
      if (
        controller.signal.aborted ||
        reqId !== trendsReqIdRef.current ||
        (err instanceof DOMException && err.name === "AbortError") ||
        (err instanceof Error && err.name === "AbortError")
      ) {
        return;
      }
      setTrends(null);
      setTrendsError(err instanceof Error ? err.message : "历史趋势暂不可用");
    } finally {
      if (reqId === trendsReqIdRef.current) {
        if (trendsAbortRef.current === controller) trendsAbortRef.current = null;
        setTrendsLoading(false);
      }
    }
  }, []);

  const fetchOverview = useCallback(
    async (withTrends: boolean, rangeOverride?: PublicTrendRangeKey) => {
      const reqId = ++overviewReqIdRef.current;
      overviewAbortRef.current?.abort();
      const controller = new AbortController();
      overviewAbortRef.current = controller;

      setRefreshing(true);
      setOverviewError("");
      try {
        const resp = await fetch("/ippool/api/public/overview", {
          credentials: "same-origin",
          headers: { Accept: "application/json" },
          signal: controller.signal,
        });
        const payload = (await resp.json()) as PublicPoolShowcase & { detail?: string; error?: string };
        if (reqId !== overviewReqIdRef.current || controller.signal.aborted) return;
        if (!resp.ok) {
          throw new Error(payload.detail || payload.error || `刷新失败 (${resp.status})`);
        }
        setShowcase(payload);
        setLoadingOverview(false);
        if (withTrends && payload.pool_reachable) {
          void loadTrends(rangeOverride ?? trendRangeRef.current);
        }
      } catch (err) {
        if (
          controller.signal.aborted ||
          reqId !== overviewReqIdRef.current ||
          (err instanceof DOMException && err.name === "AbortError") ||
          (err instanceof Error && err.name === "AbortError")
        ) {
          return;
        }
        setOverviewError(err instanceof Error ? err.message : "刷新实时看板失败");
        setShowcase((prev) => prev ?? FALLBACK_OFFLINE_SHOWCASE);
        setLoadingOverview(false);
      } finally {
        if (reqId === overviewReqIdRef.current) {
          if (overviewAbortRef.current === controller) overviewAbortRef.current = null;
          setRefreshing(false);
        }
      }
    },
    [loadTrends]
  );

  // Cancel any in-flight overview fetch strictly on unmount.
  useEffect(() => {
    return () => {
      overviewAbortRef.current?.abort();
      overviewAbortRef.current = null;
    };
  }, []);

  // If mounted without preloaded showcase (e.g. Admin showcase tab), fetch once on mount.
  useEffect(() => {
    if (initialShowcase === null) {
      void fetchOverview(false);
    }
  }, [initialShowcase, fetchOverview]);

  const reachable = Boolean(showcase?.pool_reachable);

  useEffect(() => {
    if (!reachable) {
      trendsAbortRef.current?.abort();
      trendsAbortRef.current = null;
      return;
    }
    void loadTrends(trendRange);
    return () => {
      trendsAbortRef.current?.abort();
    };
  }, [reachable, trendRange, loadTrends]);

  const activeShowcase = showcase ?? FALLBACK_OFFLINE_SHOWCASE;
  const totalNodes = activeShowcase.pool_health.total_nodes;
  const healthyNodes = activeShowcase.pool_health.healthy_nodes;
  const degradedNodes = activeShowcase.pool_health.degraded_nodes;
  const otherNodes = Math.max(0, totalNodes - healthyNodes - degradedNodes);
  const healthRatePct = Math.round(activeShowcase.pool_health.health_rate_pct);

  const shareCount = activeShowcase.share_export.count;
  const shareLimit = activeShowcase.share_export.limit;
  const shareQualified = activeShowcase.share_export.qualified;
  const shareRegionCount = activeShowcase.share_export.region_count;
  const showcaseLatency = useMemo(() => resolveShowcaseLatency(activeShowcase), [activeShowcase]);

  const donutCards = useMemo(() => {
    if (!reachable) return [];
    const slices: HealthDonutSlice[] = [
      { label: "健康可用", value: healthyNodes, tone: "emerald" },
      { label: "降级观察", value: degradedNodes, tone: "amber" },
      { label: "待检/离线", value: otherNodes, tone: "zinc" },
    ];
    return [
      {
        title: "池状态分布",
        caption: `总容量 ${totalNodes} 个出口节点`,
        slices,
      },
    ];
  }, [reachable, healthyNodes, degradedNodes, otherNodes, totalNodes]);

  const egressMixBars = useMemo<SegmentBreakdownItem[]>(
    () =>
      (activeShowcase.egress_mix || []).map((item, idx) => ({
        label: item.label,
        value: item.count,
        unit: " 条",
        tone: EGRESS_TONES[idx % EGRESS_TONES.length],
      })),
    [activeShowcase.egress_mix]
  );

  const shareRegionBars = useMemo<SegmentBreakdownItem[]>(
    () =>
      [...(activeShowcase.share_export.regions || [])]
        .sort((a, b) => b.count - a.count)
        .slice(0, 10)
        .map((item, idx) => ({
          label: item.label || item.code.toUpperCase(),
          value: item.count,
          unit: " 条",
          tone: EGRESS_TONES[idx % EGRESS_TONES.length],
        })),
    [activeShowcase.share_export.regions]
  );

  const regionRankItems = useMemo(
    () =>
      [...(activeShowcase.regions || [])]
        .filter((r) => r.healthy > 0)
        .sort((a, b) => b.healthy - a.healthy || (a.avg_latency_ms ?? 9999) - (b.avg_latency_ms ?? 9999))
        .slice(0, 10)
        .map((r) => ({
          label: `${r.label} · ${r.healthy}/${r.total} 健康 (${Math.round(r.health_rate_pct)}%)`,
          value: fmtLatencyMs(r.avg_latency_ms),
          ratio: r.healthy,
          icon: "globe" as const,
        })),
    [activeShowcase.regions]
  );

  const sortedRegions = useMemo(() => {
    const list = [...(activeShowcase.regions || [])];
    if (regionSort === "health_rate") {
      return list.sort((a, b) => b.health_rate_pct - a.health_rate_pct || b.healthy - a.healthy);
    }
    if (regionSort === "latency") {
      return list.sort((a, b) => {
        const la = a.avg_latency_ms ?? Number.POSITIVE_INFINITY;
        const lb = b.avg_latency_ms ?? Number.POSITIVE_INFINITY;
        return la - lb || b.healthy - a.healthy;
      });
    }
    return list.sort((a, b) => b.total - a.total || b.healthy - a.healthy);
  }, [activeShowcase.regions, regionSort]);

  const trendLabels = Array.isArray(trends?.labels) ? trends.labels : [];
  const trendHealthValues = Array.isArray(trends?.health_rate_pct) ? trends.health_rate_pct : [];

  const latestHealthVal =
    typeof trends?.summary?.current_health_rate_pct === "number"
      ? `${Math.round(trends.summary.current_health_rate_pct)}%`
      : trendHealthValues.length
        ? `${Math.round(trendHealthValues[trendHealthValues.length - 1])}%`
        : "—";

  const deltaHealth = trends?.summary?.delta_health_rate_pct;
  const healthDeltaText =
    typeof deltaHealth === "number" && Number.isFinite(deltaHealth)
      ? `${deltaHealth > 0 ? "+" : ""}${deltaHealth.toFixed(1)}% (${trends?.summary?.total_probes ?? 0} 次探活)`
      : trends?.summary?.total_probes != null
        ? `${trends.summary.ok_probes ?? 0}/${trends.summary.total_probes} 通过`
        : undefined;
  const healthDeltaTone: "up" | "down" | "flat" =
    typeof deltaHealth === "number"
      ? deltaHealth > 0
        ? "up"
        : deltaHealth < 0
          ? "down"
          : "flat"
      : trendHealthValues.length
        ? "up"
        : "flat";

  const latencyTrendView = useMemo(
    () => resolveLatencyTrendView(trends, { publicLabel: true }),
    [trends]
  );

  const handleTrendRangeChange = (next: string) => {
    if (next === "24h" || next === "72h" || next === "7d") {
      setTrendRange(next);
    }
  };

  const roleCta = useMemo(() => {
    if (embeddedInAdmin) return null;
    if (role === "admin") {
      return { href: "/admin?tab=overview", label: "管理运维台", icon: "sliders" as const };
    }
    if (role === "user") {
      return { href: "/dashboard", label: "返回用户中心", icon: "user" as const };
    }
    return { href: "/login", label: "登录订阅", icon: "log-in" as const };
  }, [embeddedInAdmin, role]);

  const updatedLabel = activeShowcase.generated_at
    ? fmtIsoLocal(activeShowcase.generated_at)
    : "";

  return (
    <div data-pool-showcase-board className="space-y-6">
      {/* Top Status Header */}
      <LiquidGlass
        variant="card"
        intensity="light"
        interactive={false}
        className="!rounded-2xl !border-[var(--line-2)] !bg-[var(--surface)]/78 !p-5 sm:!p-6"
      >
        <div className="select-text flex flex-col gap-4 lg:flex-row lg:items-center lg:justify-between">
          <div className="space-y-2">
            <div className="flex flex-wrap items-center gap-2.5">
              <h1 className="font-serif-display text-xl font-semibold tracking-tight text-[var(--ink)] sm:text-2xl">
                全局 IP-Pool 实时数据看板
              </h1>
              <StatusIndicator
                status={loadingOverview ? "connecting" : reachable ? "online" : "offline"}
                label={loadingOverview ? "同步中" : reachable ? "全池在线" : "节点池暂不可达"}
                pingMs={
                  reachable && showcaseLatency.headline != null
                    ? Math.round(showcaseLatency.headline)
                    : undefined
                }
              />
              {reachable && activeShowcase.local_sync?.status ? (
                <Tag
                  size="sm"
                  tone={activeShowcase.local_sync.status === "fresh" ? "emerald" : "amber"}
                  icon="refresh"
                  label={
                    activeShowcase.local_sync.limit > 0
                      ? `本地同步 ${activeShowcase.local_sync.count}/${activeShowcase.local_sync.limit}`
                      : `本地同步 ${activeShowcase.local_sync.count} 条（全量达标）`
                  }
                />
              ) : null}
            </div>
            <p className="max-w-2xl text-xs leading-relaxed text-[var(--ink-2)] sm:text-sm">
              实时公开聚合遥测：展示全局多栈出口容量、探活健康率走势、地区延迟分布与 Clash 精选共享输出，严格隔离脱敏且零凭据暴露。
            </p>
            {updatedLabel ? (
              <p className="flex items-center gap-1.5 text-[11px] text-[var(--ink-3)]">
                <UiIcon name="clock" size={12} />
                <span>统计快照时间：{updatedLabel}</span>
              </p>
            ) : null}
          </div>

          <div className="flex flex-wrap items-center gap-2.5">
            <button
              type="button"
              disabled={refreshing}
              onClick={() => void fetchOverview(true)}
              className="inline-flex items-center gap-1.5 rounded-xl border border-[var(--line-2)] bg-[var(--surface)] px-3.5 py-2 text-xs font-semibold text-[var(--ink)] transition-colors hover:bg-[var(--surface-2)] disabled:cursor-not-allowed disabled:opacity-60"
            >
              <UiIcon
                name="refresh"
                size={13}
                className={refreshing ? "animate-spin text-[var(--accent)]" : "text-[var(--accent)]"}
              />
              <span>{refreshing ? "刷新中…" : "刷新看板"}</span>
            </button>

            {roleCta ? (
              <a
                href={roleCta.href}
                className="inline-flex items-center gap-1.5 rounded-xl bg-[var(--accent)] px-4 py-2 text-xs font-semibold text-[var(--accent-fg)] shadow-xs transition-colors hover:bg-[var(--accent-hover)] hover:no-underline"
              >
                <UiIcon name={roleCta.icon} size={13} />
                <span>{roleCta.label}</span>
              </a>
            ) : null}
          </div>
        </div>
      </LiquidGlass>

      {overviewError ? (
        <AlertBanner tone="warning" title="看板刷新失败" description={overviewError} />
      ) : null}

      {!loadingOverview && !reachable ? (
        <AlertBanner
          tone="warning"
          title="实时节点池暂未响应"
          description="当前未能获取节点池实时健康快照。你可以稍后点击右上角「刷新看板」重试，已发布订阅节点的本地同步状态不受单次看板探测波动影响。"
        />
      ) : null}

      {/* Core KPI Row (4x StatCard + AnimatedCounter) */}
      <section aria-label="核心遥测指标" className="grid grid-cols-1 gap-3.5 sm:grid-cols-2 xl:grid-cols-4">
        <StatCard
          label="IP-Pool 健康出口 / 总容量"
          icon="activity"
          value={
            reachable ? (
              <span className="inline-flex items-baseline gap-1.5">
                <AnimatedCounter key={healthyNodes} target={healthyNodes} duration={700} />
                <span className="text-sm font-medium text-[var(--ink-3)]">/ {totalNodes}</span>
              </span>
            ) : (
              "—"
            )
          }
          subtitle={
            reachable
              ? `全局健康率 ${healthRatePct}% · 降级观察 ${degradedNodes}`
              : "等待节点池快照恢复"
          }
        />

        <StatCard
          label="Clash 精选共享出口"
          icon="layers"
          value={
            reachable ? (
              <span className="inline-flex items-baseline gap-1.5">
                <AnimatedCounter key={shareCount} target={shareCount} duration={700} />
                <span className="text-sm font-medium text-[var(--ink-3)]">
                  {shareLimit > 0 ? `/ ${shareLimit}` : "/ 全量达标"}
                </span>
              </span>
            ) : (
              "—"
            )
          }
          subtitle={
            reachable
              ? `合格候选 ${shareQualified} · 本地可用 ${activeShowcase.local_sync.share_node_count}`
              : "暂无精选导出快照"
          }
        />

        <StatCard
          label="覆盖全球地区数"
          icon="globe"
          value={
            reachable ? (
              <AnimatedCounter key={activeShowcase.region_count} target={activeShowcase.region_count} suffix=" 地区" duration={700} />
            ) : (
              "—"
            )
          }
          subtitle={
            reachable
              ? `Clash 精选覆盖 ${shareRegionCount} 个地区分组`
              : "暂无地区统计"
          }
        />

        <StatCard
          label={showcaseLatency.hasCurated ? "精选 P50 中位延迟" : "全池平均探测延迟"}
          icon="zap"
          value={
            reachable && showcaseLatency.headline != null ? (
              <AnimatedCounter
                key={Math.round(showcaseLatency.headline)}
                target={Math.round(showcaseLatency.headline)}
                suffix=" ms"
                duration={700}
              />
            ) : (
              "—"
            )
          }
          subtitle={
            reachable
              ? showcaseLatency.hasCurated
                ? `P90 ${fmtLatencyMs(showcaseLatency.p90)} · 全池均值 ${fmtLatencyMs(showcaseLatency.avg)}`
                : showcaseLatency.avg != null
                  ? "基于在线健康节点的最新探测均值"
                  : "等待下一轮探测延迟样本"
              : "暂无探测延迟样本"
          }
        />
      </section>

      {/* Telemetry Gauge + Donut + Egress Mix */}
      {reachable ? (
        <section aria-label="池健康度与构成仪表" className="grid grid-cols-1 gap-4 lg:grid-cols-2">
          <div className="grid grid-cols-1 gap-4 sm:grid-cols-2">
            <TargetGauge
              label="全局探活健康率 %"
              value={healthRatePct}
              target={100}
              valueSuffix="%"
              zones={[
                { from: 0, tone: "rose" },
                { from: 60, tone: "amber" },
                { from: 85, tone: "emerald" },
              ]}
              remainingLabel={`在线 ${healthyNodes} / 总计 ${totalNodes} 个出口`}
            />
            <TargetGauge
              label={shareLimit > 0 ? "Clash 优选席位满载度" : "Clash 达标入池率"}
              value={shareCount}
              target={shareLimit > 0 ? shareLimit : Math.max(1, shareQualified, shareCount)}
              valueSuffix=" 条"
              zones={[
                { from: 0, tone: "rose" },
                { from: 40, tone: "amber" },
                { from: 75, tone: "emerald" },
              ]}
              remainingLabel={
                shareLimit > 0
                  ? `合格池 ${shareQualified} 条 · 目标上限 ${shareLimit} 条`
                  : `全量达标模式 · 已入池 ${shareCount} / 合格 ${shareQualified} 条`
              }
            />
          </div>

          <div className="grid grid-cols-1 gap-4 sm:grid-cols-2">
            <HealthDonutStats
              cards={donutCards}
              className="!grid-cols-1 sm:!grid-cols-1 lg:!grid-cols-1"
            />
            {egressMixBars.length > 0 ? (
              <SegmentBreakdownBars
                headline={totalNodes}
                headlineUnit="节点"
                caption="出口类型构成 (egress_mix)"
                unit=" 条"
                items={egressMixBars}
              />
            ) : (
              <div className="rounded-2xl border border-[var(--line)] bg-[var(--surface)] mc-glass p-4 shadow-[var(--shadow)]">
                <EmptyState
                  icon="layers"
                  title="暂无出口构成数据"
                  description="等待节点池同步出口分类统计。"
                  className="py-6"
                />
              </div>
            )}
          </div>
        </section>
      ) : (
        <EmptyState
          icon="activity"
          title={loadingOverview ? "正在读取全站遥测快照…" : "节点池遥测暂处于离线状态"}
          description={
            loadingOverview
              ? "正在请求 /ippool/api/public/overview 获取最新聚合指标。"
              : "节点池恢复连通后将自动展示探活健康率仪表、历史趋势曲线与地区排行。"
          }
          className="rounded-2xl border border-[var(--line)] bg-[var(--surface)] mc-glass shadow-[var(--shadow)]"
        />
      )}

      {/* Interactive 24h / 72h / 7d Trends */}
      {reachable ? (
        <section data-public-trends-panel aria-label="历史健康与延迟趋势" className="space-y-3">
          {trendsError ? (
            <AlertBanner tone="warning" title="历史趋势数据加载受限" description={trendsError} />
          ) : null}
          <div className="grid grid-cols-1 gap-4 lg:grid-cols-2">
            <div data-public-trend-chart="health">
              <MetricLineChart
                key={`public-health-${trendRange}`}
                headline="全池探活健康率趋势"
                value={latestHealthVal}
                delta={healthDeltaText}
                deltaTone={healthDeltaTone}
                ranges={["24h", "72h", "7d"]}
                defaultRange={trendRange}
                labels={trendLabels}
                unit="%"
                series={[{ name: "健康率", color: "var(--ok)", values: trendHealthValues }]}
                emptyText={trendsLoading ? "正在加载健康趋势…" : trendsError || "暂无探活趋势样本"}
                onRangeChange={handleTrendRangeChange}
              />
            </div>

            <div data-public-trend-chart="latency">
              <MetricLineChart
                key={`public-latency-${trendRange}`}
                headline={latencyTrendView.headline}
                value={latencyTrendView.headlineValue}
                delta={trends?.bucket_minutes ? `${trends.bucket_minutes}m 粒度` : undefined}
                deltaTone="flat"
                summaryBadges={latencyTrendView.summaryBadges}
                ranges={["24h", "72h", "7d"]}
                defaultRange={trendRange}
                labels={trendLabels}
                unit=" ms"
                series={latencyTrendView.series}
                emptyText={trendsLoading ? "正在加载延迟趋势…" : trendsError || "暂无延迟趋势样本"}
                onRangeChange={handleTrendRangeChange}
              />
            </div>
          </div>
        </section>
      ) : null}

      {/* Global Regions & Share Distribution */}
      {reachable ? (
        <section aria-label="全球地区分布与延迟排行" className="space-y-4">
          <div className="grid grid-cols-1 gap-4 lg:grid-cols-2">
            {shareRegionBars.length > 0 ? (
              <SegmentBreakdownBars
                headline={shareCount}
                headlineUnit="条精选"
                caption="Clash 精选出口按地区分布 (Top 10)"
                unit=" 条"
                items={shareRegionBars}
              />
            ) : (
              <div className="rounded-2xl border border-[var(--line)] bg-[var(--surface)] mc-glass p-4 shadow-[var(--shadow)]">
                <EmptyState
                  icon="globe"
                  title="暂无 Clash 精选地区分布"
                  description="等待下一次共享导出调度完成。"
                  className="py-8"
                />
              </div>
            )}

            <RankList
              title="全球区域健康度与平均延迟排行"
              valueHeader="AVG RTT"
              items={regionRankItems}
              showRatio
              emptyText="暂无健康地区延迟排行"
            />
          </div>

          <section
            data-public-regions-table
            className="overflow-hidden rounded-2xl border border-[var(--line)] bg-[var(--surface)] mc-glass shadow-[var(--shadow)]"
          >
            <header className="flex flex-wrap items-center justify-between gap-2 border-b border-[var(--line)] px-4 py-3">
              <div>
                <h2 className="text-sm font-semibold text-[var(--ink)]">全站地区容量与健康明细</h2>
                <p className="text-[11px] text-[var(--ink-3)]">
                  共 {sortedRegions.length} 个地区 · 仅展示聚合统计，不含任何节点凭据
                </p>
              </div>
              <div role="group" aria-label="地区排序方式" className="flex items-center gap-1 rounded-xl border border-[var(--line)] bg-[var(--surface-2)] p-0.5">
                {(
                  [
                    { key: "total", label: "总容量" },
                    { key: "health_rate", label: "健康率" },
                    { key: "latency", label: "低延迟" },
                  ] as const
                ).map((opt) => (
                  <button
                    key={opt.key}
                    type="button"
                    aria-pressed={regionSort === opt.key}
                    onClick={() => setRegionSort(opt.key)}
                    className={`rounded-lg px-2.5 py-1 text-[11px] font-medium transition-colors ${
                      regionSort === opt.key
                        ? "bg-[var(--surface)] font-semibold text-[var(--ink)] shadow-xs"
                        : "text-[var(--ink-2)] hover:text-[var(--ink)]"
                    }`}
                  >
                    {opt.label}
                  </button>
                ))}
              </div>
            </header>

            {sortedRegions.length === 0 ? (
              <EmptyState
                icon="globe"
                title="暂无地区统计明细"
                description="等待节点池地区标签同步。"
                className="py-8"
              />
            ) : (
              <div className="table-wrap max-h-80 overflow-y-auto">
                <table className="w-full min-w-[520px] border-collapse text-left text-xs">
                  <thead>
                    <tr className="border-b border-[var(--line)] bg-[var(--surface-2)]/60 text-[11px] font-semibold text-[var(--ink-2)]">
                      <th className="px-4 py-2.5">地区</th>
                      <th className="px-3 py-2.5 text-right">健康 / 总数</th>
                      <th className="px-3 py-2.5 text-right">健康率</th>
                      <th className="px-4 py-2.5 text-right">平均延迟</th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-[var(--line)]/60">
                    {sortedRegions.map((reg) => {
                      const pct = Math.round(reg.health_rate_pct);
                      return (
                        <tr key={reg.code} className="hover:bg-[var(--surface-2)]/35">
                          <td className="px-4 py-2.5">
                            <span className="font-medium text-[var(--ink)]">{reg.label}</span>
                            <span className="font-mono-code ml-2 rounded bg-[var(--surface-2)] px-1.5 py-0.5 text-[10px] text-[var(--ink-3)]">
                              {reg.code.toUpperCase()}
                            </span>
                          </td>
                          <td className="tabular px-3 py-2.5 text-right text-[var(--ink-2)]">
                            <strong className="text-[var(--ink)]">{reg.healthy}</strong> / {reg.total}
                          </td>
                          <td className="px-3 py-2.5 text-right">
                            <Tag
                              size="sm"
                              tone={pct >= 70 ? "emerald" : pct >= 40 ? "amber" : "rose"}
                              label={`${pct}%`}
                            />
                          </td>
                          <td className="font-mono-code tabular px-4 py-2.5 text-right text-[var(--ink-2)]">
                            {fmtLatencyMs(reg.avg_latency_ms)}
                          </td>
                        </tr>
                      );
                    })}
                  </tbody>
                </table>
              </div>
            )}
          </section>
        </section>
      ) : null}

      {/* Site Advantage Highlights (BentoFeatureGrid + SpotlightGlareCard) */}
      <section aria-label="核心架构与站点优势" className="space-y-4">
        <BentoFeatureGrid
          title="全站节点引擎与分发架构优势"
          description="高可用底池、智能测速分组、全平台协议转换与逐字节流量对齐共同支撑稳定交付。"
          tiles={SITE_ADVANTAGE_TILES}
        />

        <div className="grid grid-cols-1 gap-4 md:grid-cols-2">
          <SpotlightGlareCard glareOpacity={0.22} className="!rounded-2xl">
            <div className="select-text flex h-full flex-col justify-between gap-3 p-5">
              <div className="flex items-start gap-3">
                <span className="flex h-9 w-9 shrink-0 items-center justify-center rounded-xl bg-[var(--accent-wash)] text-[var(--accent)]">
                  <UiIcon name="zap" size={17} />
                </span>
                <div>
                  <h3 className="text-sm font-semibold text-[var(--ink)]">自动精选与延迟优化链路</h3>
                  <p className="mt-1 text-xs leading-relaxed text-[var(--ink-2)]">
                    底池周期淘汰失活来源并按区域均衡优选出口，配合 Clash 地区 url-test 自动测速组，避免单节点抖动影响体验。
                  </p>
                </div>
              </div>
              <div className="flex flex-wrap items-center gap-2 border-t border-[var(--line)] pt-3">
                <Tag size="sm" tone="accent" icon="globe" label="区域自动归类" />
                <Tag size="sm" tone="emerald" icon="check-circle" label="熔断自愈巡检" />
              </div>
            </div>
          </SpotlightGlareCard>

          <SpotlightGlareCard glareOpacity={0.22} className="!rounded-2xl">
            <div className="select-text flex h-full flex-col justify-between gap-3 p-5">
              <div className="flex items-start gap-3">
                <span className="flex h-9 w-9 shrink-0 items-center justify-center rounded-xl bg-[var(--ok-wash)] text-[var(--ok)]">
                  <UiIcon name="shield" size={17} />
                </span>
                <div>
                  <h3 className="text-sm font-semibold text-[var(--ink)]">受邀鉴权与脱敏观测分离</h3>
                  <p className="mt-1 text-xs leading-relaxed text-[var(--ink-2)]">
                    公共看板仅渲染脱敏统计与聚合趋势；专属订阅链接、二维码与逐节点诊断均受受邀会话保护。
                  </p>
                </div>
              </div>
              <div className="flex flex-wrap items-center gap-2 border-t border-[var(--line)] pt-3">
                <Tag size="sm" tone="emerald" icon="lock" label="零凭据泄露" />
                <Tag size="sm" tone="neutral" icon="code" label="5 种格式订阅输出" />
              </div>
            </div>
          </SpotlightGlareCard>
        </div>
      </section>
    </div>
  );
};

export default PoolShowcaseBoard;
