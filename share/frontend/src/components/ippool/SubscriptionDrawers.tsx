import React, { useCallback, useEffect, useRef, useState } from "react";
import { SideDrawer } from "../awesome-ui/SideDrawer";
import { FormField } from "../awesome-ui/FormField";
import { Tag, type TagTone } from "../awesome-ui/Tag";
import { ToggleSwitch } from "../awesome-ui/ToggleSwitch";
import { AlertBanner } from "../awesome-ui/AlertBanner";
import { EmptyState } from "../awesome-ui/EmptyState";
import { UiIcon } from "../awesome-ui/UiIcon";
import { fmtBytes, fmtDate } from "../../lib/format";
import type {
  HygieneReport,
  PoolManageNode,
  SingleProbeResult,
  SubscriptionPreflightResult,
  SubscriptionSource,
} from "../../types/ippool";

export interface ImportDrawerProps {
  isOpen: boolean;
  availableRelays: string[];
  busy: boolean;
  onClose: () => void;
  onPreflight: (url: string) => Promise<SubscriptionPreflightResult>;
  onImport: (payload: {
    url: string;
    label: string;
    notes: string;
    relay: string;
    region_override: string;
    enabled: boolean;
    allow_duplicate: boolean;
    trigger_refresh: boolean;
    preflight: SubscriptionPreflightResult | null;
  }) => Promise<void>;
}

const INPUT_CLASS =
  "w-full rounded-xl border border-[var(--line-2)] bg-[var(--surface-opaque)] px-3 py-2 text-xs text-[var(--ink)] placeholder:text-[var(--ink-3)] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--accent)]";

export const ImportSubscriptionDrawer: React.FC<ImportDrawerProps> = ({
  isOpen,
  availableRelays,
  busy,
  onClose,
  onPreflight,
  onImport,
}) => {
  const [url, setUrl] = useState("");
  const [label, setLabel] = useState("");
  const [notes, setNotes] = useState("");
  const [relay, setRelay] = useState("");
  const [regionOverride, setRegionOverride] = useState("");
  const [enabled, setEnabled] = useState(true);
  const [allowDup, setAllowDup] = useState(false);
  const [triggerRefresh, setTriggerRefresh] = useState(true);
  const [preflighting, setPreflighting] = useState(false);
  const [preflight, setPreflight] = useState<SubscriptionPreflightResult | null>(null);
  const [localError, setLocalError] = useState("");

  useEffect(() => {
    if (isOpen) {
      setLocalError("");
      setPreflight(null);
    }
  }, [isOpen]);

  const handlePreflight = async () => {
    const trimmed = url.trim();
    if (!trimmed) {
      setLocalError("请先粘贴 http:// 或 https:// 订阅 URL");
      return;
    }
    setLocalError("");
    setPreflighting(true);
    try {
      const res = await onPreflight(trimmed);
      setPreflight(res);
      if (!label.trim()) {
        try {
          setLabel(new URL(trimmed).hostname);
        } catch {
          // ignore invalid URL parse fallback
        }
      }
    } catch (err) {
      setLocalError(err instanceof Error ? err.message : "预检请求失败");
    } finally {
      setPreflighting(false);
    }
  };

  const submitImport = async () => {
    const trimmed = url.trim();
    if (!trimmed) {
      setLocalError("订阅 URL 不能为空");
      return;
    }
    setLocalError("");
    try {
      await onImport({
        url: trimmed,
        label: label.trim(),
        notes: notes.trim(),
        relay: relay.trim(),
        region_override: regionOverride.trim().toLowerCase(),
        enabled,
        allow_duplicate: allowDup,
        trigger_refresh: triggerRefresh,
        preflight,
      });
      setUrl("");
      setLabel("");
      setNotes("");
      setRelay("");
      setRegionOverride("");
      setPreflight(null);
    } catch (err) {
      setLocalError(err instanceof Error ? err.message : "导入失败");
    }
  };

  const handleSubmit = (e: React.FormEvent) => {
    e.preventDefault();
    void submitImport();
  };

  return (
    <SideDrawer
      isOpen={isOpen}
      onClose={onClose}
      size="lg"
      title="自动导入动态订阅源"
      description="安全写入控制面动态订阅槽位 (SUB<N>_URL)，支持 SSRF 校验与上线前格式预检"
      footer={
        <div className="flex flex-wrap items-center justify-end gap-2">
          <button
            type="button"
            onClick={onClose}
            className="rounded-xl border border-[var(--line-2)] px-3.5 py-2 text-xs font-medium text-[var(--ink-2)] hover:bg-[var(--surface-2)]"
          >
            取消
          </button>
          <button
            type="button"
            disabled={busy || preflighting}
            onClick={() => void submitImport()}
            className="inline-flex items-center gap-1.5 rounded-xl bg-[var(--accent)] px-4 py-2 text-xs font-semibold text-[var(--accent-fg)] transition-opacity hover:opacity-90 disabled:opacity-50"
          >
            <UiIcon name={busy ? "loader" : "plus"} size={13} />
            {busy ? "导入中…" : "确认导入并入池"}
          </button>
        </div>
      }
    >
      <form id="ippool-import-sub-form" onSubmit={handleSubmit} className="space-y-4">
        {localError ? <AlertBanner tone="danger" title="校验失败" description={localError} /> : null}

        <FormField
          label="订阅链接 (SUB<N>_URL)"
          htmlFor="sub-import-url"
          required
          hint="支持 Clash YAML 与 Base64 URI 列表；保存后永远仅显示脱敏指纹，不回传明文 URL"
        >
          <div className="flex flex-col gap-2 sm:flex-row">
            <input
              id="sub-import-url"
              type="url"
              value={url}
              onChange={(e) => setUrl(e.target.value)}
              placeholder="https://example.test/api/v1/client/subscribe?token=..."
              className={`${INPUT_CLASS} flex-1 font-mono-code`}
            />
            <button
              type="button"
              disabled={preflighting || busy}
              onClick={handlePreflight}
              className="inline-flex shrink-0 items-center justify-center gap-1.5 rounded-xl border border-[var(--line-2)] bg-[var(--surface)] px-3.5 py-2 text-xs font-semibold text-[var(--ink)] hover:bg-[var(--surface-2)] disabled:opacity-50"
            >
              <UiIcon name={preflighting ? "loader" : "activity"} size={13} className="text-[var(--accent)]" />
              {preflighting ? "探测中…" : "预检解析"}
            </button>
          </div>
        </FormField>

        {preflight ? (
          <div
            data-preflight-card
            className="space-y-3 rounded-2xl border border-[var(--line)] bg-[var(--surface)] p-3.5"
          >
            <div className="flex flex-wrap items-center justify-between gap-2">
              <div className="flex items-center gap-2">
                <Tag
                  tone={preflight.ok ? "emerald" : "rose"}
                  label={preflight.ok ? "预检通过" : "预检异常"}
                />
                <span className="font-mono-code text-[11px] text-[var(--ink-2)]">
                  {preflight.url_masked}
                </span>
              </div>
              <span className="text-[11px] text-[var(--ink-3)]">
                HTTP {preflight.http_status ?? "—"} · {preflight.format ?? "unknown"}
              </span>
            </div>

            {preflight.error ? (
              <p className="text-xs font-medium text-[var(--bad)]">{preflight.error}</p>
            ) : (
              <div className="grid grid-cols-3 gap-2 text-center">
                <div className="rounded-xl bg-[var(--surface-2)]/70 p-2">
                  <div className="tabular text-sm font-semibold text-[var(--ink)]">{preflight.valid_count}</div>
                  <div className="text-[10px] text-[var(--ink-3)]">可用解析节点</div>
                </div>
                <div className="rounded-xl bg-[var(--surface-2)]/70 p-2">
                  <div className="tabular text-sm font-semibold text-[var(--ink)]">{preflight.filtered_info_count}</div>
                  <div className="text-[10px] text-[var(--ink-3)]">已剔除信息行</div>
                </div>
                <div className="rounded-xl bg-[var(--surface-2)]/70 p-2">
                  <div className="tabular text-sm font-semibold text-[var(--ink)]">{preflight.filtered_junk_count}</div>
                  <div className="text-[10px] text-[var(--ink-3)]">已过滤伪节点</div>
                </div>
              </div>
            )}

            {Object.keys(preflight.regions || {}).length > 0 ? (
              <div className="flex flex-wrap items-center gap-1.5">
                <span className="text-[11px] text-[var(--ink-3)]">地区分布:</span>
                {Object.entries(preflight.regions)
                  .slice(0, 8)
                  .map(([reg, cnt]) => (
                    <Tag key={reg} tone="neutral" label={`${reg.toUpperCase()} ×${cnt}`} />
                  ))}
              </div>
            ) : null}

            {preflight.userinfo ? (
              <div className="rounded-xl border border-[var(--line)] bg-[var(--paper)]/60 px-3 py-2 text-[11px] text-[var(--ink-2)]">
                订阅配额：已用 {fmtBytes(preflight.userinfo.used_bytes)} / 总计{" "}
                {preflight.userinfo.total_bytes > 0 ? fmtBytes(preflight.userinfo.total_bytes) : "不限"}
                {" · "}到期 {preflight.userinfo.expire_ts ? fmtDate(preflight.userinfo.expire_ts) : "长期"}
              </div>
            ) : null}

            {preflight.duplicate_of !== null ? (
              <AlertBanner
                tone="warning"
                title={`与现有 SUB${preflight.duplicate_of} 链接指纹一致`}
                description="若非故意多开中转通道，建议避免重复导入。"
              />
            ) : null}
          </div>
        ) : null}

        <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
          <FormField label="源名称 / 备注标签" htmlFor="sub-import-label">
            <input
              id="sub-import-label"
              type="text"
              value={label}
              onChange={(e) => setLabel(e.target.value)}
              placeholder="例如：主站机场 / 日本家宽"
              className={INPUT_CLASS}
            />
          </FormField>

          <FormField label="地理纠偏 (可选)" htmlFor="sub-import-region" hint="留空按节点名称自动识别，如 jp / hk / us-west">
            <input
              id="sub-import-region"
              type="text"
              value={regionOverride}
              onChange={(e) => setRegionOverride(e.target.value)}
              placeholder="jp / sg / us-west"
              className={INPUT_CLASS}
            />
          </FormField>
        </div>

        <FormField label="中转前置代理 (SUB<N>_RELAY，可选)" htmlFor="sub-import-relay" hint="需要经桥核中转才能连通的机场可指定已有代理名">
          <input
            id="sub-import-relay"
            type="text"
            list="ippool-relay-list"
            value={relay}
            onChange={(e) => setRelay(e.target.value)}
            placeholder="留空则直连拉取与拨号"
            className={INPUT_CLASS}
          />
          <datalist id="ippool-relay-list">
            {availableRelays.map((name) => (
              <option key={name} value={name} />
            ))}
          </datalist>
        </FormField>

        <FormField label="运维备注" htmlFor="sub-import-notes">
          <input
            id="sub-import-notes"
            type="text"
            value={notes}
            onChange={(e) => setNotes(e.target.value)}
            placeholder="月付到期时间 / 来源账号说明"
            className={INPUT_CLASS}
          />
        </FormField>

        <div className="space-y-2.5 rounded-2xl border border-[var(--line)] bg-[var(--surface)] p-3.5">
          <ToggleSwitch
            checked={enabled}
            onChange={setEnabled}
            label="导入后启用该订阅源"
            description="关闭则以 DISABLED_WEB 注释状态存入环境文件，不参与动态刷新"
          />
          <ToggleSwitch
            checked={triggerRefresh}
            onChange={setTriggerRefresh}
            disabled={!enabled}
            label="保存后立即触发单槽位精准刷新"
            description="后台单飞运行 sub_pool_refresh.py --slots <新槽位>，无需等待全量 41 源刷新"
          />
          {preflight?.duplicate_of !== null ? (
            <ToggleSwitch
              checked={allowDup}
              onChange={setAllowDup}
              label="允许与既有槽位重复导入"
            />
          ) : null}
        </div>
      </form>
    </SideDrawer>
  );
};

export interface EditDrawerProps {
  source: SubscriptionSource | null;
  availableRelays: string[];
  busy: boolean;
  onClose: () => void;
  onSave: (
    slot: number,
    payload: {
      label: string;
      notes: string;
      relay: string;
      region_override: string;
      enabled: boolean;
      url?: string;
    }
  ) => Promise<void>;
}

export const EditSubscriptionDrawer: React.FC<EditDrawerProps> = ({
  source,
  availableRelays,
  busy,
  onClose,
  onSave,
}) => {
  const [label, setLabel] = useState("");
  const [notes, setNotes] = useState("");
  const [relay, setRelay] = useState("");
  const [regionOverride, setRegionOverride] = useState("");
  const [enabled, setEnabled] = useState(true);
  const [newUrl, setNewUrl] = useState("");
  const [err, setErr] = useState("");

  useEffect(() => {
    if (source) {
      setLabel(source.label || "");
      setNotes(source.notes || "");
      setRelay(source.relay || "");
      setRegionOverride(source.region_override || "");
      setEnabled(source.enabled);
      setNewUrl("");
      setErr("");
    }
  }, [source]);

  const submitEdit = async () => {
    if (!source) return;
    setErr("");
    try {
      await onSave(source.slot, {
        label: label.trim(),
        notes: notes.trim(),
        relay: relay.trim(),
        region_override: regionOverride.trim().toLowerCase(),
        enabled,
        ...(newUrl.trim() ? { url: newUrl.trim() } : {}),
      });
    } catch (e2) {
      setErr(e2 instanceof Error ? e2.message : "保存失败");
    }
  };

  const handleSubmit = (e: React.FormEvent) => {
    e.preventDefault();
    void submitEdit();
  };

  return (
    <SideDrawer
      isOpen={source !== null}
      onClose={onClose}
      size="md"
      title={source ? `编辑 ${source.env_key}` : "编辑订阅源"}
      description={source ? `当前指纹: ${source.url_masked}` : undefined}
      footer={
        <div className="flex items-center justify-end gap-2">
          <button
            type="button"
            onClick={onClose}
            className="rounded-xl border border-[var(--line-2)] px-3.5 py-2 text-xs font-medium text-[var(--ink-2)] hover:bg-[var(--surface-2)]"
          >
            取消
          </button>
          <button
            type="button"
            disabled={busy}
            onClick={() => void submitEdit()}
            className="inline-flex items-center gap-1.5 rounded-xl bg-[var(--accent)] px-4 py-2 text-xs font-semibold text-[var(--accent-fg)] disabled:opacity-50"
          >
            <UiIcon name={busy ? "loader" : "check"} size={13} />
            {busy ? "保存中…" : "保存配置"}
          </button>
        </div>
      }
    >
      {source ? (
        <form id="ippool-edit-sub-form" onSubmit={handleSubmit} className="space-y-3.5">
          {err ? <AlertBanner tone="danger" title="更新失败" description={err} /> : null}
          <FormField label="源名称" htmlFor="edit-sub-label">
            <input
              id="edit-sub-label"
              type="text"
              value={label}
              onChange={(e) => setLabel(e.target.value)}
              className={INPUT_CLASS}
            />
          </FormField>
          <FormField label="更换订阅链接 (留空保持不变)" htmlFor="edit-sub-url" hint="轮换新链接会自动清零该槽位的历史连续失败计数">
            <input
              id="edit-sub-url"
              type="url"
              value={newUrl}
              onChange={(e) => setNewUrl(e.target.value)}
              placeholder="仅在续费换链或修复死链时填写"
              className={`${INPUT_CLASS} font-mono-code`}
            />
          </FormField>
          <FormField label="地理纠偏 (region_override)" htmlFor="edit-sub-region" hint="填入地区码覆盖识别，填入 '-' 取消静态预设">
            <input
              id="edit-sub-region"
              type="text"
              value={regionOverride}
              onChange={(e) => setRegionOverride(e.target.value)}
              className={INPUT_CLASS}
            />
          </FormField>
          <FormField label="中转前置代理 (SUB<N>_RELAY)" htmlFor="edit-sub-relay">
            <input
              id="edit-sub-relay"
              type="text"
              list="ippool-relay-edit-list"
              value={relay}
              onChange={(e) => setRelay(e.target.value)}
              className={INPUT_CLASS}
            />
            <datalist id="ippool-relay-edit-list">
              {availableRelays.map((name) => (
                <option key={name} value={name} />
              ))}
            </datalist>
          </FormField>
          <FormField label="运维备注" htmlFor="edit-sub-notes">
            <input
              id="edit-sub-notes"
              type="text"
              value={notes}
              onChange={(e) => setNotes(e.target.value)}
              className={INPUT_CLASS}
            />
          </FormField>
          <div className="rounded-2xl border border-[var(--line)] bg-[var(--surface)] p-3">
            <ToggleSwitch checked={enabled} onChange={setEnabled} label="启用该订阅源参与每日与手动刷新" />
          </div>
        </form>
      ) : null}
    </SideDrawer>
  );
};

export interface HygieneOptions {
  min_fail_streak: number;
  min_zero_healthy_streak: number;
  min_age_hours: number;
  min_remaining_enabled: number;
  include_expired: boolean;
  include_permanent_dead: boolean;
}

export interface HygieneDrawerProps {
  isOpen: boolean;
  canManage: boolean;
  onClose: () => void;
  onRunHygiene: (opts: HygieneOptions, dryRun: boolean) => Promise<HygieneReport>;
  onExecuted?: (report: HygieneReport) => Promise<void> | void;
}

const DEFAULT_HYGIENE_OPTS: HygieneOptions = {
  min_fail_streak: 5,
  min_zero_healthy_streak: 3,
  min_age_hours: 48,
  min_remaining_enabled: 5,
  include_expired: true,
  include_permanent_dead: true,
};

export const HygieneDrawer: React.FC<HygieneDrawerProps> = ({
  isOpen,
  canManage,
  onClose,
  onRunHygiene,
  onExecuted,
}) => {
  const [opts, setOpts] = useState<HygieneOptions>(DEFAULT_HYGIENE_OPTS);
  const [loading, setLoading] = useState(false);
  const [executing, setExecuting] = useState(false);
  const [report, setReport] = useState<HygieneReport | null>(null);
  const [err, setErr] = useState("");

  const preview = useCallback(
    async (targetOpts: HygieneOptions) => {
      setLoading(true);
      setErr("");
      try {
        const res = await onRunHygiene(targetOpts, true);
        setReport(res);
      } catch (e) {
        setErr(e instanceof Error ? e.message : "体检预览失败");
      } finally {
        setLoading(false);
      }
    },
    [onRunHygiene]
  );

  useEffect(() => {
    if (isOpen) {
      setOpts(DEFAULT_HYGIENE_OPTS);
      setReport(null);
      setErr("");
      void preview(DEFAULT_HYGIENE_OPTS);
    }
  }, [isOpen, preview]);

  const executeClean = async () => {
    if (!canManage) return;
    setExecuting(true);
    setErr("");
    try {
      const res = await onRunHygiene(opts, false);
      setReport(res);
      await onExecuted?.(res);
    } catch (e) {
      setErr(e instanceof Error ? e.message : "批量停用执行失败");
    } finally {
      setExecuting(false);
    }
  };

  const candidates = report?.candidates || [];
  const actionableCandidates = candidates.filter((c) => c.action !== "skipped_guardrail");
  const actionableCount = Array.isArray(report?.would_disable_slots)
    ? report.would_disable_slots.length
    : actionableCandidates.length;
  const skippedNewCount = report?.skipped_too_new?.length ?? 0;
  const skippedGuardCount = report?.skipped_guardrail?.length ?? 0;

  return (
    <SideDrawer
      isOpen={isOpen}
      onClose={onClose}
      size="lg"
      title="订阅源死链体检与安全清理"
      description="按连续失败 / 连续零健康 / 过期 / 永久 4xx 筛选候选源，带新生保护与最低规模护栏；软停用保留原 URL 注释，可随时恢复"
      footer={
        <div className="flex flex-wrap items-center justify-between gap-2">
          <button
            type="button"
            disabled={loading || executing}
            onClick={() => void preview(opts)}
            className="inline-flex items-center gap-1.5 rounded-xl border border-[var(--line-2)] bg-[var(--surface)] px-3 py-2 text-xs font-semibold text-[var(--ink)] hover:bg-[var(--surface-2)] disabled:opacity-50"
          >
            <UiIcon name={loading ? "loader" : "refresh"} size={13} />
            重新预览体检
          </button>
          <div className="flex items-center gap-2">
            <button
              type="button"
              onClick={onClose}
              className="rounded-xl border border-[var(--line-2)] px-3.5 py-2 text-xs font-medium text-[var(--ink-2)] hover:bg-[var(--surface-2)]"
            >
              关闭
            </button>
            <button
              type="button"
              disabled={!canManage || loading || executing || actionableCount === 0}
              onClick={() => void executeClean()}
              className="inline-flex items-center gap-1.5 rounded-xl border border-[var(--warn)]/50 bg-[var(--warn)] px-4 py-2 text-xs font-semibold text-[var(--warn-fg)] hover:opacity-90 disabled:opacity-50"
            >
              <UiIcon name={executing ? "loader" : "shield"} size={13} />
              {executing ? "停用中…" : `确认软停用 (${actionableCount} 源)`}
            </button>
          </div>
        </div>
      }
    >
      <div className="space-y-4">
        {err ? <AlertBanner tone="danger" title="体检执行异常" description={err} /> : null}

        <div className="grid grid-cols-2 gap-3 sm:grid-cols-4">
          <FormField label="连续探测失败 ≥" htmlFor="hygiene-fail-streak">
            <input
              id="hygiene-fail-streak"
              type="number"
              min={1}
              max={50}
              value={opts.min_fail_streak}
              onChange={(e) =>
                setOpts((p) => ({ ...p, min_fail_streak: Math.max(1, Number(e.target.value) || 1) }))
              }
              className={INPUT_CLASS}
            />
          </FormField>
          <FormField label="连续零健康轮 ≥" htmlFor="hygiene-zero-healthy">
            <input
              id="hygiene-zero-healthy"
              type="number"
              min={1}
              max={50}
              value={opts.min_zero_healthy_streak}
              onChange={(e) =>
                setOpts((p) => ({
                  ...p,
                  min_zero_healthy_streak: Math.max(1, Number(e.target.value) || 1),
                }))
              }
              className={INPUT_CLASS}
            />
          </FormField>
          <FormField label="新生保护期 (h)" htmlFor="hygiene-min-age">
            <input
              id="hygiene-min-age"
              type="number"
              min={0}
              max={720}
              value={opts.min_age_hours}
              onChange={(e) =>
                setOpts((p) => ({ ...p, min_age_hours: Math.max(0, Number(e.target.value) || 0) }))
              }
              className={INPUT_CLASS}
            />
          </FormField>
          <FormField label="保底启用源数" htmlFor="hygiene-min-rem">
            <input
              id="hygiene-min-rem"
              type="number"
              min={1}
              max={100}
              value={opts.min_remaining_enabled}
              onChange={(e) =>
                setOpts((p) => ({
                  ...p,
                  min_remaining_enabled: Math.max(1, Number(e.target.value) || 1),
                }))
              }
              className={INPUT_CLASS}
            />
          </FormField>
        </div>

        <div className="grid grid-cols-1 gap-2 rounded-2xl border border-[var(--line)] bg-[var(--surface)] p-3 sm:grid-cols-2">
          <ToggleSwitch
            size="sm"
            checked={opts.include_expired}
            onChange={(v) => setOpts((p) => ({ ...p, include_expired: v }))}
            label="纳入已到期订阅"
          />
          <ToggleSwitch
            size="sm"
            checked={opts.include_permanent_dead}
            onChange={(v) => setOpts((p) => ({ ...p, include_permanent_dead: v }))}
            label="纳入永久 4xx 失效订阅"
          />
        </div>

        {loading && !report ? (
          <div className="rounded-2xl border border-[var(--line)] bg-[var(--surface)] p-8 text-center text-xs text-[var(--ink-3)]">
            正在扫描所有启用中的订阅源…
          </div>
        ) : report ? (
          <div className="space-y-3" data-hygiene-report>
            <div className="grid grid-cols-2 gap-2 text-center sm:grid-cols-4">
              <div className="rounded-xl border border-[var(--line)] bg-[var(--surface)] p-2.5">
                <div className="tabular text-base font-semibold text-[var(--warn)]">
                  {actionableCount}
                </div>
                <div className="text-[10px] text-[var(--ink-3)]">待停用候选</div>
              </div>
              <div className="rounded-xl border border-[var(--line)] bg-[var(--surface)] p-2.5">
                <div className="tabular text-base font-semibold text-[var(--ink)]">
                  {skippedNewCount}
                </div>
                <div className="text-[10px] text-[var(--ink-3)]">新生保护跳过</div>
              </div>
              <div className="rounded-xl border border-[var(--line)] bg-[var(--surface)] p-2.5">
                <div className="tabular text-base font-semibold text-[var(--ink)]">
                  {skippedGuardCount}
                </div>
                <div className="text-[10px] text-[var(--ink-3)]">规模护栏保留</div>
              </div>
              <div className="rounded-xl border border-[var(--line)] bg-[var(--surface)] p-2.5">
                <div className="tabular text-base font-semibold text-[var(--ok)]">
                  {report.remaining_enabled ?? "—"}
                </div>
                <div className="text-[10px] text-[var(--ink-3)]">清理后剩余启用</div>
              </div>
            </div>

            {skippedNewCount > 0 || skippedGuardCount > 0 ? (
              <AlertBanner
                tone="info"
                title="护栏机制已触发保护"
                description={`新生期保护跳过 ${skippedNewCount} 源，最低启用数护栏保留 ${skippedGuardCount} 源。`}
              />
            ) : null}

            {!report.dry_run ? (
              <AlertBanner
                tone="success"
                title={`已安全软停用 ${report.disabled_count ?? report.disabled_slots?.length ?? 0} 个订阅源`}
                description="原 URL 已保存为 DISABLED_HYGIENE 注释，后续可在列表中一键重新开启。"
              />
            ) : null}

            {candidates.length === 0 ? (
              <EmptyState
                icon="check-circle"
                title="当前无符合清理条件的死源"
                description="所有启用中的订阅源均未触发阈值，或已受新生/规模护栏保护。"
              />
            ) : (
              <div className="space-y-2">
                {candidates.map((cand) => (
                  <div
                    key={cand.slot}
                    data-hygiene-candidate={cand.slot}
                    className="rounded-xl border border-[var(--line)] bg-[var(--paper)]/70 p-3"
                  >
                    <div className="flex flex-wrap items-center justify-between gap-2">
                      <div className="flex items-center gap-2">
                        <span className="font-mono-code rounded-md bg-[var(--accent-wash)] px-1.5 py-0.5 text-[11px] font-bold text-[var(--accent-ink)]">
                          SUB{cand.slot}
                        </span>
                        <span className="font-semibold text-[var(--ink)]">
                          {cand.label || cand.env_key}
                        </span>
                      </div>
                      <div className="flex flex-wrap items-center gap-1">
                        {cand.action === "skipped_guardrail" ? (
                          <Tag tone="emerald" size="sm" label="护栏保留" />
                        ) : null}
                        {cand.reasons.map((r) => (
                          <Tag key={r} tone="amber" size="sm" label={r} />
                        ))}
                      </div>
                    </div>
                    <div className="mt-1.5 flex flex-wrap items-center gap-3 text-[11px] text-[var(--ink-3)]">
                      {cand.url_masked ? <span className="font-mono-code">{cand.url_masked}</span> : null}
                      {cand.fail_streak !== undefined ? (
                        <span>连续失败 {cand.fail_streak}</span>
                      ) : null}
                      {cand.zero_healthy_streak !== undefined ? (
                        <span>连续零健康 {cand.zero_healthy_streak}</span>
                      ) : null}
                    </div>
                  </div>
                ))}
              </div>
            )}
          </div>
        ) : null}
      </div>
    </SideDrawer>
  );
};

export interface NodeInspectorDrawerProps {
  node: PoolManageNode | null;
  canManage: boolean;
  updatingPolicy: boolean;
  onClose: () => void;
  onSharePolicy: (name: string, policy: "allow" | "auto" | "deny") => Promise<void>;
  onProbeNode: (name: string) => Promise<SingleProbeResult>;
  onResetCircuit: (name: string) => Promise<void>;
}

function inspectorStatusTone(status: string): TagTone {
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

export const NodeInspectorDrawer: React.FC<NodeInspectorDrawerProps> = ({
  node,
  canManage,
  updatingPolicy,
  onClose,
  onSharePolicy,
  onProbeNode,
  onResetCircuit,
}) => {
  const [probing, setProbing] = useState(false);
  const [probeResult, setProbeResult] = useState<SingleProbeResult | null>(null);
  const [probeErr, setProbeErr] = useState("");
  const [resetting, setResetting] = useState(false);
  const [resetMsg, setResetMsg] = useState("");

  const activeNodeNameRef = useRef<string | null>(node?.name ?? null);
  const probeReqIdRef = useRef(0);
  const resetReqIdRef = useRef(0);
  activeNodeNameRef.current = node?.name ?? null;

  useEffect(() => {
    activeNodeNameRef.current = node?.name ?? null;
    probeReqIdRef.current += 1;
    resetReqIdRef.current += 1;
    setProbeResult(null);
    setProbeErr("");
    setResetMsg("");
    setProbing(false);
    setResetting(false);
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

  return (
    <SideDrawer
      isOpen={node !== null}
      onClose={onClose}
      size="md"
      title={node ? `节点详情 · ${node.name}` : "节点详情"}
      description={node ? `${node.region.toUpperCase()} · ${node.source} · ${node.egress_type || "proxy"}` : undefined}
    >
      {node ? (
        <div className="space-y-4" data-node-inspector>
          <div className="rounded-2xl border border-[var(--line)] bg-[var(--surface)] p-3.5 space-y-2.5">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <div className="flex flex-wrap items-center gap-1.5">
                <Tag tone={inspectorStatusTone(node.status)} label={node.status} />
                <Tag tone={inspectorStatusTone(node.share_status)} label={`share: ${node.share_status}`} />
                <Tag tone="accent" label={node.tier} />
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
              <div className="col-span-2">
                <span className="block text-[var(--ink-3)]">源节点名 (vendor_name)</span>
                <span className="font-mono-code break-all text-[var(--ink)]">
                  {node.vendor_name || "—"}
                </span>
              </div>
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
                  <span>出口 IP: <strong className="font-mono-code text-[var(--ink)]">{probeResult.exit_ip || "—"}</strong></span>
                  {probeResult.country_code ? <span>国家码: {probeResult.country_code}</span> : null}
                </div>
                {probeResult.error ? (
                  <p className="text-[var(--bad)]">{probeResult.error}</p>
                ) : null}
              </div>
            ) : null}
          </div>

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
                    {opt === "allow" ? "强制放行 (allow)" : opt === "deny" ? "强制屏蔽 (deny)" : "自动评分 (auto)"}
                  </button>
                );
              })}
            </div>
          </div>
        </div>
      ) : null}
    </SideDrawer>
  );
};
