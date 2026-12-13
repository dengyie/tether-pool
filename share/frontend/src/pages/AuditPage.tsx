import React, { useMemo, useRef, useState } from "react";
import { AppShell } from "../layout/AppShell";
import { PageHeader, type PageHeaderAction } from "../components/awesome-ui/PageHeader";
import { FilterToolbar, type FilterChip } from "../components/awesome-ui/FilterToolbar";
import { Tabs, type TabItem } from "../components/awesome-ui/Tabs";
import {
  AuditLogTable,
  type AuditEvent,
  type AuditEventStatus,
  type AuditFilterTab,
  type AuditTrendPoint,
} from "../components/awesome-ui/AuditLogTable";
import {
  EventTagGrid,
  type EventTagGroup,
} from "../components/awesome-ui/EventTagGrid";
import { SideDrawer } from "../components/awesome-ui/SideDrawer";
import { CodeBlock } from "../components/awesome-ui/CodeBlock";
import { Pagination } from "../components/awesome-ui/Pagination";
import { EmptyState } from "../components/awesome-ui/EmptyState";
import { UiIcon } from "../components/awesome-ui/UiIcon";
import { fmtTs } from "../lib/format";
import type { AuditEntry, PageBootstrap } from "../types/bootstrap";

export interface AuditPageProps {
  data: Extract<PageBootstrap, { page: "audit" }>;
}

type CategoryKey = "all" | "user" | "token" | "password" | "auth";
type StatusFilterKey = "all" | AuditEventStatus;

const PAGE_SIZE = 25;

const CATEGORY_META: { id: CategoryKey; label: string }[] = [
  { id: "all", label: "全部" },
  { id: "user", label: "用户管理" },
  { id: "token", label: "订阅令牌" },
  { id: "password", label: "密码安全" },
  { id: "auth", label: "认证事件" },
];

const CATEGORY_LABEL: Record<string, string> = {
  user: "用户管理",
  token: "订阅令牌",
  password: "密码安全",
  auth: "认证事件",
};

const STATUS_LABEL: Record<StatusFilterKey, string> = {
  all: "全部状态",
  success: "成功",
  pending: "变更",
  failure: "失败",
};

function pad2(n: number): string {
  return String(n).padStart(2, "0");
}

function formatIsoDayLocal(ts: number): string {
  if (!Number.isFinite(ts) || ts <= 0) return "";
  const d = new Date(ts * 1000);
  if (Number.isNaN(d.getTime())) return "";
  return `${d.getFullYear()}-${pad2(d.getMonth() + 1)}-${pad2(d.getDate())}`;
}

function readInitialSearchParam(name: string): string {
  if (typeof window === "undefined") return "";
  try {
    return (new URLSearchParams(window.location.search).get(name) || "").trim();
  } catch {
    return "";
  }
}

function actionPrefix(action: string): string {
  const raw = String(action || "");
  if (raw.startsWith("cli.")) {
    return raw.slice(4).split(".")[0] || "other";
  }
  return raw.split(".")[0] || "other";
}

function entryCategoryLabel(action: string): string {
  const prefix = actionPrefix(action);
  return CATEGORY_LABEL[prefix] || prefix;
}

function classifyEventStatus(entry: AuditEntry): AuditEventStatus {
  const act = String(entry.action || "").toLowerCase();
  const detail = entry.detail;
  if (
    act.includes("fail") ||
    act.includes("deny") ||
    act.includes("error") ||
    act.includes("reject") ||
    act.includes("invalid") ||
    (detail && (detail.ok === false || Boolean(detail.error)))
  ) {
    return "failure";
  }
  if (
    act.includes("disable") ||
    act.includes("revoke") ||
    act.includes("reset") ||
    act.includes("regen") ||
    act.includes("set-") ||
    act.includes("rotate") ||
    act.includes("change") ||
    act.includes("update")
  ) {
    return "pending";
  }
  return "success";
}

interface TrendBuildResult {
  points: AuditTrendPoint[];
  dayKeyByLabel: Map<string, string>;
  startDay: string;
  endDay: string;
}

function buildSevenDayTrend(entries: AuditEntry[]): TrendBuildResult {
  const nowSec = Math.floor(Date.now() / 1000);
  const countsByDay = new Map<string, number>();
  let latestAt = 0;

  for (const e of entries) {
    const at = Number(e.at) || 0;
    if (at <= 0) continue;
    if (at > latestAt) latestAt = at;
    const key = formatIsoDayLocal(at);
    if (key) countsByDay.set(key, (countsByDay.get(key) || 0) + 1);
  }

  const anchorSec =
    latestAt > 0 && nowSec - latestAt > 6 * 86400 ? latestAt : Math.max(nowSec, latestAt);
  const anchorRaw = new Date(anchorSec * 1000);
  const baseYear = anchorRaw.getFullYear();
  const baseMonth = anchorRaw.getMonth();
  const baseDate = anchorRaw.getDate();

  const points: AuditTrendPoint[] = [];
  const dayKeyByLabel = new Map<string, string>();
  let startDay = "";
  let endDay = "";

  for (let offset = 6; offset >= 0; offset -= 1) {
    const d = new Date(baseYear, baseMonth, baseDate - offset);
    const fullKey = `${d.getFullYear()}-${pad2(d.getMonth() + 1)}-${pad2(d.getDate())}`;
    const label = `${pad2(d.getMonth() + 1)}-${pad2(d.getDate())}`;
    if (!startDay) startDay = fullKey;
    endDay = fullKey;
    dayKeyByLabel.set(label, fullKey);
    points.push({ label, value: countsByDay.get(fullKey) || 0 });
  }
  return { points, dayKeyByLabel, startDay, endDay };
}

export const AuditPage: React.FC<AuditPageProps> = ({ data }) => {
  const [query, setQuery] = useState<string>(data.q || "");
  const [actionFilter, setActionFilter] = useState<string>(() => readInitialSearchParam("action"));
  const [actorFilter, setActorFilter] = useState<string>(() => readInitialSearchParam("actor"));
  const [categoryFilter, setCategoryFilter] = useState<CategoryKey>("all");
  const [statusFilter, setStatusFilter] = useState<StatusFilterKey>("all");
  const [selectedDay, setSelectedDay] = useState<string>("");
  const [activeView, setActiveView] = useState<string>("事件明细");
  const [page, setPage] = useState<number>(1);
  const [selectedEntry, setSelectedEntry] = useState<AuditEntry | null>(null);
  const searchFormRef = useRef<HTMLFormElement | null>(null);

  const exportUrl = useMemo(() => {
    const params = new URLSearchParams();
    const activeQ = query.trim();
    if (activeQ) params.set("q", activeQ);
    if (actionFilter) params.set("action", actionFilter);
    if (actorFilter) params.set("actor", actorFilter);
    const qs = params.toString();
    return qs ? `/admin/audit/export?${qs}` : "/admin/audit/export";
  }, [query, actionFilter, actorFilter]);

  const trendData = useMemo(() => buildSevenDayTrend(data.entries), [data.entries]);

  const activeTrendLabel = useMemo(() => {
    if (selectedDay) return `已选 ${selectedDay}（点击取消）`;
    if (trendData.startDay && trendData.endDay) {
      return `近 7 日 ${trendData.startDay} ~ ${trendData.endDay}`;
    }
    return "近 7 日";
  }, [selectedDay, trendData.startDay, trendData.endDay]);

  const queryFilteredEntries = useMemo(() => {
    const term = query.trim().toLowerCase();
    const actTerm = actionFilter.trim().toLowerCase();
    const actorTerm = actorFilter.trim().toLowerCase();
    return data.entries.filter((e) => {
      if (selectedDay && formatIsoDayLocal(e.at) !== selectedDay) {
        return false;
      }
      if (actTerm && !e.action.toLowerCase().includes(actTerm)) {
        return false;
      }
      if (actorTerm && !e.actor.toLowerCase().includes(actorTerm)) {
        return false;
      }
      if (!term) return true;
      const detailText = e.detail ? JSON.stringify(e.detail).toLowerCase() : "";
      return (
        e.actor.toLowerCase().includes(term) ||
        e.action.toLowerCase().includes(term) ||
        e.target.toLowerCase().includes(term) ||
        e.ip.toLowerCase().includes(term) ||
        detailText.includes(term)
      );
    });
  }, [data.entries, query, actionFilter, actorFilter, selectedDay]);

  const categoryCounts = useMemo(() => {
    const counts: Record<CategoryKey, number> = {
      all: queryFilteredEntries.length,
      user: 0,
      token: 0,
      password: 0,
      auth: 0,
    };
    for (const e of queryFilteredEntries) {
      const prefix = actionPrefix(e.action);
      if (prefix === "user" || prefix === "token" || prefix === "password" || prefix === "auth") {
        counts[prefix] += 1;
      }
    }
    return counts;
  }, [queryFilteredEntries]);

  const categoryTabs: TabItem[] = useMemo(
    () =>
      CATEGORY_META.map((c) => ({
        id: c.id,
        label: c.label,
        badge: categoryCounts[c.id],
      })),
    [categoryCounts]
  );

  const categoryFilteredEntries = useMemo(() => {
    if (categoryFilter === "all") return queryFilteredEntries;
    return queryFilteredEntries.filter((e) => actionPrefix(e.action) === categoryFilter);
  }, [queryFilteredEntries, categoryFilter]);

  const statusCounts = useMemo(() => {
    const counts: Record<AuditEventStatus, number> = { success: 0, pending: 0, failure: 0 };
    for (const e of categoryFilteredEntries) {
      counts[classifyEventStatus(e)] += 1;
    }
    return counts;
  }, [categoryFilteredEntries]);

  const statusFilterTabs: AuditFilterTab[] = useMemo(
    () => [
      { id: "all", label: "全部状态", count: categoryFilteredEntries.length },
      { id: "success", label: "成功", count: statusCounts.success },
      { id: "pending", label: "变更", count: statusCounts.pending },
      { id: "failure", label: "失败", count: statusCounts.failure },
    ],
    [categoryFilteredEntries.length, statusCounts]
  );

  const filteredEntries = useMemo(() => {
    if (statusFilter === "all") return categoryFilteredEntries;
    return categoryFilteredEntries.filter((e) => classifyEventStatus(e) === statusFilter);
  }, [categoryFilteredEntries, statusFilter]);

  const pageCount = Math.max(1, Math.ceil(filteredEntries.length / PAGE_SIZE));
  const safePage = Math.min(page, pageCount);

  const pagedEntries = useMemo(() => {
    const start = (safePage - 1) * PAGE_SIZE;
    return filteredEntries.slice(start, start + PAGE_SIZE);
  }, [filteredEntries, safePage]);

  const rawById = useMemo(() => {
    const map = new Map<string, AuditEntry>();
    pagedEntries.forEach((e, idx) => {
      map.set(`${safePage}-${idx}-${e.at}-${e.action}`, e);
    });
    return map;
  }, [pagedEntries, safePage]);

  const auditEvents = useMemo<AuditEvent[]>(
    () =>
      pagedEntries.map((e, idx) => {
        const isSummary = activeView === "摘要视图";
        const detailSummary =
          e.detail && Object.keys(e.detail).length > 0 ? JSON.stringify(e.detail) : "";
        return {
          id: `${safePage}-${idx}-${e.at}-${e.action}`,
          time: fmtTs(e.at),
          actor: e.actor || "system",
          event: isSummary ? `${entryCategoryLabel(e.action)} · ${e.action}` : e.action,
          status: classifyEventStatus(e),
          target: isSummary
            ? [e.target || "—", detailSummary].filter(Boolean).join(" · ")
            : e.target || "—",
        };
      }),
    [pagedEntries, safePage, activeView]
  );

  const serverHasFilter = Boolean(
    (data.q && data.q.trim()) ||
      (typeof window !== "undefined" && window.location.search.length > 1)
  );
  const hasAnyFilter = Boolean(
    (data.q && data.q.trim()) ||
      query.trim() ||
      actionFilter ||
      actorFilter ||
      categoryFilter !== "all" ||
      statusFilter !== "all" ||
      selectedDay
  );

  const chips = useMemo<FilterChip[]>(() => {
    const list: FilterChip[] = [];
    if (data.q && data.q.trim()) {
      list.push({
        label: "关键词",
        value: data.q.trim(),
        valueTone: "accent",
        removable: true,
      });
    }
    if (actionFilter) {
      list.push({
        label: "动作",
        value: actionFilter,
        valueTone: "accent",
        removable: true,
      });
    }
    if (actorFilter) {
      list.push({
        label: "操作者",
        value: actorFilter,
        valueTone: "accent",
        removable: true,
      });
    }
    if (categoryFilter !== "all") {
      list.push({
        label: "类别",
        value: CATEGORY_LABEL[categoryFilter] || categoryFilter,
        valueTone: "accent",
        removable: true,
      });
    }
    if (statusFilter !== "all") {
      list.push({
        label: "状态",
        value: STATUS_LABEL[statusFilter],
        valueTone:
          statusFilter === "failure"
            ? "rose"
            : statusFilter === "pending"
              ? "amber"
              : "emerald",
        removable: true,
      });
    }
    if (selectedDay) {
      list.push({
        label: "日期",
        value: selectedDay,
        valueTone: "accent",
        removable: true,
      });
    }
    return list;
  }, [data.q, actionFilter, actorFilter, categoryFilter, statusFilter, selectedDay]);

  const resetAllFilters = () => {
    setQuery("");
    setActionFilter("");
    setActorFilter("");
    setCategoryFilter("all");
    setStatusFilter("all");
    setSelectedDay("");
    setPage(1);
    if (serverHasFilter) {
      window.location.assign("/admin/audit");
    }
  };

  const submitServerSearch = () => {
    const trimmed = query.trim();
    if (!trimmed) {
      if (actionFilter || actorFilter) {
        const params = new URLSearchParams();
        if (actionFilter) params.set("action", actionFilter);
        if (actorFilter) params.set("actor", actorFilter);
        window.location.assign(`/admin/audit?${params.toString()}`);
        return;
      }
      if (serverHasFilter) {
        window.location.assign("/admin/audit");
      }
      return;
    }
    if (searchFormRef.current) {
      searchFormRef.current.submit();
    } else {
      window.location.assign(`/admin/audit?q=${encodeURIComponent(trimmed)}`);
    }
  };

  const handleChipRemove = (_index: number, chip: FilterChip) => {
    if (chip.label === "关键词") {
      resetAllFilters();
      return;
    }
    if (chip.label === "动作") setActionFilter("");
    if (chip.label === "操作者") setActorFilter("");
    if (chip.label === "类别") setCategoryFilter("all");
    if (chip.label === "状态") setStatusFilter("all");
    if (chip.label === "日期") setSelectedDay("");
    setPage(1);
  };

  const headerActions: PageHeaderAction[] = [
    { label: "用户管理", variant: "secondary", icon: "users" },
    { label: "导出 CSV", variant: "primary", icon: "download" },
  ];

  const handleHeaderAction = (action: PageHeaderAction) => {
    if (action.label === "用户管理") {
      window.location.assign("/admin");
      return;
    }
    window.location.assign(exportUrl);
  };

  const tagGroups = useMemo<EventTagGroup[]>(() => {
    if (!selectedEntry) return [];
    return [
      {
        id: "actor",
        title: "操作主体",
        tags: [
          { key: "操作主体", value: selectedEntry.actor || "system", link: Boolean(selectedEntry.actor) },
          { key: "动作标识", value: selectedEntry.action },
          { key: "目标对象", value: selectedEntry.target || "—", link: Boolean(selectedEntry.target) },
        ],
      },
      {
        id: "context",
        title: "请求上下文",
        tags: [
          { key: "发生时间", value: fmtTs(selectedEntry.at) },
          { key: "来源 IP", value: selectedEntry.ip || "—", link: Boolean(selectedEntry.ip) },
          { key: "事件分类", value: entryCategoryLabel(selectedEntry.action) },
        ],
      },
    ];
  }, [selectedEntry]);

  return (
    <AppShell role={data.role} active="audit" logoutCsrf={data.logoutCsrf}>
      <div className="space-y-6">
        <PageHeader
          title="审计流水"
          description="管理员与账号安全操作记录（append-only），最近 500 条；不含任何口令或 token 明文。"
          actions={headerActions}
          onAction={handleHeaderAction}
        />

        <form
          ref={searchFormRef}
          method="get"
          action="/admin/audit"
          onSubmit={(e) => {
            e.preventDefault();
            submitServerSearch();
          }}
        >
          <input type="hidden" name="q" value={query.trim()} />
          <div className="mc-glass flex flex-col gap-2 rounded-2xl border border-[var(--line)] bg-[var(--paper-raised)] p-3 shadow-[var(--shadow)] sm:flex-row sm:items-center">
            <div className="min-w-0 flex-1">
              <FilterToolbar
                chips={chips}
                searchValue={query}
                searchPlaceholder="按用户名 / 动作 / 对象 / IP 过滤"
                actionLabel="过滤"
                actionIcon="search"
                onChipRemove={handleChipRemove}
                onSearch={(val) => {
                  setQuery(val);
                  setPage(1);
                }}
                onAction={submitServerSearch}
                className="!border-0 !bg-transparent !p-0 !shadow-none"
              />
            </div>
            {hasAnyFilter && (
              <button
                type="button"
                onClick={resetAllFilters}
                className="inline-flex h-8 shrink-0 items-center justify-center gap-1 self-end rounded-xl border border-[var(--line-2)] bg-[var(--paper)] px-3 text-xs font-medium text-[var(--ink-2)] transition-colors hover:bg-[var(--surface-2)] hover:text-[var(--ink)] sm:self-auto"
              >
                <UiIcon name="x" size={12} />
                <span>重置筛选</span>
              </button>
            )}
          </div>
        </form>

        <div className="flex flex-wrap items-center justify-between gap-3">
          <Tabs
            tabs={categoryTabs}
            activeId={categoryFilter}
            variant="pills"
            ariaLabel="审计事件分类"
            onChange={(id) => {
              setCategoryFilter(id as CategoryKey);
              setPage(1);
            }}
            className="mc-glass max-w-full overflow-x-auto"
          />
          <span className="tabular text-xs text-[var(--ink-3)]">
            命中 {filteredEntries.length} / {data.entries.length} 条记录
          </span>
        </div>

        {filteredEntries.length === 0 ? (
          <div className="mc-glass rounded-2xl border border-[var(--line)] bg-[var(--paper-raised)] shadow-[var(--shadow)]">
            <EmptyState
              icon="history"
              title="暂无记录"
              description={hasAnyFilter ? "没有匹配的审计条目" : "还没有任何管理操作"}
              actionLabel={hasAnyFilter ? "重置筛选" : undefined}
              onAction={resetAllFilters}
            />
          </div>
        ) : (
          <div className="space-y-4">
            <AuditLogTable
              title="安全与管理事件"
              filters={[{ label: "时间窗口", value: activeTrendLabel }]}
              trend={trendData.points}
              filterTabs={statusFilterTabs}
              activeFilterTab={statusFilter}
              views={["事件明细", "摘要视图"]}
              activeView={activeView}
              events={auditEvents}
              totalCount={filteredEntries.length}
              onFilterClick={() => {
                if (selectedDay) {
                  setSelectedDay("");
                  setPage(1);
                }
              }}
              onFilterTabChange={(tabId) => {
                setStatusFilter(tabId as StatusFilterKey);
                setPage(1);
              }}
              onViewChange={(view) => setActiveView(view)}
              onTrendClick={(point) => {
                const fullDay = trendData.dayKeyByLabel.get(point.label) || point.label;
                setSelectedDay((prev) => (prev === fullDay ? "" : fullDay));
                setPage(1);
              }}
              onEventClick={(ev) => {
                const raw = rawById.get(ev.id);
                if (raw) setSelectedEntry(raw);
              }}
              className="mc-glass !border-[var(--line)] !bg-[var(--paper-raised)]"
            />

            {pageCount > 1 && (
              <div className="mc-glass flex flex-wrap items-center justify-between gap-2 rounded-xl border border-[var(--line)] bg-[var(--paper-raised)] px-4 py-3 shadow-[var(--shadow)]">
                <span className="text-xs text-[var(--ink-3)]">
                  第 {safePage} / {pageCount} 页（共 {filteredEntries.length} 条）
                </span>
                <Pagination
                  page={safePage}
                  pageCount={pageCount}
                  onChange={(next) => setPage(next)}
                />
              </div>
            )}
          </div>
        )}
      </div>

      <SideDrawer
        isOpen={Boolean(selectedEntry)}
        onClose={() => setSelectedEntry(null)}
        title="审计条目详情"
        description={
          selectedEntry
            ? `${fmtTs(selectedEntry.at)} · ${selectedEntry.actor || "system"}`
            : undefined
        }
        size="md"
      >
        {selectedEntry && (
          <div className="space-y-4">
            <EventTagGrid
              title="操作主体与请求上下文"
              groups={tagGroups}
              onTagClick={(tag) => {
                if (tag.link && tag.value && tag.value !== "—") {
                  setQuery(tag.value);
                  setPage(1);
                  setSelectedEntry(null);
                }
              }}
              className="!border-[var(--line)] !bg-[var(--paper)] !shadow-none"
            />

            <div>
              <p className="mb-2 text-xs font-semibold text-[var(--ink-2)]">
                完整事件载荷
              </p>
              <CodeBlock
                language="json"
                filename="audit-entry.json"
                code={JSON.stringify(selectedEntry, null, 2)}
                showLineNumbers
                showCopy
              />
            </div>
          </div>
        )}
      </SideDrawer>
    </AppShell>
  );
};

export default AuditPage;
