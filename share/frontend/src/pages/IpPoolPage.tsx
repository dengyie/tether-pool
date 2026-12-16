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
  HygieneDrawer,
  type HygieneOptions,
  ImportSubscriptionDrawer,
  NodeInspectorDrawer,
} from "../components/ippool/SubscriptionDrawers";
import { useToast } from "../lib/toast";
import { fmtBytes, fmtDate } from "../lib/format";
import type {
  ExportSelectedNode,
  HygieneReport,
  IpPoolBootstrap,
  PoolAdminOverview,
  PoolManageNode,
  QuarantineRecord,
  QuarantinesPayload,
  SingleProbeResult,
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

const VALID_SECTIONS: ReadonlySet<IpPoolSectionId> = new Set([
  "overview",
  "subscriptions",
  "automation",
  "share",
  "diagnostics",
]);

function readSectionFromHash(): IpPoolSectionId {
  if (typeof window === "undefined" || !window.location) return "overview";
  const raw = (window.location.hash || "").replace(/^#/, "").trim() as IpPoolSectionId;
  return VALID_SECTIONS.has(raw) ? raw : "overview";
}

function isResidentialOrStandalone(node: Pick<PoolManageNode, "egress_type" | "tier" | "source" | "tags">): boolean {
  const egress = (node.egress_type || "").toLowerCase();
  const tier = (node.tier || "").toLowerCase();
  const src = (node.source || "").toLowerCase();
  const tags = node.tags || [];
  if (egress === "residential" || tier === "premium") return true;
  if (tags.some((t) => ["residential", "home", "isp"].includes(String(t).toLowerCase()))) return true;
  return Boolean(src) && !/^s\d+$/.test(src);
}

export const IpPoolPage: React.FC<IpPoolPageProps> = ({ data }) => {
  const [section, setSection] = useState<IpPoolSectionId>(() => readSectionFromHash());
  const [overview, setOverview] = useState<PoolAdminOverview>(data.overview);
  const isFirstRenderRef = useRef(true);

  useEffect(() => {
    if (typeof window === "undefined" || typeof window.addEventListener !== "function") {
      return;
    }
    const onHashChange = () => {
      const next = readSectionFromHash();
      setSection((prev) => (prev === next ? prev : next));
    };
    window.addEventListener("hashchange", onHashChange);
    return () => window.removeEventListener("hashchange", onHashChange);
  }, []);

  useEffect(() => {
    if (isFirstRenderRef.current) {
      isFirstRenderRef.current = false;
      return;
    }
    if (
      typeof window !== "undefined" &&
      window.history &&
      typeof window.history.replaceState === "function"
    ) {
      try {
        if (window.location?.hash !== `#${section}`) {
          window.history.replaceState(null, "", `#${section}`);
        }
      } catch {
        // ignore restricted history environments
      }
    }
  }, [section]);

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
  const [hygieneOpen, setHygieneOpen] = useState(false);
  const [editingSource, setEditingSource] = useState<SubscriptionSource | null>(null);
  const [mutating, setMutating] = useState(false);
  const [probingSlot, setProbingSlot] = useState<number | null>(null);
  const [refreshingSlot, setRefreshingSlot] = useState<number | null>(null);
  const [batchProbing, setBatchProbing] = useState(false);
  const [batchReport, setBatchReport] = useState<BatchProbeSummary | null>(null);
  const [logMode, setLogMode] = useState<"job" | "cron">("job");

  // Nodes / Share governance state
  const [nodes, setNodes] = useState<PoolManageNode[]>([]);
  const [nodesTotal, setNodesTotal] = useState(0);
  const [nodesPage, setNodesPage] = useState(1);
  const [nodesTotalPages, setNodesTotalPages] = useState(1);
  const [nodesLoading, setNodesLoading] = useState(false);
  const [nodeSearchInput, setNodeSearchInput] = useState("");
  const [nodeSearch, setNodeSearch] = useState("");
  const nodesAbortRef = useRef<AbortController | null>(null);
  const nodesReqIdRef = useRef(0);
  const [nodeRegion, setNodeRegion] = useState("");
  const [nodeStatus, setNodeStatus] = useState("");
  const [nodePolicy, setNodePolicy] = useState("");
  const [nodeSource, setNodeSource] = useState("");
  const [residentialOnly, setResidentialOnly] = useState(false);
  const [availableNodeRegions, setAvailableNodeRegions] = useState<string[]>([]);
  const [availableNodeSources, setAvailableNodeSources] = useState<string[]>([]);
  const [updatingNode, setUpdatingNode] = useState<string | null>(null);
  const [selectedNodeNames, setSelectedNodeNames] = useState<Set<string>>(new Set());
  const [batchUpdating, setBatchUpdating] = useState(false);
  const [inspectedNode, setInspectedNode] = useState<PoolManageNode | null>(null);

  // Diagnostics: Quarantines & Health Event source filter
  const [quarantines, setQuarantines] = useState<QuarantinesPayload | null>(null);
  const [quarantinesLoading, setQuarantinesLoading] = useState(false);
  const [quarantinesError, setQuarantinesError] = useState("");
  const [eventSourceFilter, setEventSourceFilter] = useState<"" | "pool" | "share" | "entry">("");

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
  }, [data.csrf, pushToast, setOverview]);

  const loadNodes = useCallback(
    async (targetPage = nodesPage, searchOverride?: string) => {
      const reqId = ++nodesReqIdRef.current;
      if (nodesAbortRef.current) {
        nodesAbortRef.current.abort();
      }
      const controller = new AbortController();
      nodesAbortRef.current = controller;

      setNodesLoading(true);
      try {
        const effectiveSearch = (searchOverride ?? nodeSearch).trim();
        const params = new URLSearchParams({
          page: String(targetPage),
          page_size: residentialOnly ? "100" : "20",
        });
        if (effectiveSearch) params.set("q", effectiveSearch);
        if (nodeRegion) params.set("region", nodeRegion);
        if (nodeStatus) params.set("status", nodeStatus);
        if (nodePolicy) params.set("policy", nodePolicy);
        if (nodeSource) params.set("source", nodeSource);
        if (residentialOnly) params.set("preset", "residential");
        const res = await apiJson<{
          total: number;
          page: number;
          total_pages: number;
          regions: string[];
          sources: string[];
          items: PoolManageNode[];
        }>(`/ippool/api/nodes?${params.toString()}`, data.csrf, {
          signal: controller.signal,
        });
        if (reqId !== nodesReqIdRef.current || controller.signal.aborted) {
          return;
        }
        const items = res.items || [];
        setNodes(items);
        setNodesTotal(Number(res.total || 0));
        setNodesPage(Number(res.page || 1));
        setNodesTotalPages(Number(res.total_pages || 1));
        setAvailableNodeRegions(res.regions || []);
        setAvailableNodeSources(res.sources || []);
        setSelectedNodeNames(new Set());
        setInspectedNode((prev) =>
          prev ? items.find((item) => item.name === prev.name) || prev : null
        );
      } catch (err) {
        if (
          controller.signal.aborted ||
          reqId !== nodesReqIdRef.current ||
          (err instanceof DOMException && err.name === "AbortError") ||
          (err instanceof Error && err.name === "AbortError")
        ) {
          return;
        }
        pushToast(err instanceof Error ? err.message : "加载节点列表失败", "error");
      } finally {
        if (reqId === nodesReqIdRef.current) {
          if (nodesAbortRef.current === controller) {
            nodesAbortRef.current = null;
          }
          setNodesLoading(false);
        }
      }
    },
    [data.csrf, nodePolicy, nodeRegion, nodeSearch, nodeSource, nodeStatus, nodesPage, pushToast, residentialOnly]
  );

  const commitNodeSearch = useCallback(() => {
    const trimmed = nodeSearchInput.trim();
    if (trimmed !== nodeSearch || nodesPage !== 1) {
      setNodesPage(1);
      setNodeSearch(trimmed);
    } else {
      void loadNodes(1, trimmed);
    }
  }, [loadNodes, nodeSearch, nodeSearchInput, nodesPage]);

  const loadQuarantines = useCallback(async () => {
    setQuarantinesLoading(true);
    setQuarantinesError("");
    try {
      const res = await apiJson<QuarantinesPayload>("/ippool/api/quarantines", data.csrf);
      setQuarantines(res);
    } catch (err) {
      setQuarantinesError(err instanceof Error ? err.message : "加载服务级隔离记录失败");
    } finally {
      setQuarantinesLoading(false);
    }
  }, [data.csrf]);

  // Debounce search input -> committed nodeSearch (resets page to 1)
  useEffect(() => {
    if (section !== "share") return;
    const trimmed = nodeSearchInput.trim();
    if (trimmed === nodeSearch) return;
    const timer = window.setTimeout(() => {
      setNodesPage(1);
      setNodeSearch(trimmed);
    }, 300);
    return () => window.clearTimeout(timer);
  }, [section, nodeSearchInput, nodeSearch]);

  // Lazy-load node table when entering share governance tab or changing filters
  useEffect(() => {
    if (section !== "share") {
      nodesAbortRef.current?.abort();
      nodesAbortRef.current = null;
      return;
    }
    void loadNodes(nodesPage);
    return () => {
      nodesAbortRef.current?.abort();
    };
  }, [section, nodesPage, nodeRegion, nodeStatus, nodePolicy, nodeSource, residentialOnly, nodeSearch, loadNodes]);

  // Lazy-load quarantines when opening diagnostics section
  useEffect(() => {
    if (section === "diagnostics") {
      void loadQuarantines();
    }
  }, [section, loadQuarantines]);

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
      const hasWarning =
        src.enabled &&
        (src.fail_streak > 0 ||
          (src.zero_healthy_streak ?? 0) >= 3 ||
          src.last_probe?.ok === false);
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

  const displayedNodes = useMemo(
    () => (residentialOnly ? nodes.filter((n) => isResidentialOrStandalone(n)) : nodes),
    [nodes, residentialOnly]
  );

  const selectedExportNodes = useMemo<ExportSelectedNode[]>(
    () => summary?.share_export?.selected_nodes || [],
    [summary]
  );

  const filteredHealthEvents = useMemo(() => {
    const recent = summary?.health_events.recent || [];
    if (!eventSourceFilter) return recent;
    return recent.filter((ev) => ev.source === eventSourceFilter);
  }, [summary, eventSourceFilter]);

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
      const wantsTargetedRefresh = Boolean(payload.trigger_refresh && payload.enabled);
      const res = await apiJson<{ source: SubscriptionSource; job?: { id?: string; status?: string } }>(
        "/ippool/api/subscriptions",
        data.csrf,
        { method: "POST", jsonBody: { ...payload, trigger_refresh: false } }
      );
      let startedJobId = res.job?.id || "";
      let refreshError = "";
      if (wantsTargetedRefresh && res.source?.slot) {
        try {
          const refRes = await apiJson<{ job?: { id?: string } }>(
            "/ippool/api/subscriptions/refresh",
            data.csrf,
            {
              method: "POST",
              jsonBody: { target: "sub", slots: [res.source.slot], trigger: "ippool_import" },
            }
          );
          if (refRes.job?.id) startedJobId = refRes.job.id;
        } catch (err) {
          refreshError = err instanceof Error ? err.message : "精准刷新触发失败";
        }
      }
      setImportOpen(false);
      if (refreshError) {
        pushToast(`已导入 ${res.source.env_key}，但精准刷新触发失败：${refreshError}`, "warning");
      } else {
        pushToast(
          `已导入 ${res.source.env_key}` +
            (startedJobId ? `，已启动 SUB${res.source.slot} 精准刷新` : ""),
          "success"
        );
      }
      if (startedJobId) setSection("automation");
      await refreshOverview();
    } finally {
      setMutating(false);
    }
  };

  const handleRunHygiene = useCallback(
    async (opts: HygieneOptions, dryRun: boolean) => {
      return await apiJson<HygieneReport>("/ippool/api/subscriptions/hygiene", data.csrf, {
        method: "POST",
        jsonBody: { ...opts, dry_run: dryRun },
      });
    },
    [data.csrf]
  );

  const handleTriggerSlotRefresh = async (src: SubscriptionSource) => {
    setRefreshingSlot(src.slot);
    try {
      await apiJson("/ippool/api/subscriptions/refresh", data.csrf, {
        method: "POST",
        jsonBody: { target: "sub", slots: [src.slot], trigger: "ippool_slot" },
      });
      setLogMode("job");
      setSection("automation");
      pushToast(`已启动 ${src.env_key} (SUB${src.slot}) 精准刷新`, "success");
      await refreshOverview();
    } catch (err) {
      pushToast(err instanceof Error ? err.message : "单源精准刷新失败", "error");
    } finally {
      setRefreshingSlot(null);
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
      setInspectedNode((prev) =>
        prev && prev.name === nodeName ? { ...prev, share_policy: policyVal } : prev
      );
      await Promise.all([loadNodes(nodesPage), refreshOverview()]);
    } catch (err) {
      pushToast(err instanceof Error ? err.message : "策略更新失败", "error");
    } finally {
      setUpdatingNode(null);
    }
  };

  const applyBatchSharePolicy = async (policyVal: "allow" | "deny" | "auto") => {
    const names = Array.from(selectedNodeNames);
    if (!names.length || batchUpdating) return;
    setBatchUpdating(true);
    try {
      const res = await apiJson<{ updated_count?: number }>(
        "/ippool/api/nodes/share-policy/batch",
        data.csrf,
        { method: "POST", jsonBody: { names, policy: policyVal } }
      );
      setSelectedNodeNames(new Set());
      pushToast(
        `已批量更新 ${res.updated_count ?? names.length} 个节点为 ${policyVal} 并同步缓存`,
        "success"
      );
      await Promise.all([loadNodes(nodesPage), refreshOverview()]);
    } catch (err) {
      pushToast(err instanceof Error ? err.message : "批量策略更新失败", "error");
    } finally {
      setBatchUpdating(false);
    }
  };

  const handleProbeSingleNode = async (nodeName: string) => {
    return await apiJson<SingleProbeResult>("/ippool/api/nodes/probe", data.csrf, {
      method: "POST",
      jsonBody: { name: nodeName },
    });
  };

  const handleResetNodeCircuit = async (nodeName: string) => {
    await apiJson("/ippool/api/nodes/reset-circuit", data.csrf, {
      method: "POST",
      jsonBody: { name: nodeName },
    });
    pushToast(`节点 ${nodeName} 熔断已重置为 healthy`, "success");
    setInspectedNode((prev) =>
      prev && prev.name === nodeName
        ? { ...prev, status: "healthy", share_status: "alive", consecutive_failures: 0 }
        : prev
    );
    await Promise.all([loadNodes(nodesPage), refreshOverview()]);
  };

  const handleReleaseQuarantine = async (rec: QuarantineRecord) => {
    await apiJson("/ippool/api/quarantines/release", data.csrf, {
      method: "POST",
      jsonBody: { service: rec.service, node_id: rec.node_name },
    });
    pushToast(`已解除 ${rec.service} 对 ${rec.node_name} 的隔离`, "success");
    await Promise.all([loadQuarantines(), refreshOverview()]);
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
                {
                  label: "Outbox 待上报",
                  value: Number(
                    overview.local?.usage_outbox?.pending ??
                      overview.local?.usage_outbox?.pending_events ??
                      0
                  ),
                  icon: "upload",
                },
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
                  onClick={() => setHygieneOpen(true)}
                  className="inline-flex items-center gap-1.5 rounded-xl border border-[var(--line-2)] bg-[var(--surface)] px-3 py-1.5 text-xs font-semibold text-[var(--ink)] hover:bg-[var(--surface-2)] disabled:opacity-50"
                >
                  <UiIcon name="filter" size={13} className="text-[var(--warn)]" />
                  死源体检 / 批量清理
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
                              {(src.zero_healthy_streak ?? 0) >= 1 ? (
                                <Tag
                                  tone="amber"
                                  label={`连续零健康 ${src.zero_healthy_streak} 轮`}
                                />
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
                              disabled={
                                !canManage ||
                                !src.enabled ||
                                runningJobFlag ||
                                refreshingSlot === src.slot
                              }
                              onClick={() => void handleTriggerSlotRefresh(src)}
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
            {/* Current Top-30 Share Export Live Preview */}
            <section
              data-share-export-preview
              className="rounded-2xl border border-[var(--line)] bg-[var(--surface)] mc-glass p-4 shadow-[var(--shadow)] space-y-3"
            >
              <div className="flex flex-wrap items-center justify-between gap-2">
                <div>
                  <h3 className="text-sm font-semibold text-[var(--ink)]">
                    当前共享导出预览 (Top {selectedExportNodes.length || 30})
                  </h3>
                  <p className="mt-0.5 text-[11px] text-[var(--ink-2)]">
                    Generation #{summary?.share_export.generation || 0} · 指纹{" "}
                    <span className="font-mono-code">
                      {(summary?.share_export.membership_hash || "—").slice(0, 12)}
                    </span>{" "}
                    · 仅展示非密运维字段
                  </p>
                </div>
                <div className="flex items-center gap-2">
                  <Tag
                    tone="emerald"
                    label={`已导出 ${summary?.share_export.count ?? selectedExportNodes.length} 条`}
                  />
                  <Tag
                    tone="accent"
                    label={`合格候选 ${summary?.share_export.qualified ?? 0}`}
                  />
                </div>
              </div>

              {selectedExportNodes.length === 0 ? (
                <p className="rounded-xl border border-[var(--line)] bg-[var(--paper)]/50 px-3 py-4 text-center text-xs text-[var(--ink-3)]">
                  控制面暂未返回导出节点明细，可点击下方列表或右侧「即时同步共享缓存」。
                </p>
              ) : (
                <div className="grid grid-cols-1 gap-2 sm:grid-cols-2 lg:grid-cols-3">
                  {selectedExportNodes.map((exp, idx) => (
                    <div
                      key={exp.name}
                      data-export-preview-item={exp.name}
                      className="flex items-center justify-between gap-2 rounded-xl border border-[var(--line)] bg-[var(--paper)]/65 px-3 py-2 text-xs"
                    >
                      <div className="min-w-0 flex-1 space-y-0.5">
                        <div className="flex items-center gap-1.5">
                          <span className="tabular text-[10px] font-bold text-[var(--ink-3)]">
                            #{idx + 1}
                          </span>
                          <button
                            type="button"
                            onClick={() => {
                              const matched = nodes.find((n) => n.name === exp.name);
                              setInspectedNode(
                                matched || {
                                  name: exp.name,
                                  region: exp.region || "global",
                                  status: exp.status || "healthy",
                                  share_status: exp.share_status || "alive",
                                  egress_type: exp.egress_type || "",
                                  tier: exp.tier || "standard",
                                  quality_score: exp.quality_score ?? 0,
                                  latency_ms: exp.latency_ms ?? null,
                                  consecutive_failures: 0,
                                  share_policy: exp.share_policy || "auto",
                                  source: exp.source || "other",
                                  exit_ip: "",
                                  vendor_name: "",
                                  tags: [],
                                }
                              );
                            }}
                            className="font-mono-code truncate font-semibold text-[var(--ink)] hover:text-[var(--accent)] hover:underline"
                          >
                            {exp.name}
                          </button>
                        </div>
                        <div className="flex flex-wrap items-center gap-1.5 text-[10px] text-[var(--ink-3)]">
                          <Tag tone="neutral" size="sm" label={(exp.region || "global").toUpperCase()} />
                          <span className="tabular">{exp.quality_score}分</span>
                          <span>
                            {exp.latency_ms != null ? `${Math.round(exp.latency_ms)}ms` : "—"}
                          </span>
                          {exp.egress_type ? <span>{exp.egress_type}</span> : null}
                          {exp.share_policy ? (
                            <Tag
                              tone={
                                exp.share_policy === "allow"
                                  ? "emerald"
                                  : exp.share_policy === "deny"
                                    ? "rose"
                                    : "accent"
                              }
                              size="sm"
                              label={exp.share_policy}
                            />
                          ) : null}
                        </div>
                      </div>
                      <button
                        type="button"
                        disabled={!canManage || updatingNode === exp.name}
                        onClick={() => void applySharePolicy(exp.name, "deny")}
                        className="shrink-0 rounded-lg border border-[var(--line)] bg-[var(--surface)] px-2 py-1 text-[11px] font-medium text-[var(--bad)] hover:bg-[var(--bad-wash)] disabled:opacity-50"
                      >
                        移出导出
                      </button>
                    </div>
                  ))}
                </div>
              )}
            </section>

            <div className="flex flex-wrap items-center gap-2 rounded-2xl border border-[var(--line)] bg-[var(--surface)] mc-glass p-3.5 shadow-[var(--shadow)]">
              <div className="relative min-w-[180px] flex-1">
                <UiIcon
                  name="search"
                  size={13}
                  className="pointer-events-none absolute left-3 top-1/2 -translate-y-1/2 text-[var(--ink-3)]"
                />
                <input
                  type="text"
                  value={nodeSearchInput}
                  onChange={(e) => setNodeSearchInput(e.target.value)}
                  onKeyDown={(e) => {
                    if (e.key === "Enter") {
                      e.preventDefault();
                      commitNodeSearch();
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
                aria-pressed={residentialOnly}
                onClick={() => {
                  setResidentialOnly((prev) => !prev);
                  setNodesPage(1);
                }}
                className={`inline-flex items-center gap-1 rounded-xl border px-3 py-1.5 text-xs font-semibold transition-colors ${
                  residentialOnly
                    ? "border-[var(--accent)] bg-[var(--accent-wash)] text-[var(--accent-ink)]"
                    : "border-[var(--line)] bg-[var(--paper)] text-[var(--ink-2)] hover:text-[var(--ink)]"
                }`}
              >
                <UiIcon name="home" size={12} />
                家宽 / 独立节点
              </button>

              <button
                type="button"
                onClick={() => commitNodeSearch()}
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

            {selectedNodeNames.size > 0 ? (
              <div
                data-batch-toolbar
                className="flex flex-wrap items-center justify-between gap-2 rounded-2xl border border-[var(--accent)]/35 bg-[var(--accent-wash)] px-4 py-2.5 text-xs"
              >
                <span className="font-semibold text-[var(--accent-ink)]">
                  已选 {selectedNodeNames.size} 个节点
                </span>
                <div className="flex flex-wrap items-center gap-2">
                  <button
                    type="button"
                    disabled={!canManage || batchUpdating}
                    onClick={() => void applyBatchSharePolicy("allow")}
                    className="rounded-xl bg-[var(--ok)] px-3 py-1 font-semibold text-[var(--ok-fg)] hover:opacity-90 disabled:opacity-50"
                  >
                    批量白名单
                  </button>
                  <button
                    type="button"
                    disabled={!canManage || batchUpdating}
                    onClick={() => void applyBatchSharePolicy("deny")}
                    className="rounded-xl bg-[var(--bad)] px-3 py-1 font-semibold text-[var(--bad-fg)] hover:opacity-90 disabled:opacity-50"
                  >
                    批量黑名单
                  </button>
                  <button
                    type="button"
                    disabled={!canManage || batchUpdating}
                    onClick={() => void applyBatchSharePolicy("auto")}
                    className="rounded-xl border border-[var(--line-2)] bg-[var(--surface)] px-3 py-1 font-semibold text-[var(--ink)] hover:bg-[var(--surface-2)] disabled:opacity-50"
                  >
                    批量恢复自动
                  </button>
                  <button
                    type="button"
                    onClick={() => setSelectedNodeNames(new Set())}
                    className="rounded-xl px-2 py-1 text-[var(--ink-2)] hover:text-[var(--ink)]"
                  >
                    清空选择
                  </button>
                </div>
              </div>
            ) : null}

            <div className="overflow-hidden rounded-2xl border border-[var(--line)] bg-[var(--surface)] mc-glass shadow-[var(--shadow)]">
              <div className="overflow-x-auto">
                <table className="w-full min-w-[760px] border-collapse text-left text-xs">
                  <thead>
                    <tr className="border-b border-[var(--line)] bg-[var(--surface-2)]/60 text-[11px] font-semibold text-[var(--ink-2)]">
                      <th className="w-10 px-3 py-2.5">
                        <input
                          type="checkbox"
                          aria-label="全选当前页节点"
                          checked={
                            displayedNodes.length > 0 &&
                            displayedNodes.every((n) => selectedNodeNames.has(n.name))
                          }
                          onChange={(e) => {
                            if (e.target.checked) {
                              setSelectedNodeNames(new Set(displayedNodes.map((n) => n.name)));
                            } else {
                              setSelectedNodeNames(new Set());
                            }
                          }}
                          className="h-3.5 w-3.5 rounded border-[var(--line-2)] accent-[var(--accent)]"
                        />
                      </th>
                      <th className="px-3 py-2.5">节点标识</th>
                      <th className="px-3 py-2.5">地区 / 来源</th>
                      <th className="px-3 py-2.5">状态 / 评分</th>
                      <th className="px-3 py-2.5">延迟 / 出口 IP</th>
                      <th className="px-4 py-2.5 text-right">mode=share 导出策略</th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-[var(--line)]/60">
                    {nodesLoading ? (
                      <tr>
                        <td colSpan={6} className="px-4 py-8 text-center text-xs text-[var(--ink-3)]">
                          正在加载节点池列表…
                        </td>
                      </tr>
                    ) : displayedNodes.length === 0 ? (
                      <tr>
                        <td colSpan={6} className="px-4 py-8 text-center text-xs text-[var(--ink-3)]">
                          当前筛选条件下无匹配节点
                        </td>
                      </tr>
                    ) : (
                      displayedNodes.map((node) => (
                        <tr key={node.name} className="hover:bg-[var(--surface-2)]/40">
                          <td className="px-3 py-2.5">
                            <input
                              type="checkbox"
                              aria-label={`选择节点 ${node.name}`}
                              checked={selectedNodeNames.has(node.name)}
                              onChange={(e) => {
                                setSelectedNodeNames((prev) => {
                                  const next = new Set(prev);
                                  if (e.target.checked) next.add(node.name);
                                  else next.delete(node.name);
                                  return next;
                                });
                              }}
                              className="h-3.5 w-3.5 rounded border-[var(--line-2)] accent-[var(--accent)]"
                            />
                          </td>
                          <td className="px-3 py-2.5">
                            <button
                              type="button"
                              onClick={() => setInspectedNode(node)}
                              className="font-mono-code text-left font-semibold text-[var(--ink)] hover:text-[var(--accent)] hover:underline"
                            >
                              {node.name}
                            </button>
                            {node.vendor_name ? (
                              <div className="max-w-[260px] truncate text-[11px] text-[var(--ink-3)]">
                                {node.vendor_name}
                              </div>
                            ) : null}
                          </td>
                          <td className="px-3 py-2.5">
                            <div className="flex flex-wrap items-center gap-1.5">
                              <Tag tone="neutral" label={node.region.toUpperCase()} />
                              <Tag tone="accent" label={node.source} />
                              {node.egress_type === "residential" ? (
                                <Tag tone="emerald" label="家宽" />
                              ) : null}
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
                            <div className="inline-flex items-center gap-1.5">
                              <button
                                type="button"
                                onClick={() => setInspectedNode(node)}
                                className="rounded-lg border border-[var(--line)] bg-[var(--paper)] px-2 py-1 text-[11px] font-medium text-[var(--ink-2)] hover:text-[var(--ink)]"
                              >
                                详情
                              </button>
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
                                            ? "bg-[var(--ok)] text-[var(--ok-fg)]"
                                            : opt === "deny"
                                              ? "bg-[var(--bad)] text-[var(--bad-fg)]"
                                              : "bg-[var(--accent)] text-[var(--accent-fg)]"
                                          : "text-[var(--ink-2)] hover:text-[var(--ink)]"
                                      }`}
                                    >
                                      {opt === "allow" ? "放行" : opt === "deny" ? "屏蔽" : "自动"}
                                    </button>
                                  );
                                })}
                              </div>
                            </div>
                          </td>
                        </tr>
                      ))
                    )}
                  </tbody>
                </table>
              </div>
              <div className="flex flex-wrap items-center justify-between gap-2 border-t border-[var(--line)] px-4 py-3">
                <span className="text-xs text-[var(--ink-3)]">
                  共 {residentialOnly ? displayedNodes.length : nodesTotal} 条节点记录
                </span>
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
          (() => {
            const outbox = overview.local?.usage_outbox;
            const outboxEnabled = Boolean(outbox?.enabled);
            const outboxPending = Number(outbox?.pending ?? outbox?.pending_events ?? 0);
            const outboxQuarantined = Number(
              outbox?.quarantined ?? outbox?.failed_events ?? 0
            );
            const uptimeS = overview.local?.uptime_s;
            const uptimeHours = uptimeS !== undefined ? uptimeS / 3600 : null;
            const cutoverPct =
              uptimeHours !== null ? Math.min(100, (uptimeHours / 48) * 100) : 0;
            const reconcile = summary?.backbone.reconcile;
            const minDriftBytes =
              typeof reconcile?.min_drift_bytes === "number" &&
              Number.isFinite(reconcile.min_drift_bytes)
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

            return (
              <div className="space-y-4">
                {/* Phase 2 Outbox Cutover Readiness Board */}
                <section
                  data-outbox-cutover-board
                  className="rounded-2xl border border-[var(--line)] bg-[var(--surface)] mc-glass p-4 shadow-[var(--shadow)] space-y-3"
                >
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <div>
                      <h3 className="text-sm font-semibold text-[var(--ink)]">
                        Phase 2 Outbox 切桥就绪看板
                      </h3>
                      <p className="mt-0.5 text-[11px] text-[var(--ink-2)]">
                        要求：Outbox 已开启、pending=0、quarantined=0、无对账异常且连续运行 ≥ 48.0h
                      </p>
                    </div>
                    <Tag
                      tone={cutoverReady ? "emerald" : "amber"}
                      label={cutoverReady ? "满足切桥门禁" : "观察窗口中"}
                    />
                  </div>

                  <div className="grid grid-cols-2 gap-3 sm:grid-cols-4 text-xs">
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
                            <div>噪底门槛：&gt;= {minDriftLabel} ({minDriftBytes} B)</div>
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
                      onClick={() => void loadQuarantines()}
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
                              <td className="px-3 py-2 font-mono-code font-medium text-[var(--ink)]">
                                {rec.node_name}
                              </td>
                              <td className="px-3 py-2 font-mono-code text-[11px] text-[var(--ink-2)]">
                                {rec.exit_ip || "—"} {rec.isp ? `(${rec.isp})` : ""}
                              </td>
                              <td className="px-3 py-2 text-[var(--ink-2)]">{rec.reason}</td>
                              <td className="px-3 py-2 font-mono-code text-[11px] text-[var(--ink-3)]">
                                {rec.quarantined_until || "—"}
                              </td>
                              <td className="px-4 py-2 text-right">
                                <button
                                  type="button"
                                  disabled={!canManage}
                                  onClick={() =>
                                    setPendingConfirm({
                                      title: `解除隔离 · ${rec.node_name}`,
                                      description: `确定提前解除业务线「${rec.service}」对节点「${rec.node_name}」的封禁隔离吗？`,
                                      confirmText: "确认解除",
                                      tone: "warning",
                                      run: async () => {
                                        await handleReleaseQuarantine(rec);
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

                <div className="overflow-hidden rounded-2xl border border-[var(--line)] bg-[var(--surface)] mc-glass shadow-[var(--shadow)]">
                  <header className="flex flex-wrap items-center justify-between gap-2 border-b border-[var(--line)] px-4 py-3">
                    <div className="flex flex-wrap items-center gap-2">
                      <h3 className="text-xs font-semibold text-[var(--ink)]">
                        最近健康事件流 (health-events.v1)
                      </h3>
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
                              onClick={() => setEventSourceFilter(pill.id)}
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
            );
          })()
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

      <HygieneDrawer
        isOpen={hygieneOpen}
        canManage={canManage}
        onClose={() => setHygieneOpen(false)}
        onRunHygiene={handleRunHygiene}
        onExecuted={async (rep) => {
          pushToast(
            `已安全软停用 ${rep.disabled_count ?? rep.disabled_slots?.length ?? 0} 个死源`,
            "success"
          );
          await refreshOverview();
        }}
      />

      <NodeInspectorDrawer
        node={inspectedNode}
        canManage={canManage}
        updatingPolicy={Boolean(inspectedNode && updatingNode === inspectedNode.name)}
        onClose={() => setInspectedNode(null)}
        onSharePolicy={applySharePolicy}
        onProbeNode={handleProbeSingleNode}
        onResetCircuit={handleResetNodeCircuit}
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
