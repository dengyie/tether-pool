import React from "react";
import LiveTailLogConsole, { type TailLogLine } from "../awesome-ui/LiveTailLogConsole";
import { AlertBanner } from "../awesome-ui/AlertBanner";
import { Tag } from "../awesome-ui/Tag";
import { UiIcon } from "../awesome-ui/UiIcon";
import { fmtIsoLocal } from "../../lib/format";
import type { SubscriptionJobsPayload, SubscriptionMaintenancePolicy } from "../../types/ippool";
import { formatDuration, type PendingConfirm } from "./shared";

export interface AutomationSectionProps {
  policy?: SubscriptionMaintenancePolicy;
  jobsData: SubscriptionJobsPayload | null;
  logMode: "job" | "cron";
  logLines: TailLogLine[];
  canManage: boolean;
  runningJobFlag: boolean;
  onLogModeChange: (mode: "job" | "cron") => void;
  onTriggerRefresh: (target: "sub" | "overnight") => Promise<void>;
  onTriggerPoolProbe: (force: boolean) => Promise<void>;
  onSyncPoolFeed: () => Promise<void>;
  onRequestConfirm: (confirm: PendingConfirm) => void;
}

export const AutomationSection: React.FC<AutomationSectionProps> = ({
  policy,
  jobsData,
  logMode,
  logLines,
  canManage,
  runningJobFlag,
  onLogModeChange,
  onTriggerRefresh,
  onTriggerPoolProbe,
  onSyncPoolFeed,
  onRequestConfirm,
}) => {
  const recentRuns = jobsData?.recent_runs || [];

  return (
    <div className="space-y-4">
      <div className="grid grid-cols-1 gap-3 sm:grid-cols-2 xl:grid-cols-4">
        <div className="rounded-2xl border border-[var(--line)] bg-[var(--surface)] mc-glass p-4">
          <p className="text-[11px] font-semibold text-[var(--ink-3)]">全量探活周期</p>
          <p className="tabular mt-1 text-lg font-semibold text-[var(--ink)]">
            每 {formatDuration(policy?.probe_interval_s)}
          </p>
          <p className="mt-1 text-[11px] text-[var(--ink-2)]">双栈实测延迟 + 出口 IP</p>
        </div>
        <div className="rounded-2xl border border-[var(--line)] bg-[var(--surface)] mc-glass p-4">
          <p className="text-[11px] font-semibold text-[var(--ink-3)]">病态节点高频复检</p>
          <p className="tabular mt-1 text-lg font-semibold text-[var(--ink)]">
            每 {formatDuration(policy?.sick_probe_interval_s)}
          </p>
          <p className="mt-1 text-[11px] text-[var(--ink-2)]">degraded/half_open 优先拉起</p>
        </div>
        <div className="rounded-2xl border border-[var(--line)] bg-[var(--surface)] mc-glass p-4">
          <p className="text-[11px] font-semibold text-[var(--ink-3)]">Janitor 冻结 / 驱逐线</p>
          <p className="tabular mt-1 text-lg font-semibold text-[var(--ink)]">
            {policy?.janitor_freeze_hours ?? 24}h / {policy?.janitor_evict_days ?? 7}d
          </p>
          <p className="mt-1 text-[11px] text-[var(--ink-2)]">长期死节点冻结或写入墓碑清理</p>
        </div>
        <div className="rounded-2xl border border-[var(--line)] bg-[var(--surface)] mc-glass p-4">
          <p className="text-[11px] font-semibold text-[var(--ink-3)]">死链连续淘汰阈值</p>
          <p className="tabular mt-1 text-lg font-semibold text-[var(--ink)]">
            连续 {policy?.sub_death_after ?? 3} 轮
          </p>
          <p className="mt-1 text-[11px] text-[var(--ink-2)]">永久 4xx 停止 carry-over 并回收槽位</p>
        </div>
      </div>

      <div className="grid grid-cols-1 gap-3 md:grid-cols-2">
        <div className="flex flex-col justify-between gap-3 rounded-2xl border border-[var(--line)] bg-[var(--surface)] mc-glass p-4 shadow-[var(--shadow)]">
          <div>
            <h3 className="text-sm font-semibold text-[var(--ink)]">订阅源刷新编排</h3>
            <p className="mt-1 text-xs text-[var(--ink-2)]">
              单飞锁互斥执行拉取、mihomo 分批探活、粘性槽位分配、mihomo -t 校验与零中断热切换。
            </p>
          </div>
          <div className="flex flex-wrap gap-2">
            <button
              type="button"
              disabled={!canManage || runningJobFlag}
              onClick={() => void onTriggerRefresh("sub")}
              className="inline-flex items-center gap-1.5 rounded-xl bg-[var(--accent)] px-3.5 py-2 text-xs font-semibold text-[var(--accent-fg)] hover:opacity-90 disabled:opacity-50"
            >
              <UiIcon name={runningJobFlag ? "loader" : "play"} size={12} />
              {runningJobFlag ? "任务运行中…" : "仅刷新动态订阅池"}
            </button>
            <button
              type="button"
              disabled={!canManage || runningJobFlag}
              onClick={() =>
                onRequestConfirm({
                  title: "启动全量 4 池夜间编排",
                  description:
                    "将顺序执行 sub、pigeonw、skyward、teleapi 全部 4 套订阅刷新脚本，耗时通常为数分钟。",
                  confirmText: "启动全量刷新",
                  tone: "default",
                  run: async () => {
                    await onTriggerRefresh("overnight");
                  },
                })
              }
              className="inline-flex items-center gap-1.5 rounded-xl border border-[var(--line-2)] bg-[var(--surface)] px-3.5 py-2 text-xs font-semibold text-[var(--ink)] hover:bg-[var(--surface-2)] disabled:opacity-50"
            >
              <UiIcon name="layers" size={12} />
              全量 4 池编排
            </button>
          </div>
        </div>

        <div className="flex flex-col justify-between gap-3 rounded-2xl border border-[var(--line)] bg-[var(--surface)] mc-glass p-4 shadow-[var(--shadow)]">
          <div>
            <h3 className="text-sm font-semibold text-[var(--ink)]">全池实时健康探活与联动</h3>
            <p className="mt-1 text-xs text-[var(--ink-2)]">
              立即触发全池节点健康扫盘，并在修改导出策略后即时同步 Clash 侧缓存。
            </p>
          </div>
          <div className="flex flex-wrap gap-2">
            <button
              type="button"
              disabled={!canManage}
              onClick={() => void onTriggerPoolProbe(false)}
              className="inline-flex items-center gap-1.5 rounded-xl border border-[var(--line-2)] bg-[var(--surface)] px-3.5 py-2 text-xs font-semibold text-[var(--ink)] hover:bg-[var(--surface-2)] disabled:opacity-50"
            >
              <UiIcon name="activity" size={12} className="text-[var(--ok)]" />
              触发全池探活
            </button>
            <button
              type="button"
              disabled={!canManage}
              onClick={() => void onTriggerPoolProbe(true)}
              className="inline-flex items-center gap-1.5 rounded-xl border border-[var(--line-2)] bg-[var(--surface)] px-3.5 py-2 text-xs font-semibold text-[var(--ink)] hover:bg-[var(--surface-2)] disabled:opacity-50"
            >
              <UiIcon name="zap" size={12} className="text-[var(--warn)]" />
              强制重探 DEAD 节点
            </button>
            <button
              type="button"
              onClick={() => void onSyncPoolFeed()}
              className="inline-flex items-center gap-1.5 rounded-xl border border-[var(--line-2)] bg-[var(--surface)] px-3.5 py-2 text-xs font-semibold text-[var(--ink)] hover:bg-[var(--surface-2)]"
            >
              <UiIcon name="refresh" size={12} className="text-[var(--accent)]" />
              同步 Clash 共享缓存
            </button>
          </div>
        </div>
      </div>

      {jobsData?.running && jobsData.active_job ? (
        <AlertBanner
          tone="info"
          title={`后台任务正在执行 (${jobsData.active_job.id})`}
          description={`目标：${jobsData.active_job.target} · 触发方式：${jobsData.active_job.trigger} · 页面每 3 秒自动同步日志`}
        />
      ) : null}

      {/* Wave 5 Structured Run History Cards */}
      <section
        data-recent-runs
        className="space-y-2.5 rounded-2xl border border-[var(--line)] bg-[var(--surface)] mc-glass p-4 shadow-[var(--shadow)]"
      >
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div>
            <h3 className="text-xs font-semibold text-[var(--ink)]">近期结构化刷新摘要 (recent_runs)</h3>
            <p className="mt-0.5 text-[11px] text-[var(--ink-3)]">
              记录每轮订阅池刷新的存活合并、粘性槽位变更、地理纠偏与悬空节点清理统计
            </p>
          </div>
          <Tag tone="neutral" label={`${recentRuns.length} 条记录`} />
        </div>

        {recentRuns.length === 0 ? (
          <p className="rounded-xl border border-[var(--line)] bg-[var(--paper)]/50 px-3 py-4 text-center text-xs text-[var(--ink-3)]">
            暂无结构化刷新运行摘要（完成下一次 sub_pool_refresh 后自动记录）
          </p>
        ) : (
          <div className="grid grid-cols-1 gap-2.5 md:grid-cols-2">
            {recentRuns.slice(0, 8).map((run, idx) => {
              const rc = run.rc;
              const rcTone = rc === 0 ? "emerald" : rc !== null && rc !== undefined ? "rose" : "neutral";
              const runTime = run.finished_at || run.timestamp || "";
              const aliveVal = run.alive_count ?? run.alive ?? 0;
              const mergedVal = run.proxies_merged ?? run.merged ?? 0;
              return (
                <article
                  key={`${run.run_id || runTime}-${idx}`}
                  data-run-card
                  className="space-y-2 rounded-xl border border-[var(--line)] bg-[var(--paper)]/65 p-3 text-xs"
                >
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <div className="flex flex-wrap items-center gap-1.5">
                      <Tag tone={run.mode === "targeted" ? "accent" : "indigo"} size="sm" label={run.mode} />
                      <Tag
                        tone={rcTone}
                        size="sm"
                        label={rc !== null && rc !== undefined ? `rc=${rc}` : "rc=—"}
                      />
                      {run.target_slots?.length ? (
                        <Tag
                          tone="neutral"
                          size="sm"
                          label={run.target_slots.map((s) => `SUB${s}`).join(",")}
                        />
                      ) : null}
                    </div>
                    <span className="font-mono-code text-[11px] text-[var(--ink-3)]">
                      {fmtIsoLocal(runTime) || runTime}
                    </span>
                  </div>
                  <div className="grid grid-cols-3 gap-2 text-[11px]">
                    <div className="rounded-lg bg-[var(--surface)] px-2 py-1.5">
                      <span className="block text-[10px] text-[var(--ink-3)]">耗时</span>
                      <span className="tabular font-semibold text-[var(--ink)]">
                        {run.duration_s != null ? `${Number(run.duration_s).toFixed(1)}s` : "—"}
                      </span>
                    </div>
                    <div className="rounded-lg bg-[var(--surface)] px-2 py-1.5">
                      <span className="block text-[10px] text-[var(--ink-3)]">存活 / 合并</span>
                      <span className="tabular font-semibold text-[var(--ink)]">
                        {aliveVal} / {mergedVal}
                      </span>
                    </div>
                    <div className="rounded-lg bg-[var(--surface)] px-2 py-1.5">
                      <span className="block text-[10px] text-[var(--ink-3)]">复用 / 新增 / 释放</span>
                      <span className="tabular font-semibold text-[var(--ink)]">
                        {run.reused ?? 0} / {run.new ?? 0} / {run.released ?? 0}
                      </span>
                    </div>
                  </div>
                  <div className="flex flex-wrap items-center gap-3 text-[11px] text-[var(--ink-2)]">
                    <span>
                      地理纠偏 <strong className="tabular text-[var(--ink)]">{run.geo_fixed ?? 0}</strong>
                    </span>
                    <span>
                      清理悬空 <strong className="tabular text-[var(--ink)]">{run.dangling_cleaned ?? 0}</strong>
                    </span>
                    {run.deployed_count != null ? (
                      <span>
                        已上线 <strong className="tabular text-[var(--ink)]">{run.deployed_count}</strong>
                      </span>
                    ) : null}
                  </div>
                </article>
              );
            })}
          </div>
        )}
      </section>

      <div className="space-y-2.5">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div className="flex items-center gap-1.5">
            <button
              type="button"
              onClick={() => onLogModeChange("job")}
              className={`rounded-xl px-3 py-1.5 text-xs font-semibold transition-colors ${
                logMode === "job"
                  ? "bg-[var(--accent)] text-[var(--accent-fg)]"
                  : "border border-[var(--line)] bg-[var(--surface)] text-[var(--ink-2)]"
              }`}
            >
              手动任务日志 ({jobsData?.jobs?.length || 0})
            </button>
            <button
              type="button"
              onClick={() => onLogModeChange("cron")}
              className={`rounded-xl px-3 py-1.5 text-xs font-semibold transition-colors ${
                logMode === "cron"
                  ? "bg-[var(--accent)] text-[var(--accent-fg)]"
                  : "border border-[var(--line)] bg-[var(--surface)] text-[var(--ink-2)]"
              }`}
            >
              夜间 Cron 脱敏日志
            </button>
          </div>
          {jobsData?.jobs?.[0] ? (
            <span className="text-xs text-[var(--ink-3)]">
              最近任务：{jobsData.jobs[0].target} · {jobsData.jobs[0].status}
              {jobsData.jobs[0].return_code !== null ? ` (rc=${jobsData.jobs[0].return_code})` : ""}
            </span>
          ) : null}
        </div>

        <LiveTailLogConsole lines={logLines} liveTail={runningJobFlag} timezone="UTC" maxLines={200} />
      </div>
    </div>
  );
};
