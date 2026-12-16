import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import type { IpPoolSectionId } from "../../layout/PoolConsoleShell";
import type { HealthDonutSlice, HealthDonutStatsProps } from "../awesome-ui/HealthDonutStats";
import type { TailLogLine } from "../awesome-ui/LiveTailLogConsole";
import { useToast } from "../../lib/toast";
import type {
  ExportSelectedNode,
  HygieneReport,
  NodePresetOption,
  NodeSortOption,
  PoolAdminOverview,
  PoolManageNode,
  PoolTrendsPayload,
  ProbeResult,
  QuarantineRecord,
  QuarantinesPayload,
  RehomeNodeResult,
  SingleProbeResult,
  SubscriptionPreflightResult,
  SubscriptionSource,
} from "../../types/ippool";
import type { HygieneOptions } from "./HygieneDrawer";
import type { TrendRangeKey } from "./OverviewSection";
import {
  apiJson,
  classifyLogLevel,
  isResidentialOrStandalone,
  type BatchProbeSummary,
  type PendingConfirm,
  type SubFilterBucket,
} from "./shared";

const TREND_PARAMS: Record<TrendRangeKey, { hours: number; bucket: number }> = {
  "24h": { hours: 24, bucket: 60 },
  "72h": { hours: 72, bucket: 180 },
  "7d": { hours: 168, bucket: 360 },
};

export interface UseIpPoolControllerArgs {
  csrf: string;
  section: IpPoolSectionId;
  setSection: React.Dispatch<React.SetStateAction<IpPoolSectionId>>;
  overview: PoolAdminOverview;
  setOverview: React.Dispatch<React.SetStateAction<PoolAdminOverview>>;
  runningJobFlag: boolean;
}

export function useIpPoolController({
  csrf,
  section,
  setSection,
  overview,
  setOverview,
  runningJobFlag,
}: UseIpPoolControllerArgs) {
  const { pushToast } = useToast();
  const [reloading, setReloading] = useState(false);

  const [trendRange, setTrendRange] = useState<TrendRangeKey>("24h");
  const [trends, setTrends] = useState<PoolTrendsPayload | null>(null);
  const [trendsLoading, setTrendsLoading] = useState(false);
  const [trendsError, setTrendsError] = useState("");
  const trendsAbortRef = useRef<AbortController | null>(null);
  const trendsReqIdRef = useRef(0);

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
  const [nodeSort, setNodeSort] = useState<NodeSortOption>("policy");
  const [nodePreset, setNodePreset] = useState<NodePresetOption>("");
  const [availableNodeRegions, setAvailableNodeRegions] = useState<string[]>([]);
  const [availableNodeSources, setAvailableNodeSources] = useState<string[]>([]);
  const [updatingNode, setUpdatingNode] = useState<string | null>(null);
  const [selectedNodeNames, setSelectedNodeNames] = useState<Set<string>>(new Set());
  const [batchUpdating, setBatchUpdating] = useState(false);
  const [inspectedNode, setInspectedNode] = useState<PoolManageNode | null>(null);

  const [quarantines, setQuarantines] = useState<QuarantinesPayload | null>(null);
  const [quarantinesLoading, setQuarantinesLoading] = useState(false);
  const [quarantinesError, setQuarantinesError] = useState("");
  const [revivingNode, setRevivingNode] = useState<string | null>(null);
  const [eventSourceFilter, setEventSourceFilter] = useState<"" | "pool" | "share" | "entry">("");

  const [pendingConfirm, setPendingConfirm] = useState<PendingConfirm | null>(null);
  const [confirmBusy, setConfirmBusy] = useState(false);

  const loadTrends = useCallback(
    async (range: TrendRangeKey) => {
      const reqId = ++trendsReqIdRef.current;
      trendsAbortRef.current?.abort();
      const controller = new AbortController();
      trendsAbortRef.current = controller;

      const { hours, bucket } = TREND_PARAMS[range];
      setTrendsLoading(true);
      setTrendsError("");
      try {
        const res = await apiJson<PoolTrendsPayload>(
          `/ippool/api/trends?hours=${hours}&bucket_minutes=${bucket}`,
          csrf,
          { signal: controller.signal }
        );
        if (reqId !== trendsReqIdRef.current || controller.signal.aborted) return;
        setTrends(res);
      } catch (err) {
        if (
          controller.signal.aborted ||
          reqId !== trendsReqIdRef.current ||
          (err instanceof DOMException && err.name === "AbortError") ||
          (err instanceof Error && err.name === "AbortError")
        ) {
          return;
        }
        setTrendsError(err instanceof Error ? err.message : "加载历史趋势失败");
      } finally {
        if (reqId === trendsReqIdRef.current) {
          if (trendsAbortRef.current === controller) trendsAbortRef.current = null;
          setTrendsLoading(false);
        }
      }
    },
    [csrf]
  );

  const overviewAbortRef = useRef<AbortController | null>(null);
  const overviewReqIdRef = useRef(0);

  const fetchLatestOverview = useCallback(
    async ({ silent }: { silent: boolean }) => {
      const reqId = ++overviewReqIdRef.current;
      overviewAbortRef.current?.abort();
      const controller = new AbortController();
      overviewAbortRef.current = controller;

      if (!silent) setReloading(true);
      try {
        const next = await apiJson<PoolAdminOverview>("/ippool/api/overview", csrf, {
          signal: controller.signal,
        });
        if (reqId !== overviewReqIdRef.current || controller.signal.aborted) return;
        setOverview(next);
      } catch (err) {
        if (
          controller.signal.aborted ||
          reqId !== overviewReqIdRef.current ||
          (err instanceof DOMException && err.name === "AbortError") ||
          (err instanceof Error && err.name === "AbortError")
        ) {
          return;
        }
        if (!silent) {
          pushToast(err instanceof Error ? err.message : "刷新池概览失败", "error");
        }
      } finally {
        if (reqId === overviewReqIdRef.current) {
          if (overviewAbortRef.current === controller) overviewAbortRef.current = null;
          setReloading(false);
        }
      }
    },
    [csrf, pushToast, setOverview]
  );

  const refreshOverview = useCallback(async () => {
    await fetchLatestOverview({ silent: false });
  }, [fetchLatestOverview]);

  const loadNodes = useCallback(
    async (targetPage = nodesPage, searchOverride?: string) => {
      const reqId = ++nodesReqIdRef.current;
      nodesAbortRef.current?.abort();
      const controller = new AbortController();
      nodesAbortRef.current = controller;

      setNodesLoading(true);
      try {
        const effectiveSearch = (searchOverride ?? nodeSearch).trim();
        const params = new URLSearchParams({
          page: String(targetPage),
          page_size: nodePreset === "residential_standalone" ? "100" : "20",
          sort: nodeSort,
        });
        if (effectiveSearch) params.set("q", effectiveSearch);
        if (nodeRegion) params.set("region", nodeRegion);
        if (nodeStatus) params.set("status", nodeStatus);
        if (nodePolicy) params.set("policy", nodePolicy);
        if (nodeSource) params.set("source", nodeSource);
        if (nodePreset) params.set("preset", nodePreset);
        const res = await apiJson<{
          total: number;
          page: number;
          total_pages: number;
          regions: string[];
          sources: string[];
          items: PoolManageNode[];
        }>(`/ippool/api/nodes?${params.toString()}`, csrf, {
          signal: controller.signal,
        });
        if (reqId !== nodesReqIdRef.current || controller.signal.aborted) return;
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
          if (nodesAbortRef.current === controller) nodesAbortRef.current = null;
          setNodesLoading(false);
        }
      }
    },
    [
      csrf,
      nodePolicy,
      nodePreset,
      nodeRegion,
      nodeSearch,
      nodeSort,
      nodeSource,
      nodeStatus,
      nodesPage,
      pushToast,
    ]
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
      const res = await apiJson<QuarantinesPayload>("/ippool/api/quarantines", csrf);
      setQuarantines(res);
    } catch (err) {
      setQuarantinesError(err instanceof Error ? err.message : "加载服务级隔离记录失败");
    } finally {
      setQuarantinesLoading(false);
    }
  }, [csrf]);

  useEffect(() => {
    if (section !== "overview" || !overview.pool_reachable) {
      trendsAbortRef.current?.abort();
      trendsAbortRef.current = null;
      return;
    }
    void loadTrends(trendRange);
    return () => {
      trendsAbortRef.current?.abort();
    };
  }, [section, trendRange, overview.pool_reachable, loadTrends]);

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
  }, [
    section,
    nodesPage,
    nodeRegion,
    nodeStatus,
    nodePolicy,
    nodeSource,
    nodeSort,
    nodePreset,
    nodeSearch,
    loadNodes,
  ]);

  useEffect(() => {
    if (section === "diagnostics") {
      void loadQuarantines();
    }
  }, [section, loadQuarantines]);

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
      void fetchLatestOverview({ silent: true });
    }, 3000);
    return () => {
      window.clearInterval(timer);
      overviewAbortRef.current?.abort();
    };
  }, [runningJobFlag, fetchLatestOverview, refreshOverview]);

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
        slices: egressSlices.length
          ? egressSlices
          : ([{ label: "暂无", value: 0, tone: "zinc" }] as HealthDonutSlice[]),
        action: { label: "管理订阅源", onClick: () => setSection("subscriptions") },
      },
    ];
  }, [summary, totalNodes, healthyNodes, degradedNodes, deadNodes, unmanagedNodes, setSection]);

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
    () =>
      nodePreset === "residential_standalone"
        ? nodes.filter((n) => isResidentialOrStandalone(n))
        : nodes,
    [nodes, nodePreset]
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

  const handlePreflight = (url: string) =>
    apiJson<SubscriptionPreflightResult>("/ippool/api/subscriptions/preflight", csrf, {
      method: "POST",
      jsonBody: { url },
    });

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
        csrf,
        { method: "POST", jsonBody: { ...payload, trigger_refresh: false } }
      );
      let startedJobId = res.job?.id || "";
      let refreshError = "";
      if (wantsTargetedRefresh && res.source?.slot) {
        try {
          const refRes = await apiJson<{ job?: { id?: string } }>(
            "/ippool/api/subscriptions/refresh",
            csrf,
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
    async (opts: HygieneOptions, dryRun: boolean) =>
      apiJson<HygieneReport>("/ippool/api/subscriptions/hygiene", csrf, {
        method: "POST",
        jsonBody: { ...opts, dry_run: dryRun },
      }),
    [csrf]
  );

  const handleTriggerSlotRefresh = async (src: SubscriptionSource) => {
    setRefreshingSlot(src.slot);
    try {
      await apiJson("/ippool/api/subscriptions/refresh", csrf, {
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
      await apiJson(`/ippool/api/subscriptions/${slot}/update`, csrf, {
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
      await apiJson(`/ippool/api/subscriptions/${src.slot}/update`, csrf, {
        method: "POST",
        jsonBody: { enabled: nextEnabled },
      });
      pushToast(`${src.env_key} 已${nextEnabled ? "启用" : "停用"}`, "info");
      await refreshOverview();
    } catch (err) {
      pushToast(err instanceof Error ? err.message : "切换状态失败", "error");
    }
  };

  const handleDeleteSource = async (src: SubscriptionSource) => {
    await apiJson(`/ippool/api/subscriptions/${src.slot}/delete`, csrf, {
      method: "POST",
      jsonBody: { purge: true },
    });
    pushToast(`${src.env_key} 已永久移除`, "info");
    await refreshOverview();
  };

  const handleProbeSlot = async (src: SubscriptionSource) => {
    setProbingSlot(src.slot);
    try {
      const res = await apiJson<{ preflight: SubscriptionPreflightResult }>(
        `/ippool/api/subscriptions/${src.slot}/probe`,
        csrf,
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
      const res = await apiJson<BatchProbeSummary>("/ippool/api/subscriptions/probe-all", csrf, {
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
      await apiJson("/ippool/api/subscriptions/refresh", csrf, {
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
        csrf,
        { method: "POST", jsonBody: { force } }
      );
      pushToast(
        res.coalesced
          ? res.message || "15 秒内已合并去重探活请求"
          : force
            ? "已触发全池强制重探 (含 DEAD)"
            : "已触发全池健康探活",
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
        csrf,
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
      await apiJson("/ippool/api/nodes/share-policy", csrf, {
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
        csrf,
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

  const handleProbeSingleNode = (nodeName: string) =>
    apiJson<SingleProbeResult>("/ippool/api/nodes/probe", csrf, {
      method: "POST",
      jsonBody: { name: nodeName },
    });

  const handleProbeNodeTarget = (nodeName: string, targetUrl: string) =>
    apiJson<ProbeResult>("/ippool/api/nodes/probe-target", csrf, {
      method: "POST",
      jsonBody: { name: nodeName, target_url: targetUrl },
    });

  const handleResetNodeCircuit = async (nodeName: string) => {
    await apiJson("/ippool/api/nodes/reset-circuit", csrf, {
      method: "POST",
      jsonBody: { name: nodeName },
    });
    pushToast(`节点 ${nodeName} 熔断已重置为 healthy`, "success");
    setInspectedNode((prev) =>
      prev && prev.name === nodeName
        ? {
            ...prev,
            status: "healthy",
            share_status: "alive",
            circuit_state: "healthy",
            consecutive_failures: 0,
          }
        : prev
    );
    await Promise.all([loadNodes(nodesPage), refreshOverview()]);
  };

  const handleToggleNodeEnabled = async (nodeName: string, enabled: boolean) => {
    const res = await apiJson<{ node?: Partial<PoolManageNode> }>("/ippool/api/nodes/toggle", csrf, {
      method: "POST",
      jsonBody: { name: nodeName, enabled },
    });
    pushToast(`节点 ${nodeName} 已${enabled ? "启用" : "停用"}`, "success");
    setInspectedNode((prev) => {
      if (!prev || prev.name !== nodeName) return prev;
      const nextStatus = res.node?.status || (enabled ? "unprobed" : "disabled");
      return {
        ...prev,
        ...(res.node || {}),
        status: nextStatus,
        circuit_state: res.node?.circuit_state || nextStatus,
        bindings_count: enabled ? prev.bindings_count : 0,
      };
    });
    await Promise.all([loadNodes(nodesPage), refreshOverview()]);
  };

  const handleRehomeNode = async (nodeName: string) => {
    const res = await apiJson<RehomeNodeResult>("/ippool/api/nodes/rehome", csrf, {
      method: "POST",
      jsonBody: { name: nodeName },
    });
    pushToast(`节点 ${nodeName} 已迁移 ${res.rehomed_count || 0} 条租约绑定`, "success");
    setInspectedNode((prev) =>
      prev && prev.name === nodeName
        ? { ...prev, bindings_count: Number(res.rehome_blocked_count || 0) }
        : prev
    );
    await Promise.all([loadNodes(nodesPage), refreshOverview()]);
    return res;
  };

  const handleReleaseQuarantine = async (rec: QuarantineRecord) => {
    await apiJson("/ippool/api/quarantines/release", csrf, {
      method: "POST",
      jsonBody: { service: rec.service, node_id: rec.node_name },
    });
    pushToast(`已解除 ${rec.service} 对 ${rec.node_name} 的隔离`, "success");
    await Promise.all([loadQuarantines(), refreshOverview()]);
  };

  const handleReviveNode = async (nodeName: string) => {
    setRevivingNode(nodeName);
    try {
      await apiJson("/ippool/api/nodes/revive", csrf, {
        method: "POST",
        jsonBody: { name: nodeName },
      });
      pushToast(`节点 ${nodeName} 已从墓碑恢复为 unprobed`, "success");
      await refreshOverview();
    } finally {
      setRevivingNode(null);
    }
  };

  return {
    pushToast,
    reloading,
    summary,
    subsData,
    jobsData,
    availableRelays,
    policy,
    canManage,
    totalNodes,
    healthyNodes,
    degradedNodes,
    deadNodes,
    healthPct,
    subWarningCount,
    donutCards,
    trendRange,
    setTrendRange,
    trends,
    trendsLoading,
    trendsError,
    loadTrends,
    refreshOverview,
    subBucket,
    setSubBucket,
    subQuery,
    setSubQuery,
    filteredSources,
    importOpen,
    setImportOpen,
    hygieneOpen,
    setHygieneOpen,
    editingSource,
    setEditingSource,
    mutating,
    probingSlot,
    refreshingSlot,
    batchProbing,
    batchReport,
    logMode,
    setLogMode,
    logLines,
    nodes,
    displayedNodes,
    nodesTotal,
    nodesPage,
    setNodesPage,
    nodesTotalPages,
    nodesLoading,
    nodeSearchInput,
    setNodeSearchInput,
    commitNodeSearch,
    nodeRegion,
    setNodeRegion,
    nodeStatus,
    setNodeStatus,
    nodePolicy,
    setNodePolicy,
    nodeSource,
    setNodeSource,
    nodeSort,
    setNodeSort,
    nodePreset,
    setNodePreset,
    availableNodeRegions,
    availableNodeSources,
    updatingNode,
    selectedNodeNames,
    setSelectedNodeNames,
    batchUpdating,
    inspectedNode,
    setInspectedNode,
    quarantines,
    quarantinesLoading,
    quarantinesError,
    revivingNode,
    eventSourceFilter,
    setEventSourceFilter,
    filteredHealthEvents,
    pendingConfirm,
    setPendingConfirm,
    confirmBusy,
    setConfirmBusy,
    selectedExportNodes,
    loadQuarantines,
    handlePreflight,
    handleImport,
    handleRunHygiene,
    handleTriggerSlotRefresh,
    handleEditSave,
    handleToggleEnabled,
    handleDeleteSource,
    handleProbeSlot,
    runProbeAll,
    handleTriggerRefresh,
    handleTriggerPoolProbe,
    handleSyncPoolFeed,
    applySharePolicy,
    applyBatchSharePolicy,
    handleProbeSingleNode,
    handleProbeNodeTarget,
    handleResetNodeCircuit,
    handleToggleNodeEnabled,
    handleRehomeNode,
    handleReleaseQuarantine,
    handleReviveNode,
  };
}
