import React, { useEffect, useMemo, useState } from "react";
import { PublicShell } from "../layout/PublicShell";
import { ClashGlobeSection } from "../components/globe/ClashGlobeSection";
import { ClashNodeGlobe, type GlobeFocusTarget } from "../components/globe/ClashNodeGlobe";
import {
  partitionLandingRegions,
  resolveClashGeo,
  type ClashFocusZone,
} from "../components/globe/clashGeo";
import { LiquidGlass } from "../components/awesome-ui/LiquidGlass";
import { StatsBand } from "../components/awesome-ui/StatsBand";
import { AnimatedCounter } from "../components/awesome-ui/AnimatedCounter";
import { Tag } from "../components/awesome-ui/Tag";
import { SpotlightGlareCard } from "../components/awesome-ui/SpotlightGlareCard";
import { Stepper, type StepperStep } from "../components/awesome-ui/Stepper";
import { BentoFeatureGrid, type BentoTile } from "../components/awesome-ui/BentoFeatureGrid";
import { LogoCloud } from "../components/awesome-ui/LogoCloud";
import { UiIcon } from "../components/awesome-ui/UiIcon";
import { fmtLatencyMs, resolveShowcaseLatency } from "../lib/format";
import type { PageBootstrap } from "../types/bootstrap";

export interface LandingPageProps {
  data: Extract<PageBootstrap, { page: "landing" }>;
}

const SUPPORTED_FORMATS = ["Clash", "Sing-Box", "Surge", "QX", "URI"] as const;

function navigateTo(href: string) {
  window.location.assign(href);
}

export const LandingPage: React.FC<LandingPageProps> = ({ data }) => {
  const authed = data.role === "user" || data.role === "admin";
  const regionCount = data.regions.length;
  const clientCount = data.clients.length;
  const totalNodes = Math.max(data.nodeCount, 0);

  const partitioned = useMemo(
    () => partitionLandingRegions(data.regions, data.nodeCount),
    [data.regions, data.nodeCount]
  );
  const showcaseLatency = useMemo(
    () => resolveShowcaseLatency(data.poolShowcase),
    [data.poolShowcase]
  );

  const [focusZone, setFocusZone] = useState<ClashFocusZone>("all");
  const [hoveredRegion, setHoveredRegion] = useState<string | null>(null);
  const [showArcs, setShowArcs] = useState(true);
  const [focusTarget, setFocusTarget] = useState<GlobeFocusTarget | null>(null);
  const [selectedRegion, setSelectedRegion] = useState<string | null>(
    () => partitioned.mapped[0]?.region ?? null
  );

  const filteredRegions = useMemo(
    () =>
      focusZone === "all"
        ? partitioned.mapped
        : partitioned.mapped.filter((item) => item.meta.zone === focusZone),
    [focusZone, partitioned.mapped]
  );

  const activeRegion = useMemo(() => {
    if (selectedRegion) {
      const matched = partitioned.mapped.find((r) => r.region === selectedRegion);
      if (matched) return matched;
    }
    return filteredRegions[0] ?? partitioned.mapped[0] ?? null;
  }, [filteredRegions, partitioned.mapped, selectedRegion]);

  useEffect(() => {
    if (!selectedRegion) return;
    const matched = partitioned.mapped.find((r) => r.region === selectedRegion);
    if (!matched) return;
    setFocusTarget((prev) => ({
      lon: matched.meta.lon,
      lat: matched.meta.lat,
      nonce: (prev?.nonce ?? 0) + 1,
    }));
  }, [partitioned.mapped, selectedRegion]);

  const handleZoneChange = (nextZone: ClashFocusZone) => {
    setFocusZone(nextZone);
    const presetCoords =
      nextZone === "apac"
        ? { lon: 118, lat: 20 }
        : nextZone === "eu-us"
          ? { lon: -42, lat: 36 }
          : { lon: 112, lat: 20 };
    setFocusTarget((prev) => ({
      ...presetCoords,
      nonce: (prev?.nonce ?? 0) + 1,
    }));
  };

  const handleRegionPick = (region: string) => {
    setSelectedRegion(region);
    const matched = partitioned.mapped.find((r) => r.region === region);
    if (matched) {
      setFocusTarget((prev) => ({
        lon: matched.meta.lon,
        lat: matched.meta.lat,
        nonce: (prev?.nonce ?? 0) + 1,
      }));
    }
  };

  const handleResetView = () => {
    setFocusZone("all");
    setFocusTarget((prev) => ({
      lon: 112,
      lat: 20,
      nonce: (prev?.nonce ?? 0) + 1,
    }));
  };

  const onboardingSteps: StepperStep[] = [
    {
      id: "login",
      label: "账号登录",
      description: "使用受邀用户名与密码登录",
    },
    {
      id: "client",
      label: "选择客户端",
      description: "按设备系统准备兼容客户端",
    },
    {
      id: "import",
      label: "扫码或一键导入",
      description: "获取专属订阅链接与二维码",
    },
    {
      id: "sync",
      label: "自动同步更新",
      description: "节点变更与分流规则周期同步",
    },
  ];

  const bentoTiles: BentoTile[] = [
    {
      id: "unified-fmt",
      title: "多格式统一订阅 (?fmt=)",
      description:
        "同一令牌通过 ?fmt=clash / singbox / surge / qx / uri 动态转换输出，并附带 Subscription-Userinfo 响应头。",
      icon: "code",
      span: 2,
    },
    {
      id: "client-adapt",
      title: "客户端深度适配",
      description: authed
        ? "前往客户端下载页获取 Clash Verge Rev、FlClash、Shadowrocket 等安装包镜像与 SHA-256 校验。"
        : "全面兼容桌面与移动端主流代理内核，策略组、中继链与分流规则自动对齐。",
      icon: "smartphone",
      span: 1,
    },
    {
      id: "region-matrix",
      title: "节点矩阵与区域调度",
      description:
        "按地区自动归类节点池并持续执行网关链路探测，不可达节点自动移出订阅输出。",
      icon: "globe",
      span: 1,
    },
    {
      id: "qr-telemetry",
      title: "扫码导入与用量遥测",
      description:
        "服务端生成 ISO/IEC 18004 二维码与一键导入链接，流量配额与到期时间与 3x-ui 逐字节对齐。",
      icon: "qr-code",
      span: 2,
    },
  ];

  const handleTileClick = (tile: BentoTile) => {
    if (!authed) {
      navigateTo("/login");
      return;
    }
    if (tile.id === "client-adapt") {
      navigateTo("/clients");
      return;
    }
    if (tile.id === "region-matrix") {
      navigateTo("/nodes");
      return;
    }
    if (tile.id === "unified-fmt") {
      navigateTo("/docs");
      return;
    }
    navigateTo("/dashboard");
  };

  const liveOverviewCard = (
    <LiquidGlass
      variant="card"
      intensity="thick"
      interactive
      enableTilt
      maxTilt={4}
      glareOpacity={0.28}
      className="!rounded-2xl !border-[var(--line-2)] !bg-[var(--surface)]/62 dark:!bg-stone-950/50 !p-5 sm:!p-6 !text-[var(--ink)] !shadow-2xl"
    >
      <div className="select-text space-y-5">
        <div className="flex items-center justify-between gap-2 border-b border-[var(--line)] pb-3.5">
          <div className="flex items-center gap-2">
            <span
              aria-hidden="true"
              className="h-2 w-2 rounded-full bg-amber-500 shadow-sm dark:bg-amber-400"
            />
            <span className="text-xs font-semibold tracking-wide text-[var(--ink)]">
              实时订阅拓扑概览
            </span>
          </div>
          <span className="rounded-full border border-amber-600/30 bg-amber-500/12 px-2.5 py-0.5 text-[11px] font-medium text-amber-900 dark:border-amber-400/30 dark:bg-amber-500/10 dark:text-amber-200">
            {authed
              ? data.role === "admin"
                ? "管理员会话"
                : "已认证成员"
              : "受邀访问模式"}
          </span>
        </div>

        <div className="grid grid-cols-3 gap-2.5">
          <div className="rounded-xl border border-[var(--line)] bg-[var(--paper)]/70 p-3">
            <p className="text-[11px] text-[var(--ink-3)]">共享节点</p>
            <p className="tabular mt-1 text-xl font-bold text-[var(--accent)]">
              {data.nodeCount}
            </p>
          </div>
          <div className="rounded-xl border border-[var(--line)] bg-[var(--paper)]/70 p-3">
            <p className="text-[11px] text-[var(--ink-3)]">覆盖地区</p>
            <p className="tabular mt-1 text-xl font-bold text-[var(--ink)]">
              {regionCount}
            </p>
          </div>
          <div className="rounded-xl border border-[var(--line)] bg-[var(--paper)]/70 p-3">
            <p className="text-[11px] text-[var(--ink-3)]">输出格式</p>
            <p className="tabular mt-1 text-xl font-bold text-[var(--ink)]">
              {data.formatCount}
            </p>
          </div>
        </div>

        {data.poolShowcase?.pool_reachable && showcaseLatency.hasCurated ? (
          <div
            data-landing-curated-latency
            className="flex flex-wrap items-center justify-between gap-2 rounded-xl border border-[var(--line)] bg-[var(--paper)]/70 px-3 py-2 text-xs"
          >
            <span className="flex items-center gap-1.5 font-medium text-[var(--ink-2)]">
              <UiIcon name="zap" size={13} className="text-[var(--ok)]" />
              <span>精选 P50 中位延迟</span>
            </span>
            <span className="tabular font-mono-code font-semibold text-[var(--ink)]">
              {fmtLatencyMs(showcaseLatency.p50)}
              <span className="ml-2 text-[11px] font-normal text-[var(--ink-3)]">
                P90 {fmtLatencyMs(showcaseLatency.p90)} · 均值 {fmtLatencyMs(showcaseLatency.avg)}
              </span>
            </span>
          </div>
        ) : null}

        <div>
          <div className="mb-2 flex items-center justify-between text-[11px] text-[var(--ink-3)]">
            <span>区域节点分布</span>
            <span>实时同步自订阅池</span>
          </div>
          {regionCount > 0 ? (
            <div className="grid grid-cols-2 gap-2">
              {data.regions.slice(0, 6).map((item) => (
                <div
                  key={item.region}
                  className="flex items-center justify-between rounded-lg border border-[var(--line)] bg-[var(--paper)]/65 px-2.5 py-1.5 text-xs"
                >
                  <span className="flex min-w-0 items-center gap-1.5 truncate text-[var(--ink)]">
                    <UiIcon name="globe" size={12} className="shrink-0 text-amber-600 dark:text-amber-400" />
                    <span className="truncate">{item.region}</span>
                  </span>
                  <span className="tabular ml-2 shrink-0 font-mono-code text-[11px] text-[var(--accent)]">
                    {item.count}
                  </span>
                </div>
              ))}
            </div>
          ) : (
            <p className="rounded-lg border border-[var(--line)] bg-[var(--paper)]/65 px-3 py-2 text-xs text-[var(--ink-3)]">
              暂无已发布区域节点
            </p>
          )}
        </div>

        <div className="space-y-2 border-t border-[var(--line)] pt-3.5">
          <div className="flex flex-wrap items-center gap-1.5">
            <span className="text-[11px] text-[var(--ink-3)]">?fmt= 协议导出：</span>
            {SUPPORTED_FORMATS.map((fmt) => (
              <span
                key={fmt}
                className="font-mono-code rounded-md border border-[var(--line)] bg-[var(--paper)]/65 px-1.5 py-0.5 text-[10px] text-[var(--ink-2)]"
              >
                {fmt}
              </span>
            ))}
          </div>
          <p className="flex items-center gap-1.5 text-[11px] text-[var(--ink-3)]">
            <UiIcon name="shield" size={12} className="shrink-0 text-amber-600 dark:text-amber-400" />
            <span>
              {authed
                ? "当前会话已通过受邀鉴权，可前往控制台管理订阅与设备导入。"
                : "订阅令牌与客户端下载仅对已登录受邀用户开放。"}
            </span>
          </p>
        </div>
      </div>
    </LiquidGlass>
  );

  return (
    <PublicShell role={data.role} logoutCsrf={data.logoutCsrf} activeHref="/">
      <div className="space-y-12 sm:space-y-14">
        {/* Open Refractive Glass Monolith Hero Stage */}
        <section
          data-hero-stage
          aria-label="服务概览"
          className="relative overflow-hidden rounded-3xl border border-[var(--line-2)] bg-[var(--surface)]/45 dark:bg-stone-950/35 text-[var(--ink)] mc-glass-stage"
        >
          <div
            aria-hidden="true"
            className="mc-hero-glow pointer-events-none absolute inset-0 z-[1] opacity-35"
          />
          <div
            aria-hidden="true"
            className="pointer-events-none absolute inset-0 z-[1] bg-gradient-to-br from-amber-500/10 via-transparent to-orange-500/10"
          />
          <div
            aria-hidden="true"
            className="pointer-events-none absolute inset-x-0 top-0 z-[1] h-px bg-gradient-to-r from-transparent via-amber-500/55 to-transparent"
          />

          <div className="relative z-10 grid grid-cols-1 items-center gap-8 px-6 py-10 sm:px-10 sm:py-14 lg:grid-cols-[minmax(0,1.02fr)_minmax(340px,0.98fr)] lg:gap-10 lg:px-12 lg:py-16">
            {/* Left Editorial Column */}
            <div className="select-text">
              <span className="inline-flex items-center gap-1.5 rounded-full border border-amber-600/30 bg-amber-500/12 px-3 py-1 text-[11px] font-semibold tracking-wide text-amber-900 dark:border-amber-400/30 dark:bg-amber-500/10 dark:text-amber-200">
                <UiIcon name="sparkles" size={12} className="text-amber-600 dark:text-amber-400" />
                <span>受邀制 · 与 3x-ui 逐字节对齐</span>
              </span>

              <h1 className="font-serif-display mt-5 text-3xl font-semibold tracking-tight text-[var(--ink)] sm:text-5xl sm:leading-[1.12]">
                私有节点矩阵，
                <span className="bg-gradient-to-r from-orange-700 via-amber-600 to-orange-500 dark:from-amber-200 dark:via-orange-300 dark:to-amber-400 bg-clip-text text-transparent">
                  逐字节同步交付
                </span>
              </h1>

              <p className="mt-4 max-w-xl text-sm leading-relaxed text-[var(--ink-2)] sm:text-base">
                受邀制节点订阅，配置下载与节点现状都在统一控制台内闭环管理。同一套节点与分流规则，客户端按周期自动更新。
              </p>

              <div className="mt-7 flex flex-wrap items-center gap-3">
                <button
                  type="button"
                  onClick={() => navigateTo(authed ? "/dashboard" : "/login")}
                  className="inline-flex items-center gap-2 rounded-xl bg-gradient-to-r from-amber-500 to-orange-600 px-5 py-2.5 text-xs font-semibold text-white shadow-lg transition-all hover:from-amber-400 hover:to-orange-500 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-amber-400 focus-visible:ring-offset-2 focus-visible:ring-offset-[var(--paper-solid)] dark:from-amber-400 dark:to-orange-500 dark:text-stone-950 dark:hover:from-amber-300 dark:hover:to-orange-400 sm:text-sm"
                >
                  <UiIcon name={authed ? "user" : "log-in"} size={15} />
                  <span>{authed ? "进入用户中心" : "立即登录"}</span>
                </button>

                <button
                  type="button"
                  onClick={() => navigateTo("/docs")}
                  className="inline-flex items-center gap-2 rounded-xl border border-[var(--line-2)] bg-[var(--surface)]/70 mc-glass px-5 py-2.5 text-xs font-semibold text-[var(--ink)] transition-colors hover:border-[var(--accent)] hover:bg-[var(--surface)] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-amber-400 sm:text-sm"
                >
                  <UiIcon name="book-open" size={15} className="text-amber-600 dark:text-amber-300" />
                  <span>接入文档</span>
                </button>

                <button
                  type="button"
                  onClick={() => navigateTo(data.role === "admin" ? "/admin?tab=showcase" : "/ippool")}
                  className="inline-flex items-center gap-2 rounded-xl border border-[var(--line-2)] bg-[var(--surface)]/70 mc-glass px-5 py-2.5 text-xs font-semibold text-[var(--ink)] transition-colors hover:border-[var(--accent)] hover:bg-[var(--surface)] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-amber-400 sm:text-sm"
                >
                  <UiIcon name="activity" size={15} className="text-amber-600 dark:text-amber-300" />
                  <span>查看实时数据看板</span>
                </button>
              </div>

              {authed ? (
                <div className="mt-5 flex flex-wrap items-center gap-2.5">
                  <a
                    href="/clients"
                    className="inline-flex items-center gap-1.5 rounded-lg border border-[var(--line)] bg-[var(--surface)]/65 mc-glass px-3 py-1.5 text-xs font-medium text-[var(--ink-2)] transition-colors hover:border-[var(--accent)] hover:text-[var(--ink)] hover:no-underline"
                  >
                    <UiIcon name="download" size={13} className="text-amber-600 dark:text-amber-300" />
                    <span>下载客户端</span>
                  </a>
                  <a
                    href="/nodes"
                    className="inline-flex items-center gap-1.5 rounded-lg border border-[var(--line)] bg-[var(--surface)]/65 mc-glass px-3 py-1.5 text-xs font-medium text-[var(--ink-2)] transition-colors hover:border-[var(--accent)] hover:text-[var(--ink)] hover:no-underline"
                  >
                    <UiIcon name="activity" size={13} className="text-amber-600 dark:text-amber-300" />
                    <span>节点现状</span>
                  </a>
                </div>
              ) : (
                <p className="mt-5 text-xs text-[var(--ink-3)]">
                  未获取受邀账号？联系分享者获取登录凭据。
                </p>
              )}

              <ul className="mt-6 flex flex-wrap gap-x-5 gap-y-2 border-t border-[var(--line)] pt-5">
                {[
                  "3x-ui 逐字节流量与到期同步",
                  `${data.formatCount} 种订阅格式 (?fmt=) 自适应`,
                  "网关探测剔除不可达节点",
                ].map((item) => (
                  <li key={item} className="flex items-center gap-1.5 text-xs text-[var(--ink-2)]">
                    <UiIcon name="check" size={13} className="shrink-0 text-amber-600 dark:text-amber-400" />
                    <span>{item}</span>
                  </li>
                ))}
              </ul>
            </div>

            {/* Right Interactive 3D Dot-Matrix Globe Showcase */}
            <div className="flex w-full flex-col items-center justify-center">
              <div className="mb-2 flex flex-wrap items-center justify-center gap-2">
                <span className="inline-flex items-center gap-1.5 rounded-full border border-amber-600/30 bg-amber-500/12 px-2.5 py-0.5 text-[11px] font-medium text-amber-900 dark:border-amber-400/30 dark:bg-amber-500/10 dark:text-amber-200">
                  <span
                    aria-hidden="true"
                    className="h-1.5 w-1.5 rounded-full bg-amber-500 dark:bg-amber-400"
                  />
                  <span>全球节点拓扑地球</span>
                </span>
                {activeRegion && (
                  <span className="tabular font-mono-code rounded-full border border-[var(--line)] bg-[var(--surface)]/75 px-2.5 py-0.5 text-[11px] font-medium text-[var(--ink-2)] mc-glass">
                    {activeRegion.meta.code} {activeRegion.region} · {activeRegion.count} 节点
                  </span>
                )}
              </div>
              <ClashNodeGlobe
                mappedRegions={partitioned.mapped}
                selectedRegion={activeRegion?.region ?? null}
                hoveredRegion={hoveredRegion}
                focusTarget={focusTarget}
                showArcs={showArcs}
                onSelect={handleRegionPick}
                onHover={setHoveredRegion}
                onToggleArcs={() => setShowArcs((prev) => !prev)}
                onResetView={handleResetView}
              />
            </div>
          </div>
        </section>

        {/* Service KPIs Band (Strictly Real Bootstrap Metrics) */}
        <section aria-label="服务核心指标">
          <StatsBand
            stats={
              data.poolShowcase?.pool_reachable
                ? [
                    {
                      value: <AnimatedCounter target={data.nodeCount} duration={900} />,
                      label: "当前分享节点",
                      note:
                        data.poolShowcase.share_export.limit > 0
                          ? `Clash 精选出口 ${data.poolShowcase.share_export.count} / ${data.poolShowcase.share_export.limit} · 实时同步`
                          : `Clash 精选出口 ${data.poolShowcase.share_export.count} 条（全量达标） · 实时同步`,
                    },
                    {
                      value: (
                        <AnimatedCounter
                          target={data.poolShowcase.pool_health.healthy_nodes}
                          duration={900}
                        />
                      ),
                      label: "全池健康出口",
                      note: `底池容量 ${data.poolShowcase.pool_health.total_nodes} · 健康率 ${Math.round(data.poolShowcase.pool_health.health_rate_pct)}%`,
                    },
                    {
                      value: (
                        <AnimatedCounter
                          target={Math.max(regionCount, data.poolShowcase.region_count)}
                          duration={900}
                        />
                      ),
                      label: "覆盖地区",
                      note: showcaseLatency.hasCurated
                        ? `精选 P50 ${fmtLatencyMs(showcaseLatency.p50)} · P90 ${fmtLatencyMs(showcaseLatency.p90)}`
                        : showcaseLatency.avg != null
                          ? `全池平均探测延迟 ${Math.round(showcaseLatency.avg)} ms`
                          : "按节点地区标签自动归类",
                    },
                    {
                      value: <AnimatedCounter target={data.formatCount} duration={900} />,
                      label: "订阅输出格式",
                      note: "Clash / Sing-Box / Surge / QX / URI",
                    },
                  ]
                : [
                    {
                      value: <AnimatedCounter target={data.nodeCount} duration={900} />,
                      label: "当前分享节点",
                      note: "实时与订阅输出池保持同步",
                    },
                    {
                      value: <AnimatedCounter target={regionCount} duration={900} />,
                      label: "覆盖地区",
                      note: "按节点地区标签自动归类",
                    },
                    {
                      value: <AnimatedCounter target={data.formatCount} duration={900} />,
                      label: "订阅输出格式",
                      note: "Clash / Sing-Box / Surge / QX / URI",
                    },
                    {
                      value: <AnimatedCounter target={clientCount} duration={900} />,
                      label: "适配主流客户端",
                      note: "桌面与移动端全平台兼容",
                    },
                  ]
            }
          />
        </section>

        {/* Architectural Capabilities Bento */}
        <section id="features" className="scroll-mt-20">
          <BentoFeatureGrid
            title="架构特性与分发链路"
            description="围绕逐字节对齐、多端转换与可观测节点池打造的受邀制分发体系。"
            tiles={bentoTiles}
            onTileClick={handleTileClick}
            className="!border-[var(--line)] !bg-[var(--surface-2)]/45"
          />
        </section>

        {/* Region Matrix Section (Interactive 3D Globe + Tilted SpotlightGlareCard Grid) */}
        <section id="regions" className="scroll-mt-20 space-y-5">
          <div className="flex flex-wrap items-end justify-between gap-3">
            <div>
              <h2 className="font-serif-display text-xl font-semibold tracking-tight text-[var(--ink)] sm:text-2xl">
                覆盖地区与节点分布矩阵
              </h2>
              <p className="mt-1 text-xs leading-relaxed text-[var(--ink-2)] sm:text-sm">
                按节点所属地区实时统计，同一套策略组与分流规则覆盖全平台客户端。
              </p>
            </div>
            <Tag
              tone="amber"
              size="md"
              label={`共 ${regionCount} 个地区 · ${data.nodeCount} 个节点`}
              icon="globe"
            />
          </div>

          <ClashGlobeSection
            partitioned={partitioned}
            totalNodes={data.nodeCount}
            authed={authed}
            focusZone={focusZone}
            activeRegion={activeRegion}
            onZoneChange={handleZoneChange}
            onSelectRegion={handleRegionPick}
            asideSlot={liveOverviewCard}
          />

          {regionCount > 0 ? (
            <div className="grid grid-cols-1 gap-3.5 sm:grid-cols-2 lg:grid-cols-3">
              {data.regions.map((item) => {
                const sharePct =
                  totalNodes > 0 ? Math.min(100, Math.round((item.count / totalNodes) * 100)) : 0;
                const isMapped = resolveClashGeo(item.region, item.flag) !== null;
                const isSelected = selectedRegion === item.region;
                return (
                  <SpotlightGlareCard
                    key={item.region}
                    enableTilt
                    maxTilt={5}
                    glareOpacity={0.22}
                    onClick={isMapped ? () => setSelectedRegion(item.region) : undefined}
                    className={`!rounded-2xl ${
                      isMapped ? "cursor-pointer" : ""
                    } ${
                      isSelected
                        ? "!border-[var(--accent)] ring-1 ring-[var(--accent)]/40"
                        : ""
                    }`}
                  >
                    <div className="select-text flex h-full flex-col justify-between gap-3 p-5">
                      <div className="flex items-start justify-between gap-2">
                        <div className="flex items-center gap-2">
                          <span className="flex h-8 w-8 items-center justify-center rounded-xl bg-[var(--accent-wash)] text-[var(--accent)]">
                            <UiIcon name="globe" size={16} />
                          </span>
                          <div>
                            <h3 className="text-sm font-semibold text-[var(--ink)]">
                              {item.region}
                            </h3>
                            <p className="text-[11px] text-[var(--ink-3)]">
                              区域策略组自动归类
                            </p>
                          </div>
                        </div>
                        <Tag
                          tone="amber"
                          size="sm"
                          label={`${item.count} 节点`}
                        />
                      </div>

                      <div className="space-y-1.5">
                        <div className="flex items-center justify-between text-[11px] text-[var(--ink-2)]">
                          <span>节点池占比</span>
                          <span className="tabular font-mono-code font-semibold text-[var(--ink)]">
                            {sharePct}%
                          </span>
                        </div>
                        <div className="h-1.5 w-full overflow-hidden rounded-full bg-[var(--surface-2)]">
                          <div
                            className="h-full rounded-full bg-[var(--accent)] transition-all"
                            style={{ width: `${sharePct}%` }}
                          />
                        </div>
                      </div>
                    </div>
                  </SpotlightGlareCard>
                );
              })}
            </div>
          ) : (
            <SpotlightGlareCard glareOpacity={0.18} className="!rounded-2xl">
              <div className="p-6 text-center text-xs text-[var(--ink-3)]">
                暂无可展示的地区分布信息。
              </div>
            </SpotlightGlareCard>
          )}
        </section>

        {/* Onboarding Stepper */}
        <section
          id="how-it-works"
          className="scroll-mt-20 rounded-2xl border border-[var(--line)] bg-[var(--surface)]/80 mc-glass-card p-6 shadow-[var(--shadow)] sm:p-7"
        >
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div>
              <h2 className="font-serif-display text-xl font-semibold tracking-tight text-[var(--ink)]">
                受邀接入流程
              </h2>
              <p className="mt-1 text-xs text-[var(--ink-2)]">
                从账号登录到自动周期同步，全程零手工录入节点。
              </p>
            </div>
            <Tag tone="amber" size="sm" label="4 步上手" icon="layers" />
          </div>

          <div className="mt-6 overflow-x-auto pb-1">
            <Stepper
              steps={onboardingSteps}
              current={authed ? 3 : 1}
              className="min-w-[540px]"
            />
          </div>
        </section>

        {/* Supported Clients LogoCloud */}
        {clientCount > 0 && (
          <LogoCloud
            kicker="适配主流代理客户端"
            logos={data.clients.map((name) => ({ name }))}
          />
        )}
      </div>
    </PublicShell>
  );
};

export default LandingPage;
