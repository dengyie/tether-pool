import React, { useCallback, useEffect, useState } from "react";
import { SideDrawer } from "../awesome-ui/SideDrawer";
import { FormField } from "../awesome-ui/FormField";
import { Tag } from "../awesome-ui/Tag";
import { ToggleSwitch } from "../awesome-ui/ToggleSwitch";
import { AlertBanner } from "../awesome-ui/AlertBanner";
import { EmptyState } from "../awesome-ui/EmptyState";
import { UiIcon } from "../awesome-ui/UiIcon";
import type { HygieneReport } from "../../types/ippool";
import { INPUT_CLASS } from "./shared";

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
