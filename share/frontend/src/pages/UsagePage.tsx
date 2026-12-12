import React, { useMemo, useState } from "react";
import { AppShell } from "../layout/AppShell";
import { AlertBanner, type AlertBannerTone } from "../components/awesome-ui/AlertBanner";
import { Breadcrumb } from "../components/awesome-ui/Breadcrumb";
import { DataTable, type DataTableColumn, type DataTableRow } from "../components/awesome-ui/DataTable";
import { EmptyState } from "../components/awesome-ui/EmptyState";
import { HabitStreakGrid, type HabitCell } from "../components/awesome-ui/HabitStreakGrid";
import MetricLineChart, { type MetricSeries } from "../components/awesome-ui/MetricLineChart";
import { MetricStrip, type MetricStripItem } from "../components/awesome-ui/MetricStrip";
import { PageHeader } from "../components/awesome-ui/PageHeader";
import { RankList, type RankListItem } from "../components/awesome-ui/RankList";
import SpendTrendChart, { type SpendPoint } from "../components/awesome-ui/SpendTrendChart";
import { TimeframePicker } from "../components/awesome-ui/TimeframePicker";
import { UiIcon } from "../components/awesome-ui/UiIcon";
import UsageCreditsDonut, { type CreditSlice } from "../components/awesome-ui/UsageCreditsDonut";
import { UsageMeter } from "../components/awesome-ui/UsageMeter";
import { fmtBytes } from "../lib/format";
import { useToast } from "../lib/toast";
import type { DailyPoint, NodeUsageRow, PageBootstrap, UserRole } from "../types/bootstrap";

export type UsageBootstrap = Extract<PageBootstrap, { page: "usage" }>;

export interface UsagePageProps {
  data: UsageBootstrap;
}

const DAY_PRESETS = [7, 14, 30, 90] as const;

const ERR_CODE_TEXT: Record<string, string> = {
  disabled: "账号已停用，无法下载配置",
  expired: "账号已到期，无法下载配置",
  quota_exceeded: "本期流量已用完，无法下载配置",
};

const DONUT_COLORS = ["#c2410c", "#15803d", "#d97706", "#be123c", "#9a3412", "#78716c"];

function resolveStatusBanner(reason: string): { tone: AlertBannerTone; title: string } {
  switch (reason) {
    case "disabled":
      return { tone: "danger", title: "账号已被停用，订阅已停止服务。请联系分享者。" };
    case "expired":
      return { tone: "danger", title: "账号已到期，订阅已停止服务。续期请联系分享者。" };
    case "quota_exceeded":
      return {
        tone: "warning",
        title: "本期流量已用完，订阅已暂停。等待下个周期自动恢复，或联系分享者调整配额。",
      };
    default:
      return { tone: "warning", title: `服务受限：${reason}` };
  }
}

const BINARY_UNITS = ["B", "KB", "MB", "GB", "TB"] as const;

function pickBinaryUnit(maxBytes: number): { unit: string; divisor: number } {
  const n = Number(maxBytes);
  if (!Number.isFinite(n) || n <= 0) return { unit: "B", divisor: 1 };
  let idx = 0;
  let value = n;
  while (value >= 1024 && idx < BINARY_UNITS.length - 1) {
    value /= 1024;
    idx += 1;
  }
  return { unit: BINARY_UNITS[idx], divisor: 1024 ** idx };
}

function roundScaled(bytes: number, divisor: number): number {
  if (!Number.isFinite(bytes) || bytes <= 0) return 0;
  return Math.round((bytes / divisor) * 100) / 100;
}

function parsePresetDays(label: string): number | null {
  const num = Number.parseInt(label.replace(/[^\d]/g, ""), 10);
  return DAY_PRESETS.includes(num as (typeof DAY_PRESETS)[number]) ? num : null;
}

function formatIsoDateLocal(d: Date): string {
  const y = d.getFullYear();
  const m = String(d.getMonth() + 1).padStart(2, "0");
  const day = String(d.getDate()).padStart(2, "0");
  return `${y}-${m}-${day}`;
}

function getWeekStartKey(dateStr: string): string {
  const parsed = new Date(`${dateStr}T00:00:00`);
  if (Number.isNaN(parsed.getTime())) return dateStr;
  const diffToMonday = (parsed.getDay() + 6) % 7;
  parsed.setDate(parsed.getDate() - diffToMonday);
  return formatIsoDateLocal(parsed);
}

function buildTrafficHeatmap(daily: DailyPoint[]): {
  cells: HabitCell[];
  streak: number;
  best: number;
  windowDays: number;
  activeDays: number;
} {
  if (!daily.length) return { cells: [], streak: 0, best: 0, windowDays: 0, activeDays: 0 };

  const ordered = [...daily].sort((a, b) => a.date.localeCompare(b.date));
  const totalsByDate = new Map<string, number>();
  let maxBytes = 0;

  for (const pt of ordered) {
    const total = (Number(pt.up) || 0) + (Number(pt.down) || 0);
    totalsByDate.set(pt.date, (totalsByDate.get(pt.date) || 0) + total);
    if (total > maxBytes) maxBytes = total;
  }

  let streak = 0;
  let best = 0;
  let running = 0;
  for (const pt of ordered) {
    const total = totalsByDate.get(pt.date) || 0;
    if (total > 0) {
      running += 1;
      if (running > best) best = running;
    } else {
      running = 0;
    }
  }
  for (let i = ordered.length - 1; i >= 0; i -= 1) {
    if ((totalsByDate.get(ordered[i].date) || 0) > 0) {
      streak += 1;
    } else {
      break;
    }
  }

  const levelFor = (bytes: number): number => {
    if (bytes <= 0 || maxBytes <= 0) return 0;
    return Math.min(4, Math.max(1, Math.ceil((bytes / maxBytes) * 4)));
  };

  const firstDate = new Date(`${ordered[0].date}T00:00:00`);
  const lastDate = new Date(`${ordered[ordered.length - 1].date}T00:00:00`);
  const validRange =
    !Number.isNaN(firstDate.getTime()) &&
    !Number.isNaN(lastDate.getTime()) &&
    (lastDate.getTime() - firstDate.getTime()) / 86400000 <= 120;

  if (!validRange) {
    const cells: HabitCell[] = ordered.map((pt) => {
      const bytes = totalsByDate.get(pt.date) || 0;
      return {
        date: pt.date,
        level: levelFor(bytes),
        note: bytes > 0 ? fmtBytes(bytes) : "0 B",
      };
    });
    const activeDays = cells.filter((c) => c.level > 0).length;
    return {
      cells,
      streak,
      best,
      windowDays: cells.length,
      activeDays,
    };
  }

  const mondayOffset = (firstDate.getDay() + 6) % 7;
  const startCursor = new Date(firstDate);
  startCursor.setDate(startCursor.getDate() - mondayOffset);

  const cells: HabitCell[] = [];
  const cursor = new Date(startCursor);
  while (cursor <= lastDate) {
    const iso = formatIsoDateLocal(cursor);
    const isPadding = cursor < firstDate;
    const hasEntry = totalsByDate.has(iso);
    const bytes = isPadding ? 0 : totalsByDate.get(iso) || 0;
    cells.push({
      date: iso,
      level: isPadding ? 0 : levelFor(bytes),
      note: isPadding ? undefined : hasEntry ? fmtBytes(bytes) : "暂无记录",
      placeholder: isPadding || undefined,
    });
    cursor.setDate(cursor.getDate() + 1);
  }

  const realCells = cells.filter((c) => !c.placeholder);
  return {
    cells,
    streak,
    best,
    windowDays: realCells.length,
    activeDays: realCells.filter((c) => c.level > 0).length,
  };
}

const UsageInner: React.FC<UsagePageProps> = ({ data }) => {
  const { pushToast } = useToast();
  const [days, setDays] = useState<number>(data.days || 14);
  const [detail, setDetail] = useState<{
    total: { up: number; down: number };
    daily: DailyPoint[];
    by_node: NodeUsageRow[];
  }>(data.detail || { total: { up: 0, down: 0 }, daily: [], by_node: [] });
  const [loadingDays, setLoadingDays] = useState(false);
  const [sortState, setSortState] = useState<{ key: string; dir: "asc" | "desc" } | null>(null);

  const user = data.user || ({} as UsageBootstrap["user"]);
  const quotaBytes = Number(user.quotaBytes) || 0;
  const usedBytes = Number(user.usedBytes) || 0;
  const hasQuota = quotaBytes > 0;

  const totalUp = Number(detail.total?.up) || 0;
  const totalDown = Number(detail.total?.down) || 0;
  const totalPeriod = totalUp + totalDown;
  const daily = detail.daily || [];
  const byNode = detail.by_node || [];

  const buildPageHref = (d: number) =>
    `/dashboard/usage?days=${d}${
      data.isAdmin && data.targetName ? `&u=${encodeURIComponent(data.targetName)}` : ""
    }`;

  const handleSelectDays = async (nextDays: number) => {
    if (nextDays === days || loadingDays) return;
    setLoadingDays(true);
    const queryUrl = `/api/usage?days=${nextDays}${
      data.isAdmin && data.targetName ? `&u=${encodeURIComponent(data.targetName)}` : ""
    }`;
    try {
      const resp = await fetch(queryUrl, { credentials: "same-origin" });
      if (!resp.ok) {
        throw new Error(`HTTP ${resp.status}`);
      }
      const payload = (await resp.json()) as {
        ok?: boolean;
        total?: { up: number; down: number };
        daily?: DailyPoint[];
        by_node?: NodeUsageRow[];
      };
      if (!payload || !payload.total || !Array.isArray(payload.daily)) {
        throw new Error("invalid payload");
      }
      setDays(nextDays);
      setDetail({
        total: payload.total,
        daily: payload.daily,
        by_node: Array.isArray(payload.by_node) ? payload.by_node : [],
      });
      if (typeof window !== "undefined" && window.history?.replaceState) {
        window.history.replaceState(null, "", buildPageHref(nextDays));
      }
    } catch {
      pushToast("获取流量明细失败，请稍后重试", "error");
    } finally {
      setLoadingDays(false);
    }
  };

  const handleStepDays = (dir: -1 | 1) => {
    const idx = DAY_PRESETS.indexOf(days as (typeof DAY_PRESETS)[number]);
    const currentIdx = idx >= 0 ? idx : 1;
    const nextIdx = Math.min(DAY_PRESETS.length - 1, Math.max(0, currentIdx + dir));
    if (nextIdx !== currentIdx) {
      void handleSelectDays(DAY_PRESETS[nextIdx]);
    }
  };

  const statusBanner = data.statusReason ? resolveStatusBanner(data.statusReason) : null;
  const errDisplay = data.err ? ERR_CODE_TEXT[data.err] || data.err : "";

  const meterScale = useMemo(
    () => pickBinaryUnit(Math.max(quotaBytes, usedBytes)),
    [quotaBytes, usedBytes]
  );
  const metricItems: MetricStripItem[] = [
    {
      label: "本期用量",
      value: fmtBytes(usedBytes),
      deltaLabel: hasQuota ? `/ ${fmtBytes(quotaBytes)}` : "不限量",
      icon: "activity",
    },
    {
      label: `近 ${days} 天合计`,
      value: fmtBytes(totalPeriod),
      icon: "trending-up",
    },
    {
      label: "上行总计",
      value: fmtBytes(totalUp),
      icon: "upload",
    },
    {
      label: "下行总计",
      value: fmtBytes(totalDown),
      icon: "download",
    },
  ];

  const dailyMaxBytes = useMemo(
    () =>
      daily.reduce((peak, pt) => {
        const up = Number(pt.up) || 0;
        const down = Number(pt.down) || 0;
        return Math.max(peak, up + down);
      }, 0),
    [daily]
  );
  const dailyScale = useMemo(() => pickBinaryUnit(dailyMaxBytes), [dailyMaxBytes]);

  const lineLabels = useMemo(
    () => daily.map((pt) => (pt.date.length > 5 ? pt.date.slice(5) : pt.date)),
    [daily]
  );

  const lineSeries: MetricSeries[] = useMemo(
    () => [
      {
        name: "下行",
        color: "#c2410c",
        values: daily.map((pt) => roundScaled(Number(pt.down) || 0, dailyScale.divisor)),
      },
      {
        name: "上行",
        color: "#15803d",
        values: daily.map((pt) => roundScaled(Number(pt.up) || 0, dailyScale.divisor)),
      },
    ],
    [daily, dailyScale.divisor]
  );

  const spendPoints = useMemo(() => {
    const dailyPts: SpendPoint[] = daily.map((pt) => ({
      label: pt.date,
      value: roundScaled((Number(pt.up) || 0) + (Number(pt.down) || 0), dailyScale.divisor),
    }));

    const weeklyMap = new Map<string, number>();
    for (const pt of daily) {
      const wk = getWeekStartKey(pt.date);
      const sumBytes = (Number(pt.up) || 0) + (Number(pt.down) || 0);
      weeklyMap.set(wk, (weeklyMap.get(wk) || 0) + sumBytes);
    }
    const weeklyPts: SpendPoint[] = Array.from(weeklyMap.entries()).map(([wk, bytes]) => ({
      label: wk.length > 5 ? `${wk.slice(5)}周` : wk,
      value: roundScaled(bytes, dailyScale.divisor),
    }));

    return { 按日: dailyPts, 按周: weeklyPts };
  }, [daily, dailyScale.divisor]);

  const heatmap = useMemo(() => buildTrafficHeatmap(daily), [daily]);

  const sortedByNode = useMemo(() => {
    const list = [...byNode].map((r) => ({
      node: r.node,
      up: Number(r.up) || 0,
      down: Number(r.down) || 0,
      total: (Number(r.up) || 0) + (Number(r.down) || 0),
    }));
    if (!sortState) {
      return list.sort((a, b) => b.total - a.total);
    }
    const { key, dir } = sortState;
    const mult = dir === "asc" ? 1 : -1;
    return list.sort((a, b) => {
      if (key === "node") return a.node.localeCompare(b.node) * mult;
      if (key === "up") return (a.up - b.up) * mult;
      if (key === "down") return (a.down - b.down) * mult;
      return (a.total - b.total) * mult;
    });
  }, [byNode, sortState]);

  const nodeTotalMax = useMemo(
    () => sortedByNode.reduce((acc, r) => acc + r.total, 0),
    [sortedByNode]
  );
  const nodeScale = useMemo(() => pickBinaryUnit(nodeTotalMax), [nodeTotalMax]);

  const donutSlices: CreditSlice[] = useMemo(() => {
    const bySum = [...byNode]
      .map((r) => ({
        node: r.node,
        total: (Number(r.up) || 0) + (Number(r.down) || 0),
      }))
      .filter((r) => r.total > 0)
      .sort((a, b) => b.total - a.total);
    const top5 = bySum.slice(0, 5);
    const rest = bySum.slice(5).reduce((acc, r) => acc + r.total, 0);
    const slices: CreditSlice[] = top5.map((r, i) => ({
      id: `node-${i}-${r.node}`,
      label: r.node,
      value: roundScaled(r.total, nodeScale.divisor),
      color: DONUT_COLORS[i % DONUT_COLORS.length],
    }));
    if (rest > 0) {
      slices.push({
        id: "node-others",
        label: "其他节点",
        value: roundScaled(rest, nodeScale.divisor),
        color: DONUT_COLORS[5],
      });
    }
    return slices;
  }, [byNode, nodeScale.divisor]);

  const rankItems: RankListItem[] = useMemo(
    () =>
      [...byNode]
        .map((r) => ({
          node: r.node,
          total: (Number(r.up) || 0) + (Number(r.down) || 0),
        }))
        .sort((a, b) => b.total - a.total)
        .map((r) => ({
          label: r.node,
          value: fmtBytes(r.total),
          ratio: r.total,
          icon: "globe",
        })),
    [byNode]
  );

  const tableColumns: DataTableColumn[] = [
    { key: "node", label: "节点", align: "left" },
    { key: "up", label: "上行", align: "right" },
    { key: "down", label: "下行", align: "right" },
    { key: "total", label: "合计", align: "right" },
  ];

  const tableRows: DataTableRow[] = useMemo(
    () =>
      sortedByNode.map((r) => ({
        node: r.node,
        up: fmtBytes(r.up),
        down: fmtBytes(r.down),
        total: fmtBytes(r.total),
      })),
    [sortedByNode]
  );

  const initial = (data.targetName.trim().slice(0, 1) || "?").toUpperCase();
  const hasDailyTraffic = daily.some((pt) => (Number(pt.up) || 0) + (Number(pt.down) || 0) > 0);
  const hasNodeTraffic = byNode.some((r) => (Number(r.up) || 0) + (Number(r.down) || 0) > 0);

  return (
    <div className="space-y-6">
      <Breadcrumb
        items={[
          { label: "用户中心", href: "/dashboard", icon: "user" },
          { label: "流量明细" },
        ]}
      />

      <section className="space-y-4 border-b border-[var(--line)] pb-5">
        <PageHeader
          title="流量明细"
          description={`统计近 ${days} 天经过计量节点的上行与下行流量分布`}
          actions={[{ label: "返回用户中心", icon: "arrow-left", variant: "secondary" }]}
          onAction={() => window.location.assign("/dashboard")}
        />

        <div className="mc-glass-card flex flex-wrap items-center justify-between gap-4 rounded-2xl border border-[var(--line)] bg-[var(--surface)] px-4 py-3 shadow-[var(--shadow)]">
          <div className="flex min-w-0 items-center gap-3">
            <div
              aria-hidden="true"
              className="flex h-10 w-10 shrink-0 items-center justify-center rounded-xl border border-[var(--line-2)] bg-[var(--accent-wash)] text-base font-bold text-[var(--accent-ink)]"
            >
              {initial}
            </div>
            <div className="min-w-0">
              <p className="text-[11px] font-medium text-[var(--ink-3)]">统计成员</p>
              <h1 className="font-serif-display truncate text-lg font-bold tracking-tight text-[var(--ink)] sm:text-xl">
                {data.targetName}
              </h1>
            </div>
          </div>

          {data.isAdmin ? (
            <form method="get" action="/dashboard/usage" className="flex flex-wrap items-center gap-2">
              <label htmlFor="u" className="text-xs font-medium text-[var(--ink-2)]">
                查看用户
              </label>
              <input
                id="u"
                type="text"
                name="u"
                defaultValue={data.targetName}
                spellCheck={false}
                className="w-32 rounded-lg border border-[var(--line-2)] bg-[var(--paper)] px-2.5 py-1 text-xs text-[var(--ink)] focus:outline-none focus:ring-2 focus:ring-[var(--accent)] sm:w-40"
              />
              <input type="hidden" name="days" value={days} />
              <button
                type="submit"
                className="rounded-lg bg-[var(--ink)] px-3 py-1 text-xs font-semibold text-[var(--paper)] transition-opacity hover:opacity-90"
              >
                切换
              </button>
            </form>
          ) : null}
        </div>
      </section>

      {(statusBanner || data.msg || errDisplay) && (
        <div className="space-y-2.5">
          {statusBanner ? (
            <AlertBanner tone={statusBanner.tone} title={statusBanner.title} />
          ) : null}
          {data.msg ? <AlertBanner tone="success" title={data.msg} /> : null}
          {errDisplay ? <AlertBanner tone="danger" title={errDisplay} /> : null}
        </div>
      )}

      <div className="flex flex-wrap items-center justify-between gap-3">
        <TimeframePicker
          presets={DAY_PRESETS.map((d) => `${d}天`)}
          value={`${days}天`}
          rangeLabel={`近 ${days} 天`}
          disabled={loadingDays}
          onChange={(val) => {
            const parsed = parsePresetDays(val);
            if (parsed) void handleSelectDays(parsed);
          }}
          onStep={(dir) => handleStepDays(dir)}
        />
        {loadingDays ? (
          <span className="inline-flex items-center gap-1.5 text-xs text-[var(--ink-3)]">
            <UiIcon name="loader" size={13} className="animate-spin" />
            <span>正在加载明细…</span>
          </span>
        ) : null}
      </div>

      <MetricStrip metrics={metricItems} className="mc-glass-card" />

      {hasQuota ? (
        <UsageMeter
          label="本期流量配额"
          used={roundScaled(usedBytes, meterScale.divisor)}
          limit={roundScaled(quotaBytes, meterScale.divisor)}
          unit={meterScale.unit}
          showLegend
          className="mc-glass-card"
        />
      ) : (
        <div className="mc-glass-card flex items-center gap-2.5 rounded-2xl border border-[var(--line)] bg-[var(--surface)] px-4 py-3 text-xs text-[var(--ink-2)] shadow-[var(--shadow)]">
          <UiIcon name="activity" size={15} className="text-[var(--ok)]" />
          <span>不限量配额 · 本期累计已用 {fmtBytes(usedBytes)}</span>
        </div>
      )}

      <section aria-label="流量趋势图表" className="space-y-6">
        {!hasDailyTraffic ? (
          <div className="mc-glass rounded-2xl border border-[var(--line)] bg-[var(--surface)] shadow-[var(--shadow)]">
            <EmptyState
              icon="activity"
              title="暂无每日流量记录"
              description={`近 ${days} 天暂无经过计量节点的流量数据。`}
            />
          </div>
        ) : (
          <div className="space-y-6">
            <div className="grid grid-cols-1 gap-6 lg:grid-cols-2">
              <MetricLineChart
                key={`line-${days}-${dailyScale.unit}`}
                headline={`近 ${days} 天每日下行与上行`}
                value={fmtBytes(totalPeriod)}
                ranges={[]}
                labels={lineLabels}
                series={lineSeries}
                unit={` ${dailyScale.unit}`}
                className="mc-glass-card"
              />

              <SpendTrendChart
                key={`spend-${days}-${dailyScale.unit}`}
                headline={`流量消耗趋势（${dailyScale.unit}）`}
                unitSuffix={` ${dailyScale.unit}`}
                granularities={["按日", "按周"]}
                defaultGranularity="按日"
                points={spendPoints}
                className="mc-glass-card"
              />
            </div>

            <HabitStreakGrid
              cells={heatmap.cells}
              label={`近 ${days} 天活跃热度`}
              windowDays={heatmap.windowDays}
              activeDays={heatmap.activeDays}
              streak={heatmap.streak}
              best={heatmap.best}
              className="mc-glass-card"
            />
          </div>
        )}

        {!hasNodeTraffic ? (
          <div className="mc-glass rounded-2xl border border-[var(--line)] bg-[var(--surface)] shadow-[var(--shadow)]">
            <EmptyState
              icon="globe"
              title="暂无节点流量记录"
              description={`近 ${days} 天暂无经过计量节点的流量记录；未经过计量入口的直连流量不在此列。`}
            />
          </div>
        ) : (
          <>
            <div className="grid grid-cols-1 gap-6 lg:grid-cols-2">
              <UsageCreditsDonut
                title={`节点流量占比（Top 5 · 近 ${days} 天）`}
                unit={nodeScale.unit}
                total={roundScaled(nodeTotalMax, nodeScale.divisor)}
                centerValue={fmtBytes(nodeTotalMax)}
                centerLabel="节点总流量"
                slices={donutSlices}
                ranges={[]}
                className="mc-glass-card"
              />

              <RankList
                title={`节点用量排行（近 ${days} 天）`}
                valueHeader="合计"
                items={rankItems}
                showRatio
                maxItems={8}
                emptyText="暂无节点流量记录"
                className="mc-glass-card"
              />
            </div>

            <div className="mc-glass space-y-3 rounded-2xl border border-[var(--line)] bg-[var(--surface)] p-5 shadow-[var(--shadow)]">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <div className="flex items-center gap-2">
                  <UiIcon name="globe" size={16} className="text-[var(--accent)]" />
                  <h2 className="text-base font-semibold text-[var(--ink)]">按节点明细</h2>
                </div>
                <span className="text-xs text-[var(--ink-3)]">近 {days} 天 · 点击表头可排序</span>
              </div>

              <DataTable
                columns={tableColumns}
                rows={tableRows}
                onSort={(key, dir) => setSortState({ key, dir })}
                emptyText={`近 ${days} 天暂无经过计量节点的流量记录`}
              />

              <p className="text-xs text-[var(--ink-3)]">
                用量由计量节点侧上报：自建节点经 node-agent，外部节点经中转入口（启用后）；未经过计量入口的直连流量不在此列。
              </p>
            </div>
          </>
        )}
      </section>

      <table className="sr-only">
        <caption>近 {days} 天每日流量</caption>
        <thead>
          <tr>
            <th scope="col">日期</th>
            <th scope="col">上行</th>
            <th scope="col">下行</th>
          </tr>
        </thead>
        <tbody>
          {daily.map((pt) => (
            <tr key={pt.date}>
              <th scope="row">{pt.date}</th>
              <td>{fmtBytes(Number(pt.up) || 0)}</td>
              <td>{fmtBytes(Number(pt.down) || 0)}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
};

export const UsagePage: React.FC<UsagePageProps> = ({ data }) => (
  <AppShell
    role={(data.actorRole as UserRole) || data.role}
    active="dashboard"
    logoutCsrf={data.logoutCsrf}
  >
    <UsageInner data={data} />
  </AppShell>
);

export default UsagePage;
