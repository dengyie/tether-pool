// Source: awesome-ui v3.19.0 llms.txt #11 StatusIndicator, #32 StatCard, #55 Tabs,
// #80 PageHeader, #217 AnimatedCounter
import React, { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { AlertBanner } from "../awesome-ui/AlertBanner";
import { AnimatedCounter } from "../awesome-ui/AnimatedCounter";
import { ConfirmDialog } from "../awesome-ui/ConfirmDialog";
import { PageHeader, type PageHeaderAction } from "../awesome-ui/PageHeader";
import { StatCard } from "../awesome-ui/StatCard";
import { StatusIndicator } from "../awesome-ui/StatusIndicator";
import { Tabs, type TabItem } from "../awesome-ui/Tabs";
import { UiIcon, type UiIconName } from "../awesome-ui/UiIcon";
import { AutomationSection } from "./AutomationSection";
import { DiagnosticsSection } from "./DiagnosticsSection";
import { HygieneDrawer } from "./HygieneDrawer";
import { NodeInspectorDrawer } from "./NodeInspectorDrawer";
import { OverviewSection } from "./OverviewSection";
import { ShareGovernanceSection } from "./ShareGovernanceSection";
import { apiJson } from "./shared";
import { EditSubscriptionDrawer, ImportSubscriptionDrawer } from "./SubscriptionDrawers";
import { SubscriptionsSection } from "./SubscriptionsSection";
import { useIpPoolController } from "./useIpPoolController";
import { fmtLatencyMs } from "../../lib/format";
import type { IpPoolSectionId, PoolAdminOverview } from "../../types/ippool";

const EMPTY_OVERVIEW: PoolAdminOverview = {
  ok: false,
  generated_at: "",
  pool_reachable: false,
  can_manage: false,
  error: "",
  summary: null,
  subscriptions: null,
  jobs: null,
  local: {},
};

const SECTION_META: Record<
  IpPoolSectionId,
  { label: string; hint: string; icon: UiIconName }
> = {
  overview: {
    label: "池态势可视化",
    hint: "健康分布、地区延迟与绑定容量",
    icon: "activity",
  },
  subscriptions: {
    label: "订阅源自动维护",
    hint: "导入预检、死链清理与槽位管理",
    icon: "layers",
  },
  automation: {
    label: "自动巡检与刷新",
    hint: "全池探活、动态池刷新与脱敏日志",
    icon: "zap",
  },
  share: {
    label: "共享出口治理",
    hint: "mode=share 白名单/黑名单与即时同步",
    icon: "sliders",
  },
  diagnostics: {
    label: "健康事件与对账",
    hint: "Backbone 对账与近期健康事件流",
    icon: "shield",
  },
};

const OPS_TABS: TabItem[] = [
  { id: "overview", label: "池态势可视化", icon: "activity" },
  { id: "subscriptions", label: "订阅源自动维护", icon: "layers" },
  { id: "automation", label: "自动巡检与刷新", icon: "zap" },
  { id: "share", label: "共享出口治理", icon: "sliders" },
  { id: "diagnostics", label: "健康事件与对账", icon: "shield" },
];

export interface IpPoolOpsWorkspaceProps {
  csrf: string;
  /** Embedded inside /admin tab (renders streamlined header & auto-fetches overview when omitted). */
  embedded?: boolean;
  /** Hide nested OPS_TABS bar when outer shell/tabs already control active section. */
  hideSectionTabs?: boolean;
  overview?: PoolAdminOverview | null;
  section?: IpPoolSectionId;
  onSectionChange?: React.Dispatch<React.SetStateAction<IpPoolSectionId>>;
  onOverviewChange?:
    | React.Dispatch<React.SetStateAction<PoolAdminOverview | null>>
    | React.Dispatch<React.SetStateAction<PoolAdminOverview>>;
}

export const IpPoolOpsWorkspace: React.FC<IpPoolOpsWorkspaceProps> = ({
  csrf,
  embedded = false,
  hideSectionTabs = false,
  overview: overviewProp,
  section: sectionProp,
  onSectionChange,
  onOverviewChange,
}) => {
  const [internalSection, setInternalSection] = useState<IpPoolSectionId>("overview");
  const [internalOverview, setInternalOverview] = useState<PoolAdminOverview>(
    () => overviewProp ?? EMPTY_OVERVIEW
  );
  const [initialLoading, setInitialLoading] = useState<boolean>(
    Boolean(embedded && !overviewProp)
  );
  const [initialLoadError, setInitialLoadError] = useState<string>("");

  const section = sectionProp ?? internalSection;
  const setSection = onSectionChange ?? setInternalSection;
  const overview = overviewProp ?? internalOverview;

  const overviewPropRef = useRef<PoolAdminOverview | null | undefined>(overviewProp);
  overviewPropRef.current = overviewProp;
  const internalOverviewRef = useRef<PoolAdminOverview>(internalOverview);
  internalOverviewRef.current = internalOverview;
  const onOverviewChangeRef = useRef(onOverviewChange);
  onOverviewChangeRef.current = onOverviewChange;

  const setOverview = useCallback<React.Dispatch<React.SetStateAction<PoolAdminOverview>>>(
    (updater) => {
      const current = overviewPropRef.current ?? internalOverviewRef.current;
      const next = typeof updater === "function" ? updater(current) : updater;
      internalOverviewRef.current = next;
      setInternalOverview(next);
      if (onOverviewChangeRef.current) {
        (onOverviewChangeRef.current as (value: PoolAdminOverview) => void)(next);
      }
    },
    []
  );

  useEffect(() => {
    if (overviewProp) {
      internalOverviewRef.current = overviewProp;
      setInternalOverview(overviewProp);
      setInitialLoading(false);
      setInitialLoadError("");
    }
  }, [overviewProp]);

  useEffect(() => {
    if (!embedded || overviewProp) return;
    const controller = new AbortController();
    let active = true;
    setInitialLoading(true);
    setInitialLoadError("");
    void apiJson<PoolAdminOverview>("/ippool/api/overview", csrf, {
      signal: controller.signal,
    })
      .then((next) => {
        if (!active || controller.signal.aborted) return;
        setOverview(next);
        setInitialLoading(false);
      })
      .catch((err) => {
        if (
          !active ||
          controller.signal.aborted ||
          (err instanceof DOMException && err.name === "AbortError") ||
          (err instanceof Error && err.name === "AbortError")
        ) {
          return;
        }
        setInitialLoadError(err instanceof Error ? err.message : "加载 IP-Pool 概览失败");
        setInitialLoading(false);
      });
    return () => {
      active = false;
      controller.abort();
    };
  }, [embedded, overviewProp, csrf, setOverview]);

  const runningJobFlag = Boolean(overview.jobs?.running);

  const ctrl = useIpPoolController({
    csrf,
    section,
    setSection,
    overview,
    setOverview,
    runningJobFlag,
  });

  const headerActions = useMemo<PageHeaderAction[]>(() => {
    const acts: PageHeaderAction[] = [
      { label: ctrl.reloading ? "刷新中…" : "重新加载", variant: "secondary", icon: "refresh" },
    ];
    if (ctrl.canManage) {
      acts.push(
        { label: "刷新动态池", variant: "secondary", icon: "zap" },
        { label: "导入订阅", variant: "primary", icon: "plus" }
      );
    }
    return acts;
  }, [ctrl.canManage, ctrl.reloading]);

  const onHeaderAction = (action: PageHeaderAction) => {
    if (action.label.startsWith("重新加载") || action.label.startsWith("刷新中")) {
      void ctrl.refreshOverview();
      if (section === "overview" && overview.pool_reachable) {
        void ctrl.loadTrends(ctrl.trendRange);
      }
    } else if (action.label === "导入订阅") {
      ctrl.setImportOpen(true);
    } else if (action.label === "刷新动态池") {
      void ctrl.handleTriggerRefresh("sub");
    }
  };

  const embeddedTabs = useMemo<TabItem[]>(
    () =>
      OPS_TABS.map((t) => ({
        ...t,
        badge:
          t.id === "subscriptions" && ctrl.subWarningCount > 0
            ? ctrl.subWarningCount
            : t.id === "automation" && runningJobFlag
              ? "运行中"
              : undefined,
      })),
    [ctrl.subWarningCount, runningJobFlag]
  );

  const { summary, subsData } = ctrl;
  const activeMeta = SECTION_META[section];

  return (
    <>
      <div data-ippool-ops-workspace className="space-y-6">
        {embedded ? (
          <div
            data-ippool-embedded-header
            className="flex flex-col gap-3 rounded-2xl border border-[var(--line)] bg-[var(--surface)] mc-glass p-4 shadow-[var(--shadow)] sm:p-5"
          >
            <div className="flex flex-wrap items-center justify-between gap-3">
              <div className="flex flex-wrap items-center gap-2.5">
                {hideSectionTabs ? (
                  <span className="flex h-7 w-7 shrink-0 items-center justify-center rounded-xl bg-[var(--accent-wash)] text-[var(--accent)]">
                    <UiIcon name={activeMeta.icon} size={15} />
                  </span>
                ) : null}
                <h3 className="font-serif-display text-lg font-semibold text-[var(--ink)]">
                  {hideSectionTabs ? activeMeta.label : "IP-Pool 运维控制台"}
                </h3>
                <StatusIndicator
                  status={
                    initialLoading
                      ? "connecting"
                      : overview.pool_reachable
                        ? "online"
                        : "offline"
                  }
                  label={
                    initialLoading
                      ? "正在同步"
                      : overview.pool_reachable
                        ? "控制面在线"
                        : "控制面离线"
                  }
                />
                {hideSectionTabs ? (
                  <span className="hidden text-xs text-[var(--ink-3)] sm:inline">
                    {activeMeta.hint}
                  </span>
                ) : null}
              </div>

              <div className="flex flex-wrap items-center gap-2">
                <button
                  type="button"
                  disabled={ctrl.reloading}
                  onClick={() => {
                    void ctrl.refreshOverview();
                    if (section === "overview" && overview.pool_reachable) {
                      void ctrl.loadTrends(ctrl.trendRange);
                    }
                  }}
                  className="inline-flex items-center gap-1.5 rounded-xl border border-[var(--line-2)] bg-[var(--surface)] px-3 py-1.5 text-xs font-semibold text-[var(--ink)] transition-colors hover:bg-[var(--surface-2)] disabled:opacity-50"
                >
                  <UiIcon
                    name="refresh"
                    size={13}
                    className={ctrl.reloading ? "animate-spin" : undefined}
                  />
                  <span>{ctrl.reloading ? "刷新中…" : "重新加载"}</span>
                </button>
                {ctrl.canManage ? (
                  <>
                    <button
                      type="button"
                      onClick={() => void ctrl.handleTriggerRefresh("sub")}
                      className="inline-flex items-center gap-1.5 rounded-xl border border-[var(--line-2)] bg-[var(--surface)] px-3 py-1.5 text-xs font-semibold text-[var(--ink)] transition-colors hover:bg-[var(--surface-2)]"
                    >
                      <UiIcon name="zap" size={13} className="text-[var(--accent)]" />
                      <span>刷新动态池</span>
                    </button>
                    <button
                      type="button"
                      onClick={() => ctrl.setImportOpen(true)}
                      className="inline-flex items-center gap-1.5 rounded-xl bg-[var(--accent)] px-3.5 py-1.5 text-xs font-semibold text-[var(--accent-fg)] transition-colors hover:bg-[var(--accent-hover)]"
                    >
                      <UiIcon name="plus" size={13} />
                      <span>导入订阅</span>
                    </button>
                  </>
                ) : null}
              </div>
            </div>

            {!hideSectionTabs ? (
              <div className="overflow-x-auto pb-0.5">
                <Tabs
                  variant="pills"
                  ariaLabel="IP-Pool 运维模块切换"
                  tabs={embeddedTabs}
                  activeId={section}
                  onChange={(id) => setSection(id as IpPoolSectionId)}
                />
              </div>
            ) : null}
          </div>
        ) : (
          <PageHeader
            title="IP-Pool 运维控制台"
            description="全局出口池健康度可视化、订阅源自动预检导入、死链淘汰与 Clash mode=share 共享出口联动"
            statusText={overview.pool_reachable ? "控制面在线" : undefined}
            actions={headerActions}
            onAction={onHeaderAction}
          />
        )}

        {initialLoading ? (
          <div
            data-ippool-loading
            className="flex items-center gap-3 rounded-2xl border border-[var(--line)] bg-[var(--surface)] mc-glass p-6 text-sm text-[var(--ink-2)] shadow-[var(--shadow)]"
          >
            <UiIcon name="loader" size={18} className="animate-spin text-[var(--accent)]" />
            <span>正在加载 IP-Pool 运维控制台与订阅源状态…</span>
          </div>
        ) : null}

        {!initialLoading && !overview.pool_reachable ? (
          <AlertBanner
            tone="danger"
            title="IP-Pool 控制面暂不可达"
            description={
              initialLoadError ||
              overview.error ||
              "请检查 ip-pool-core 服务与 SHARE_POOL_API_BASE 配置。"
            }
          />
        ) : null}

        {!initialLoading && !ctrl.canManage && overview.pool_reachable ? (
          <AlertBanner
            tone="warning"
            title="当前为只读观测模式"
            description="未配置有效的 SHARE_POOL_ADMIN_TOKEN：可查看可视化指标与节点，订阅写入、探活和共享策略修改已锁定。"
          />
        ) : null}

        {!initialLoading ? (
          <>
            {/* KPI Row */}
            <section className="grid grid-cols-1 gap-3.5 sm:grid-cols-2 xl:grid-cols-4">
              <StatCard
                label="IP-Pool 健康节点"
                value={
                  <span className="inline-flex items-baseline gap-1.5">
                    <AnimatedCounter
                      key={ctrl.healthyNodes}
                      target={ctrl.healthyNodes}
                      duration={600}
                    />
                    <span className="text-sm font-medium text-[var(--ink-3)]">
                      / {ctrl.totalNodes}
                    </span>
                  </span>
                }
                subtitle={`总健康率 ${ctrl.healthPct}% · 降级 ${ctrl.degradedNodes} · 死亡 ${ctrl.deadNodes}`}
                icon="activity"
              />
              <StatCard
                label="动态订阅源"
                value={
                  <span className="inline-flex items-baseline gap-1.5">
                    <AnimatedCounter
                      key={subsData?.summary.enabled_sources || 0}
                      target={subsData?.summary.enabled_sources || 0}
                      duration={600}
                    />
                    <span className="text-sm font-medium text-[var(--ink-3)]">
                      / {subsData?.summary.total_sources || 0}
                    </span>
                  </span>
                }
                subtitle={`已纳管 ${subsData?.summary.total_live_nodes || 0} 节点 · 告警 ${ctrl.subWarningCount} 源`}
                icon="layers"
              />
              <StatCard
                label="Clash 共享导出 (mode=share)"
                value={
                  <AnimatedCounter
                    key={summary?.share_export.count || 0}
                    target={summary?.share_export.count || 0}
                    duration={600}
                  />
                }
                subtitle={`合格 ${summary?.share_export.qualified || 0} · P50 ${fmtLatencyMs(summary?.share_export.p50_latency_ms)} · P90 ${fmtLatencyMs(summary?.share_export.p90_latency_ms)} · Gen #${summary?.share_export.generation || 0}`}
                icon="sliders"
              />
              <StatCard
                label="活跃租约与隔离"
                value={
                  <AnimatedCounter
                    key={summary?.bindings.total || 0}
                    target={summary?.bindings.total || 0}
                    duration={600}
                  />
                }
                subtitle={
                  summary?.backbone.reconcile
                    ? `对账漂移 ${(summary.backbone.reconcile.drift_ratio * 100).toFixed(2)}% · 隔离 ${summary.quarantines.active_nodes}`
                    : `当前隔离节点 ${summary?.quarantines.active_nodes || 0}`
                }
                icon="shield"
              />
            </section>

            {section === "overview" ? (
              <OverviewSection
                summary={summary}
                local={overview.local}
                donutCards={ctrl.donutCards}
                trends={ctrl.trends}
                trendsLoading={ctrl.trendsLoading}
                trendsError={ctrl.trendsError}
                trendRange={ctrl.trendRange}
                onTrendRangeChange={ctrl.setTrendRange}
              />
            ) : null}

            {section === "subscriptions" ? (
              <SubscriptionsSection
                subsData={subsData}
                filteredSources={ctrl.filteredSources}
                subBucket={ctrl.subBucket}
                subQuery={ctrl.subQuery}
                subWarningCount={ctrl.subWarningCount}
                canManage={ctrl.canManage}
                runningJobFlag={runningJobFlag}
                batchProbing={ctrl.batchProbing}
                batchReport={ctrl.batchReport}
                probingSlot={ctrl.probingSlot}
                refreshingSlot={ctrl.refreshingSlot}
                onSubBucketChange={ctrl.setSubBucket}
                onSubQueryChange={ctrl.setSubQuery}
                onRunProbeAll={ctrl.runProbeAll}
                onOpenHygiene={() => ctrl.setHygieneOpen(true)}
                onOpenImport={() => ctrl.setImportOpen(true)}
                onToggleEnabled={ctrl.handleToggleEnabled}
                onProbeSlot={ctrl.handleProbeSlot}
                onTriggerSlotRefresh={ctrl.handleTriggerSlotRefresh}
                onEditSource={ctrl.setEditingSource}
                onDeleteSource={ctrl.handleDeleteSource}
                onRequestConfirm={ctrl.setPendingConfirm}
              />
            ) : null}

            {section === "automation" ? (
              <AutomationSection
                policy={ctrl.policy}
                jobsData={ctrl.jobsData}
                logMode={ctrl.logMode}
                logLines={ctrl.logLines}
                canManage={ctrl.canManage}
                runningJobFlag={runningJobFlag}
                onLogModeChange={ctrl.setLogMode}
                onTriggerRefresh={ctrl.handleTriggerRefresh}
                onTriggerPoolProbe={ctrl.handleTriggerPoolProbe}
                onSyncPoolFeed={ctrl.handleSyncPoolFeed}
                onRequestConfirm={ctrl.setPendingConfirm}
              />
            ) : null}

            {section === "share" ? (
              <ShareGovernanceSection
                generation={summary?.share_export.generation || 0}
                membershipHash={summary?.share_export.membership_hash || ""}
                exportCount={summary?.share_export.count || 0}
                exportQualified={summary?.share_export.qualified || 0}
                exportLimit={
                  summary?.share_export?.limit ?? overview.local?.pool_feed?.limit ?? 100
                }
                exportRegions={summary?.share_export?.regions ?? {}}
                exportP50LatencyMs={summary?.share_export?.p50_latency_ms}
                exportP90LatencyMs={summary?.share_export?.p90_latency_ms}
                exportAvgLatencyMs={summary?.share_export?.avg_latency_ms}
                selectedExportNodes={ctrl.selectedExportNodes}
                nodes={ctrl.nodes}
                displayedNodes={ctrl.displayedNodes}
                nodesTotal={ctrl.nodesTotal}
                nodesPage={ctrl.nodesPage}
                nodesTotalPages={ctrl.nodesTotalPages}
                nodesLoading={ctrl.nodesLoading}
                nodeSearchInput={ctrl.nodeSearchInput}
                nodeRegion={ctrl.nodeRegion}
                nodeStatus={ctrl.nodeStatus}
                nodePolicy={ctrl.nodePolicy}
                nodeSource={ctrl.nodeSource}
                nodeSort={ctrl.nodeSort}
                nodePreset={ctrl.nodePreset}
                availableNodeRegions={ctrl.availableNodeRegions}
                availableNodeSources={ctrl.availableNodeSources}
                canManage={ctrl.canManage}
                updatingNode={ctrl.updatingNode}
                selectedNodeNames={ctrl.selectedNodeNames}
                batchUpdating={ctrl.batchUpdating}
                onNodeSearchInputChange={ctrl.setNodeSearchInput}
                onCommitSearch={ctrl.commitNodeSearch}
                onRegionChange={(val) => {
                  ctrl.setNodeRegion(val);
                  ctrl.setNodesPage(1);
                }}
                onStatusChange={(val) => {
                  ctrl.setNodeStatus(val);
                  ctrl.setNodesPage(1);
                }}
                onPolicyChange={(val) => {
                  ctrl.setNodePolicy(val);
                  ctrl.setNodesPage(1);
                }}
                onSourceChange={(val) => {
                  ctrl.setNodeSource(val);
                  ctrl.setNodesPage(1);
                }}
                onSortChange={(val) => {
                  ctrl.setNodeSort(val);
                  ctrl.setNodesPage(1);
                }}
                onPresetToggle={(preset) => {
                  ctrl.setNodePreset((prev) => (prev === preset ? "" : preset));
                  ctrl.setNodesPage(1);
                }}
                onPageChange={ctrl.setNodesPage}
                onSyncPoolFeed={ctrl.handleSyncPoolFeed}
                onApplySharePolicy={ctrl.applySharePolicy}
                onApplyBatchSharePolicy={ctrl.applyBatchSharePolicy}
                onSelectedNodeNamesChange={ctrl.setSelectedNodeNames}
                onInspectNode={ctrl.setInspectedNode}
              />
            ) : null}

            {section === "diagnostics" ? (
              <DiagnosticsSection
                overview={overview}
                summary={summary}
                canManage={ctrl.canManage}
                quarantines={ctrl.quarantines}
                quarantinesLoading={ctrl.quarantinesLoading}
                quarantinesError={ctrl.quarantinesError}
                revivingNode={ctrl.revivingNode}
                eventSourceFilter={ctrl.eventSourceFilter}
                filteredHealthEvents={ctrl.filteredHealthEvents}
                onReloadQuarantines={ctrl.loadQuarantines}
                onReleaseQuarantine={ctrl.handleReleaseQuarantine}
                onReviveNode={ctrl.handleReviveNode}
                onEventSourceFilterChange={ctrl.setEventSourceFilter}
                onRequestConfirm={ctrl.setPendingConfirm}
              />
            ) : null}
          </>
        ) : null}
      </div>

      <ImportSubscriptionDrawer
        isOpen={ctrl.importOpen}
        availableRelays={ctrl.availableRelays}
        busy={ctrl.mutating}
        onClose={() => ctrl.setImportOpen(false)}
        onPreflight={ctrl.handlePreflight}
        onImport={ctrl.handleImport}
      />

      <EditSubscriptionDrawer
        source={ctrl.editingSource}
        availableRelays={ctrl.availableRelays}
        busy={ctrl.mutating}
        onClose={() => ctrl.setEditingSource(null)}
        onSave={ctrl.handleEditSave}
      />

      <HygieneDrawer
        isOpen={ctrl.hygieneOpen}
        canManage={ctrl.canManage}
        onClose={() => ctrl.setHygieneOpen(false)}
        onRunHygiene={ctrl.handleRunHygiene}
        onExecuted={async (rep) => {
          ctrl.pushToast(
            `已安全软停用 ${rep.disabled_count ?? rep.disabled_slots?.length ?? 0} 个死源`,
            "success"
          );
          await ctrl.refreshOverview();
        }}
      />

      <NodeInspectorDrawer
        node={ctrl.inspectedNode}
        canManage={ctrl.canManage}
        updatingPolicy={Boolean(
          ctrl.inspectedNode && ctrl.updatingNode === ctrl.inspectedNode.name
        )}
        onClose={() => ctrl.setInspectedNode(null)}
        onSharePolicy={ctrl.applySharePolicy}
        onProbeNode={ctrl.handleProbeSingleNode}
        onResetCircuit={ctrl.handleResetNodeCircuit}
        onProbeTarget={ctrl.handleProbeNodeTarget}
        onToggleEnabled={ctrl.handleToggleNodeEnabled}
        onRehomeNode={ctrl.handleRehomeNode}
      />

      <ConfirmDialog
        isOpen={ctrl.pendingConfirm !== null}
        title={ctrl.pendingConfirm?.title || ""}
        description={ctrl.pendingConfirm?.description}
        confirmText={ctrl.pendingConfirm?.confirmText}
        tone={ctrl.pendingConfirm?.tone || "default"}
        requireText={ctrl.pendingConfirm?.requireText}
        loading={ctrl.confirmBusy}
        onCancel={() => {
          if (!ctrl.confirmBusy) ctrl.setPendingConfirm(null);
        }}
        onConfirm={async () => {
          if (!ctrl.pendingConfirm) return;
          ctrl.setConfirmBusy(true);
          try {
            await ctrl.pendingConfirm.run();
            ctrl.setPendingConfirm(null);
          } catch (err) {
            ctrl.pushToast(err instanceof Error ? err.message : "操作失败", "error");
          } finally {
            ctrl.setConfirmBusy(false);
          }
        }}
      />
    </>
  );
};

export default IpPoolOpsWorkspace;
