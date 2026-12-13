import React, { useCallback, useEffect, useMemo, useState } from "react";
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
import { SideDrawer } from "../components/awesome-ui/SideDrawer";
import { SpotlightGlareCard } from "../components/awesome-ui/SpotlightGlareCard";
import { StatusIndicator, type StatusType } from "../components/awesome-ui/StatusIndicator";
import { Tabs, type TabItem } from "../components/awesome-ui/Tabs";
import { Tag, type TagTone } from "../components/awesome-ui/Tag";
import { UiIcon } from "../components/awesome-ui/UiIcon";
import { matchRegionSearch } from "../lib/regionSearch";
import { copyText } from "../lib/clipboard";
import { fmtIsoLocal } from "../lib/format";
import { useToast } from "../lib/toast";
import type { PageBootstrap, PoolNode } from "../types/bootstrap";

export type NodesBootstrap = Extract<PageBootstrap, { page: "nodes" }>;

export interface NodesPageProps {
  data: NodesBootstrap;
}

type NodeStatusKey = "alive" | "suspect" | "dead" | "pending" | "unmanaged";
type FilterTabId = "all" | "alive" | "suspect" | "dead" | "other";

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
  return (
    (status === "alive" || status === "suspect") &&
    typeof node.delay === "number" &&
    Number.isFinite(node.delay)
  );
}

function formatDelayLabel(node: PoolNode, status: NodeStatusKey): string {
  if (isTimed(node, status)) {
    return `${Math.round(node.delay)} ms`;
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
  const [probeError, setProbeError] = useState<string>(data.error || "");
  const [updatedStamp, setUpdatedStamp] = useState<string>("已加载");
  const [refreshing, setRefreshing] = useState(false);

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
      setRefreshing(true);
      try {
        const resp = await fetch("/nodes/api", { credentials: "same-origin" });
        const payload = (await resp.json()) as {
          ok?: boolean;
          nodes?: PoolNode[];
          error?: string | null;
        };
        if (resp.ok && payload && payload.ok) {
          setNodes(Array.isArray(payload.nodes) ? payload.nodes : []);
          setProbeError(payload.error || "");
          setUpdatedStamp(formatTimeStampNow());
          if (manual) pushToast("节点状态已刷新", "success");
        } else {
          if (payload?.error) setProbeError(payload.error);
          if (manual) pushToast("节点池暂时不可用", "warning");
        }
      } catch {
        if (manual) pushToast("刷新失败，请稍后重试", "error");
      } finally {
        setRefreshing(false);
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
    return () => window.clearInterval(timer);
  }, [refreshNodes]);

  const counts = useMemo(() => {
    let alive = 0;
    let suspect = 0;
    let dead = 0;
    let pending = 0;
    let unmanaged = 0;
    let delaySum = 0;
    let delayCount = 0;

    for (const node of nodes) {
      const st = normalizeStatus(node);
      if (st === "alive") {
        alive += 1;
        if (typeof node.delay === "number" && Number.isFinite(node.delay)) {
          delaySum += node.delay;
          delayCount += 1;
        }
      } else if (st === "suspect") {
        suspect += 1;
      } else if (st === "dead") {
        dead += 1;
      } else if (st === "pending") {
        pending += 1;
      } else {
        unmanaged += 1;
      }
    }

    const avgDelay = delayCount > 0 ? Math.floor(delaySum / delayCount) : 0;
    return {
      alive,
      suspect,
      dead,
      pending,
      unmanaged,
      other: pending + unmanaged,
      total: nodes.length,
      avgDelay,
    };
  }, [nodes]);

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
    for (const node of nodes) {
      const proto = String(node.type || "unknown").toLowerCase();
      map.set(proto, (map.get(proto) || 0) + 1);
    }
    return Array.from(map.entries()).sort((a, b) => b[1] - a[1]);
  }, [nodes]);

  const segmentItems: SegmentBreakdownItem[] = useMemo(
    () =>
      protocolBreakdown.map(([proto, count], idx) => ({
        label: proto,
        value: count,
        tone: SEGMENT_TONES[idx % SEGMENT_TONES.length],
      })),
    [protocolBreakdown]
  );

  const metricItems: MetricStripItem[] = [
    { label: "可用", value: counts.alive, icon: "check-circle" },
    { label: "存疑", value: counts.suspect, icon: "alert-triangle" },
    { label: "死亡", value: counts.dead, icon: "circle-x" },
    {
      label: "平均延迟",
      value: counts.avgDelay > 0 ? `${counts.avgDelay} ms` : "—",
      deltaLabel: `共 ${counts.total} 个节点`,
      icon: "clock",
    },
  ];

  const statusTabs: TabItem[] = useMemo(
    () => [
      { id: "all", label: "全部", badge: counts.total },
      { id: "alive", label: "可用", badge: counts.alive, icon: "check-circle" },
      { id: "suspect", label: "存疑", badge: counts.suspect, icon: "alert-triangle" },
      { id: "dead", label: "死亡", badge: counts.dead, icon: "circle-x" },
      { id: "other", label: "未探测", badge: counts.other, icon: "clock" },
    ],
    [counts.total, counts.alive, counts.suspect, counts.dead, counts.other]
  );

  const filteredNodes = useMemo(() => {
    const term = search.trim().toLowerCase();
    return nodes.filter((node) => {
      const st = normalizeStatus(node);
      if (statusTab === "other") {
        if (st !== "pending" && st !== "unmanaged") return false;
      } else if (statusTab !== "all" && st !== statusTab) {
        return false;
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
  }, [nodes, statusTab, protocolFilter, search]);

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
  }, [statusTab, protocolFilter, statusTabs, search]);

  const hasFilters = statusTab !== "all" || protocolFilter !== "all" || search.trim() !== "";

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
    if (chip.label === "状态") setStatusTab("all");
    if (chip.label === "协议") setProtocolFilter("all");
    if (chip.label === "筛选") handleSearchChange("");
  };

  const clearAllFilters = () => {
    handleSearchChange("");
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
    return [
      {
        id: "basic",
        title: "基础属性",
        tags: [
          { key: "节点名称", value: selectedNode.name, link: true },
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
              label: refreshing ? "刷新中..." : "刷新",
              icon: "refresh",
              variant: "secondary",
            },
          ]}
          onAction={() => {
            if (!refreshing) void refreshNodes(true);
          }}
        />

        <div className="flex flex-wrap items-center justify-between gap-2 text-xs">
          <div className="flex flex-wrap items-center gap-3">
            <StatusIndicator
              status={healthStatus}
              label={healthLabel}
              pingMs={counts.avgDelay > 0 ? counts.avgDelay : undefined}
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

      <MetricStrip metrics={metricItems} className="mc-glass-card" />

      {segmentItems.length > 0 ? (
        <SegmentBreakdownBars
          headline={counts.total}
          headlineUnit="个节点"
          caption="节点池协议分布"
          items={segmentItems}
          unit=" 个"
          className="mc-glass-card"
        />
      ) : null}

      <section className="space-y-3">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div className="overflow-x-auto">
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
          className="mc-glass"
        />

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
