import React, { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { PoolConsoleShell, type IpPoolSectionId } from "../layout/PoolConsoleShell";
import { PageHeader, type PageHeaderAction } from "../components/awesome-ui/PageHeader";
import { StatCard } from "../components/awesome-ui/StatCard";
import { AnimatedCounter } from "../components/awesome-ui/AnimatedCounter";
import { HealthDonutStats, type HealthDonutSlice, type HealthDonutStatsProps } from "../components/awesome-ui/HealthDonutStats";
import { SegmentBreakdownBars } from "../components/awesome-ui/SegmentBreakdownBars";
import { MetricStrip } from "../components/awesome-ui/MetricStrip";
import { RankList } from "../components/awesome-ui/RankList";
import StatusCountTabs from "../components/awesome-ui/StatusCountTabs";
import { Tag, type TagTone } from "../components/awesome-ui/Tag";
import { ToggleSwitch } from "../components/awesome-ui/ToggleSwitch";
import LiveTailLogConsole, { type TailLogLine } from "../components/awesome-ui/LiveTailLogConsole";
import { AlertBanner } from "../components/awesome-ui/AlertBanner";
import { EmptyState } from "../components/awesome-ui/EmptyState";
import { Pagination } from "../components/awesome-ui/Pagination";
import { ConfirmDialog } from "../components/awesome-ui/ConfirmDialog";
import { UiIcon } from "../components/awesome-ui/UiIcon";
import {
  EditSubscriptionDrawer,
  ImportSubscriptionDrawer,
} from "../components/ippool/SubscriptionDrawers";
import { useToast } from "../lib/toast";
import { fmtBytes, fmtDate } from "../lib/format";
import type {
  IpPoolBootstrap,
  PoolAdminOverview,
  PoolManageNode,
  SubscriptionPreflightResult,
  SubscriptionSource,
} from "../types/ippool";

export interface IpPoolPageProps {
  data: IpPoolBootstrap;
}

type SubFilterBucket = "all" | "enabled" | "warning" | "disabled";

interface BatchProbeSummary {
  probed: number;
  ok_count: number;
  failed_count: number;
  expired_slots: number[];
  dead_slots: number[];
  auto_disabled_slots: number[];
  checked_at: string;
}

interface PendingConfirm {
  title: string;
  description: string;
  confirmText: string;
  tone: "danger" | "warning" | "default";
  requireText?: string;
  run: () => Promise<void>;
}

const REGION_LABEL: Record<string, string> = {
  hk: "HK · 香港",
  jp: "JP · 日本",
  sg: "SG · 新加坡",
  tw: "TW · 台湾",
  kr: "KR · 韩国",
  "us-west": "US-W · 美西",
  "us-east": "US-E · 美东",
  us: "US · 美国",
  de: "DE · 德国",
  gb: "GB · 英国",
  nl: "NL · 荷兰",
  fr: "FR · 法国",
  ca: "CA · 加拿大",
  au: "AU · 澳大利亚",
  in: "IN · 印度",
  cn: "CN · 中国",
  misc: "MISC · 其他",
  global: "GLOBAL · 全局",
};

function labelRegion(reg: string): string {
  const key = (reg || "").toLowerCase();
  return REGION_LABEL[key] || key.toUpperCase();
}

function formatDuration(seconds: number | undefined): string {
  const val = Number(seconds || 0);
  if (!val) return "—";
  if (val >= 86400) return `${Math.round(val / 86400)} 天`;
  if (val >= 3600) return `${Math.round(val / 3600)} 小时`;
  if (val >= 60) return `${Math.round(val / 60)} 分钟`;
  return `${val} 秒`;
}

function classifyLogLevel(line: string): TailLogLine["level"] {
  const upper = line.toUpperCase();
  if (upper.includes("FAIL") || upper.includes("ERROR") || upper.includes("DEAD")) return "error";
  if (upper.includes("WARN") || upper.includes("FROZEN") || upper.includes("SKIP") || upper.includes("SUSPECT")) return "warn";
  if (upper.includes("DEPLOYED") || upper.includes("SUCCEEDED") || upper.includes("REVIVED")) return "success";
  return "info";
}

function statusTone(status: string): TagTone {
  switch ((status || "").toLowerCase()) {
    case "healthy":
    case "alive":
      return "emerald";
    case "degraded":
    case "half_open":
    case "suspect":
      return "amber";
    case "dead":
      return "rose";
    default:
      return "neutral";
  }
}

async function apiJson<T>(
  url: string,
  csrf: string,
  init?: RequestInit & { jsonBody?: unknown }
): Promise<T> {
  const headers: Record<string, string> = {
    Accept: "application/json",
  };
  if (csrf) headers["X-CSRF-Token"] = csrf;
  let body: BodyInit | undefined = init?.body ?? undefined;
  if (init?.jsonBody !== undefined) {
    headers["Content-Type"] = "application/json";
    body = JSON.stringify(init.jsonBody);
  }
  const resp = await fetch(url, {
    credentials: "same-origin",
    ...init,
    headers: { ...headers, ...(init?.headers as Record<string, string> | undefined) },
    body,
  });
  const text = await resp.text();
  let parsed: Record<string, unknown> = {};
  try {
    parsed = text ? (JSON.parse(text) as Record<string, unknown>) : {};
  } catch {
    parsed = {};
  }
  if (!resp.ok) {
    const msg =
      (typeof parsed.detail === "string" && parsed.detail) ||
      (typeof parsed.error === "string" && parsed.error) ||
      `请求失败 (${resp.status})`;
    throw new Error(msg);
  }
  return parsed as T;
}

export const IpPoolPage: React.FC<IpPoolPageProps> = ({ data }) => {
  const [section, setSection] = useState<IpPoolSectionId>("overview");
  const [overview, setOverview] = useState<PoolAdminOverview>(data.overview);

  const subWarningCount = overview.subscriptions?.summary.warning_sources || 0;
  const runningJobFlag = Boolean(overview.jobs?.running);

  return (
    <PoolConsoleShell
      activeSection={section}
      onSectionChange={setSection}
      warningCount={subWarningCount}
      runningJob={runningJobFlag}
      logoutCsrf={data.logoutCsrf}
      actor={data.actor}
    >
      <IpPoolContent
        data={data}
        section={section}
        setSection={setSection}
        overview={overview}
        setOverview={setOverview}
        runningJobFlag={runningJobFlag}
      />
    </PoolConsoleShell>
  );
};

interface IpPoolContentProps {
  data: IpPoolBootstrap;
  section: IpPoolSectionId;
  setSection: React.Dispatch<React.SetStateAction<IpPoolSectionId>>;
  overview: PoolAdminOverview;
  setOverview: React.Dispatch<React.SetStateAction<PoolAdminOverview>>;
  runningJobFlag: boolean;
}

const IpPoolContent: React.FC<IpPoolContentProps> = ({
  data,
  section,
  setSection,
  overview,
  setOverview,
  runningJobFlag,
}) => {
  const { pushToast } = useToast();
  const [reloading, setReloading] = useState(false);

  // Subscription filters & drawers
  const [subBucket, setSubBucket] = useState<SubFilterBucket>("all");
  const [subQuery, setSubQuery] = useState("");
  const [importOpen, setImportOpen] = useState(false);
  const [editingSource, setEditingSource] = useState<SubscriptionSource | null>(null);
  const [mutating, setMutating] = useState(false);
  const [probingSlot, setProbingSlot] = useState<number | null>(null);
  const [batchProbing, setBatchProbing] = useState(false);
  const [batchReport, setBatchReport] = useState<BatchProbeSummary | null>(null);
  const [logMode, setLogMode] = useState<"job" | "cron">("job");

  // Nodes / Share governance state
  const [nodes, setNodes] = useState<PoolManageNode[]>([]);
  const [nodesTotal, setNodesTotal] = useState(0);
  const [nodesPage, setNodesPage] = useState(1);
  const [nodesTotalPages, setNodesTotalPages] = useState(1);
  const [nodesLoading, setNodesLoading] = useState(false);
  const [nodeSearch, setNodeSearch] = useState("");
  const [nodeRegion, setNodeRegion] = useState("");
  const [nodeStatus, setNodeStatus] = useState("");
  const [nodePolicy, setNodePolicy] = useState("");
  const [nodeSource, setNodeSource] = useState("");
  const [availableNodeRegions, setAvailableNodeRegions] = useState<string[]>([]);
  const [availableNodeSources, setAvailableNodeSources] = useState<string[]>([]);
  const [updatingNode, setUpdatingNode] = useState<string | null>(null);

  const [pendingConfirm, setPendingConfirm] = useState<PendingConfirm | null>(null);
  const [confirmBusy, setConfirmBusy] = useState(false);

  const refreshOverview = useCallback(async () => {
    setReloading(true);
    try {
      const next = await apiJson<PoolAdminOverview>("/ippool/api/overview", data.csrf);
      setOverview(next);
    } catch (err) {
      pushToast(err instanceof Error ? err.message : "刷新池概览失败", "error");
    } finally {
      setReloading(false);
    }
  }, [data.csrf, pushToast]);

  const loadNodes = useCallback(
    async (targetPage = nodesPage) => {
      setNodesLoading(true);
      try {
        const params = new URLSearchParams({
          page: String(targetPage),
          page_size: "20",
        });
        if (nodeSearch.trim()) params.set("q", nodeSearch.trim());
        if (nodeRegion) params.set("region", nodeRegion);
        if (nodeStatus) params.set("status", nodeStatus);
        if (nodePolicy) params.set("policy", nodePolicy);
        if (nodeSource) params.set("source", nodeSource);
        const res = await apiJson<{
          total: number;
          page: number;
          total_pages: number;
          regions: string[];
          sources: string[];
          items: PoolManageNode[];
        }>(`/ippool/api/nodes?${params.toString()}`, data.csrf);
        setNodes(res.items || []);
        setNodesTotal(Number(res.total || 0));
        setNodesPage(Number(res.page || 1));
        setNodesTotalPages(Number(res.total_pages || 1));
        setAvailableNodeRegions(res.regions || []);
        setAvailableNodeSources(res.sources || []);
      } catch (err) {
        pushToast(err instanceof Error ? err.message : "加载节点列表失败", "error");
      } finally {
        setNodesLoading(false);
      }
    },
    [data.csrf, nodePolicy, nodeRegion, nodeSearch, nodeSource, nodeStatus, nodesPage, pushToast]
  );

  // Lazy-load node table when entering share governance tab or changing filters
  useEffect(() => {
    if (section === "share") {
      void loadNodes(nodesPage);
    }
  }, [section, nodesPage, nodeRegion, nodeStatus, nodePolicy, nodeSource, loadNodes]);

  // Poll job progress every 3s when a refresh job is active
  const wasRunningRef = useRef(runningJobFlag);
  useEffect(() => {
    if (!runningJobFlag) {
      if (wasRunningRef.current) {
        wasRunningRef.current = false;
        void refreshOverview();
      }
      return;
    }
    wasRunningRef.current = true;
    const timer = window.setInterval(() => {
      void apiJson<PoolAdminOverview>("/ippool/api/overview", data.csrf)
        .then((next) => setOverview(next))
        .catch(() => undefined);
    }, 3000);
    return () => window.clearInterval(timer);
  }, [runningJobFlag, data.csrf, refreshOverview]);

  const summary = overview.summary;
  const subsData = overview.subscriptions;
  const jobsData = overview.jobs;
  const sources = subsData?.sources || [];
  const availableRelays = subsData?.available_relays || [];
  const policy = subsData?.maintenance_policy;
  const canManage = overview.can_manage;

  const totalNodes = summary?.pool_health.total_nodes || 0;
  const healthyNodes = summary?.pool_health.by_status?.healthy || 0;
  const degradedNodes =
    (summary?.pool_health.by_status?.degraded || 0) +
    (summary?.pool_health.by_status?.half_open || 0);
  const deadNodes = summary?.pool_health.by_status?.dead || 0;
  const unmanagedNodes =
    (summary?.pool_health.by_status?.unprobed || 0) +
    (summary?.pool_health.by_status?.disabled || 0);
  const healthPct = totalNodes > 0 ? Math.round((healthyNodes / totalNodes) * 100) : 0;

  const subWarningCount = subsData?.summary.warning_sources || 0;

  const donutCards = useMemo<HealthDonutStatsProps["cards"]>(() => {
    if (!summary) return [];
    const poolSlices: HealthDonutSlice[] = [
      { label: "健康可用", value: healthyNodes, tone: "emerald" },
      { label: "降级/半开", value: degradedNodes, tone: "amber" },
      { label: "探测死亡", value: deadNodes, tone: "rose" },
      { label: "禁用/待检", value: unmanagedNodes, tone: "zinc" },
    ];
    const sh = summary.pool_health.share_mapped || {};
    const shareSlices: HealthDonutSlice[] = [
      { label: "Alive (可用)", value: sh.alive || 0, tone: "emerald" },
      { label: "Suspect (观察)", value: sh.suspect || 0, tone: "amber" },
      { label: "Dead (熔断)", value: sh.dead || 0, tone: "rose" },
      { label: "Unmanaged", value: sh.unmanaged || 0, tone: "zinc" },
    ];
    const egressEntries = Object.entries(summary.egress_types || {}).sort((a, b) => b[1] - a[1]);
    const tones: HealthDonutSlice["tone"][] = ["indigo", "emerald", "amber", "zinc"];
    const egressSlices: HealthDonutSlice[] = egressEntries.slice(0, 4).map(([k, v], i) => ({
      label: k,
      value: v,
      tone: tones[i % tones.length],
    }));
    return [
      {
        title: "IP-Pool 6 态健康分布",
        caption: `全池共 ${totalNodes} 个节点`,
        slices: poolSlices,
        action: { label: "进入共享导出治理", onClick: () => setSection("share") },
      },
      {
        title: "Share 4 态映射视角",
        caption: `mode=share 已导出 ${summary.share_export.count} 条`,
        slices: shareSlices,
        action: { label: "查看巡检调度", onClick: () => setSection("automation") },
      },
      {
        title: "出口类型分布",
        caption: `Tier: standard ${summary.tiers?.standard || 0} / premium ${summary.tiers?.premium || 0}`,
        slices: egressSlices.length ? egressSlices : ([{ label: "暂无", value: 0, tone: "zinc" }] as HealthDonutSlice[]),
        action: { label: "管理订阅源", onClick: () => setSection("subscriptions") },
      },
    ];
  }, [summary, totalNodes, healthyNodes, degradedNodes, deadNodes, unmanagedNodes]);

  const regionBars = useMemo(() => {
    if (!summary) return [];
    return Object.entries(summary.regions || {})
      .sort((a, b) => b[1].total - a[1].total)
      .slice(0, 10)
      .map(([reg, stat]) => ({
        label: labelRegion(reg),
        value: stat.total,
        unit: "个",
        tone: (stat.healthy > 0 ? "indigo" : "amber") as "indigo" | "amber",
      }));
  }, [summary]);

  const regionRank = useMemo(() => {
    if (!summary) return [];
    return Object.entries(summary.regions || {})
      .filter(([, s]) => s.healthy > 0)
      .sort((a, b) => b[1].healthy - a[1].healthy)
      .slice(0, 10)
      .map(([reg, stat]) => ({
        label: `${labelRegion(reg)} · ${stat.healthy}/${stat.total} 健康`,
        value: stat.avg_latency_ms != null ? `${Math.round(stat.avg_latency_ms)} ms` : "—",
        ratio: stat.healthy,
        icon: "globe" as const,
      }));
  }, [summary]);

  const filteredSources = useMemo(() => {
    const q = subQuery.trim().toLowerCase();
    return sources.filter((src) => {
      const hasWarning = src.enabled && (src.fail_streak > 0 || src.last_probe?.ok === false);
      if (subBucket === "enabled" && !src.enabled) return false;
      if (subBucket === "disabled" && src.enabled) return false;
      if (subBucket === "warning" && !hasWarning) return false;
      if (!q) return true;
      return (
        src.label.toLowerCase().includes(q) ||
        src.env_key.toLowerCase().includes(q) ||
        src.url_masked.toLowerCase().includes(q) ||
        src.notes.toLowerCase().includes(q) ||
        src.relay.toLowerCase().includes(q) ||
        src.region_override.toLowerCase().includes(q)
      );
    });
  }, [sources, subBucket, subQuery]);

  const logLines = useMemo<TailLogLine[]>(() => {
    const rawLines =
      logMode === "cron"
        ? jobsData?.cron_log_tail || []
        : jobsData?.active_job?.log_lines || jobsData?.jobs?.[0]?.log_lines || [];
    return rawLines.map((msg) => ({
      level: classifyLogLevel(msg),
      message: msg,
      source: logMode === "cron" ? "cron" : jobsData?.active_job?.target || "job",
    }));
  }, [jobsData, logMode]);

  // Action handlers
  const handlePreflight = async (url: string) => {
    return await apiJson<SubscriptionPreflightResult>("/ippool/api/subscriptions/preflight", data.csrf, {
      method: "POST",
      jsonBody: { url },
    });
  };

  const handleImport = async (payload: {
    url: string;
    label: string;
    notes: string;
    relay: string;
    region_override: string;
    enabled: boolean;
    allow_duplicate: boolean;
    trigger_refresh: boolean;
    preflight: SubscriptionPreflightResult | null;
  }) => {
    setMutating(true);
    try {
      const res = await apiJson<{ source: SubscriptionSource; job?: { id?: string; status?: string } }>(
        "/ippool/api/subscriptions",
        data.csrf,
        { method: "POST", jsonBody: payload }
      );
      setImportOpen(false);
      pushToast(
        `已导入 ${res.source.env_key}` + (res.job?.id ? "，后台刷新任务已启动" : ""),
        "success"
      );
      if (res.job?.id) setSection("automation");
      await refreshOverview();
    } finally {
      setMutating(false);
    }
  };

  const handleEditSave = async (
    slot: number,
    payload: {
      label: string;
      notes: string;
      relay: string;
      region_override: string;
      enabled: boolean;
      url?: string;
    }
  ) => {
    setMutating(true);
    try {
      await apiJson(`/ippool/api/subscriptions/${slot}/update`, data.csrf, {
        method: "POST",
        jsonBody: payload,
      });
      setEditingSource(null);
      pushToast(`SUB${slot} 配置已更新`, "success");
      await refreshOverview();
    } finally {
      setMutating(false);
    }
  };

  const handleToggleEnabled = async (src: SubscriptionSource, nextEnabled: boolean) => {
    try {
      await apiJson(`/ippool/api/subscriptions/${src.slot}/update`, data.csrf, {
        method: "POST",
        jsonBody: { enabled: nextEnabled },
      });
      pushToast(`${src.env_key} 已${nextEnabled ? "启用" : "停用"}`, "info");
      await refreshOverview();
    } catch (err) {
      pushToast(err instanceof Error ? err.message : "切换状态失败", "error");
    }
  };

  const handleProbeSlot = async (src: SubscriptionSource) => {
    setProbingSlot(src.slot);
    try {
      const res = await apiJson<{ preflight: SubscriptionPreflightResult }>(
        `/ippool/api/subscriptions/${src.slot}/probe`,
        data.csrf,
        { method: "POST", jsonBody: {} }
      );
      pushToast(
        res.preflight.ok
          ? `${src.env_key} 探测正常 (${res.preflight.valid_count} 个有效节点)`
          : `${src.env_key} 探测异常：${res.preflight.error || "失败"}`,
        res.preflight.ok ? "success" : "warning"
      );
      await refreshOverview();
    } catch (err) {
      pushToast(err instanceof Error ? err.message : "探测失败", "error");
    } finally {
      setProbingSlot(null);
    }
  };

  const runProbeAll = async (autoDisableDead: boolean) => {
    setBatchProbing(true);
    try {
      const res = await apiJson<BatchProbeSummary>("/ippool/api/subscriptions/probe-all", data.csrf, {
        method: "POST",
        jsonBody: { auto_disable_dead: autoDisableDead },
      });
      setBatchReport(res);
      pushToast(
        `全量巡检完成：正常 ${res.ok_count}，异常 ${res.failed_count}` +
          (res.auto_disabled_slots.length ? `，自动停用 ${res.auto_disabled_slots.length} 条` : ""),
        res.failed_count > 0 ? "warning" : "success"
      );
      await refreshOverview();
    } catch (err) {
      pushToast(err instanceof Error ? err.message : "全量巡检失败", "error");
    } finally {
      setBatchProbing(false);
    }
  };

  const handleTriggerRefresh = async (target: "sub" | "overnight") => {
    try {
      await apiJson("/ippool/api/subscriptions/refresh", data.csrf, {
        method: "POST",
        jsonBody: { target, trigger: "ippool_console" },
      });
      setLogMode("job");
      setSection("automation");
      pushToast(target === "overnight" ? "全量 4 池夜间编排已在后台启动" : "动态订阅池刷新已启动", "success");
      await refreshOverview();
    } catch (err) {
      pushToast(err instanceof Error ? err.message : "触发刷新失败", "error");
    }
  };

  const handleTriggerPoolProbe = async (force: boolean) => {
    try {
      const res = await apiJson<{ started?: boolean; coalesced?: boolean; message?: string }>(
        "/ippool/api/pool/probe",
        data.csrf,
        { method: "POST", jsonBody: { force } }
      );
      pushToast(
        res.coalesced ? res.message || "15 秒内已合并去重探活请求" : force ? "已触发全池强制重探 (含 DEAD)" : "已触发全池健康探活",
        "success"
      );
      await refreshOverview();
    } catch (err) {
      pushToast(err instanceof Error ? err.message : "触发全池探活失败", "error");
    }
  };

  const handleSyncPoolFeed = async () => {
    try {
      const res = await apiJson<{ pool_feed?: { count?: number } }>(
        "/ippool/api/pool-feed/sync",
        data.csrf,
        { method: "POST", jsonBody: {} }
      );
      pushToast(`已即时同步 Clash 共享出口缓存 (${res.pool_feed?.count ?? 0} 个节点)`, "success");
      await refreshOverview();
    } catch (err) {
      pushToast(err instanceof Error ? err.message : "同步失败", "error");
    }
  };

  const applySharePolicy = async (nodeName: string, policyVal: "allow" | "deny" | "auto") => {
    setUpdatingNode(nodeName);
    try {
      await apiJson("/ippool/api/nodes/share-policy", data.csrf, {
        method: "POST",
        jsonBody: { name: nodeName, policy: policyVal },
      });
      pushToast(`节点 ${nodeName} 共享策略已切换为 ${policyVal} 并同步缓存`, "success");
      await Promise.all([loadNodes(nodesPage), refreshOverview()]);
    } catch (err) {
      pushToast(err instanceof Error ? err.message : "策略更新失败", "error");
    } finally {
      setUpdatingNode(null);
    }
  };

  const headerActions = useMemo<PageHeaderAction[]>(() => {
    const acts: PageHeaderAction[] = [
      { label: reloading ? "刷新中…" : "重新加载", variant: "secondary", icon: "refresh" },
    ];
    if (canManage) {
      acts.push(
        { label: "刷新动态池", variant: "secondary", icon: "zap" },
        { label: "导入订阅", variant: "primary", icon: "plus" }
      );
    }
    return acts;
  }, [canManage, reloading]);

  const onHeaderAction = (action: PageHeaderAction) => {
    if (action.label.startsWith("重新加载") || action.label.startsWith("刷新中")) {
      void refreshOverview();
    } else if (action.label === "导入订阅") {
      setImportOpen(true);
    } else if (action.label === "刷新动态池") {
      void handleTriggerRefresh("sub");
    }
  };

  return (
    <>
      <div className="space-y-6">
        <PageHeader
          title="IP-Pool 运维控制台"
          description="全局出口池健康度可视化、订阅源自动预检导入、死链淘汰与 Clash mode=share 共享出口联动"
          statusText={overview.pool_reachable ? "控制面在线" : undefined}
          actions={headerActions}
          onAction={onHeaderAction}
        />

        {!overview.pool_reachable ? (
          <AlertBanner
            tone="danger"
            title="IP-Pool 控制面暂不可达"
            description={overview.error || "请检查 ip-pool-core 服务与 SHARE_POOL_API_BASE 配置。"}
          />
        ) : null}

        {!canManage && overview.pool_reachable ? (
          <AlertBanner
            tone="warning"
            title="当前为只读观测模式"
            description="未配置有效的 SHARE_POOL_ADMIN_TOKEN：可查看可视化指标与节点，订阅写入、探活和共享策略修改已锁定。"
          />
        ) : null}

        {/* KPI Row */}
        <section className="grid grid-cols-1 gap-3.5 sm:grid-cols-2 xl:grid-cols-4">
          <StatCard
            label="IP-Pool 健康节点"
            value={
              <span className="inline-flex items-baseline gap-1.5">
                <AnimatedCounter key={healthyNodes} target={healthyNodes} duration={600} />
                <span className="text-sm font-medium text-[var(--ink-3)]">/ {totalNodes}</span>
              </span>
            }
            subtitle={`总健康率 ${healthPct}% · 降级 ${degradedNodes} · 死亡 ${deadNodes}`}
            icon="activity"
          />
          <StatCard
            label="动态订阅源"
            value={
              <span className="inline-flex items-baseline gap-1.5">
                <AnimatedCounter key={subsData?.summary.enabled_sources || 0} target={subsData?.summary.enabled_sources || 0} duration={600} />
                <span className="text-sm font-medium text-[var(--ink-3)]">
                  / {subsData?.summary.total_sources || 0}
                </span>
              </span>
            }
            subtitle={`已纳管 ${subsData?.summary.total_live_nodes || 0} 节点 · 告警 ${subWarningCount} 源`}
            icon="layers"
          />
          <StatCard
            label="Clash 共享导出 (mode=share)"
            value={<AnimatedCounter key={summary?.share_export.count || 0} target={summary?.share_export.count || 0} duration={600} />}
            subtitle={`合格 ${summary?.share_export.qualified || 0} · Generation #${summary?.share_export.generation || 0}`}
            icon="sliders"
          />
          <StatCard
            label="活跃租约与隔离"
            value={<AnimatedCounter key={summary?.bindings.total || 0} target={summary?.bindings.total || 0} duration={600} />}
            subtitle={
              summary?.backbone.reconcile
                ? `对账漂移 ${(summary.backbone.reconcile.drift_ratio * 100).toFixed(2)}% · 隔离 ${summary.quarantines.active_nodes}`
                : `当前隔离节点 ${summary?.quarantines.active_nodes || 0}`
            }
            icon="shield"
          />
        </section>

        {/* SECTION 1: OVERVIEW */}
        {section === "overview" ? (
          <div className="space-y-5">
            {donutCards.length > 0 ? <HealthDonutStats cards={donutCards} /> : null}

            <MetricStrip
              metrics={[
                { label: "共享候选节点", value: summary?.share_export.eligible || 0, icon: "check-circle" },
                { label: "强制放行 (allow)", value: summary?.share_export.share_allow_nodes.length || 0, icon: "thumbs-up" },
                { label: "强制屏蔽 (deny)", value: summary?.share_export.share_deny_nodes.length || 0, icon: "thumbs-down" },
                { label: "本地同步节点", value: Number(overview.local?.pool_feed?.count || 0), icon: "refresh" },
                { label: "Outbox 待上报", value: Number(overview.local?.usage_outbox?.pending_events || 0), icon: "upload" },
              ]}
            />

            <div className="grid grid-cols-1 gap-4 lg:grid-cols-2">
              <SegmentBreakdownBars
                headline={Object.keys(summary?.regions || {}).length}
                headlineUnit="个地区"
                caption="按地理地区统计 IP-Pool 容量分布 (Top 10)"
                items={regionBars}
              />
              <RankList
                title="地区健康可用与平均延迟"
                valueHeader="AVG RTT"
                items={regionRank}
                showRatio
                emptyText="暂无健康地区数据"
              />
            </div>
          </div>
        ) : null}

        {/* SECTION 2: SUBSCRIPTIONS AUTO-IMPORT & MAINTENANCE */}
        {section === "subscriptions" ? (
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
                  onClick={() => void runProbeAll(false)}
                  className="inline-flex items-center gap-1.5 rounded-xl border border-[var(--line-2)] bg-[var(--surface)] px-3 py-1.5 text-xs font-semibold text-[var(--ink)] hover:bg-[var(--surface-2)] disabled:opacity-50"
                >
                  <UiIcon name={batchProbing ? "loader" : "activity"} size={13} className="text-[var(--accent)]" />
                  {batchProbing ? "巡检中…" : "全量巡检"}
                </button>
                <button
                  type="button"
                  disabled={!canManage || batchProbing}
                  onClick={() =>
                    setPendingConfirm({
                      title: "全量巡检并自动清理死链",
                      description: "将并发探测所有已启用的订阅源，并将返回 401/403/404/410、Token 失效或已过期的源自动软停用 (DISABLED_AUTO)。",
                      confirmText: "开始清理巡检",
                      tone: "warning",
                      run: async () => {
                        await runProbeAll(true);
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
                  onClick={() => setImportOpen(true)}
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
                onChange={(id) => setSubBucket(id as SubFilterBucket)}
                tabs={[
                  { id: "all", label: "全部", count: subsData?.summary.total_sources || 0 },
                  { id: "enabled", label: "运行中", count: subsData?.summary.enabled_sources || 0 },
                  { id: "warning", label: "告警", count: subWarningCount },
                  { id: "disabled", label: "已停用", count: subsData?.summary.disabled_sources || 0 },
                ]}
              />
              <div className="rounded-b-2xl border border-[var(--line)] bg-[var(--surface)] mc-glass p-4 shadow-[var(--shadow)] space-y-3">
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
                      onChange={(e) => setSubQuery(e.target.value)}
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
                              onChange={(val) => void handleToggleEnabled(src, val)}
                            />
                            <button
                              type="button"
                              disabled={!canManage || probingSlot === src.slot}
                              onClick={() => void handleProbeSlot(src)}
                              className="inline-flex items-center gap-1 rounded-xl border border-[var(--line)] bg-[var(--surface)] px-2.5 py-1.5 text-xs font-medium text-[var(--ink)] hover:bg-[var(--surface-2)] disabled:opacity-50"
                            >
                              <UiIcon name={probingSlot === src.slot ? "loader" : "activity"} size={12} />
                              探测
                            </button>
                            <button
                              type="button"
                              disabled={!canManage}
                              onClick={() => setEditingSource(src)}
                              className="inline-flex items-center gap-1 rounded-xl border border-[var(--line)] bg-[var(--surface)] px-2.5 py-1.5 text-xs font-medium text-[var(--ink)] hover:bg-[var(--surface-2)] disabled:opacity-50"
                            >
                              <UiIcon name="sliders" size={12} />
                              编辑
                            </button>
                            <button
                              type="button"
                              disabled={!canManage}
                              onClick={() =>
                                setPendingConfirm({
                                  title: `删除订阅源 ${src.env_key}`,
                                  description: `确认将 ${src.label} (${src.env_key}) 从环境配置彻底移除并清除其备注元数据吗？槽位序号不会被重用。`,
                                  confirmText: "确认删除",
                                  tone: "danger",
                                  requireText: `SUB${src.slot}`,
                                  run: async () => {
                                    await apiJson(`/ippool/api/subscriptions/${src.slot}/delete`, data.csrf, {
                                      method: "POST",
                                      jsonBody: { purge: true },
                                    });
                                    pushToast(`${src.env_key} 已永久移除`, "info");
                                    await refreshOverview();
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
        ) : null}

        {/* SECTION 3: AUTONOMOUS MAINTENANCE & REFRESH JOBS */}
        {section === "automation" ? (
          <div className="space-y-4">
            <div className="grid grid-cols-1 gap-3 sm:grid-cols-2 xl:grid-cols-4">
              <div className="rounded-2xl border border-[var(--line)] bg-[var(--surface)] mc-glass p-4">
                <p className="text-[11px] font-semibold text-[var(--ink-3)]">全量探活周期</p>
                <p className="tabular mt-1 text-lg font-semibold text-[var(--ink)]">
                  每 {formatDuration(policy?.probe_interval_s)}
                </p>
                <p className="mt-1 text-[11px] text-[var(--ink-2)]">双栈实测延迟 + 出口 IP</p>
              </div>
              <div className="rounded-2xl border border-[var(--line)] bg-[var(--surface)] mc-glass p-4">
                <p className="text-[11px] font-semibold text-[var(--ink-3)]">病态节点高频复检</p>
                <p className="tabular mt-1 text-lg font-semibold text-[var(--ink)]">
                  每 {formatDuration(policy?.sick_probe_interval_s)}
                </p>
                <p className="mt-1 text-[11px] text-[var(--ink-2)]">degraded/half_open 优先拉起</p>
              </div>
              <div className="rounded-2xl border border-[var(--line)] bg-[var(--surface)] mc-glass p-4">
                <p className="text-[11px] font-semibold text-[var(--ink-3)]">Janitor 冻结 / 驱逐线</p>
                <p className="tabular mt-1 text-lg font-semibold text-[var(--ink)]">
                  {policy?.janitor_freeze_hours ?? 24}h / {policy?.janitor_evict_days ?? 7}d
                </p>
                <p className="mt-1 text-[11px] text-[var(--ink-2)]">长期死节点冻结或写入墓碑清理</p>
              </div>
              <div className="rounded-2xl border border-[var(--line)] bg-[var(--surface)] mc-glass p-4">
                <p className="text-[11px] font-semibold text-[var(--ink-3)]">死链连续淘汰阈值</p>
                <p className="tabular mt-1 text-lg font-semibold text-[var(--ink)]">
                  连续 {policy?.sub_death_after ?? 3} 轮
                </p>
                <p className="mt-1 text-[11px] text-[var(--ink-2)]">永久 4xx 停止 carry-over 并回收槽位</p>
              </div>
            </div>

            <div className="grid grid-cols-1 gap-3 md:grid-cols-2">
              <div className="flex flex-col justify-between gap-3 rounded-2xl border border-[var(--line)] bg-[var(--surface)] mc-glass p-4 shadow-[var(--shadow)]">
                <div>
                  <h3 className="text-sm font-semibold text-[var(--ink)]">订阅源刷新编排</h3>
                  <p className="mt-1 text-xs text-[var(--ink-2)]">
                    单飞锁互斥执行拉取、mihomo 分批探活、粘性槽位分配、mihomo -t 校验与零中断热切换。
                  </p>
                </div>
                <div className="flex flex-wrap gap-2">
                  <button
                    type="button"
                    disabled={!canManage || runningJobFlag}
                    onClick={() => void handleTriggerRefresh("sub")}
                    className="inline-flex items-center gap-1.5 rounded-xl bg-[var(--accent)] px-3.5 py-2 text-xs font-semibold text-[var(--accent-fg)] hover:opacity-90 disabled:opacity-50"
                  >
                    <UiIcon name={runningJobFlag ? "loader" : "play"} size={12} />
                    {runningJobFlag ? "任务运行中…" : "仅刷新动态订阅池"}
                  </button>
                  <button
                    type="button"
                    disabled={!canManage || runningJobFlag}
                    onClick={() =>
                      setPendingConfirm({
                        title: "启动全量 4 池夜间编排",
                        description: "将顺序执行 sub、pigeonw、skyward、teleapi 全部 4 套订阅刷新脚本，耗时通常为数分钟。",
                        confirmText: "启动全量刷新",
                        tone: "default",
                        run: async () => {
                          await handleTriggerRefresh("overnight");
                        },
                      })
                    }
                    className="inline-flex items-center gap-1.5 rounded-xl border border-[var(--line-2)] bg-[var(--surface)] px-3.5 py-2 text-xs font-semibold text-[var(--ink)] hover:bg-[var(--surface-2)] disabled:opacity-50"
                  >
                    <UiIcon name="layers" size={12} />
                    全量 4 池编排
                  </button>
                </div>
              </div>

              <div className="flex flex-col justify-between gap-3 rounded-2xl border border-[var(--line)] bg-[var(--surface)] mc-glass p-4 shadow-[var(--shadow)]">
                <div>
                  <h3 className="text-sm font-semibold text-[var(--ink)]">全池实时健康探活与联动</h3>
                  <p className="mt-1 text-xs text-[var(--ink-2)]">
                    立即触发全池节点健康扫盘，并在修改导出策略后即时同步 Clash 侧缓存。
                  </p>
                </div>
                <div className="flex flex-wrap gap-2">
                  <button
                    type="button"
                    disabled={!canManage}
                    onClick={() => void handleTriggerPoolProbe(false)}
                    className="inline-flex items-center gap-1.5 rounded-xl border border-[var(--line-2)] bg-[var(--surface)] px-3.5 py-2 text-xs font-semibold text-[var(--ink)] hover:bg-[var(--surface-2)] disabled:opacity-50"
                  >
                    <UiIcon name="activity" size={12} className="text-[var(--ok)]" />
                    触发全池探活
                  </button>
                  <button
                    type="button"
                    disabled={!canManage}
                    onClick={() => void handleTriggerPoolProbe(true)}
                    className="inline-flex items-center gap-1.5 rounded-xl border border-[var(--line-2)] bg-[var(--surface)] px-3.5 py-2 text-xs font-semibold text-[var(--ink)] hover:bg-[var(--surface-2)] disabled:opacity-50"
                  >
                    <UiIcon name="zap" size={12} className="text-[var(--warn)]" />
                    强制重探 DEAD 节点
                  </button>
                  <button
                    type="button"
                    onClick={() => void handleSyncPoolFeed()}
                    className="inline-flex items-center gap-1.5 rounded-xl border border-[var(--line-2)] bg-[var(--surface)] px-3.5 py-2 text-xs font-semibold text-[var(--ink)] hover:bg-[var(--surface-2)]"
                  >
                    <UiIcon name="refresh" size={12} className="text-[var(--accent)]" />
                    同步 Clash 共享缓存
                  </button>
                </div>
              </div>
            </div>

            {jobsData?.running && jobsData.active_job ? (
              <AlertBanner
                tone="info"
                title={`后台任务正在执行 (${jobsData.active_job.id})`}
                description={`目标：${jobsData.active_job.target} · 触发方式：${jobsData.active_job.trigger} · 页面每 3 秒自动同步日志`}
              />
            ) : null}

            <div className="space-y-2.5">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <div className="flex items-center gap-1.5">
                  <button
                    type="button"
                    onClick={() => setLogMode("job")}
                    className={`rounded-xl px-3 py-1.5 text-xs font-semibold transition-colors ${
                      logMode === "job"
                        ? "bg-[var(--accent)] text-[var(--accent-fg)]"
                        : "border border-[var(--line)] bg-[var(--surface)] text-[var(--ink-2)]"
                    }`}
                  >
                    手动任务日志 ({jobsData?.jobs?.length || 0})
                  </button>
                  <button
                    type="button"
                    onClick={() => setLogMode("cron")}
                    className={`rounded-xl px-3 py-1.5 text-xs font-semibold transition-colors ${
                      logMode === "cron"
                        ? "bg-[var(--accent)] text-[var(--accent-fg)]"
                        : "border border-[var(--line)] bg-[var(--surface)] text-[var(--ink-2)]"
                    }`}
                  >
                    夜间 Cron 脱敏日志
                  </button>
                </div>
                {jobsData?.jobs?.[0] ? (
                  <span className="text-xs text-[var(--ink-3)]">
                    最近任务：{jobsData.jobs[0].target} · {jobsData.jobs[0].status}
                    {jobsData.jobs[0].return_code !== null ? ` (rc=${jobsData.jobs[0].return_code})` : ""}
                  </span>
                ) : null}
              </div>

              <LiveTailLogConsole
                lines={logLines}
                liveTail={runningJobFlag}
                timezone="UTC"
                maxLines={200}
              />
            </div>
          </div>
        ) : null}

        {/* SECTION 4: NODE & SHARE EXPORT GOVERNANCE */}
        {section === "share" ? (
          <div className="space-y-4">
            <div className="flex flex-wrap items-center gap-2 rounded-2xl border border-[var(--line)] bg-[var(--surface)] mc-glass p-3.5 shadow-[var(--shadow)]">
              <div className="relative min-w-[180px] flex-1">
                <UiIcon
                  name="search"
                  size={13}
                  className="pointer-events-none absolute left-3 top-1/2 -translate-y-1/2 text-[var(--ink-3)]"
                />
                <input
                  type="text"
                  value={nodeSearch}
                  onChange={(e) => setNodeSearch(e.target.value)}
                  onKeyDown={(e) => {
                    if (e.key === "Enter") {
                      setNodesPage(1);
                      void loadNodes(1);
                    }
                  }}
                  placeholder="搜索节点名 / vendor / 出口 IP…"
                  className="w-full rounded-xl border border-[var(--line)] bg-[var(--paper)] py-1.5 pl-8 pr-3 text-xs text-[var(--ink)] placeholder:text-[var(--ink-3)] focus-visible:outline-none"
                />
              </div>

              <select
                aria-label="筛选地区"
                value={nodeRegion}
                onChange={(e) => {
                  setNodeRegion(e.target.value);
                  setNodesPage(1);
                }}
                className="rounded-xl border border-[var(--line)] bg-[var(--paper)] px-2.5 py-1.5 text-xs text-[var(--ink)]"
              >
                <option value="">全部地区</option>
                {availableNodeRegions.map((r) => (
                  <option key={r} value={r}>
                    {r.toUpperCase()}
                  </option>
                ))}
              </select>

              <select
                aria-label="筛选健康状态"
                value={nodeStatus}
                onChange={(e) => {
                  setNodeStatus(e.target.value);
                  setNodesPage(1);
                }}
                className="rounded-xl border border-[var(--line)] bg-[var(--paper)] px-2.5 py-1.5 text-xs text-[var(--ink)]"
              >
                <option value="">全部健康态</option>
                <option value="healthy">healthy</option>
                <option value="degraded">degraded</option>
                <option value="half_open">half_open</option>
                <option value="dead">dead</option>
                <option value="disabled">disabled</option>
              </select>

              <select
                aria-label="筛选共享策略"
                value={nodePolicy}
                onChange={(e) => {
                  setNodePolicy(e.target.value);
                  setNodesPage(1);
                }}
                className="rounded-xl border border-[var(--line)] bg-[var(--paper)] px-2.5 py-1.5 text-xs text-[var(--ink)]"
              >
                <option value="">全部共享策略</option>
                <option value="allow">强制放行 (allow)</option>
                <option value="auto">自动评分 (auto)</option>
                <option value="deny">强制屏蔽 (deny)</option>
              </select>

              <select
                aria-label="筛选来源"
                value={nodeSource}
                onChange={(e) => {
                  setNodeSource(e.target.value);
                  setNodesPage(1);
                }}
                className="rounded-xl border border-[var(--line)] bg-[var(--paper)] px-2.5 py-1.5 text-xs text-[var(--ink)]"
              >
                <option value="">全部来源</option>
                {availableNodeSources.map((s) => (
                  <option key={s} value={s}>
                    {s}
                  </option>
                ))}
              </select>

              <button
                type="button"
                onClick={() => {
                  setNodesPage(1);
                  void loadNodes(1);
                }}
                className="rounded-xl border border-[var(--line-2)] bg-[var(--surface)] px-3 py-1.5 text-xs font-semibold text-[var(--ink)] hover:bg-[var(--surface-2)]"
              >
                筛选
              </button>
              <button
                type="button"
                onClick={() => void handleSyncPoolFeed()}
                className="inline-flex items-center gap-1 rounded-xl bg-[var(--accent)] px-3 py-1.5 text-xs font-semibold text-[var(--accent-fg)]"
              >
                <UiIcon name="refresh" size={12} />
                即时同步共享缓存
              </button>
            </div>

            <div className="overflow-hidden rounded-2xl border border-[var(--line)] bg-[var(--surface)] mc-glass shadow-[var(--shadow)]">
              <div className="overflow-x-auto">
                <table className="w-full min-w-[720px] border-collapse text-left text-xs">
                  <thead>
                    <tr className="border-b border-[var(--line)] bg-[var(--surface-2)]/60 text-[11px] font-semibold text-[var(--ink-2)]">
                      <th className="px-4 py-2.5">节点标识</th>
                      <th className="px-3 py-2.5">地区 / 来源</th>
                      <th className="px-3 py-2.5">状态 / 评分</th>
                      <th className="px-3 py-2.5">延迟 / 出口 IP</th>
                      <th className="px-4 py-2.5 text-right">mode=share 导出策略</th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-[var(--line)]/60">
                    {nodesLoading ? (
                      <tr>
                        <td colSpan={5} className="px-4 py-8 text-center text-xs text-[var(--ink-3)]">
                          正在加载节点池列表…
                        </td>
                      </tr>
                    ) : nodes.length === 0 ? (
                      <tr>
                        <td colSpan={5} className="px-4 py-8 text-center text-xs text-[var(--ink-3)]">
                          当前筛选条件下无匹配节点
                        </td>
                      </tr>
                    ) : (
                      nodes.map((node) => (
                        <tr key={node.name} className="hover:bg-[var(--surface-2)]/40">
                          <td className="px-4 py-2.5">
                            <div className="font-mono-code font-semibold text-[var(--ink)]">{node.name}</div>
                            {node.vendor_name ? (
                              <div className="max-w-[260px] truncate text-[11px] text-[var(--ink-3)]">
                                {node.vendor_name}
                              </div>
                            ) : null}
                          </td>
                          <td className="px-3 py-2.5">
                            <div className="flex items-center gap-1.5">
                              <Tag tone="neutral" label={node.region.toUpperCase()} />
                              <Tag tone="accent" label={node.source} />
                            </div>
                          </td>
                          <td className="px-3 py-2.5">
                            <div className="flex items-center gap-2">
                              <Tag tone={statusTone(node.status)} label={node.status} />
                              <span className="tabular font-semibold text-[var(--ink)]">
                                {node.quality_score} 分
                              </span>
                            </div>
                          </td>
                          <td className="px-3 py-2.5 font-mono-code text-[11px] text-[var(--ink-2)]">
                            <div>{node.latency_ms != null ? `${Math.round(node.latency_ms)} ms` : "—"}</div>
                            <div className="text-[var(--ink-3)]">{node.exit_ip || "—"}</div>
                          </td>
                          <td className="px-4 py-2.5 text-right">
                            <div className="inline-flex items-center gap-1 rounded-xl border border-[var(--line)] bg-[var(--paper)] p-0.5">
                              {(["allow", "auto", "deny"] as const).map((opt) => {
                                const active = node.share_policy === opt;
                                return (
                                  <button
                                    key={opt}
                                    type="button"
                                    disabled={!canManage || updatingNode === node.name}
                                    onClick={() => void applySharePolicy(node.name, opt)}
                                    className={`rounded-lg px-2 py-1 text-[11px] font-semibold transition-colors disabled:opacity-50 ${
                                      active
                                        ? opt === "allow"
                                          ? "bg-[var(--ok)] text-white"
                                          : opt === "deny"
                                            ? "bg-[var(--bad)] text-white"
                                            : "bg-[var(--accent)] text-[var(--accent-fg)]"
                                        : "text-[var(--ink-2)] hover:text-[var(--ink)]"
                                    }`}
                                  >
                                    {opt === "allow" ? "放行" : opt === "deny" ? "屏蔽" : "自动"}
                                  </button>
                                );
                              })}
                            </div>
                          </td>
                        </tr>
                      ))
                    )}
                  </tbody>
                </table>
              </div>
              <div className="flex flex-wrap items-center justify-between gap-2 border-t border-[var(--line)] px-4 py-3">
                <span className="text-xs text-[var(--ink-3)]">共 {nodesTotal} 条节点记录</span>
                <Pagination
                  page={nodesPage}
                  pageCount={nodesTotalPages}
                  onChange={(p: number) => setNodesPage(p)}
                />
              </div>
            </div>
          </div>
        ) : null}

        {/* SECTION 5: DIAGNOSTICS & HEALTH EVENTS */}
        {section === "diagnostics" ? (
          <div className="space-y-4">
            <div className="grid grid-cols-1 gap-3 md:grid-cols-3">
              <div className="rounded-2xl border border-[var(--line)] bg-[var(--surface)] mc-glass p-4">
                <p className="text-xs font-semibold text-[var(--ink)]">Backbone 入口与对账</p>
                <div className="mt-2 space-y-1 text-xs text-[var(--ink-2)]">
                  <div>
                    已发布入口：{summary?.backbone.entries_published || 0} /{" "}
                    {summary?.backbone.entries_total || 0}
                  </div>
                  <div>延迟矩阵对：{summary?.backbone.latency_pairs || 0}</div>
                  {summary?.backbone.reconcile ? (
                    <>
                      <div>对账周期：{summary.backbone.reconcile.date_utc || "—"}</div>
                      <div>
                        Ingress / Exit：{fmtBytes(summary.backbone.reconcile.ingress_total_bytes)} /{" "}
                        {fmtBytes(summary.backbone.reconcile.exit_total_bytes)}
                      </div>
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
                <p className="text-xs font-semibold text-[var(--ink)]">Usage Outbox 双写桥状态</p>
                <div className="mt-2 space-y-1 text-xs text-[var(--ink-2)]">
                  <div>待发送事件：{Number(overview.local?.usage_outbox?.pending_events || 0)}</div>
                  <div>累计已冲刷：{Number(overview.local?.usage_outbox?.sent_events || 0)}</div>
                  <div>累计失败：{Number(overview.local?.usage_outbox?.failed_events || 0)}</div>
                </div>
              </div>
            </div>

            <div className="overflow-hidden rounded-2xl border border-[var(--line)] bg-[var(--surface)] mc-glass shadow-[var(--shadow)]">
              <header className="flex items-center justify-between border-b border-[var(--line)] px-4 py-3">
                <h3 className="text-xs font-semibold text-[var(--ink)]">最近健康事件流 (health-events.v1)</h3>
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
                    {(summary?.health_events.recent || []).length === 0 ? (
                      <tr>
                        <td colSpan={6} className="px-4 py-6 text-center text-xs text-[var(--ink-3)]">
                          暂无健康事件记录
                        </td>
                      </tr>
                    ) : (
                      (summary?.health_events.recent || []).map((ev, idx) => (
                        <tr key={`${ev.name}-${ev.at}-${idx}`}>
                          <td className="px-4 py-2 font-mono-code text-[11px] text-[var(--ink-3)]">{ev.at}</td>
                          <td className="px-3 py-2">
                            <Tag tone="neutral" label={ev.source} />
                          </td>
                          <td className="px-3 py-2 font-mono-code font-medium text-[var(--ink)]">{ev.name}</td>
                          <td className="px-3 py-2">
                            <Tag tone={statusTone(ev.share_status)} label={`${ev.status} → ${ev.share_status}`} />
                          </td>
                          <td className="px-3 py-2 tabular text-[var(--ink-2)]">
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
        ) : null}
      </div>

      <ImportSubscriptionDrawer
        isOpen={importOpen}
        availableRelays={availableRelays}
        busy={mutating}
        onClose={() => setImportOpen(false)}
        onPreflight={handlePreflight}
        onImport={handleImport}
      />

      <EditSubscriptionDrawer
        source={editingSource}
        availableRelays={availableRelays}
        busy={mutating}
        onClose={() => setEditingSource(null)}
        onSave={handleEditSave}
      />

      <ConfirmDialog
        isOpen={pendingConfirm !== null}
        title={pendingConfirm?.title || ""}
        description={pendingConfirm?.description}
        confirmText={pendingConfirm?.confirmText}
        tone={pendingConfirm?.tone || "default"}
        requireText={pendingConfirm?.requireText}
        loading={confirmBusy}
        onCancel={() => {
          if (!confirmBusy) setPendingConfirm(null);
        }}
        onConfirm={async () => {
          if (!pendingConfirm) return;
          setConfirmBusy(true);
          try {
            await pendingConfirm.run();
            setPendingConfirm(null);
          } catch (err) {
            pushToast(err instanceof Error ? err.message : "操作失败", "error");
          } finally {
            setConfirmBusy(false);
          }
        }}
      />
    </>
  );
};

export default IpPoolPage;
