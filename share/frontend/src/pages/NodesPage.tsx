// Source: awesome-ui v3.19.0 llms.txt #265 SegmentedControl (prompt #57), #77 MetricStrip,
// #96 FilterToolbar, #80 PageHeader, #70 Tag
import React, { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { AppShell } from "../layout/AppShell";
import { AlertBanner } from "../components/awesome-ui/AlertBanner";
import { DataTable, type DataTableColumn, type DataTableRow } from "../components/awesome-ui/DataTable";
import { EmptyState } from "../components/awesome-ui/EmptyState";
import EventTagGrid, { type EventTagGroup } from "../components/awesome-ui/EventTagGrid";
import { FilterToolbar, type FilterChip } from "../components/awesome-ui/FilterToolbar";
import { MetricStrip, type MetricStripItem } from "../components/awesome-ui/MetricStrip";
import { NoResultsState } from "../components/awesome-ui/NoResultsState";
import { PageHeader } from "../components/awesome-ui/PageHeader";
import { SegmentBreakdownBars, type SegmentBreakdownItem } from "../components/awesome-ui/SegmentBreakdownBars";
import { SegmentedControl } from "../components/awesome-ui/SegmentedControl";
import { SideDrawer } from "../components/awesome-ui/SideDrawer";
import { SpotlightGlareCard } from "../components/awesome-ui/SpotlightGlareCard";
import { StatusIndicator, type StatusType } from "../components/awesome-ui/StatusIndicator";
import { Tabs, type TabItem } from "../components/awesome-ui/Tabs";
import { Tag, type TagTone } from "../components/awesome-ui/Tag";
import { UiIcon } from "../components/awesome-ui/UiIcon";
import { detectNodeRegion, matchRegionSearch } from "../lib/regionSearch";
import { copyText } from "../lib/clipboard";
import { calcPercentile, fmtIsoLocal, fmtLatencyMs, isValidLatency } from "../lib/format";
import { useToast } from "../lib/toast";
import type { PageBootstrap, PoolNode } from "../types/bootstrap";

export type NodesBootstrap = Extract<PageBootstrap, { page: "nodes" }>;

export interface NodesPageProps {
  data: NodesBootstrap;
}

type NodeStatusKey = "alive" | "suspect" | "dead" | "pending" | "unmanaged";
type FilterTabId = "all" | "alive" | "suspect" | "dead" | "other";
export type NodeSourceBucket = "all" | "ip-pool" | "core";

/**
 * Classifies a /nodes item into IP-Pool curated or self-built core using source/group/tags/name metadata.
 */
export function classifyNodeSource(node: PoolNode): Exclude<NodeSourceBucket, "all"> {
  const src = String(node.source || "").trim().toLowerCase();
  if (src === "ip-pool" || src === "ippool" || src === "pool") {
    return "ip-pool";
  }
  if (src) {
    return "core";
  }
  const grp = String(node.group || "").trim().toLowerCase();
  if (grp === "ip-pool" || grp === "ippool" || grp.includes("ip-pool")) {
    return "ip-pool";
  }
  if (Array.isArray(node.tags)) {
    const hasPoolTag = node.tags.some((t) => {
      const low = String(t || "").trim().toLowerCase();
      return low === "ip-pool" || low === "ippool";
    });
    if (hasPoolTag) return "ip-pool";
  }
  const lowName = String(node.name || "").trim().toLowerCase();
  if (lowName.startsWith("[ip-pool]") || lowName.startsWith("ip-pool ") || lowName.includes("[ip-pool]")) {
    return "ip-pool";
  }
  return "core";
}

function countNodeStatuses(list: ReadonlyArray<PoolNode>) {
  let alive = 0;
  let suspect = 0;
  let dead = 0;
  let pending = 0;
  let unmanaged = 0;

  for (const node of list) {
    const st = normalizeStatus(node);
    if (st === "alive") alive += 1;
    else if (st === "suspect") suspect += 1;
    else if (st === "dead") dead += 1;
    else if (st === "pending") pending += 1;
    else unmanaged += 1;
  }

  return {
    alive,
    suspect,
    dead,
    pending,
    unmanaged,
    other: pending + unmanaged,
    total: list.length,
  };
}

const STATUS_META: Record<
  NodeStatusKey,
  { label: string; tagTone: TagTone; fallbackText: string }
> = {
  alive: { label: "可用", tagTone: "emerald", fallbackText: "未测" },
  suspect: { label: "存疑", tagTone: "amber", fallbackText: "探测失败" },
  dead: { label: "死亡", tagTone: "rose", fallbackText: "不可达" },
  pending: { label: "检测中", tagTone: "neutral", fallbackText: "检测中" },
  unmanaged: { label: "未纳管", tagTone: "neutral", fallbackText: "网关未加载" },
};

const SEGMENT_TONES: Array<NonNullable<SegmentBreakdownItem["tone"]>> = [
  "accent",
  "emerald",
  "amber",
  "rose",
];

function normalizeStatus(node: PoolNode): NodeStatusKey {
  const st = String(node.status || (node.alive ? "alive" : "dead"));
  if (st === "alive" || st === "suspect" || st === "dead" || st === "pending" || st === "unmanaged") {
    return st;
  }
  return "pending";
}

function isTimed(node: PoolNode, status: NodeStatusKey): node is PoolNode & { delay: number } {
  return (status === "alive" || status === "suspect") && isValidLatency(node.delay);
}

function formatDelayLabel(node: PoolNode, status: NodeStatusKey): string {
  if (isTimed(node, status)) {
    return fmtLatencyMs(node.delay);
  }
  if (status === "suspect" && node.fails) {
    return `连续失败 ${Math.round(node.fails)} 次`;
  }
  return STATUS_META[status].fallbackText;
}

function delayTextColor(delay: number): string {
  if (delay < 200) return "text-emerald-600 dark:text-emerald-400";
  if (delay < 600) return "text-amber-600 dark:text-amber-400";
  return "text-rose-600 dark:text-rose-400";
}

function delayBarColor(delay: number): string {
  if (delay < 200) return "bg-emerald-500";
  if (delay < 600) return "bg-amber-500";
  return "bg-rose-500";
}

function formatTimeStampNow(): string {
  const d = new Date();
  const hh = String(d.getHours()).padStart(2, "0");
  const mm = String(d.getMinutes()).padStart(2, "0");
  const ss = String(d.getSeconds()).padStart(2, "0");
  return `更新于 ${hh}:${mm}:${ss}`;
}

const NodesInner: React.FC<NodesPageProps> = ({ data }) => {
  const { pushToast } = useToast();
  const [nodes, setNodes] = useState<PoolNode[]>(data.nodes || []);
  const [poolP50, setPoolP50] = useState<number | null>(() =>
    isValidLatency(data.pool_p50_latency_ms)
      ? data.pool_p50_latency_ms
      : isValidLatency(data.poolShowcase?.share_export?.p50_latency_ms)
        ? data.poolShowcase.share_export.p50_latency_ms
        : null
  );
  const [poolP90, setPoolP90] = useState<number | null>(() =>
    isValidLatency(data.pool_p90_latency_ms)
      ? data.pool_p90_latency_ms
      : isValidLatency(data.poolShowcase?.share_export?.p90_latency_ms)
        ? data.poolShowcase.share_export.p90_latency_ms
        : null
  );
  const [probeError, setProbeError] = useState<string>(data.error || "");
  const [updatedStamp, setUpdatedStamp] = useState<string>("已加载");
  const [refreshing, setRefreshing] = useState(false);
  const refreshAbortRef = useRef<AbortController | null>(null);
  const refreshReqIdRef = useRef(0);

  const [sourceFilter, setSourceFilter] = useState<NodeSourceBucket>("all");
  const [regionFilter, setRegionFilter] = useState<string | null>(null);
  const [showAllRegions, setShowAllRegions] = useState<boolean>(false);
  const [statusTab, setStatusTab] = useState<FilterTabId>("all");
  const [protocolFilter, setProtocolFilter] = useState<string>("all");
  const [search, setSearch] = useState(() => {
    if (typeof window === "undefined") return "";
    return (new URLSearchParams(window.location.search).get("q") || "").trim();
  });
  const [viewMode, setViewMode] = useState<"grid" | "list">("grid");
  const [selectedNode, setSelectedNode] = useState<PoolNode | null>(null);
  const [sortState, setSortState] = useState<{ key: string; dir: "asc" | "desc" } | null>(null);

  const refreshNodes = useCallback(
    async (manual: boolean) => {
      const reqId = ++refreshReqIdRef.current;
      refreshAbortRef.current?.abort();
      const controller = new AbortController();
      refreshAbortRef.current = controller;

      setRefreshing(true);
      try {
        const resp = await fetch("/nodes/api", {
          credentials: "same-origin",
          signal: controller.signal,
        });
        const payload = (await resp.json()) as {
          ok?: boolean;
          nodes?: PoolNode[];
          error?: string | null;
          pool_p50_latency_ms?: number | null;
          pool_p90_latency_ms?: number | null;
        };
        if (reqId !== refreshReqIdRef.current || controller.signal.aborted) return;
        if (resp.ok && payload && payload.ok) {
          setNodes(Array.isArray(payload.nodes) ? payload.nodes : []);
          setProbeError(payload.error || "");
          if ("pool_p50_latency_ms" in payload) {
            setPoolP50(
              isValidLatency(payload.pool_p50_latency_ms)
                ? payload.pool_p50_latency_ms
                : null
            );
          }
          if ("pool_p90_latency_ms" in payload) {
            setPoolP90(
              isValidLatency(payload.pool_p90_latency_ms)
                ? payload.pool_p90_latency_ms
                : null
            );
          }
          setUpdatedStamp(formatTimeStampNow());
          if (manual) pushToast("节点状态已刷新", "success");
        } else {
          if (payload?.error) setProbeError(payload.error);
          if (manual) pushToast("节点池暂时不可用", "warning");
        }
      } catch (err) {
        if (
          controller.signal.aborted ||
          reqId !== refreshReqIdRef.current ||
          (err instanceof DOMException && err.name === "AbortError") ||
          (err instanceof Error && err.name === "AbortError")
        ) {
          return;
        }
        if (manual) pushToast("刷新失败，请稍后重试", "error");
      } finally {
        if (reqId === refreshReqIdRef.current) {
          if (refreshAbortRef.current === controller) refreshAbortRef.current = null;
          setRefreshing(false);
        }
      }
    },
    [pushToast]
  );

  useEffect(() => {
    const timer = window.setInterval(() => {
      if (typeof document !== "undefined" && !document.hidden) {
        void refreshNodes(false);
      }
    }, 15000);
    return () => {
      window.clearInterval(timer);
      refreshAbortRef.current?.abort();
      refreshAbortRef.current = null;
    };
  }, [refreshNodes]);

  const counts = useMemo(() => countNodeStatuses(nodes), [nodes]);

  const sourceCounts = useMemo(() => {
    let ipPool = 0;
    let core = 0;
    for (const node of nodes) {
      if (classifyNodeSource(node) === "ip-pool") ipPool += 1;
      else core += 1;
    }
    return { all: nodes.length, ipPool, core };
  }, [nodes]);

  const sourceScopedNodes = useMemo(
    () =>
      sourceFilter === "all"
        ? nodes
        : nodes.filter((node) => classifyNodeSource(node) === sourceFilter),
    [nodes, sourceFilter]
  );

  const scopedCounts = useMemo(() => countNodeStatuses(sourceScopedNodes), [sourceScopedNodes]);

  const regionOptions = useMemo(() => {
    const map = new Map<string, number>();
    for (const node of sourceScopedNodes) {
      const reg = detectNodeRegion(node);
      if (reg) {
        map.set(reg, (map.get(reg) || 0) + 1);
      }
    }
    return Array.from(map.entries()).sort((a, b) => b[1] - a[1] || a[0].localeCompare(b[0], "zh-CN"));
  }, [sourceScopedNodes]);

  const visibleRegionOptions = useMemo(() => {
    if (showAllRegions || regionOptions.length <= 12) return regionOptions;
    const head = regionOptions.slice(0, 12);
    if (regionFilter && !head.some(([reg]) => reg === regionFilter)) {
      const activeEntry = regionOptions.find(([reg]) => reg === regionFilter);
      if (activeEntry) return [...head, activeEntry];
    }
    return head;
  }, [regionOptions, showAllRegions, regionFilter]);

  const probedCount = counts.alive + counts.suspect + counts.dead;
  const healthStatus: StatusType =
    probedCount > 0 && counts.alive === probedCount
      ? "online"
      : counts.alive > 0
        ? "busy"
        : "offline";
  const healthLabel =
    healthStatus === "online" ? "全部可用" : healthStatus === "busy" ? "部分可用" : "暂无可用";

  const protocolBreakdown = useMemo(() => {
    const map = new Map<string, number>();
    for (const node of sourceScopedNodes) {
      const proto = String(node.type || "unknown").toLowerCase();
      map.set(proto, (map.get(proto) || 0) + 1);
    }
    return Array.from(map.entries()).sort((a, b) => b[1] - a[1]);
  }, [sourceScopedNodes]);

  const segmentItems: SegmentBreakdownItem[] = useMemo(
    () =>
      protocolBreakdown.map(([proto, count], idx) => ({
        label: proto,
        value: count,
        tone: SEGMENT_TONES[idx % SEGMENT_TONES.length],
      })),
    [protocolBreakdown]
  );

  const statusTabs: TabItem[] = useMemo(
    () => [
      { id: "all", label: "全部", badge: scopedCounts.total },
      { id: "alive", label: "可用", badge: scopedCounts.alive, icon: "check-circle" },
      { id: "suspect", label: "存疑", badge: scopedCounts.suspect, icon: "alert-triangle" },
      { id: "dead", label: "死亡", badge: scopedCounts.dead, icon: "circle-x" },
      { id: "other", label: "未探测", badge: scopedCounts.other, icon: "clock" },
    ],
    [scopedCounts.total, scopedCounts.alive, scopedCounts.suspect, scopedCounts.dead, scopedCounts.other]
  );

  const filteredNodes = useMemo(() => {
    const term = search.trim().toLowerCase();
    return sourceScopedNodes.filter((node) => {
      const st = normalizeStatus(node);
      if (statusTab === "other") {
        if (st !== "pending" && st !== "unmanaged") return false;
      } else if (statusTab !== "all" && st !== statusTab) {
        return false;
      }
      if (regionFilter) {
        const reg = detectNodeRegion(node);
        if (reg !== regionFilter && !matchRegionSearch(String(node.name || ""), String(node.type || ""), regionFilter)) {
          return false;
        }
      }
      if (protocolFilter !== "all") {
        const proto = String(node.type || "unknown").toLowerCase();
        if (proto !== protocolFilter) return false;
      }
      if (term && !matchRegionSearch(String(node.name || ""), String(node.type || ""), term)) {
        return false;
      }
      return true;
    });
  }, [sourceScopedNodes, statusTab, regionFilter, protocolFilter, search]);

  const hasFilters =
    sourceFilter !== "all" ||
    regionFilter !== null ||
    statusTab !== "all" ||
    protocolFilter !== "all" ||
    search.trim() !== "";

  const latencyMetrics = useMemo(() => {
    const timedDelays: number[] = [];
    for (const node of filteredNodes) {
      const st = normalizeStatus(node);
      if (isTimed(node, st) && node.delay > 0) {
        timedDelays.push(node.delay);
      }
    }
    const clientP50 = calcPercentile(timedDelays, 0.5);
    const clientP90 = calcPercentile(timedDelays, 0.9);
    const bootstrapP50 = !hasFilters && timedDelays.length === 0 ? poolP50 : null;
    const bootstrapP90 = !hasFilters && timedDelays.length === 0 ? poolP90 : null;
    return {
      p50: clientP50 ?? bootstrapP50,
      p90: clientP90 ?? bootstrapP90,
      sampleCount: timedDelays.length,
    };
  }, [filteredNodes, hasFilters, poolP50, poolP90]);

  const metricItems: MetricStripItem[] = [
    { label: "可用", value: scopedCounts.alive, icon: "check-circle" },
    { label: "存疑", value: scopedCounts.suspect, icon: "alert-triangle" },
    { label: "死亡", value: scopedCounts.dead, icon: "circle-x" },
    {
      label: "P50 中位延迟",
      value: fmtLatencyMs(latencyMetrics.p50),
      deltaLabel:
        isValidLatency(latencyMetrics.p90)
          ? `P90 ${fmtLatencyMs(latencyMetrics.p90)} · ${filteredNodes.length} 节点`
          : `共 ${filteredNodes.length} 个节点`,
      icon: "zap",
    },
  ];

  const sortedNodes = useMemo(() => {
    if (!sortState) return filteredNodes;
    const { key, dir } = sortState;
    const mult = dir === "asc" ? 1 : -1;
    return [...filteredNodes].sort((a, b) => {
      if (key === "delay") {
        const sa = normalizeStatus(a);
        const sb = normalizeStatus(b);
        const da = isTimed(a, sa) ? a.delay : Number.POSITIVE_INFINITY;
        const db = isTimed(b, sb) ? b.delay : Number.POSITIVE_INFINITY;
        if (da === db) return String(a.name).localeCompare(String(b.name)) * mult;
        return (da - db) * mult;
      }
      if (key === "type") {
        return String(a.type || "").localeCompare(String(b.type || "")) * mult;
      }
      if (key === "status") {
        return normalizeStatus(a).localeCompare(normalizeStatus(b)) * mult;
      }
      return String(a.name || "").localeCompare(String(b.name || "")) * mult;
    });
  }, [filteredNodes, sortState]);

  const activeChips: FilterChip[] = useMemo(() => {
    const list: FilterChip[] = [];
    if (sourceFilter !== "all") {
      list.push({
        label: "来源",
        value: sourceFilter === "ip-pool" ? "IP-Pool 精选" : "自建与核心",
        valueTone: sourceFilter === "ip-pool" ? "emerald" : "accent",
        removable: true,
      });
    }
    if (regionFilter) {
      list.push({
        label: "区域",
        value: regionFilter,
        valueTone: "accent",
        removable: true,
      });
    }
    if (statusTab !== "all") {
      const tabLabel = statusTabs.find((t) => t.id === statusTab)?.label || statusTab;
      list.push({
        label: "状态",
        value: tabLabel,
        valueTone: statusTab === "alive" ? "emerald" : statusTab === "dead" ? "rose" : "amber",
        removable: true,
      });
    }
    if (protocolFilter !== "all") {
      list.push({
        label: "协议",
        value: protocolFilter,
        valueTone: "accent",
        removable: true,
      });
    }
    if (search.trim()) {
      list.push({
        label: "筛选",
        value: search.trim(),
        valueTone: "accent",
        removable: true,
      });
    }
    return list;
  }, [sourceFilter, regionFilter, statusTab, protocolFilter, statusTabs, search]);

  const clearUrlQueryIfNeeded = () => {
    if (
      typeof window !== "undefined" &&
      window.location.search.includes("q=") &&
      typeof window.history?.replaceState === "function"
    ) {
      window.history.replaceState(null, "", window.location.pathname || "/nodes");
    }
  };

  const handleSearchChange = (value: string) => {
    setSearch(value);
    if (!value.trim()) clearUrlQueryIfNeeded();
  };

  const handleChipRemove = (_index: number, chip: FilterChip) => {
    if (chip.label === "来源") setSourceFilter("all");
    if (chip.label === "区域") setRegionFilter(null);
    if (chip.label === "状态") setStatusTab("all");
    if (chip.label === "协议") setProtocolFilter("all");
    if (chip.label === "筛选") handleSearchChange("");
  };

  const clearAllFilters = () => {
    handleSearchChange("");
    setSourceFilter("all");
    setRegionFilter(null);
    setStatusTab("all");
    setProtocolFilter("all");
  };

  const tableColumns: DataTableColumn[] = [
    { key: "name", label: "节点名称", align: "left" },
    { key: "status", label: "状态", align: "left" },
    { key: "delay", label: "延迟", align: "right" },
    { key: "type", label: "协议", align: "left" },
    { key: "transport", label: "传输", align: "left" },
    { key: "subState", label: "订阅状态", align: "left" },
  ];

  const tableRows: DataTableRow[] = useMemo(
    () =>
      sortedNodes.map((node) => {
        const st = normalizeStatus(node);
        return {
          name: node.name,
          status: STATUS_META[st].label,
          delay: formatDelayLabel(node, st),
          type: node.type || "unknown",
          transport: node.udp ? "UDP" : "TCP",
          subState: st === "dead" ? "已移出订阅" : "通过订阅使用",
        };
      }),
    [sortedNodes]
  );

  const alignedAtFormatted = data.alignedAt ? fmtIsoLocal(data.alignedAt) : "";

  const inspectorGroups = useMemo<EventTagGroup[]>(() => {
    if (!selectedNode) return [];
    const st = normalizeStatus(selectedNode);
    const meta = STATUS_META[st];
    const sourceBucket = classifyNodeSource(selectedNode);
    const detectedRegion = detectNodeRegion(selectedNode);
    return [
      {
        id: "basic",
        title: "基础属性",
        tags: [
          { key: "节点名称", value: selectedNode.name, link: true },
          {
            key: "节点来源",
            value: sourceBucket === "ip-pool" ? "IP-Pool 精选" : "自建与核心",
          },
          ...(detectedRegion ? [{ key: "所属区域", value: detectedRegion }] : []),
          { key: "协议类型", value: selectedNode.type || "unknown" },
          { key: "传输支持", value: selectedNode.udp ? "支持 UDP" : "仅 TCP" },
          { key: "当前状态", value: meta.label },
        ],
      },
      {
        id: "probe",
        title: "链路探活状态",
        tags: [
          { key: "探测延迟", value: formatDelayLabel(selectedNode, st) },
          {
            key: "订阅状态",
            value: st === "dead" ? "已移出订阅（每日复测）" : "已包含在订阅中",
            link: st !== "dead",
          },
          {
            key: "连续失败",
            value:
              typeof selectedNode.fails === "number" && selectedNode.fails > 0
                ? `${selectedNode.fails} 次`
                : "0 次",
          },
          { key: "安全范围", value: "不含地址与凭据" },
        ],
      },
    ];
  }, [selectedNode]);

  return (
    <div className="space-y-6">
      <section className="space-y-3 border-b border-[var(--line)] pb-5">
        <PageHeader
          title="节点现状"
          description="站点自维护节点池：每个节点都经网关真实链路（含中继）定期探测；死亡节点自动移出订阅并每日复测，未纳管节点不探测也不移除。本页不含服务器地址与凭据。"
          actions={[
            {
              id: "ippool-showcase",
              label: "全局数据看板",
              icon: "activity",
              variant: "secondary",
              href: data.role === "admin" ? "/admin?tab=showcase" : "/ippool",
            },
            {
              id: "refresh-nodes",
              label: refreshing ? "刷新中..." : "刷新",
              icon: "refresh",
              variant: "secondary",
            },
          ]}
          onAction={(action) => {
            if (action.id === "refresh-nodes" && !refreshing) void refreshNodes(true);
          }}
        />

        <div className="flex flex-wrap items-center justify-between gap-2 text-xs">
          <div className="flex flex-wrap items-center gap-3">
            <StatusIndicator
              status={healthStatus}
              label={healthLabel}
              pingMs={latencyMetrics.p50 != null ? Math.round(latencyMetrics.p50) : undefined}
            />
            <span className="tabular text-[var(--ink-3)]">
              可用 {counts.alive} / {counts.total} 个节点
            </span>
          </div>
          <span id="nodes-updated" className="font-mono-code text-xs text-[var(--ink-3)]">
            {updatedStamp}
          </span>
        </div>
      </section>

      {(probeError || data.aligned === true || data.aligned === false) && (
        <div className="space-y-2.5">
          {probeError ? (
            <AlertBanner
              tone="warning"
              title={`节点池暂时无法探测：${probeError}`}
              description="当前显示的是最近一次探测结果。"
            />
          ) : null}
          {data.aligned === true ? (
            <AlertBanner
              tone="success"
              title={`与 3x-ui 已对齐${alignedAtFormatted ? `（更新于 ${alignedAtFormatted}）` : ""}`}
            />
          ) : data.aligned === false ? (
            <AlertBanner
              tone="warning"
              title="与 3x-ui 未对齐"
              description="网关配置有更新尚未传导，等待 10 分钟对齐拉取或手动触发。"
            />
          ) : null}
        </div>
      )}

      {/* Source: awesome-ui v3.19.0 llms.txt #77 MetricStrip */}
      <MetricStrip metrics={metricItems} className="mc-glass-card" />

      {segmentItems.length > 0 ? (
        <SegmentBreakdownBars
          headline={scopedCounts.total}
          headlineUnit="个节点"
          caption="节点池协议分布"
          items={segmentItems}
          unit=" 个"
          className="mc-glass-card"
        />
      ) : null}

      <section className="space-y-3">
        <div className="flex flex-wrap items-center justify-between gap-3">
          {/* Source: awesome-ui v3.19.0 llms.txt #265 SegmentedControl (prompt #57) */}
          <div className="max-w-full overflow-x-auto pb-0.5">
            <SegmentedControl
              ariaLabel="节点来源筛选"
              size="sm"
              value={sourceFilter}
              onChange={(val) => setSourceFilter(val as NodeSourceBucket)}
              options={[
                { value: "all", label: "全部", badge: sourceCounts.all },
                { value: "ip-pool", label: "IP-Pool 精选", badge: sourceCounts.ipPool, icon: "layers" },
                { value: "core", label: "自建与核心", badge: sourceCounts.core, icon: "shield" },
              ]}
              className="mc-glass"
            />
          </div>
        </div>

        <div className="flex flex-wrap items-center justify-between gap-3">
          <div className="max-w-full overflow-x-auto">
            <Tabs
              tabs={statusTabs}
              activeId={statusTab}
              variant="pills"
              ariaLabel="按节点状态筛选"
              onChange={(id) => setStatusTab(id as FilterTabId)}
              className="mc-glass"
            />
          </div>

          {protocolBreakdown.length > 1 ? (
            <div className="flex flex-wrap items-center gap-1.5" role="group" aria-label="协议筛选">
              <button
                type="button"
                onClick={() => setProtocolFilter("all")}
                className={`mc-glass rounded-full border px-2.5 py-1 text-xs font-medium transition-colors ${
                  protocolFilter === "all"
                    ? "border-[var(--accent)] bg-[var(--accent-wash)] text-[var(--accent-ink)]"
                    : "border-[var(--line)] bg-[var(--surface)] text-[var(--ink-2)] hover:text-[var(--ink)]"
                }`}
              >
                全部协议
              </button>
              {protocolBreakdown.map(([proto]) => (
                <button
                  key={proto}
                  type="button"
                  onClick={() => setProtocolFilter(proto === protocolFilter ? "all" : proto)}
                  className={`mc-glass rounded-full border px-2.5 py-1 text-xs font-medium transition-colors ${
                    protocolFilter === proto
                      ? "border-[var(--accent)] bg-[var(--accent-wash)] text-[var(--accent-ink)]"
                      : "border-[var(--line)] bg-[var(--surface)] text-[var(--ink-2)] hover:text-[var(--ink)]"
                  }`}
                >
                  {proto}
                </button>
              ))}
            </div>
          ) : null}
        </div>

        {/* Source: awesome-ui v3.19.0 llms.txt #96 FilterToolbar + Region Toggle Chips */}
        <div className="mc-glass space-y-2.5 rounded-2xl border border-[var(--line)] bg-[var(--surface)] p-3 shadow-[var(--shadow)]">
          <FilterToolbar
            chips={activeChips}
            searchValue={search}
            searchPlaceholder="按名称筛选"
            view={viewMode}
            viewOnChange={setViewMode}
            actionLabel={hasFilters ? "重置筛选" : undefined}
            actionIcon="refresh"
            onAction={clearAllFilters}
            onSearch={handleSearchChange}
            onChipRemove={handleChipRemove}
            className="!border-0 !bg-transparent !p-0 !shadow-none"
          />

          {regionOptions.length > 0 ? (
            <div
              data-region-chips
              role="group"
              aria-label="快捷区域筛选"
              className="flex flex-wrap items-center gap-1.5 border-t border-[var(--line)] pt-2.5"
            >
              <span className="inline-flex items-center gap-1 px-1 text-[11px] font-medium text-[var(--ink-3)]">
                <UiIcon name="globe" size={12} className="text-[var(--accent)]" />
                <span>区域</span>
              </span>
              <button
                type="button"
                aria-pressed={regionFilter === null}
                onClick={() => setRegionFilter(null)}
                className={`inline-flex items-center gap-1 whitespace-nowrap rounded-full border px-2.5 py-1 text-xs font-medium transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--accent)] ${
                  regionFilter === null
                    ? "border-[var(--accent)] bg-[var(--accent-wash)] font-semibold text-[var(--accent-ink)]"
                    : "border-[var(--line)] bg-[var(--paper)] text-[var(--ink-2)] hover:text-[var(--ink)]"
                }`}
              >
                全部地区
              </button>
              {visibleRegionOptions.map(([reg, count]) => {
                const active = regionFilter === reg;
                return (
                  <button
                    key={reg}
                    type="button"
                    data-region-chip={reg}
                    aria-pressed={active}
                    onClick={() => setRegionFilter(active ? null : reg)}
                    className={`inline-flex items-center gap-1.5 whitespace-nowrap rounded-full border px-2.5 py-1 text-xs font-medium transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--accent)] ${
                      active
                        ? "border-[var(--accent)] bg-[var(--accent-wash)] font-semibold text-[var(--accent-ink)]"
                        : "border-[var(--line)] bg-[var(--paper)] text-[var(--ink-2)] hover:text-[var(--ink)]"
                    }`}
                  >
                    <span>{reg}</span>
                    <span className="font-mono-code tabular text-[10px] opacity-75">{count}</span>
                  </button>
                );
              })}
              {regionOptions.length > 12 ? (
                <button
                  type="button"
                  onClick={() => setShowAllRegions((prev) => !prev)}
                  className="inline-flex items-center gap-1 whitespace-nowrap rounded-full border border-dashed border-[var(--line-2)] px-2.5 py-1 text-[11px] font-medium text-[var(--ink-2)] hover:text-[var(--ink)]"
                >
                  <span>{showAllRegions ? "收起地区" : `+${regionOptions.length - 12} 更多`}</span>
                </button>
              ) : null}
            </div>
          ) : null}
        </div>

        {nodes.length === 0 ? (
          <div className="mc-glass rounded-2xl border border-[var(--line)] bg-[var(--surface)] shadow-[var(--shadow)]">
            <EmptyState
              icon="globe"
              title="暂无可用节点"
              description="节点池尚未配置或暂未返回探测结果，请稍后点击刷新重试。"
              actionLabel={refreshing ? "刷新中..." : "刷新节点"}
              onAction={() => {
                if (!refreshing) void refreshNodes(true);
              }}
            />
          </div>
        ) : sortedNodes.length === 0 ? (
          <NoResultsState
            query={search.trim()}
            clearLabel="重置筛选"
            onClearFilters={clearAllFilters}
            className="mc-glass"
          />
        ) : viewMode === "grid" ? (
          <div id="nodes-grid" className="grid grid-cols-1 gap-3.5 sm:grid-cols-2 lg:grid-cols-3">
            {sortedNodes.map((node, index) => {
              const st = normalizeStatus(node);
              const meta = STATUS_META[st];
              const timed = isTimed(node, st);
              const delayLabel = formatDelayLabel(node, st);
              const barPct = timed ? Math.max(6, Math.min(100, node.delay / 10)) : 0;
              const nodeSource = classifyNodeSource(node);

              return (
                <SpotlightGlareCard
                  key={`${node.name}-${index}`}
                  glareOpacity={0.22}
                  className={`mc-glass-card cursor-pointer p-4 ${st === "dead" ? "opacity-75" : ""}`}
                  onClick={() => setSelectedNode(node)}
                >
                  <div
                    role="button"
                    tabIndex={0}
                    onKeyDown={(e) => {
                      if (e.key === "Enter" || e.key === " ") {
                        e.preventDefault();
                        setSelectedNode(node);
                      }
                    }}
                    className="select-text space-y-3 focus:outline-none"
                  >
                    <div className="flex items-start justify-between gap-2">
                      <span className="min-w-0 flex-1 truncate text-sm font-semibold text-[var(--ink)]">
                        {node.name}
                      </span>
                      <Tag label={meta.label} tone={meta.tagTone} size="sm" />
                    </div>

                    <div className="space-y-1.5">
                      <div className="flex items-center justify-between text-xs">
                        <span className="text-[var(--ink-3)]">延迟</span>
                        <span
                          className={`font-mono font-semibold tabular-nums ${
                            timed ? delayTextColor(node.delay) : "text-[var(--ink-3)]"
                          }`}
                        >
                          {delayLabel}
                        </span>
                      </div>
                      <div className="h-1.5 w-full overflow-hidden rounded-full bg-[var(--surface-2)]">
                        <div
                          className={`h-full rounded-full transition-all duration-300 ${
                            timed ? delayBarColor(node.delay) : "bg-transparent"
                          }`}
                          style={{ width: `${barPct.toFixed(0)}%` }}
                        />
                      </div>
                    </div>

                    <div className="flex flex-wrap items-center justify-between gap-2 pt-0.5 text-[11px] text-[var(--ink-2)]">
                      <div className="flex items-center gap-1.5">
                        <Tag label={node.type || "unknown"} tone="accent" size="sm" />
                        <Tag
                          label={nodeSource === "ip-pool" ? "IP-Pool" : "自建"}
                          tone={nodeSource === "ip-pool" ? "emerald" : "neutral"}
                          size="sm"
                        />
                        <span className="rounded bg-[var(--sunken)] px-1.5 py-0.5 font-mono text-[10px]">
                          {node.udp ? "UDP" : "TCP"}
                        </span>
                      </div>
                      <span className="text-[var(--ink-3)]">
                        {st === "dead" ? "已移出订阅" : "通过订阅使用"}
                      </span>
                    </div>
                  </div>
                </SpotlightGlareCard>
              );
            })}
          </div>
        ) : (
          <div className="mc-glass rounded-2xl border border-[var(--line)] bg-[var(--surface)] p-2 shadow-[var(--shadow)]">
            <DataTable
              columns={tableColumns}
              rows={tableRows}
              onSort={(key, dir) => setSortState({ key, dir })}
              onRowClick={(row, rowIndex) => {
                const matched =
                  sortedNodes[rowIndex] ?? sortedNodes.find((n) => n.name === String(row.name || ""));
                if (matched) setSelectedNode(matched);
              }}
              actions={[
                {
                  label: "复制名称",
                  icon: "copy",
                  onClick: (row) => {
                    const name = String(row.name || "");
                    if (!name) return;
                    void copyText(name).then((ok) => {
                      if (ok) pushToast(`已复制节点名称：${name}`, "success");
                      else pushToast("复制失败，请手动复制", "error");
                    });
                  },
                },
                {
                  label: "详情",
                  icon: "eye",
                  onClick: (row) => {
                    const matched = sortedNodes.find((n) => n.name === String(row.name || ""));
                    if (matched) setSelectedNode(matched);
                  },
                },
              ]}
            />
          </div>
        )}
      </section>

      <SideDrawer
        isOpen={selectedNode !== null}
        onClose={() => setSelectedNode(null)}
        title={selectedNode?.name || "节点详情"}
        description="网关实时探测详情（不含服务器地址与凭据）"
        side="right"
        size="lg"
        footer={
          <div className="flex flex-wrap items-center justify-end gap-2">
            {selectedNode ? (
              <button
                type="button"
                onClick={() => {
                  void copyText(selectedNode.name).then((ok) => {
                    if (ok) pushToast(`已复制节点名称：${selectedNode.name}`, "success");
                  });
                }}
                className="inline-flex items-center gap-1.5 rounded-xl border border-[var(--line-2)] bg-[var(--surface)] px-3.5 py-1.5 text-xs font-semibold text-[var(--ink)] transition-colors hover:bg-[var(--surface-2)]"
              >
                <UiIcon name="copy" size={13} />
                <span>复制名称</span>
              </button>
            ) : null}
            <button
              type="button"
              onClick={() => setSelectedNode(null)}
              className="rounded-xl bg-[var(--ink)] px-3.5 py-1.5 text-xs font-semibold text-[var(--paper)]"
            >
              关闭
            </button>
          </div>
        }
      >
        {selectedNode ? (
          (() => {
            const st = normalizeStatus(selectedNode);
            const meta = STATUS_META[st];
            const indicatorStatus: StatusType =
              st === "alive" ? "online" : st === "suspect" ? "busy" : "offline";
            return (
              <div className="space-y-4">
                <div className="flex flex-wrap items-center gap-2">
                  <StatusIndicator
                    status={indicatorStatus}
                    label={meta.label}
                    pingMs={isTimed(selectedNode, st) ? Math.round(selectedNode.delay) : undefined}
                  />
                  <Tag label={selectedNode.type || "unknown"} tone="accent" />
                  <Tag label={selectedNode.udp ? "UDP 支持" : "仅 TCP"} tone="neutral" />
                </div>

                <EventTagGrid
                  title="基础属性与链路探活"
                  groups={inspectorGroups}
                  className="!shadow-none"
                  onTagClick={(tag) => {
                    void copyText(tag.value).then((ok) => {
                      if (ok) pushToast(`已复制 ${tag.key}：${tag.value}`, "success");
                    });
                  }}
                />

                <div className="rounded-2xl border border-[var(--line)] bg-[var(--surface-2)]/60 p-4 text-xs leading-relaxed text-[var(--ink-2)]">
                  <div className="mb-1 flex items-center gap-1.5 font-semibold text-[var(--ink)]">
                    <UiIcon name="info" size={14} className="text-[var(--accent)]" />
                    <span>探测策略说明</span>
                  </div>
                  <p>
                    可用节点每 10 分钟探测一次，连续失败 3 次转为「存疑」；存疑节点每 30 分钟复测，连续成功 2 次恢复「可用」，连续失败 10 次判为「死亡」并从订阅中移出；死亡节点每天自动复测。
                  </p>
                </div>
              </div>
            );
          })()
        ) : null}
      </SideDrawer>
    </div>
  );
};

export const NodesPage: React.FC<NodesPageProps> = ({ data }) => (
  <AppShell role={data.role} active="nodes" logoutCsrf={data.logoutCsrf}>
    <NodesInner data={data} />
  </AppShell>
);

export default NodesPage;
