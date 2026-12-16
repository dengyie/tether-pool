import React, { useEffect, useRef, useState } from "react";
import { SideDrawer } from "../awesome-ui/SideDrawer";
import { ConfirmDialog } from "../awesome-ui/ConfirmDialog";
import { Tag } from "../awesome-ui/Tag";
import { AlertBanner } from "../awesome-ui/AlertBanner";
import { UiIcon } from "../awesome-ui/UiIcon";
import { fmtIsoLocal } from "../../lib/format";
import type {
  PoolManageNode,
  ProbeResult,
  RehomeNodeResult,
  SingleProbeResult,
} from "../../types/ippool";
import { statusTone, TARGET_PROBE_PRESETS, type TargetProbePreset } from "./shared";

export interface NodeInspectorDrawerProps {
  node: PoolManageNode | null;
  canManage: boolean;
  updatingPolicy: boolean;
  onClose: () => void;
  onSharePolicy: (name: string, policy: "allow" | "auto" | "deny") => Promise<void>;
  onProbeNode: (name: string) => Promise<SingleProbeResult>;
  onResetCircuit: (name: string) => Promise<void>;
  onProbeTarget?: (name: string, targetUrl: string) => Promise<ProbeResult>;
  onToggleEnabled?: (name: string, enabled: boolean) => Promise<void>;
  onRehomeNode?: (name: string) => Promise<RehomeNodeResult | void>;
}

interface InspectorConfirm {
  title: string;
  description: string;
  confirmText: string;
  tone: "danger" | "warning" | "default";
  run: () => Promise<void>;
}

export const NodeInspectorDrawer: React.FC<NodeInspectorDrawerProps> = ({
  node,
  canManage,
  updatingPolicy,
  onClose,
  onSharePolicy,
  onProbeNode,
  onResetCircuit,
  onProbeTarget,
  onToggleEnabled,
  onRehomeNode,
}) => {
  const [probing, setProbing] = useState(false);
  const [probeResult, setProbeResult] = useState<SingleProbeResult | null>(null);
  const [probeErr, setProbeErr] = useState("");
  const [resetting, setResetting] = useState(false);
  const [resetMsg, setResetMsg] = useState("");

  const [probingTargetId, setProbingTargetId] = useState<TargetProbePreset["id"] | null>(null);
  const [targetResult, setTargetResult] = useState<(ProbeResult & { label?: string }) | null>(null);
  const [targetErr, setTargetErr] = useState("");

  const [lifecycleBusy, setLifecycleBusy] = useState<"toggle" | "rehome" | null>(null);
  const [lifecycleMsg, setLifecycleMsg] = useState("");
  const [lifecycleErr, setLifecycleErr] = useState("");
  const [confirmState, setConfirmState] = useState<InspectorConfirm | null>(null);
  const [confirmBusy, setConfirmBusy] = useState(false);

  const activeNodeNameRef = useRef<string | null>(node?.name ?? null);
  const probeReqIdRef = useRef(0);
  const resetReqIdRef = useRef(0);
  const targetProbeReqIdRef = useRef(0);
  const lifecycleReqIdRef = useRef(0);
  activeNodeNameRef.current = node?.name ?? null;

  useEffect(() => {
    activeNodeNameRef.current = node?.name ?? null;
    probeReqIdRef.current += 1;
    resetReqIdRef.current += 1;
    targetProbeReqIdRef.current += 1;
    lifecycleReqIdRef.current += 1;
    setProbeResult(null);
    setProbeErr("");
    setResetMsg("");
    setProbing(false);
    setResetting(false);
    setProbingTargetId(null);
    setTargetResult(null);
    setTargetErr("");
    setLifecycleBusy(null);
    setLifecycleMsg("");
    setLifecycleErr("");
    setConfirmState(null);
    setConfirmBusy(false);
  }, [node?.name]);

  const handleProbe = async () => {
    if (!node || probing) return;
    const targetNodeName = node.name;
    const reqId = ++probeReqIdRef.current;
    setProbing(true);
    setProbeErr("");
    try {
      const res = await onProbeNode(targetNodeName);
      if (reqId !== probeReqIdRef.current || activeNodeNameRef.current !== targetNodeName) {
        return;
      }
      setProbeResult(res);
    } catch (e) {
      if (reqId !== probeReqIdRef.current || activeNodeNameRef.current !== targetNodeName) {
        return;
      }
      setProbeErr(e instanceof Error ? e.message : "单点探活失败");
    } finally {
      if (reqId === probeReqIdRef.current && activeNodeNameRef.current === targetNodeName) {
        setProbing(false);
      }
    }
  };

  const handleReset = async () => {
    if (!node || resetting || !canManage) return;
    const targetNodeName = node.name;
    const reqId = ++resetReqIdRef.current;
    setResetting(true);
    setProbeErr("");
    setResetMsg("");
    try {
      await onResetCircuit(targetNodeName);
      if (reqId !== resetReqIdRef.current || activeNodeNameRef.current !== targetNodeName) {
        return;
      }
      setResetMsg("熔断器已重置为 healthy");
    } catch (e) {
      if (reqId !== resetReqIdRef.current || activeNodeNameRef.current !== targetNodeName) {
        return;
      }
      setProbeErr(e instanceof Error ? e.message : "重置熔断失败");
    } finally {
      if (reqId === resetReqIdRef.current && activeNodeNameRef.current === targetNodeName) {
        setResetting(false);
      }
    }
  };

  const handleTargetProbe = async (preset: TargetProbePreset) => {
    if (!node || !onProbeTarget || !canManage || probingTargetId !== null) return;
    const targetNodeName = node.name;
    const reqId = ++targetProbeReqIdRef.current;
    setProbingTargetId(preset.id);
    setTargetErr("");
    try {
      const res = await onProbeTarget(targetNodeName, preset.target_url);
      if (reqId !== targetProbeReqIdRef.current || activeNodeNameRef.current !== targetNodeName) {
        return;
      }
      setTargetResult({
        ...res,
        target_url: res.target_url || preset.target_url,
        label: preset.label,
      });
    } catch (e) {
      if (reqId !== targetProbeReqIdRef.current || activeNodeNameRef.current !== targetNodeName) {
        return;
      }
      setTargetErr(e instanceof Error ? e.message : `${preset.shortLabel} 探测失败`);
    } finally {
      if (reqId === targetProbeReqIdRef.current && activeNodeNameRef.current === targetNodeName) {
        setProbingTargetId(null);
      }
    }
  };

  const runToggle = async (targetNodeName: string, nextEnabled: boolean) => {
    if (!onToggleEnabled) return;
    const reqId = ++lifecycleReqIdRef.current;
    setLifecycleBusy("toggle");
    setLifecycleErr("");
    setLifecycleMsg("");
    try {
      await onToggleEnabled(targetNodeName, nextEnabled);
      if (reqId !== lifecycleReqIdRef.current || activeNodeNameRef.current !== targetNodeName) {
        return;
      }
      setLifecycleMsg(nextEnabled ? "节点已启用并进入下一轮探活" : "节点已停用并迁移绑定租约");
    } catch (e) {
      if (reqId !== lifecycleReqIdRef.current || activeNodeNameRef.current !== targetNodeName) {
        return;
      }
      setLifecycleErr(e instanceof Error ? e.message : nextEnabled ? "启用节点失败" : "停用节点失败");
    } finally {
      if (reqId === lifecycleReqIdRef.current && activeNodeNameRef.current === targetNodeName) {
        setLifecycleBusy(null);
      }
    }
  };

  const runRehome = async (targetNodeName: string) => {
    if (!onRehomeNode) return;
    const reqId = ++lifecycleReqIdRef.current;
    setLifecycleBusy("rehome");
    setLifecycleErr("");
    setLifecycleMsg("");
    try {
      const res = await onRehomeNode(targetNodeName);
      if (reqId !== lifecycleReqIdRef.current || activeNodeNameRef.current !== targetNodeName) {
        return;
      }
      const moved = res ? Number(res.rehomed_count || 0) : 0;
      const blocked = res ? Number(res.rehome_blocked_count || 0) : 0;
      setLifecycleMsg(
        blocked > 0
          ? `租约迁移完成：已迁移 ${moved} 条，阻塞 ${blocked} 条`
          : `租约迁移完成：共迁移 ${moved} 条绑定`
      );
    } catch (e) {
      if (reqId !== lifecycleReqIdRef.current || activeNodeNameRef.current !== targetNodeName) {
        return;
      }
      setLifecycleErr(e instanceof Error ? e.message : "租约迁移失败");
    } finally {
      if (reqId === lifecycleReqIdRef.current && activeNodeNameRef.current === targetNodeName) {
        setLifecycleBusy(null);
      }
    }
  };

  const isDisabled = (node?.status || "").toLowerCase() === "disabled";
  const bindingsCount = node?.bindings_count ?? 0;

  return (
    <>
      <SideDrawer
        isOpen={node !== null}
        onClose={onClose}
        size="md"
        title={node ? `节点详情 · ${node.name}` : "节点详情"}
        description={
          node ? `${node.region.toUpperCase()} · ${node.source} · ${node.egress_type || "proxy"}` : undefined
        }
      >
        {node ? (
          <div className="space-y-4" data-node-inspector>
            <div className="space-y-2.5 rounded-2xl border border-[var(--line)] bg-[var(--surface)] p-3.5">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <div className="flex flex-wrap items-center gap-1.5">
                  <Tag tone={statusTone(node.status)} label={node.status} />
                  <Tag tone={statusTone(node.share_status)} label={`share: ${node.share_status}`} />
                  <Tag tone="accent" label={node.tier} />
                  {node.is_quarantined ? <Tag tone="amber" label="服务隔离中" /> : null}
                </div>
                <span className="tabular text-xs font-semibold text-[var(--ink)]">
                  评分 {node.quality_score}
                </span>
              </div>

              <div className="grid grid-cols-2 gap-2.5 pt-1 text-[11px]">
                <div>
                  <span className="block text-[var(--ink-3)]">最近延迟</span>
                  <span className="tabular font-semibold text-[var(--ink)]">
                    {node.latency_ms != null ? `${Math.round(node.latency_ms)} ms` : "—"}
                  </span>
                </div>
                <div>
                  <span className="block text-[var(--ink-3)]">连续失败</span>
                  <span className="tabular font-semibold text-[var(--ink)]">
                    {node.consecutive_failures}
                  </span>
                </div>
                <div>
                  <span className="block text-[var(--ink-3)]">活跃绑定数</span>
                  <span className="tabular font-semibold text-[var(--ink)]" data-node-bindings-count>
                    {bindingsCount}
                  </span>
                </div>
                <div>
                  <span className="block text-[var(--ink-3)]">断路状态</span>
                  <span className="font-mono-code font-medium text-[var(--ink)]">
                    {node.circuit_state || node.status}
                  </span>
                </div>
                <div>
                  <span className="block text-[var(--ink-3)]">出口 IP</span>
                  <span className="font-mono-code font-medium text-[var(--ink)]">
                    {node.exit_ip || "—"}
                  </span>
                </div>
                <div>
                  <span className="block text-[var(--ink-3)]">出口类型</span>
                  <span className="font-medium text-[var(--ink)]">
                    {node.egress_type || "—"}
                  </span>
                </div>
                <div>
                  <span className="block text-[var(--ink-3)]">中继策略 (relay_mode)</span>
                  <span className="font-mono-code font-medium text-[var(--ink)]">
                    {node.relay_mode || "—"}
                  </span>
                </div>
                <div>
                  <span className="block text-[var(--ink-3)]">故障域 (fault_domain)</span>
                  <span className="font-mono-code font-medium text-[var(--ink)]">
                    {node.fault_domain || "—"}
                  </span>
                </div>
                <div className="col-span-2">
                  <span className="block text-[var(--ink-3)]">最近探活时间</span>
                  <span className="font-mono-code text-[var(--ink)]">
                    {node.last_probed_at ? fmtIsoLocal(node.last_probed_at) : "—"}
                  </span>
                </div>
                <div className="col-span-2">
                  <span className="block text-[var(--ink-3)]">源节点名 (vendor_name)</span>
                  <span className="font-mono-code break-all text-[var(--ink)]">
                    {node.vendor_name || "—"}
                  </span>
                </div>
                {node.last_error ? (
                  <div className="col-span-2 rounded-xl border border-[var(--bad)]/25 bg-[var(--bad-wash)] px-2.5 py-2">
                    <span className="block text-[10px] font-semibold text-[var(--bad)]">
                      最近探测错误 (last_error)
                    </span>
                    <span className="font-mono-code break-all text-[11px] text-[var(--bad)]">
                      {node.last_error}
                    </span>
                  </div>
                ) : null}
              </div>

              {node.tags?.length ? (
                <div className="flex flex-wrap gap-1 pt-1">
                  {node.tags.map((tag) => (
                    <Tag key={tag} tone="neutral" size="sm" label={tag} />
                  ))}
                </div>
              ) : null}
            </div>

            <div className="space-y-2 rounded-2xl border border-[var(--line)] bg-[var(--surface)] p-3.5">
              <p className="text-[11px] font-semibold text-[var(--ink)]">即时运维操作</p>
              <div className="flex flex-wrap gap-2">
                <button
                  type="button"
                  disabled={probing}
                  onClick={() => void handleProbe()}
                  className="inline-flex items-center gap-1.5 rounded-xl bg-[var(--accent)] px-3 py-1.5 text-xs font-semibold text-[var(--accent-fg)] hover:opacity-90 disabled:opacity-50"
                >
                  <UiIcon name={probing ? "loader" : "activity"} size={12} />
                  {probing ? "探活中…" : "单点即时探活"}
                </button>
                <button
                  type="button"
                  disabled={!canManage || resetting}
                  onClick={() => void handleReset()}
                  className="inline-flex items-center gap-1.5 rounded-xl border border-[var(--line-2)] bg-[var(--paper)] px-3 py-1.5 text-xs font-semibold text-[var(--ink)] hover:bg-[var(--surface-2)] disabled:opacity-50"
                >
                  <UiIcon name={resetting ? "loader" : "refresh"} size={12} />
                  {resetting ? "重置中…" : "重置熔断"}
                </button>
              </div>

              {probeErr ? <AlertBanner tone="danger" title="操作异常" description={probeErr} /> : null}
              {resetMsg ? <AlertBanner tone="success" title={resetMsg} /> : null}

              {probeResult ? (
                <div
                  data-single-probe-result
                  className="space-y-1.5 rounded-xl border border-[var(--line)] bg-[var(--paper)] p-3 text-[11px]"
                >
                  <div className="flex items-center justify-between gap-2">
                    <Tag
                      tone={probeResult.success ? "emerald" : "rose"}
                      label={probeResult.success ? "探活成功" : "探活失败"}
                    />
                    <span className="tabular font-semibold text-[var(--ink)]">
                      {typeof probeResult.latency_ms === "number" &&
                      Number.isFinite(probeResult.latency_ms)
                        ? `${Math.round(probeResult.latency_ms)} ms`
                        : "—"}
                    </span>
                  </div>
                  <div className="flex flex-wrap gap-3 text-[var(--ink-2)]">
                    <span>
                      出口 IP:{" "}
                      <strong className="font-mono-code text-[var(--ink)]">
                        {probeResult.exit_ip || "—"}
                      </strong>
                    </span>
                    {probeResult.country_code ? <span>国家码: {probeResult.country_code}</span> : null}
                  </div>
                  {probeResult.error ? (
                    <p className="text-[var(--bad)]">{probeResult.error}</p>
                  ) : null}
                </div>
              ) : null}
            </div>

            {onProbeTarget ? (
              <div
                data-target-probe-panel
                className="space-y-2 rounded-2xl border border-[var(--line)] bg-[var(--surface)] p-3.5"
              >
                <div className="flex items-center justify-between gap-2">
                  <p className="text-[11px] font-semibold text-[var(--ink)]">目标站防封测试</p>
                  <span className="text-[10px] text-[var(--ink-3)]">按节点实测主流业务可达性</span>
                </div>
                <div className="flex flex-wrap gap-2">
                  {TARGET_PROBE_PRESETS.map((preset) => {
                    const isBusy = probingTargetId === preset.id;
                    return (
                      <button
                        key={preset.id}
                        type="button"
                        disabled={!canManage || probingTargetId !== null}
                        onClick={() => void handleTargetProbe(preset)}
                        className="inline-flex items-center gap-1.5 rounded-xl border border-[var(--line-2)] bg-[var(--paper)] px-3 py-1.5 text-xs font-semibold text-[var(--ink)] hover:bg-[var(--surface-2)] disabled:opacity-50"
                      >
                        <UiIcon name={isBusy ? "loader" : "globe"} size={12} className="text-[var(--accent)]" />
                        {isBusy ? `探测 ${preset.shortLabel}…` : preset.shortLabel}
                      </button>
                    );
                  })}
                </div>

                {targetErr ? (
                  <AlertBanner tone="danger" title="目标站探测失败" description={targetErr} />
                ) : null}

                {targetResult ? (
                  <div
                    data-target-probe-result
                    className="space-y-1.5 rounded-xl border border-[var(--line)] bg-[var(--paper)] p-3 text-[11px]"
                  >
                    <div className="flex items-center justify-between gap-2">
                      <div className="flex items-center gap-1.5">
                        <Tag
                          tone={targetResult.success ? "emerald" : "rose"}
                          label={targetResult.success ? "目标可达" : "目标受阻"}
                        />
                        <span className="font-semibold text-[var(--ink)]">
                          {targetResult.label || targetResult.target_url}
                        </span>
                      </div>
                      <span className="tabular font-semibold text-[var(--ink)]">
                        {typeof targetResult.latency_ms === "number" &&
                        Number.isFinite(targetResult.latency_ms)
                          ? `${Math.round(targetResult.latency_ms)} ms`
                          : "—"}
                      </span>
                    </div>
                    <div className="flex flex-wrap gap-3 text-[var(--ink-2)]">
                      <span>
                        出口 IP:{" "}
                        <strong className="font-mono-code text-[var(--ink)]">
                          {targetResult.exit_ip || "—"}
                        </strong>
                      </span>
                      {targetResult.target_url ? (
                        <span className="font-mono-code truncate text-[var(--ink-3)]">
                          {targetResult.target_url}
                        </span>
                      ) : null}
                    </div>
                    {targetResult.error ? (
                      <p className="text-[var(--bad)]">{targetResult.error}</p>
                    ) : null}
                  </div>
                ) : null}
              </div>
            ) : null}

            {(onToggleEnabled || onRehomeNode) ? (
              <div
                data-node-lifecycle-panel
                className="space-y-2 rounded-2xl border border-[var(--line)] bg-[var(--surface)] p-3.5"
              >
                <p className="text-[11px] font-semibold text-[var(--ink)]">节点启停与租约迁移</p>
                <div className="flex flex-wrap gap-2">
                  {onToggleEnabled ? (
                    <button
                      type="button"
                      disabled={!canManage || lifecycleBusy !== null}
                      onClick={() => {
                        if (isDisabled) {
                          void runToggle(node.name, true);
                          return;
                        }
                        if (bindingsCount > 0) {
                          setConfirmState({
                            title: `确认停用节点 · ${node.name}`,
                            description: `当前节点仍有 ${bindingsCount} 个活跃租约绑定。停用后将跳过探活、退出分配池，并立即触发绑定的租约迁移 (Rehome)。`,
                            confirmText: "确认停用并迁移",
                            tone: "warning",
                            run: async () => {
                              await runToggle(node.name, false);
                            },
                          });
                        } else {
                          void runToggle(node.name, false);
                        }
                      }}
                      className={`inline-flex items-center gap-1.5 rounded-xl px-3 py-1.5 text-xs font-semibold transition-opacity hover:opacity-90 disabled:opacity-50 ${
                        isDisabled
                          ? "bg-[var(--ok)] text-[var(--ok-fg)]"
                          : "bg-[var(--warn)] text-[var(--warn-fg)]"
                      }`}
                    >
                      <UiIcon name={lifecycleBusy === "toggle" ? "loader" : isDisabled ? "play" : "pause"} size={12} />
                      {lifecycleBusy === "toggle"
                        ? isDisabled
                          ? "启用中…"
                          : "停用中…"
                        : isDisabled
                          ? "启用节点"
                          : "停用节点"}
                    </button>
                  ) : null}
                  {onRehomeNode ? (
                    <button
                      type="button"
                      disabled={!canManage || lifecycleBusy !== null}
                      onClick={() =>
                        setConfirmState({
                          title: `迁移节点租约 · ${node.name}`,
                          description: `当前共有 ${bindingsCount} 个活跃账号租约绑定在该节点。确认将它们批量迁移到同地区健康备用节点吗？`,
                          confirmText: "确认迁移租约",
                          tone: "warning",
                          run: async () => {
                            await runRehome(node.name);
                          },
                        })
                      }
                      className="inline-flex items-center gap-1.5 rounded-xl border border-[var(--line-2)] bg-[var(--paper)] px-3 py-1.5 text-xs font-semibold text-[var(--ink)] hover:bg-[var(--surface-2)] disabled:opacity-50"
                    >
                      <UiIcon name={lifecycleBusy === "rehome" ? "loader" : "git-branch"} size={12} />
                      {lifecycleBusy === "rehome" ? "迁移中…" : "迁移租约 (Rehome)"}
                    </button>
                  ) : null}
                </div>
                {lifecycleErr ? (
                  <AlertBanner tone="danger" title="生命周期操作失败" description={lifecycleErr} />
                ) : null}
                {lifecycleMsg ? <AlertBanner tone="success" title={lifecycleMsg} /> : null}
              </div>
            ) : null}

            <div className="space-y-2 rounded-2xl border border-[var(--line)] bg-[var(--surface)] p-3.5">
              <p className="text-[11px] font-semibold text-[var(--ink)]">mode=share 导出策略</p>
              <div className="flex items-center gap-1.5">
                {(["allow", "auto", "deny"] as const).map((opt) => {
                  const active = node.share_policy === opt;
                  return (
                    <button
                      key={opt}
                      type="button"
                      disabled={!canManage || updatingPolicy}
                      onClick={() => void onSharePolicy(node.name, opt)}
                      className={`flex-1 rounded-xl border px-3 py-1.5 text-xs font-semibold transition-colors disabled:opacity-50 ${
                        active
                          ? opt === "allow"
                            ? "border-[var(--ok)] bg-[var(--ok)] text-[var(--ok-fg)]"
                            : opt === "deny"
                              ? "border-[var(--bad)] bg-[var(--bad)] text-[var(--bad-fg)]"
                              : "border-[var(--accent)] bg-[var(--accent)] text-[var(--accent-fg)]"
                          : "border-[var(--line)] bg-[var(--paper)] text-[var(--ink-2)] hover:text-[var(--ink)]"
                      }`}
                    >
                      {opt === "allow"
                        ? "强制放行 (allow)"
                        : opt === "deny"
                          ? "强制屏蔽 (deny)"
                          : "自动评分 (auto)"}
                    </button>
                  );
                })}
              </div>
            </div>
          </div>
        ) : null}
      </SideDrawer>

      <ConfirmDialog
        isOpen={confirmState !== null}
        title={confirmState?.title || ""}
        description={confirmState?.description}
        confirmText={confirmState?.confirmText}
        tone={confirmState?.tone || "default"}
        loading={confirmBusy}
        onCancel={() => {
          if (!confirmBusy) setConfirmState(null);
        }}
        onConfirm={async () => {
          if (!confirmState) return;
          setConfirmBusy(true);
          try {
            await confirmState.run();
            setConfirmState(null);
          } finally {
            setConfirmBusy(false);
          }
        }}
      />
    </>
  );
};
