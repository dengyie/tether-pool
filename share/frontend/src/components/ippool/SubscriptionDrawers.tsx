import React, { useEffect, useState } from "react";
import { SideDrawer } from "../awesome-ui/SideDrawer";
import { FormField } from "../awesome-ui/FormField";
import { Tag } from "../awesome-ui/Tag";
import { ToggleSwitch } from "../awesome-ui/ToggleSwitch";
import { AlertBanner } from "../awesome-ui/AlertBanner";
import { UiIcon } from "../awesome-ui/UiIcon";
import { fmtBytes, fmtDate } from "../../lib/format";
import type { SubscriptionPreflightResult, SubscriptionSource } from "../../types/ippool";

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
      description="写入独立凭据库 (/etc/ip-pool-secrets.env SUB<N>_URL)，支持 SSRF 校验与上线前格式预检"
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
            label="保存后立即触发动态订阅池刷新"
            description="后台单飞运行 sub_pool_refresh.py 拉取、探活并分配粘性槽位"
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
