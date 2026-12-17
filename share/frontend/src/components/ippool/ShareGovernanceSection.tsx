import React from "react";
import { Tag } from "../awesome-ui/Tag";
import { Pagination } from "../awesome-ui/Pagination";
import { UiIcon } from "../awesome-ui/UiIcon";
import { fmtLatencyMs, isValidLatency } from "../../lib/format";
import type {
  ExportSelectedNode,
  NodePresetOption,
  NodeSortOption,
  PoolManageNode,
} from "../../types/ippool";
import { labelRegion, statusTone } from "./shared";

export interface ShareGovernanceSectionProps {
  generation: number;
  membershipHash: string;
  exportCount: number;
  exportQualified: number;
  exportLimit?: number;
  exportRegions?: Record<string, number>;
  exportP50LatencyMs?: number | null;
  exportP90LatencyMs?: number | null;
  exportAvgLatencyMs?: number | null;
  selectedExportNodes: ExportSelectedNode[];
  nodes: PoolManageNode[];
  displayedNodes: PoolManageNode[];
  nodesTotal: number;
  nodesPage: number;
  nodesTotalPages: number;
  nodesLoading: boolean;
  nodeSearchInput: string;
  nodeRegion: string;
  nodeStatus: string;
  nodePolicy: string;
  nodeSource: string;
  nodeSort: NodeSortOption;
  nodePreset: NodePresetOption;
  availableNodeRegions: string[];
  availableNodeSources: string[];
  canManage: boolean;
  updatingNode: string | null;
  selectedNodeNames: Set<string>;
  batchUpdating: boolean;
  onNodeSearchInputChange: (val: string) => void;
  onCommitSearch: () => void;
  onRegionChange: (val: string) => void;
  onStatusChange: (val: string) => void;
  onPolicyChange: (val: string) => void;
  onSourceChange: (val: string) => void;
  onSortChange: (val: NodeSortOption) => void;
  onPresetToggle: (preset: Exclude<NodePresetOption, "">) => void;
  onPageChange: (page: number) => void;
  onSyncPoolFeed: () => Promise<void>;
  onApplySharePolicy: (name: string, policy: "allow" | "deny" | "auto") => Promise<void>;
  onApplyBatchSharePolicy: (policy: "allow" | "deny" | "auto") => Promise<void>;
  onSelectedNodeNamesChange: React.Dispatch<React.SetStateAction<Set<string>>>;
  onInspectNode: (node: PoolManageNode) => void;
}

const SORT_OPTIONS: ReadonlyArray<{ value: NodeSortOption; label: string }> = [
  { value: "policy", label: "策略优先" },
  { value: "score", label: "评分降序" },
  { value: "latency", label: "延迟升序" },
  { value: "bindings", label: "绑定最多" },
  { value: "failures", label: "连败最多" },
  { value: "name", label: "名称" },
];

export const ShareGovernanceSection: React.FC<ShareGovernanceSectionProps> = ({
  generation,
  membershipHash,
  exportCount,
  exportQualified,
  exportLimit,
  exportRegions,
  exportP50LatencyMs,
  exportP90LatencyMs,
  exportAvgLatencyMs,
  selectedExportNodes,
  nodes,
  displayedNodes,
  nodesTotal,
  nodesPage,
  nodesTotalPages,
  nodesLoading,
  nodeSearchInput,
  nodeRegion,
  nodeStatus,
  nodePolicy,
  nodeSource,
  nodeSort,
  nodePreset,
  availableNodeRegions,
  availableNodeSources,
  canManage,
  updatingNode,
  selectedNodeNames,
  batchUpdating,
  onNodeSearchInputChange,
  onCommitSearch,
  onRegionChange,
  onStatusChange,
  onPolicyChange,
  onSourceChange,
  onSortChange,
  onPresetToggle,
  onPageChange,
  onSyncPoolFeed,
  onApplySharePolicy,
  onApplyBatchSharePolicy,
  onSelectedNodeNamesChange,
  onInspectNode,
}) => {
  const [previewExpanded, setPreviewExpanded] = React.useState(false);

  const sortedExportRegions = React.useMemo(
    () =>
      Object.entries(exportRegions || {})
        .filter(([, count]) => typeof count === "number" && Number.isFinite(count) && count > 0)
        .sort((a, b) => b[1] - a[1] || a[0].localeCompare(b[0])),
    [exportRegions]
  );

  const previewCollapseLimit = 18;
  const visibleExportNodes =
    previewExpanded || selectedExportNodes.length <= previewCollapseLimit
      ? selectedExportNodes
      : selectedExportNodes.slice(0, previewCollapseLimit);

  return (
    <div className="space-y-4">
      {/* Current Share Export Live Preview */}
      <section
        data-share-export-preview
        className="space-y-3 rounded-2xl border border-[var(--line)] bg-[var(--surface)] mc-glass p-4 shadow-[var(--shadow)]"
      >
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div>
            <h3 className="text-sm font-semibold text-[var(--ink)]">
              {typeof exportLimit === "number" && exportLimit > 0
                ? `当前共享导出预览 (共 ${exportCount ?? selectedExportNodes.length} / 上限 ${exportLimit} 条)`
                : `当前共享导出预览 (共 ${exportCount ?? selectedExportNodes.length} 条 · 全量达标模式)`}
            </h3>
            <p className="mt-0.5 text-[11px] text-[var(--ink-2)]">
              Generation #{generation || 0} · 指纹{" "}
              <span className="font-mono-code">{(membershipHash || "—").slice(0, 12)}</span>
              {isValidLatency(exportAvgLatencyMs)
                ? ` · 导出均值 ${fmtLatencyMs(exportAvgLatencyMs)}`
                : ""}{" "}
              · 仅展示非密运维字段
            </p>
          </div>
          <div className="flex flex-wrap items-center gap-1.5">
            <Tag tone="emerald" label={`已导出 ${exportCount ?? selectedExportNodes.length} 条`} />
            <Tag tone="accent" label={`合格候选 ${exportQualified ?? 0}`} />
            <Tag
              tone="emerald"
              icon="zap"
              label={`P50 ${fmtLatencyMs(exportP50LatencyMs)}`}
            />
            <Tag
              tone="amber"
              label={`P90 ${fmtLatencyMs(exportP90LatencyMs)}`}
            />
          </div>
        </div>

        {sortedExportRegions.length > 0 ? (
          <div data-export-region-pills className="flex flex-wrap items-center gap-1.5">
            {sortedExportRegions.map(([reg, count]) => (
              <Tag
                key={reg}
                tone="neutral"
                size="sm"
                label={`${reg.toUpperCase()} ${count}`}
              />
            ))}
          </div>
        ) : null}

        {selectedExportNodes.length === 0 ? (
          <p className="rounded-xl border border-[var(--line)] bg-[var(--paper)]/50 px-3 py-4 text-center text-xs text-[var(--ink-3)]">
            控制面暂未返回导出节点明细，可点击下方列表或右侧「即时同步共享缓存」。
          </p>
        ) : (
          <div className="space-y-2.5">
            <div className="grid grid-cols-1 gap-2 sm:grid-cols-2 lg:grid-cols-3">
              {visibleExportNodes.map((exp, idx) => (
                <div
                  key={exp.name}
                  data-export-preview-item={exp.name}
                  className="flex items-center justify-between gap-2 rounded-xl border border-[var(--line)] bg-[var(--paper)]/65 px-3 py-2 text-xs"
                >
                  <div className="min-w-0 flex-1 space-y-0.5">
                    <div className="flex items-center gap-1.5">
                      <span className="tabular text-[10px] font-bold text-[var(--ink-3)]">#{idx + 1}</span>
                      <button
                        type="button"
                        onClick={() => {
                          const matched = nodes.find((n) => n.name === exp.name);
                          onInspectNode(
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
                      <Tag tone="neutral" size="sm" label={labelRegion(exp.region || "global")} />
                      <span className="tabular">{exp.quality_score}分</span>
                      <span>{exp.latency_ms != null ? `${Math.round(exp.latency_ms)}ms` : "—"}</span>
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
                    onClick={() => void onApplySharePolicy(exp.name, "deny")}
                    className="shrink-0 rounded-lg border border-[var(--line)] bg-[var(--surface)] px-2 py-1 text-[11px] font-medium text-[var(--bad)] hover:bg-[var(--bad-wash)] disabled:opacity-50"
                  >
                    移出导出
                  </button>
                </div>
              ))}
            </div>
            {selectedExportNodes.length > previewCollapseLimit ? (
              <div className="flex justify-center pt-0.5">
                <button
                  type="button"
                  data-export-preview-toggle
                  onClick={() => setPreviewExpanded((prev) => !prev)}
                  className="inline-flex items-center gap-1.5 rounded-xl border border-[var(--line)] bg-[var(--paper)] px-3 py-1.5 text-xs font-medium text-[var(--ink-2)] transition-colors hover:border-[var(--line-2)] hover:text-[var(--ink)]"
                >
                  <UiIcon name={previewExpanded ? "chevron-up" : "chevron-down"} size={13} />
                  <span>
                    {previewExpanded
                      ? "收起至前 18 条"
                      : `展开全部 ${selectedExportNodes.length} 条导出节点`}
                  </span>
                </button>
              </div>
            ) : null}
          </div>
        )}
      </section>

      {/* Filter & Sort Toolbar */}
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
            onChange={(e) => onNodeSearchInputChange(e.target.value)}
            onKeyDown={(e) => {
              if (e.key === "Enter") {
                e.preventDefault();
                onCommitSearch();
              }
            }}
            placeholder="搜索节点名 / vendor / 出口 IP…"
            className="w-full rounded-xl border border-[var(--line)] bg-[var(--paper)] py-1.5 pl-8 pr-3 text-xs text-[var(--ink)] placeholder:text-[var(--ink-3)] focus-visible:outline-none"
          />
        </div>

        <select
          aria-label="筛选地区"
          value={nodeRegion}
          onChange={(e) => onRegionChange(e.target.value)}
          className="rounded-xl border border-[var(--line)] bg-[var(--paper)] px-2.5 py-1.5 text-xs text-[var(--ink)]"
        >
          <option value="">全部地区</option>
          {availableNodeRegions.map((r) => (
            <option key={r} value={r}>
              {labelRegion(r)}
            </option>
          ))}
        </select>

        <select
          aria-label="筛选健康状态"
          value={nodeStatus}
          onChange={(e) => onStatusChange(e.target.value)}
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
          onChange={(e) => onPolicyChange(e.target.value)}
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
          onChange={(e) => onSourceChange(e.target.value)}
          className="rounded-xl border border-[var(--line)] bg-[var(--paper)] px-2.5 py-1.5 text-xs text-[var(--ink)]"
        >
          <option value="">全部来源</option>
          {availableNodeSources.map((s) => (
            <option key={s} value={s}>
              {s}
            </option>
          ))}
        </select>

        <select
          aria-label="排序方式"
          value={nodeSort}
          onChange={(e) => onSortChange(e.target.value as NodeSortOption)}
          className="rounded-xl border border-[var(--line)] bg-[var(--paper)] px-2.5 py-1.5 text-xs text-[var(--ink)]"
        >
          {SORT_OPTIONS.map((opt) => (
            <option key={opt.value} value={opt.value}>
              {opt.label}
            </option>
          ))}
        </select>

        <button
          type="button"
          aria-pressed={nodePreset === "residential_standalone"}
          onClick={() => onPresetToggle("residential_standalone")}
          className={`inline-flex items-center gap-1 rounded-xl border px-3 py-1.5 text-xs font-semibold transition-colors ${
            nodePreset === "residential_standalone"
              ? "border-[var(--accent)] bg-[var(--accent-wash)] text-[var(--accent-ink)]"
              : "border-[var(--line)] bg-[var(--paper)] text-[var(--ink-2)] hover:text-[var(--ink)]"
          }`}
        >
          <UiIcon name="home" size={12} />
          家宽 / 独立节点
        </button>

        <button
          type="button"
          aria-pressed={nodePreset === "bound"}
          onClick={() => onPresetToggle("bound")}
          className={`inline-flex items-center gap-1 rounded-xl border px-3 py-1.5 text-xs font-semibold transition-colors ${
            nodePreset === "bound"
              ? "border-[var(--accent)] bg-[var(--accent-wash)] text-[var(--accent-ink)]"
              : "border-[var(--line)] bg-[var(--paper)] text-[var(--ink-2)] hover:text-[var(--ink)]"
          }`}
        >
          <UiIcon name="users" size={12} />
          有绑定节点
        </button>

        <button
          type="button"
          aria-pressed={nodePreset === "disabled"}
          onClick={() => onPresetToggle("disabled")}
          className={`inline-flex items-center gap-1 rounded-xl border px-3 py-1.5 text-xs font-semibold transition-colors ${
            nodePreset === "disabled"
              ? "border-[var(--accent)] bg-[var(--accent-wash)] text-[var(--accent-ink)]"
              : "border-[var(--line)] bg-[var(--paper)] text-[var(--ink-2)] hover:text-[var(--ink)]"
          }`}
        >
          <UiIcon name="pause" size={12} />
          已停用
        </button>

        <button
          type="button"
          onClick={onCommitSearch}
          className="rounded-xl border border-[var(--line-2)] bg-[var(--surface)] px-3 py-1.5 text-xs font-semibold text-[var(--ink)] hover:bg-[var(--surface-2)]"
        >
          筛选
        </button>
        <button
          type="button"
          onClick={() => void onSyncPoolFeed()}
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
          <span className="font-semibold text-[var(--accent-ink)]">已选 {selectedNodeNames.size} 个节点</span>
          <div className="flex flex-wrap items-center gap-2">
            <button
              type="button"
              disabled={!canManage || batchUpdating}
              onClick={() => void onApplyBatchSharePolicy("allow")}
              className="rounded-xl bg-[var(--ok)] px-3 py-1 font-semibold text-[var(--ok-fg)] hover:opacity-90 disabled:opacity-50"
            >
              批量白名单
            </button>
            <button
              type="button"
              disabled={!canManage || batchUpdating}
              onClick={() => void onApplyBatchSharePolicy("deny")}
              className="rounded-xl bg-[var(--bad)] px-3 py-1 font-semibold text-[var(--bad-fg)] hover:opacity-90 disabled:opacity-50"
            >
              批量黑名单
            </button>
            <button
              type="button"
              disabled={!canManage || batchUpdating}
              onClick={() => void onApplyBatchSharePolicy("auto")}
              className="rounded-xl border border-[var(--line-2)] bg-[var(--surface)] px-3 py-1 font-semibold text-[var(--ink)] hover:bg-[var(--surface-2)] disabled:opacity-50"
            >
              批量恢复自动
            </button>
            <button
              type="button"
              onClick={() => onSelectedNodeNamesChange(new Set())}
              className="rounded-xl px-2 py-1 text-[var(--ink-2)] hover:text-[var(--ink)]"
            >
              清空选择
            </button>
          </div>
        </div>
      ) : null}

      <div className="overflow-hidden rounded-2xl border border-[var(--line)] bg-[var(--surface)] mc-glass shadow-[var(--shadow)]">
        <div className="overflow-x-auto">
          <table className="w-full min-w-[820px] border-collapse text-left text-xs">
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
                        onSelectedNodeNamesChange(new Set(displayedNodes.map((n) => n.name)));
                      } else {
                        onSelectedNodeNamesChange(new Set());
                      }
                    }}
                    className="h-3.5 w-3.5 rounded border-[var(--line-2)] accent-[var(--accent)]"
                  />
                </th>
                <th className="px-3 py-2.5">节点标识</th>
                <th className="px-3 py-2.5">地区 / 来源 / 拓扑</th>
                <th className="px-3 py-2.5">状态 / 评分 / 绑定</th>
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
                displayedNodes.map((node) => {
                  const bindingsCount = node.bindings_count ?? 0;
                  return (
                    <tr key={node.name} className="hover:bg-[var(--surface-2)]/40">
                      <td className="px-3 py-2.5">
                        <input
                          type="checkbox"
                          aria-label={`选择节点 ${node.name}`}
                          checked={selectedNodeNames.has(node.name)}
                          onChange={(e) => {
                            onSelectedNodeNamesChange((prev) => {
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
                        <div className="flex flex-wrap items-center gap-1.5">
                          <button
                            type="button"
                            onClick={() => onInspectNode(node)}
                            className="font-mono-code text-left font-semibold text-[var(--ink)] hover:text-[var(--accent)] hover:underline"
                          >
                            {node.name}
                          </button>
                          {node.is_quarantined ? <Tag tone="amber" size="sm" label="隔离" /> : null}
                        </div>
                        {node.vendor_name ? (
                          <div className="max-w-[260px] truncate text-[11px] text-[var(--ink-3)]">
                            {node.vendor_name}
                          </div>
                        ) : null}
                      </td>
                      <td className="px-3 py-2.5">
                        <div className="flex flex-wrap items-center gap-1.5">
                          <Tag tone="neutral" label={labelRegion(node.region)} />
                          <Tag tone="accent" label={node.source} />
                          {node.egress_type === "residential" ? (
                            <Tag tone="emerald" label="家宽" />
                          ) : null}
                          {node.relay_mode ? (
                            <Tag tone="neutral" size="sm" label={node.relay_mode} />
                          ) : null}
                          {node.fault_domain ? (
                            <Tag tone="indigo" size="sm" label={node.fault_domain} />
                          ) : null}
                        </div>
                      </td>
                      <td className="px-3 py-2.5">
                        <div className="flex flex-wrap items-center gap-2">
                          <Tag tone={statusTone(node.status)} label={node.status} />
                          <span className="tabular font-semibold text-[var(--ink)]">
                            {node.quality_score} 分
                          </span>
                          <Tag
                            tone={bindingsCount > 0 ? "accent" : "neutral"}
                            size="sm"
                            label={`绑定 ${bindingsCount}`}
                          />
                        </div>
                      </td>
                      <td className="font-mono-code px-3 py-2.5 text-[11px] text-[var(--ink-2)]">
                        <div>{node.latency_ms != null ? `${Math.round(node.latency_ms)} ms` : "—"}</div>
                        <div className="text-[var(--ink-3)]">{node.exit_ip || "—"}</div>
                      </td>
                      <td className="px-4 py-2.5 text-right">
                        <div className="inline-flex items-center gap-1.5">
                          <button
                            type="button"
                            onClick={() => onInspectNode(node)}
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
                                  onClick={() => void onApplySharePolicy(node.name, opt)}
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
                  );
                })
              )}
            </tbody>
          </table>
        </div>
        <div className="flex flex-wrap items-center justify-between gap-2 border-t border-[var(--line)] px-4 py-3">
          <span data-nodes-total-count className="text-xs text-[var(--ink-3)]">
            共 {nodesTotal} 条节点记录
          </span>
          <Pagination page={nodesPage} pageCount={nodesTotalPages} onChange={onPageChange} />
        </div>
      </div>
    </div>
  );
};
