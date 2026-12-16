import React, { useEffect, useMemo, useRef, useState } from "react";
import { PoolConsoleShell, type IpPoolSectionId } from "../layout/PoolConsoleShell";
import { PageHeader, type PageHeaderAction } from "../components/awesome-ui/PageHeader";
import { StatCard } from "../components/awesome-ui/StatCard";
import { AnimatedCounter } from "../components/awesome-ui/AnimatedCounter";
import { AlertBanner } from "../components/awesome-ui/AlertBanner";
import { ConfirmDialog } from "../components/awesome-ui/ConfirmDialog";
import {
  EditSubscriptionDrawer,
  ImportSubscriptionDrawer,
} from "../components/ippool/SubscriptionDrawers";
import { HygieneDrawer } from "../components/ippool/HygieneDrawer";
import { NodeInspectorDrawer } from "../components/ippool/NodeInspectorDrawer";
import { OverviewSection } from "../components/ippool/OverviewSection";
import { SubscriptionsSection } from "../components/ippool/SubscriptionsSection";
import { AutomationSection } from "../components/ippool/AutomationSection";
import { ShareGovernanceSection } from "../components/ippool/ShareGovernanceSection";
import { DiagnosticsSection } from "../components/ippool/DiagnosticsSection";
import { useIpPoolController } from "../components/ippool/useIpPoolController";
import type { IpPoolBootstrap, PoolAdminOverview } from "../types/ippool";

export interface IpPoolPageProps {
  data: IpPoolBootstrap;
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
  const ctrl = useIpPoolController({
    csrf: data.csrf,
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

  const { summary, subsData } = ctrl;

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

        {!ctrl.canManage && overview.pool_reachable ? (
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
                <AnimatedCounter key={ctrl.healthyNodes} target={ctrl.healthyNodes} duration={600} />
                <span className="text-sm font-medium text-[var(--ink-3)]">/ {ctrl.totalNodes}</span>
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
            subtitle={`合格 ${summary?.share_export.qualified || 0} · Generation #${summary?.share_export.generation || 0}`}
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
            exportLimit={summary?.share_export?.limit ?? overview.local?.pool_feed?.limit ?? 100}
            exportRegions={summary?.share_export?.regions ?? {}}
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
        updatingPolicy={Boolean(ctrl.inspectedNode && ctrl.updatingNode === ctrl.inspectedNode.name)}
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

export default IpPoolPage;
