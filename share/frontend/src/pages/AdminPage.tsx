import React, { Suspense, useCallback, useEffect, useMemo, useRef, useState } from "react";
import { AppShell } from "../layout/AppShell";
import { PageHeader, type PageHeaderAction } from "../components/awesome-ui/PageHeader";
import { AlertBanner } from "../components/awesome-ui/AlertBanner";
import { StatCard } from "../components/awesome-ui/StatCard";
import { MetricStrip } from "../components/awesome-ui/MetricStrip";
import { Tabs, type TabItem } from "../components/awesome-ui/Tabs";
import StatusCountTabs, { type StatusCountTab } from "../components/awesome-ui/StatusCountTabs";
import { FilterToolbar, type FilterChip } from "../components/awesome-ui/FilterToolbar";
import { Tag, type TagTone } from "../components/awesome-ui/Tag";
import { Pagination } from "../components/awesome-ui/Pagination";
import { Accordion } from "../components/awesome-ui/Accordion";
import { SideDrawer } from "../components/awesome-ui/SideDrawer";
import { FormField } from "../components/awesome-ui/FormField";
import { ConfirmDialog } from "../components/awesome-ui/ConfirmDialog";
import { EmptyState } from "../components/awesome-ui/EmptyState";
import { UiIcon } from "../components/awesome-ui/UiIcon";
import { PoolShowcaseBoard } from "../components/showcase/PoolShowcaseBoard";
import { fmtBytes, fmtDate, fmtLatencyMs, fmtTs, resolveShowcaseLatency } from "../lib/format";
import type { AdminUserRow, PageBootstrap } from "../types/bootstrap";
import type { IpPoolSectionId, PoolAdminOverview } from "../types/ippool";

const LazyIpPoolOpsWorkspace = React.lazy(() => import("../components/ippool/IpPoolOpsWorkspace"));

export interface AdminPageProps {
  data: Extract<PageBootstrap, { page: "admin" }>;
}

type AdminWorkspaceTab = "users" | IpPoolSectionId | "showcase";

const IPPOOL_SECTIONS: ReadonlySet<IpPoolSectionId> = new Set([
  "overview",
  "subscriptions",
  "automation",
  "share",
  "diagnostics",
]);

function isIpPoolSection(tab: AdminWorkspaceTab): tab is IpPoolSectionId {
  return IPPOOL_SECTIONS.has(tab as IpPoolSectionId);
}

function normalizeAdminTab(raw?: string | null): AdminWorkspaceTab | null {
  const val = (raw || "").trim().toLowerCase();
  if (!val) return null;
  if (val === "ippool") return "overview";
  if (
    val === "users" ||
    val === "overview" ||
    val === "subscriptions" ||
    val === "automation" ||
    val === "share" ||
    val === "diagnostics" ||
    val === "showcase"
  ) {
    return val;
  }
  return null;
}

function readInitialAdminTab(): AdminWorkspaceTab {
  if (typeof window === "undefined") return "users";
  const hashTab = normalizeAdminTab((window.location.hash || "").replace(/^#/, ""));
  if (hashTab) return hashTab;
  const queryTab = normalizeAdminTab(new URLSearchParams(window.location.search).get("tab"));
  if (queryTab) return queryTab;
  return "users";
}

function syncAdminUrl(next: AdminWorkspaceTab): void {
  if (
    typeof window === "undefined" ||
    !window.history ||
    typeof window.history.replaceState !== "function"
  ) {
    return;
  }
  try {
    const url = new URL(window.location.href);
    if (next === "users") {
      url.searchParams.delete("tab");
    } else {
      url.searchParams.set("tab", next);
    }
    url.hash = "";
    const nextPath = `${url.pathname}${url.search}`;
    const curPath = `${window.location.pathname}${window.location.search}${window.location.hash}`;
    if (nextPath !== curPath) {
      window.history.replaceState(null, "", nextPath);
    }
  } catch {
    // ignore restricted history environments
  }
}

type StatusBucket = "all" | "active" | "warning" | "disabled";

type AdminActionType =
  | "set-plan"
  | "set-quota"
  | "adjust-quota"
  | "set-expire"
  | "set-email"
  | "reset-password"
  | "regen-token"
  | "disable"
  | "enable";

type ServerAdminActionType = Exclude<AdminActionType, "adjust-quota">;

interface PendingAction {
  user: AdminUserRow;
  action: AdminActionType;
  submitAction: ServerAdminActionType;
  submitValue: string;
  displayValue: string;
}

const PAGE_SIZE = 20;
const MAX_QUOTA_GB = 1 << 20;
const MAX_EXPIRE_DAYS = 36500;

const ACTION_OPTIONS: {
  value: AdminActionType;
  label: string;
  placeholder: string;
  noValue?: boolean;
  danger?: boolean;
}[] = [
  { value: "set-plan", label: "切换套餐 (Free/Paid)", placeholder: "选择 free 或 paid" },
  { value: "set-quota", label: "设配额 (GB)", placeholder: "输入 GB 数值（0 为不限）" },
  { value: "adjust-quota", label: "增减配额 (GB)", placeholder: "输入正负 GB，如 +10 或 -5" },
  { value: "set-expire", label: "设到期 (天数)", placeholder: "输入有效天数（0 为不限）" },
  { value: "set-email", label: "设提醒邮箱", placeholder: "输入邮箱地址（留空则清除）" },
  { value: "reset-password", label: "重置密码", placeholder: "输入新密码（至少 8 位）", danger: true },
  { value: "regen-token", label: "重发订阅", placeholder: "无需填写参数", noValue: true, danger: true },
  { value: "disable", label: "停用账号", placeholder: "无需填写参数", noValue: true, danger: true },
  { value: "enable", label: "启用账号", placeholder: "无需填写参数", noValue: true },
];

const ACTION_LABEL: Record<AdminActionType, string> = {
  "set-plan": "切换套餐 (Free/Paid)",
  "set-quota": "设配额 (GB)",
  "adjust-quota": "增减配额 (GB)",
  "set-expire": "设到期 (天数)",
  "set-email": "设提醒邮箱",
  "reset-password": "重置密码",
  "regen-token": "重发订阅",
  disable: "停用账号",
  enable: "启用账号",
};

const DANGER_ACTIONS = new Set<AdminActionType>(["disable", "regen-token", "reset-password"]);

function formatGbAmount(gb: number): string {
  if (!Number.isFinite(gb) || gb <= 0) return "0";
  const rounded = Math.round(gb * 1000) / 1000;
  return Number.isInteger(rounded) ? String(rounded) : rounded.toFixed(3).replace(/\.?0+$/, "");
}

function formatSignedDeltaGb(delta: number): string {
  if (!Number.isFinite(delta) || delta === 0) return "0 GB";
  const absText = formatGbAmount(Math.abs(delta));
  return delta > 0 ? `+${absText} GB` : `-${absText} GB`;
}

type ValidationResult =
  | { ok: true; submitAction: ServerAdminActionType; submitValue: string; displayValue: string }
  | { ok: false; error: string };

function validateManageAction(
  user: AdminUserRow,
  action: AdminActionType,
  rawValue: string,
  csrf: string
): ValidationResult {
  if (!csrf) {
    return { ok: false, error: "缺少安全令牌（CSRF），请刷新页面后重试" };
  }

  const trimmed = rawValue.trim();

  if (action === "set-plan") {
    const plan = trimmed.toLowerCase();
    if (plan !== "free" && plan !== "paid") {
      return { ok: false, error: "请选择有效的套餐（free 或 paid）" };
    }
    if (user.role === "admin" && plan === "free") {
      return { ok: false, error: "管理员账号固定为付费版，不可降级为免费版" };
    }
    return {
      ok: true,
      submitAction: "set-plan",
      submitValue: plan,
      displayValue: plan === "paid" ? "付费版 (Paid)" : "免费版 (Free)",
    };
  }

  if (action === "set-quota") {
    if (!trimmed) {
      return { ok: false, error: "请输入配额数值（GB），0 表示不限量" };
    }
    const gb = Number(trimmed);
    if (!Number.isFinite(gb)) {
      return { ok: false, error: "请输入有效的数字配额" };
    }
    if (gb < 0) {
      return { ok: false, error: "配额不能小于 0 GB（0 表示不限量）" };
    }
    if (gb > MAX_QUOTA_GB) {
      return { ok: false, error: `配额不能超过 ${MAX_QUOTA_GB} GB` };
    }
    const cleanGb = formatGbAmount(gb);
    return {
      ok: true,
      submitAction: "set-quota",
      submitValue: cleanGb,
      displayValue: gb === 0 ? "不限量 (0 GB)" : `${cleanGb} GB`,
    };
  }

  if (action === "adjust-quota") {
    if (!trimmed) {
      return { ok: false, error: "请输入配额增减数值（GB），例如 +10 或 -5" };
    }
    const delta = Number(trimmed);
    if (!Number.isFinite(delta)) {
      return { ok: false, error: "请输入有效的增减数字（例如 +10 或 -5）" };
    }
    if (delta === 0) {
      return { ok: false, error: "配额增减幅度不能为 0 GB" };
    }
    const currentGb = user.quotaBytes > 0 ? user.quotaBytes / 1024 ** 3 : 0;
    const nextGb = Math.round((currentGb + delta) * 1000) / 1000;
    if (nextGb < 0) {
      return {
        ok: false,
        error: `调整后配额不能小于 0 GB（当前为 ${formatGbAmount(currentGb)} GB）`,
      };
    }
    if (nextGb > MAX_QUOTA_GB) {
      return { ok: false, error: `调整后配额不能超过 ${MAX_QUOTA_GB} GB` };
    }
    const cleanNext = formatGbAmount(nextGb);
    const nextLabel = nextGb === 0 ? "不限量" : `${cleanNext} GB`;
    return {
      ok: true,
      submitAction: "set-quota",
      submitValue: cleanNext,
      displayValue: `${formatSignedDeltaGb(delta)}（调整为 ${nextLabel}）`,
    };
  }

  if (action === "set-expire") {
    if (!trimmed) {
      return { ok: false, error: "请输入有效天数，0 表示不限期" };
    }
    const days = Number(trimmed);
    if (!Number.isFinite(days)) {
      return { ok: false, error: "请输入有效的数字天数" };
    }
    if (days < 0) {
      return { ok: false, error: "有效天数不能小于 0 天" };
    }
    if (!Number.isInteger(days)) {
      return { ok: false, error: "有效天数必须为整数" };
    }
    if (days > MAX_EXPIRE_DAYS) {
      return { ok: false, error: `有效天数不能超过 ${MAX_EXPIRE_DAYS} 天` };
    }
    return {
      ok: true,
      submitAction: "set-expire",
      submitValue: String(days),
      displayValue: days === 0 ? "不限期 (0 天)" : `${days} 天`,
    };
  }

  if (action === "set-email") {
    if (trimmed && !/^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(trimmed)) {
      return { ok: false, error: "邮箱格式不正确，请检查后重试" };
    }
    return {
      ok: true,
      submitAction: "set-email",
      submitValue: trimmed,
      displayValue: trimmed || "（清除邮箱）",
    };
  }

  if (action === "reset-password") {
    if (rawValue.length > 0 && rawValue.length < 8) {
      return { ok: false, error: "新密码至少需要 8 位字符" };
    }
    return {
      ok: true,
      submitAction: "reset-password",
      submitValue: rawValue,
      displayValue: "（已输入新密码）",
    };
  }

  return {
    ok: true,
    submitAction: action,
    submitValue: "",
    displayValue: "",
  };
}

function classifyUserStatus(
  u: AdminUserRow,
  nowSec: number
): { bucket: Exclude<StatusBucket, "all">; label: string; tone: TagTone } {
  if (u.status === "disabled") {
    return { bucket: "disabled", label: "停用", tone: "rose" };
  }
  if (u.expireTs > 0 && nowSec >= u.expireTs) {
    return { bucket: "warning", label: "已到期", tone: "amber" };
  }
  if (u.quotaBytes > 0 && u.usedBytes >= u.quotaBytes) {
    return { bucket: "warning", label: "超限", tone: "amber" };
  }
  return { bucket: "active", label: "正常", tone: "emerald" };
}

function getQuotaMetrics(u: AdminUserRow) {
  const pct =
    u.quotaBytes > 0 ? Math.min(100, Math.max(0, (u.usedBytes / u.quotaBytes) * 100)) : 0;
  const meterColor =
    pct >= 100
      ? "bg-[var(--bad)]"
      : pct >= 85
        ? "bg-[var(--warn)]"
        : "bg-[var(--accent)]";
  return { pct, meterColor };
}

export const AdminPage: React.FC<AdminPageProps> = ({ data }) => {
  const [adminTab, setAdminTab] = useState<AdminWorkspaceTab>(() => readInitialAdminTab());
  const adminTabRef = useRef<AdminWorkspaceTab>(adminTab);
  adminTabRef.current = adminTab;
  const [poolOverview, setPoolOverview] = useState<PoolAdminOverview | null>(null);

  const selectAdminTab = useCallback((next: AdminWorkspaceTab) => {
    adminTabRef.current = next;
    setAdminTab(next);
    syncAdminUrl(next);
  }, []);

  const handleIpPoolSectionChange = useCallback<React.Dispatch<React.SetStateAction<IpPoolSectionId>>>(
    (updater) => {
      const currentSection: IpPoolSectionId = isIpPoolSection(adminTabRef.current)
        ? adminTabRef.current
        : "overview";
      const next = typeof updater === "function" ? updater(currentSection) : updater;
      selectAdminTab(next);
    },
    [selectAdminTab]
  );

  useEffect(() => {
    if (typeof window === "undefined" || typeof window.addEventListener !== "function") {
      return;
    }
    const onLocationChange = () => {
      const next = readInitialAdminTab();
      adminTabRef.current = next;
      setAdminTab((prev) => (prev === next ? prev : next));
    };
    window.addEventListener("hashchange", onLocationChange);
    window.addEventListener("popstate", onLocationChange);
    return () => {
      window.removeEventListener("hashchange", onLocationChange);
      window.removeEventListener("popstate", onLocationChange);
    };
  }, []);

  const [query, setQuery] = useState<string>(data.q || "");
  const [statusFilter, setStatusFilter] = useState<StatusBucket>("all");
  const [page, setPage] = useState<number>(1);
  const [createOpen, setCreateOpen] = useState<boolean>(false);

  const [managedUser, setManagedUser] = useState<AdminUserRow | null>(null);
  const [manageAction, setManageAction] = useState<AdminActionType>("set-quota");
  const [manageValue, setManageValue] = useState<string>("");
  const [manageError, setManageError] = useState<string>("");
  const [pendingAction, setPendingAction] = useState<PendingAction | null>(null);
  const [actionSubmitting, setActionSubmitting] = useState<boolean>(false);
  const [createError, setCreateError] = useState<string>("");
  const [createSubmitting, setCreateSubmitting] = useState<boolean>(false);

  const searchFormRef = useRef<HTMLFormElement | null>(null);
  const actionFormRef = useRef<HTMLFormElement | null>(null);
  const [nowSec] = useState<number>(() => Math.floor(Date.now() / 1000));

  const queryFiltered = useMemo(() => {
    const term = query.trim().toLowerCase();
    if (!term) return data.users;
    return data.users.filter(
      (u) =>
        u.username.toLowerCase().includes(term) ||
        u.email.toLowerCase().includes(term) ||
        u.notes.toLowerCase().includes(term) ||
        u.id.toLowerCase().includes(term)
    );
  }, [data.users, query]);

  const statusCounts = useMemo(() => {
    const counts = { all: queryFiltered.length, active: 0, warning: 0, disabled: 0 };
    for (const u of queryFiltered) {
      const { bucket } = classifyUserStatus(u, nowSec);
      counts[bucket] += 1;
    }
    return counts;
  }, [queryFiltered, nowSec]);

  const filteredUsers = useMemo(() => {
    if (statusFilter === "all") return queryFiltered;
    return queryFiltered.filter((u) => classifyUserStatus(u, nowSec).bucket === statusFilter);
  }, [queryFiltered, statusFilter, nowSec]);

  const pageCount = Math.max(1, Math.ceil(filteredUsers.length / PAGE_SIZE));
  const safePage = Math.min(page, pageCount);
  const pagedUsers = useMemo(() => {
    const start = (safePage - 1) * PAGE_SIZE;
    return filteredUsers.slice(start, start + PAGE_SIZE);
  }, [filteredUsers, safePage]);

  const statusTabs: StatusCountTab[] = useMemo(
    () => [
      { id: "all", label: "全部", count: statusCounts.all },
      { id: "active", label: "正常", count: statusCounts.active },
      { id: "warning", label: "到期/超限", count: statusCounts.warning },
      { id: "disabled", label: "停用", count: statusCounts.disabled },
    ],
    [statusCounts]
  );

  const serverHasQuery = Boolean(data.q && data.q.trim());
  const hasActiveFilter = Boolean(serverHasQuery || query.trim() || statusFilter !== "all");

  const toolbarChips = useMemo<FilterChip[]>(() => {
    const chips: FilterChip[] = [];
    if (serverHasQuery) {
      chips.push({
        label: "关键词",
        value: data.q.trim(),
        valueTone: "accent",
        removable: true,
      });
    }
    if (statusFilter !== "all") {
      const labelMap: Record<Exclude<StatusBucket, "all">, string> = {
        active: "正常",
        warning: "到期/超限",
        disabled: "停用",
      };
      chips.push({
        label: "状态",
        value: labelMap[statusFilter],
        valueTone: statusFilter === "disabled" ? "rose" : statusFilter === "warning" ? "amber" : "emerald",
        removable: true,
      });
    }
    return chips;
  }, [data.q, serverHasQuery, statusFilter]);

  const resetAllFilters = () => {
    setQuery("");
    setStatusFilter("all");
    setPage(1);
    if (serverHasQuery || (typeof window !== "undefined" && window.location.search.includes("q="))) {
      window.location.assign("/admin");
    }
  };

  const submitServerSearch = () => {
    const trimmed = query.trim();
    if (!trimmed) {
      if (serverHasQuery || (typeof window !== "undefined" && window.location.search.includes("q="))) {
        window.location.assign("/admin");
      }
      return;
    }
    if (searchFormRef.current) {
      searchFormRef.current.submit();
    } else {
      window.location.assign(`/admin?q=${encodeURIComponent(trimmed)}`);
    }
  };

  const headerActions: PageHeaderAction[] = [
    { id: "audit-log", label: "审计流水", variant: "secondary", icon: "history" },
    { id: "create-user", label: "新建用户", variant: "primary", icon: "plus" },
  ];

  const handleHeaderAction = (action: PageHeaderAction) => {
    if (action.id === "audit-log" || action.label === "审计流水") {
      window.location.assign("/admin/audit");
      return;
    }
    setCreateError("");
    setCreateSubmitting(false);
    setCreateOpen(true);
  };

  const openManageDrawer = (user: AdminUserRow) => {
    setManagedUser(user);
    setManageAction("set-quota");
    setManageValue("");
    setManageError("");
    setActionSubmitting(false);
  };

  const handlePrepareAction = () => {
    if (!managedUser) return;
    const check = validateManageAction(managedUser, manageAction, manageValue, data.csrf);
    if (!check.ok) {
      setManageError(check.error);
      return;
    }
    setManageError("");
    setActionSubmitting(false);
    setPendingAction({
      user: managedUser,
      action: manageAction,
      submitAction: check.submitAction,
      submitValue: check.submitValue,
      displayValue: check.displayValue,
    });
  };

  const handleConfirmAction = () => {
    if (!pendingAction || actionSubmitting) return;
    setActionSubmitting(true);
    actionFormRef.current?.submit();
  };

  const confirmTone =
    pendingAction && DANGER_ACTIONS.has(pendingAction.action) ? "danger" : "default";

  const confirmDescription = useMemo(() => {
    if (!pendingAction) return "";
    const actLabel = ACTION_LABEL[pendingAction.action];
    const isNoValue =
      pendingAction.action === "regen-token" ||
      pendingAction.action === "disable" ||
      pendingAction.action === "enable";
    if (isNoValue) {
      return `确定对用户「${pendingAction.user.username}」执行「${actLabel}」操作吗？`;
    }
    return `确定对用户「${pendingAction.user.username}」执行「${actLabel}」，参数：${pendingAction.displayValue || "（空）"}？`;
  }, [pendingAction]);

  const adjustDeltaPreview = useMemo(() => {
    if (!managedUser || manageAction !== "adjust-quota") return null;
    const trimmed = manageValue.trim();
    if (!trimmed) return null;
    const delta = Number(trimmed);
    if (!Number.isFinite(delta) || delta === 0) return null;
    const currentGb = managedUser.quotaBytes > 0 ? managedUser.quotaBytes / 1024 ** 3 : 0;
    const nextGb = Math.round((currentGb + delta) * 1000) / 1000;
    if (nextGb < 0 || nextGb > MAX_QUOTA_GB) return null;
    return `${formatSignedDeltaGb(delta)}（当前 ${formatGbAmount(currentGb)} GB → ${
      nextGb === 0 ? "不限量" : `${formatGbAmount(nextGb)} GB`
    }）`;
  }, [managedUser, manageAction, manageValue]);

  const activeOptMeta = ACTION_OPTIONS.find((o) => o.value === manageAction);
  const noValueRequired = Boolean(activeOptMeta?.noValue);
  const managedStatus = managedUser ? classifyUserStatus(managedUser, nowSec) : null;
  const managedQuota = managedUser ? getQuotaMetrics(managedUser) : null;

  const subWarningCount = poolOverview?.subscriptions?.summary.warning_sources || 0;
  const runningJobFlag = Boolean(poolOverview?.jobs?.running);
  const shellActive = adminTab === "users" ? "admin" : `admin-${adminTab}`;

  const navCounts = useMemo<Partial<Record<string, number>> | undefined>(() => {
    if (subWarningCount <= 0 && !runningJobFlag) return undefined;
    return {
      ...(subWarningCount > 0 ? { "admin-subscriptions": subWarningCount } : {}),
      ...(runningJobFlag ? { "admin-automation": 1 } : {}),
    };
  }, [subWarningCount, runningJobFlag]);

  const handleShellNavSelect = useCallback(
    (id: string): boolean => {
      if (id === "admin") {
        selectAdminTab("users");
        return true;
      }
      if (id === "admin-showcase") {
        selectAdminTab("showcase");
        return true;
      }
      if (id.startsWith("admin-")) {
        const sec = id.slice(6) as IpPoolSectionId;
        if (IPPOOL_SECTIONS.has(sec)) {
          selectAdminTab(sec);
          return true;
        }
      }
      return false;
    },
    [selectAdminTab]
  );

  const adminTabs = useMemo<TabItem[]>(
    () => [
      { id: "users", label: "用户与配额", icon: "users", badge: data.totalCount },
      { id: "overview", label: "池态势可视化", icon: "activity" },
      {
        id: "subscriptions",
        label: "订阅源自动维护",
        icon: "layers",
        badge: subWarningCount > 0 ? subWarningCount : undefined,
      },
      {
        id: "automation",
        label: "自动巡检与刷新",
        icon: "zap",
        badge: runningJobFlag ? "运行中" : undefined,
      },
      { id: "share", label: "共享出口治理", icon: "sliders" },
      { id: "diagnostics", label: "健康事件与对账", icon: "shield" },
      { id: "showcase", label: "全站数据看板", icon: "sparkles" },
    ],
    [data.totalCount, subWarningCount, runningJobFlag]
  );

  const poolShowcase = data.poolShowcase;
  const poolLatency = useMemo(() => resolveShowcaseLatency(poolShowcase), [poolShowcase]);

  return (
    <AppShell
      role={data.role}
      active={shellActive}
      logoutCsrf={data.logoutCsrf}
      navCounts={navCounts}
      onNavSelect={handleShellNavSelect}
    >
      <div className="space-y-6">
        <PageHeader
          title="统一管理中心"
          description="受邀成员账号配额控制、IP-Pool 出口池运维调度与全站脱敏数据看板。"
          actions={headerActions}
          onAction={handleHeaderAction}
        />

        <div className="overflow-x-auto pb-0.5">
          <Tabs
            variant="pills"
            ariaLabel="管理工作区切换"
            tabs={adminTabs}
            activeId={adminTab}
            onChange={(id) => selectAdminTab(id as AdminWorkspaceTab)}
          />
        </div>

        {adminTab === "users" ? (
          <div id="panel-users" role="tabpanel" aria-labelledby="tab-users" className="space-y-6">
        {(data.expiring.length > 0 || data.nearQuota.length > 0 || data.msg || data.err) && (
          <div className="space-y-3">
            {data.expiring.length > 0 && (
              <AlertBanner
                tone="warning"
                title="7 天内到期"
                description={`${data.expiring.map((u) => u.username).join("、")}（续期请点击对应行「管理」设置到期天数）`}
              />
            )}
            {data.nearQuota.length > 0 && (
              <AlertBanner
                tone="warning"
                title="流量已达 85%"
                description={`${data.nearQuota.map((u) => u.username).join("、")}（超额将自动停发订阅）`}
              />
            )}
            {data.msg && <AlertBanner tone="success" title="操作成功" description={data.msg} />}
            {data.err && <AlertBanner tone="danger" title="操作失败" description={data.err} />}
          </div>
        )}

        <div className="grid grid-cols-1 gap-3 sm:grid-cols-2 lg:grid-cols-4">
          <StatCard
            label="用户总数"
            value={data.totalCount}
            icon="users"
            className="mc-glass-card !border-[var(--line)] !bg-[var(--paper-raised)]"
          />
          <StatCard
            label="启用中"
            value={data.activeCount}
            icon="check-circle"
            className="mc-glass-card !border-[var(--line)] !bg-[var(--paper-raised)]"
          />
          <StatCard
            label="7 天内到期"
            value={data.expiring.length}
            icon="clock"
            className="mc-glass-card !border-[var(--line)] !bg-[var(--paper-raised)]"
          />
          <StatCard
            label="流量 ≥85%"
            value={data.nearQuota.length}
            icon="activity"
            className="mc-glass-card !border-[var(--line)] !bg-[var(--paper-raised)]"
          />
        </div>

        {poolShowcase ? (
          <div data-admin-pool-telemetry>
            <MetricStrip
              metrics={
                poolShowcase.pool_reachable
                  ? [
                      {
                        label: "IP-Pool 健康出口",
                        value: `${poolShowcase.pool_health.healthy_nodes} / ${poolShowcase.pool_health.total_nodes}`,
                        deltaLabel: `健康率 ${Math.round(poolShowcase.pool_health.health_rate_pct)}%`,
                        icon: "activity",
                      },
                      {
                        label: "Clash 精选共享",
                        value:
                          poolShowcase.share_export.limit > 0
                            ? `${poolShowcase.share_export.count} / ${poolShowcase.share_export.limit}`
                            : `${poolShowcase.share_export.count} 条`,
                        deltaLabel:
                          poolShowcase.share_export.limit > 0
                            ? `合格 ${poolShowcase.share_export.qualified}`
                            : `合格 ${poolShowcase.share_export.qualified} · 全量达标`,
                        icon: "layers",
                      },
                      {
                        label: "覆盖地区",
                        value: `${poolShowcase.region_count} 地区`,
                        icon: "globe",
                      },
                      poolLatency.hasCurated
                        ? {
                            label: "精选 P50 中位延迟",
                            value: fmtLatencyMs(poolLatency.p50),
                            deltaLabel: `P90 ${fmtLatencyMs(poolLatency.p90)} · 均值 ${fmtLatencyMs(poolLatency.avg)}`,
                            icon: "zap",
                          }
                        : {
                            label: "全池平均延迟",
                            value: fmtLatencyMs(poolLatency.avg),
                            icon: "zap",
                          },
                    ]
                  : [
                      {
                        label: "IP-Pool 控制面",
                        value: "暂不可达",
                        deltaLabel: "点击进入运维台排查",
                        icon: "alert-triangle",
                      },
                      {
                        label: "本地同步缓存",
                        value:
                          poolShowcase.local_sync.limit > 0
                            ? `${poolShowcase.local_sync.count} / ${poolShowcase.local_sync.limit}`
                            : `${poolShowcase.local_sync.count} 条`,
                        icon: "refresh",
                      },
                    ]
              }
              onMetricClick={() => selectAdminTab("overview")}
            />
          </div>
        ) : null}

        <div>
          <StatusCountTabs
            tabs={statusTabs}
            value={statusFilter}
            onChange={(id) => {
              setStatusFilter(id as StatusBucket);
              setPage(1);
            }}
          />

          <section className="mc-glass overflow-hidden rounded-b-2xl rounded-tr-2xl border border-[var(--line)] bg-[var(--paper-raised)] shadow-[var(--shadow)]">
            <div className="border-b border-[var(--line)] p-3 sm:p-4">
              <form
                ref={searchFormRef}
                method="get"
                action="/admin"
                onSubmit={(e) => {
                  e.preventDefault();
                  submitServerSearch();
                }}
              >
                <input type="hidden" name="q" value={query.trim()} />
                <div className="flex flex-col gap-2 sm:flex-row sm:items-center">
                  <div className="min-w-0 flex-1">
                    <FilterToolbar
                      chips={toolbarChips}
                      searchValue={query}
                      searchPlaceholder="搜索用户名 / 邮箱 / 备注"
                      actionLabel="搜索"
                      actionIcon="search"
                      onChipRemove={(_idx, chip) => {
                        if (chip.label === "关键词") {
                          resetAllFilters();
                          return;
                        }
                        setStatusFilter("all");
                        setPage(1);
                      }}
                      onSearch={(val) => {
                        setQuery(val);
                        setPage(1);
                      }}
                      onAction={submitServerSearch}
                      className="!border-0 !bg-transparent !p-0 !shadow-none"
                    />
                  </div>
                  {hasActiveFilter && (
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
            </div>

            {pagedUsers.length === 0 ? (
              <EmptyState
                icon="users"
                title={hasActiveFilter ? "没有匹配的用户" : "还没有用户"}
                description={
                  hasActiveFilter
                    ? "换个关键词或重置筛选试试"
                    : "点击右上角「新建用户」创建第一个受邀账号"
                }
                actionLabel={hasActiveFilter ? "重置筛选" : "新建用户"}
                onAction={() => {
                  if (!hasActiveFilter) {
                    setCreateError("");
                    setCreateSubmitting(false);
                    setCreateOpen(true);
                  } else {
                    resetAllFilters();
                  }
                }}
              />
            ) : (
              <div className="table-wrap">
                <table className="w-full min-w-[780px] border-collapse text-left text-[13px]">
                  <thead>
                    <tr className="border-b border-[var(--line)] bg-[var(--paper)]/70 text-[11.5px] font-semibold tracking-wide text-[var(--ink-3)]">
                      <th className="px-4 py-3">用户</th>
                      <th className="px-3 py-3">状态</th>
                      <th className="px-3 py-3">本期用量</th>
                      <th className="px-3 py-3">到期</th>
                      <th className="px-3 py-3">最后拉取</th>
                      <th className="px-4 py-3 text-right">操作</th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-[var(--line)]">
                    {pagedUsers.map((u) => {
                      const statusMeta = classifyUserStatus(u, nowSec);
                      const { pct, meterColor } = getQuotaMetrics(u);

                      return (
                        <tr
                          key={u.id}
                          className="transition-colors hover:bg-[var(--surface-2)]/45"
                        >
                          <td className="px-4 py-3.5 align-middle">
                            <div className="flex items-center gap-3">
                              <div
                                aria-hidden="true"
                                className="grid h-8 w-8 shrink-0 place-items-center rounded-lg bg-[var(--accent-wash)] font-serif-display text-sm font-semibold uppercase text-[var(--accent-ink)]"
                              >
                                {u.username.slice(0, 1) || "?"}
                              </div>
                              <div className="min-w-0">
                                <div className="flex flex-wrap items-center gap-1.5">
                                  <strong className="text-[13.5px] font-semibold text-[var(--ink)]">
                                    {u.username}
                                  </strong>
                                  {u.role === "admin" && (
                                    <Tag tone="accent" size="sm" label="admin" />
                                  )}
                                  <Tag
                                    tone={u.role === "admin" || u.plan === "paid" ? "emerald" : "neutral"}
                                    size="sm"
                                    label={u.role === "admin" || u.plan === "paid" ? "付费版" : "免费版"}
                                  />
                                </div>
                                {(u.email || u.notes) && (
                                  <div className="mt-0.5 flex flex-wrap items-center gap-x-2 text-[11.5px] text-[var(--ink-3)]">
                                    {u.email && <span className="break-all text-[var(--ink-2)]">{u.email}</span>}
                                    {u.notes && <span className="break-all">{u.notes}</span>}
                                  </div>
                                )}
                              </div>
                            </div>
                          </td>

                          <td className="px-3 py-3.5 align-middle">
                            <Tag tone={statusMeta.tone} label={statusMeta.label} />
                          </td>

                          <td className="min-w-[170px] px-3 py-3.5 align-middle tabular">
                            <div className="text-xs font-medium text-[var(--ink)]">
                              {u.quotaBytes > 0
                                ? `${fmtBytes(u.usedBytes)} / ${fmtBytes(u.quotaBytes)}`
                                : `${fmtBytes(u.usedBytes)} / 不限量`}
                            </div>
                            {u.quotaBytes > 0 && (
                              <div className="mt-1.5 flex items-center gap-2">
                                <div
                                  className="h-1.5 flex-1 overflow-hidden rounded-full bg-[var(--sunken)]"
                                  role="presentation"
                                >
                                  <div
                                    className={`h-full rounded-full transition-all ${meterColor}`}
                                    style={{ width: `${pct.toFixed(1)}%` }}
                                  />
                                </div>
                                <span className="text-[11px] text-[var(--ink-3)]">
                                  {pct.toFixed(0)}%
                                </span>
                              </div>
                            )}
                          </td>

                          <td className="px-3 py-3.5 align-middle tabular">
                            <div className="text-xs font-medium text-[var(--ink)]">
                              {u.expireTs > 0 ? fmtDate(u.expireTs) : "不限"}
                            </div>
                            <div className="mt-0.5 text-[11px] text-[var(--ink-3)]">
                              每月 {u.resetDay} 日重置
                            </div>
                          </td>

                          <td className="px-3 py-3.5 align-middle tabular text-xs text-[var(--ink-2)]">
                            {fmtTs(u.lastUsed)}
                          </td>

                          <td className="px-4 py-3.5 align-middle">
                            <div className="flex items-center justify-end gap-2">
                              <a
                                href={`/dashboard/usage?u=${encodeURIComponent(u.username)}`}
                                className="inline-flex h-8 items-center gap-1 rounded-lg border border-[var(--line)] bg-[var(--paper)] px-2.5 text-xs font-medium text-[var(--ink-2)] transition-colors hover:border-[var(--line-2)] hover:text-[var(--ink)] hover:no-underline"
                              >
                                <UiIcon name="activity" size={12} />
                                <span>明细</span>
                              </a>
                              <button
                                type="button"
                                aria-label={`管理 ${u.username}`}
                                onClick={() => openManageDrawer(u)}
                                className="inline-flex h-8 items-center gap-1 rounded-lg border border-[var(--line-2)] bg-[var(--surface)] px-3 text-xs font-semibold text-[var(--ink)] transition-colors hover:bg-[var(--surface-2)] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--accent)]"
                              >
                                <UiIcon name="settings" size={12} />
                                <span>管理</span>
                              </button>
                            </div>
                          </td>
                        </tr>
                      );
                    })}
                  </tbody>
                </table>
              </div>
            )}

            {pageCount > 1 && (
              <div className="flex flex-wrap items-center justify-between gap-2 border-t border-[var(--line)] px-4 py-3">
                <span className="text-xs text-[var(--ink-3)]">
                  共 {filteredUsers.length} 个账号 · 第 {safePage} / {pageCount} 页
                </span>
                <Pagination
                  page={safePage}
                  pageCount={pageCount}
                  onChange={(next) => setPage(next)}
                />
              </div>
            )}
          </section>
        </div>

        <Accordion
          items={[
            {
              id: "quota-revoke",
              title: "配额与吊销说明",
              description: "计量口径、订阅 401 阻断与凭据轮换机制",
              icon: "info",
              content:
                "用量仅统计自建节点及计量中转入口上报字节；配额超限、到期或停用都会让订阅返回 401（客户端自动更新失败）。真踢出已导入节点仍需节点侧轮换凭据。免费版（Free）的 PROXY / AUTO 仅包含不限量节点与普通洁净 IP-Pool，限量节点仅保留于 Google / AI 专项组且 YouTube 媒体分流至 PROXY；付费版（Paid）可使用全部非站长私有节点。新建账号后如需接入中转池，请在服务端同步 MANGO-RELAY 凭据。所有管理操作与安全事件均记录在「审计流水」页（支持 CSV 导出）。",
            },
          ]}
          className="mc-glass !border-[var(--line)] !bg-[var(--paper-raised)]"
        />
          </div>
        ) : null}

        {isIpPoolSection(adminTab) ? (
          <div id={`panel-${adminTab}`} role="tabpanel" aria-labelledby={`tab-${adminTab}`}>
            <Suspense
              fallback={
                <div
                  data-ippool-suspense
                  className="flex items-center gap-3 rounded-2xl border border-[var(--line)] bg-[var(--surface)] mc-glass p-6 text-sm text-[var(--ink-2)] shadow-[var(--shadow)]"
                >
                  <UiIcon name="loader" size={18} className="animate-spin text-[var(--accent)]" />
                  <span>正在按需加载 IP-Pool 运维工作区…</span>
                </div>
              }
            >
              <LazyIpPoolOpsWorkspace
                csrf={data.csrf}
                embedded
                hideSectionTabs
                section={adminTab}
                onSectionChange={handleIpPoolSectionChange}
                overview={poolOverview}
                onOverviewChange={setPoolOverview}
              />
            </Suspense>
          </div>
        ) : null}

        {adminTab === "showcase" ? (
          <div id="panel-showcase" role="tabpanel" aria-labelledby="tab-showcase">
            <PoolShowcaseBoard
              initialShowcase={poolShowcase ?? null}
              role={data.role}
              embeddedInAdmin
            />
          </div>
        ) : null}
      </div>

      {/* Hidden programmatic POST form for confirmed actions */}
      <form
        ref={actionFormRef}
        method="post"
        action={
          pendingAction ? `/admin/users/${encodeURIComponent(pendingAction.user.id)}/action` : ""
        }
        className="hidden"
      >
        <input type="hidden" name="csrf" value={data.csrf} />
        <input type="hidden" name="action" value={pendingAction?.submitAction ?? ""} />
        <input type="hidden" name="value" value={pendingAction?.submitValue ?? ""} />
      </form>

      {/* Manage User SideDrawer */}
      <SideDrawer
        isOpen={Boolean(managedUser)}
        onClose={() => {
          setManagedUser(null);
          setManageError("");
          setActionSubmitting(false);
        }}
        title={managedUser ? `管理账号 · ${managedUser.username}` : ""}
        description={
          managedUser
            ? [managedUser.id, managedUser.email, managedUser.notes].filter(Boolean).join(" · ")
            : undefined
        }
        size="md"
      >
        {managedUser && managedStatus && managedQuota && (
          <div className="space-y-5">
            {/* 1) Account snapshot */}
            <section className="mc-glass-card space-y-3 rounded-xl border border-[var(--line)] bg-[var(--paper)] p-3.5">
              <div className="flex items-center justify-between gap-2">
                <span className="text-[11px] font-semibold uppercase tracking-wide text-[var(--ink-3)]">
                  账号快照
                </span>
                <div className="flex items-center gap-1.5">
                  {managedUser.role === "admin" && (
                    <Tag tone="accent" size="sm" label="admin" />
                  )}
                  <Tag
                    tone={managedUser.role === "admin" || managedUser.plan === "paid" ? "emerald" : "neutral"}
                    size="sm"
                    label={managedUser.role === "admin" || managedUser.plan === "paid" ? "付费版" : "免费版"}
                  />
                  <Tag tone={managedStatus.tone} size="sm" label={managedStatus.label} />
                </div>
              </div>

              <div className="grid grid-cols-2 gap-3 text-xs">
                <div className="col-span-2">
                  <span className="block text-[11px] text-[var(--ink-3)]">本期用量</span>
                  <div className="mt-0.5 flex items-center justify-between gap-2 tabular">
                    <span className="font-semibold text-[var(--ink)]">
                      {managedUser.quotaBytes > 0
                        ? `${fmtBytes(managedUser.usedBytes)} / ${fmtBytes(managedUser.quotaBytes)}`
                        : `${fmtBytes(managedUser.usedBytes)} / 不限量`}
                    </span>
                    {managedUser.quotaBytes > 0 && (
                      <span className="text-[11px] text-[var(--ink-3)]">
                        {managedQuota.pct.toFixed(0)}%
                      </span>
                    )}
                  </div>
                  {managedUser.quotaBytes > 0 && (
                    <div className="mt-1.5 h-1.5 overflow-hidden rounded-full bg-[var(--sunken)]">
                      <div
                        className={`h-full rounded-full ${managedQuota.meterColor}`}
                        style={{ width: `${managedQuota.pct.toFixed(1)}%` }}
                      />
                    </div>
                  )}
                </div>

                <div>
                  <span className="block text-[11px] text-[var(--ink-3)]">到期时间</span>
                  <span className="tabular font-medium text-[var(--ink)]">
                    {managedUser.expireTs > 0 ? fmtDate(managedUser.expireTs) : "不限"}
                  </span>
                  <span className="block text-[10.5px] text-[var(--ink-3)]">
                    每月 {managedUser.resetDay} 日重置
                  </span>
                </div>

                <div>
                  <span className="block text-[11px] text-[var(--ink-3)]">最后拉取</span>
                  <span className="tabular font-medium text-[var(--ink)]">
                    {fmtTs(managedUser.lastUsed)}
                  </span>
                </div>
              </div>
            </section>

            {/* 2) Action form */}
            <section className="mc-glass space-y-3.5 rounded-xl border border-[var(--line)] bg-[var(--paper)] p-3.5">
              <div className="text-[11px] font-semibold uppercase tracking-wide text-[var(--ink-3)]">
                管理操作
              </div>

              <FormField label="操作类型" htmlFor="manage-action-select">
                <select
                  id="manage-action-select"
                  aria-label={`为 ${managedUser.username} 选择操作`}
                  value={manageAction}
                  onChange={(e) => {
                    const nextAction = e.target.value as AdminActionType;
                    setManageAction(nextAction);
                    if (nextAction === "set-plan") {
                      setManageValue(
                        managedUser.role === "admin"
                          ? "paid"
                          : managedUser.plan === "paid"
                            ? "free"
                            : "paid"
                      );
                    } else {
                      setManageValue("");
                    }
                    setManageError("");
                  }}
                  className="h-9 w-full rounded-lg border border-[var(--line-2)] bg-[var(--surface)] px-2.5 text-xs font-medium text-[var(--ink)] focus:border-[var(--accent)] focus:outline-none"
                >
                  {ACTION_OPTIONS.map((opt) => (
                    <option key={opt.value} value={opt.value}>
                      {opt.label}
                    </option>
                  ))}
                </select>
              </FormField>

              <FormField
                label="操作参数"
                htmlFor="manage-action-value"
                error={manageError || undefined}
                hint={
                  manageAction === "regen-token"
                    ? "执行后将立即使旧链接失效，并跳转展示新订阅链接"
                    : manageAction === "set-plan"
                      ? "切换后无需重启服务，用户下次拉取订阅即刻生效（管理员恒享付费版+私有节点）"
                      : noValueRequired
                        ? "当前操作无需填写参数，点击下方按钮后将弹出二次确认"
                        : adjustDeltaPreview || activeOptMeta?.placeholder
                }
              >
                {manageAction === "set-plan" ? (
                  <select
                    id="manage-action-value"
                    name="value"
                    value={manageValue || "free"}
                    onChange={(e) => {
                      setManageValue(e.target.value);
                      if (manageError) setManageError("");
                    }}
                    aria-label={`${managedUser.username} 操作参数`}
                    aria-invalid={manageError ? "true" : undefined}
                    className="h-9 w-full rounded-lg border border-[var(--line-2)] bg-[var(--surface)] px-2.5 text-xs font-medium text-[var(--ink)] focus:border-[var(--accent)] focus:outline-none"
                  >
                    <option value="free">免费版 (Free)</option>
                    <option value="paid">付费版 (Paid)</option>
                  </select>
                ) : (
                  <input
                    id="manage-action-value"
                    name="value"
                    type={manageAction === "reset-password" ? "password" : "text"}
                    inputMode={
                      manageAction === "set-quota" ||
                      manageAction === "adjust-quota" ||
                      manageAction === "set-expire"
                        ? "decimal"
                        : manageAction === "set-email"
                          ? "email"
                          : undefined
                    }
                    value={manageValue}
                    disabled={noValueRequired}
                    onChange={(e) => {
                      setManageValue(e.target.value);
                      if (manageError) setManageError("");
                    }}
                    placeholder={activeOptMeta?.placeholder || "参数"}
                    aria-label={`${managedUser.username} 操作参数`}
                    aria-invalid={manageError ? "true" : undefined}
                    className="h-9 w-full rounded-lg border border-[var(--line-2)] bg-[var(--surface)] px-3 text-xs text-[var(--ink)] placeholder:text-[var(--ink-3)] focus:border-[var(--accent)] focus:outline-none disabled:cursor-not-allowed disabled:opacity-50"
                  />
                )}
              </FormField>

              <div className="pt-1">
                <button
                  type="button"
                  disabled={actionSubmitting}
                  onClick={handlePrepareAction}
                  className={`inline-flex h-9 w-full items-center justify-center gap-1.5 rounded-xl px-4 text-xs font-semibold transition-colors focus-visible:outline-none focus-visible:ring-2 disabled:cursor-not-allowed disabled:opacity-50 ${
                    DANGER_ACTIONS.has(manageAction)
                      ? "bg-[var(--bad)] text-[var(--bad-fg)] hover:opacity-90 focus-visible:ring-[var(--bad)]"
                      : "bg-[var(--accent)] text-[var(--accent-fg)] hover:bg-[var(--accent-hover)] focus-visible:ring-[var(--accent)]"
                  }`}
                >
                  <UiIcon
                    name={DANGER_ACTIONS.has(manageAction) ? "alert-triangle" : "check"}
                    size={13}
                  />
                  <span>执行操作</span>
                </button>
              </div>
            </section>

            {/* 3) Quick links */}
            <section className="space-y-2">
              <div className="text-[11px] font-semibold uppercase tracking-wide text-[var(--ink-3)]">
                快捷跳转
              </div>
              <div className="grid grid-cols-1 gap-2 sm:grid-cols-2">
                <a
                  href={`/dashboard/usage?u=${encodeURIComponent(managedUser.username)}`}
                  className="flex items-center justify-between rounded-xl border border-[var(--line)] bg-[var(--paper)] px-3 py-2.5 text-xs font-medium text-[var(--ink)] transition-colors hover:border-[var(--line-2)] hover:bg-[var(--surface-2)]/60 hover:no-underline"
                >
                  <span className="inline-flex items-center gap-2">
                    <UiIcon name="activity" size={14} className="text-[var(--accent)]" />
                    <span>查看用量趋势</span>
                  </span>
                  <UiIcon name="arrow-right" size={13} className="text-[var(--ink-3)]" />
                </a>
                <a
                  href={`/admin/audit?q=${encodeURIComponent(managedUser.username)}`}
                  className="flex items-center justify-between rounded-xl border border-[var(--line)] bg-[var(--paper)] px-3 py-2.5 text-xs font-medium text-[var(--ink)] transition-colors hover:border-[var(--line-2)] hover:bg-[var(--surface-2)]/60 hover:no-underline"
                >
                  <span className="inline-flex items-center gap-2">
                    <UiIcon name="history" size={14} className="text-[var(--accent)]" />
                    <span>相关审计流水</span>
                  </span>
                  <UiIcon name="arrow-right" size={13} className="text-[var(--ink-3)]" />
                </a>
              </div>
            </section>
          </div>
        )}
      </SideDrawer>

      {/* Confirm Dialog */}
      <ConfirmDialog
        isOpen={Boolean(pendingAction)}
        tone={confirmTone}
        title={pendingAction ? `确认执行「${ACTION_LABEL[pendingAction.action]}」` : ""}
        description={confirmDescription}
        confirmText="确认执行"
        cancelText="取消"
        loading={actionSubmitting}
        onConfirm={handleConfirmAction}
        onCancel={() => {
          setPendingAction(null);
          setActionSubmitting(false);
        }}
      />

      {/* Create User SideDrawer */}
      <SideDrawer
        isOpen={createOpen}
        onClose={() => {
          setCreateOpen(false);
          setCreateError("");
          setCreateSubmitting(false);
        }}
        title="新建用户"
        description="创建后将跳转展示一次完整订阅链接"
        size="md"
      >
        <form
          method="post"
          action="/admin/users"
          onSubmit={(e) => {
            if (!data.csrf) {
              e.preventDefault();
              setCreateError("缺少安全令牌（CSRF），请刷新页面后重试");
              return;
            }
            const formData = new FormData(e.currentTarget);
            const quotaGb = Number(formData.get("quota_gb") ?? 0);
            const expireDays = Number(formData.get("expire_days") ?? 0);
            const resetDay = Number(formData.get("reset_day") ?? 1);
            if (!Number.isFinite(quotaGb) || quotaGb < 0 || quotaGb > MAX_QUOTA_GB) {
              e.preventDefault();
              setCreateError(`月配额必须为 0 ~ ${MAX_QUOTA_GB} 之间的数字`);
              return;
            }
            if (
              !Number.isFinite(expireDays) ||
              !Number.isInteger(expireDays) ||
              expireDays < 0 ||
              expireDays > MAX_EXPIRE_DAYS
            ) {
              e.preventDefault();
              setCreateError(`有效期天数必须为 0 ~ ${MAX_EXPIRE_DAYS} 之间的整数`);
              return;
            }
            if (!Number.isFinite(resetDay) || !Number.isInteger(resetDay) || resetDay < 1 || resetDay > 28) {
              e.preventDefault();
              setCreateError("重置日必须为 1 ~ 28 之间的整数");
              return;
            }
            setCreateError("");
            setCreateSubmitting(true);
          }}
          className="space-y-4"
        >
          <input type="hidden" name="csrf" value={data.csrf} />
          {createError && <AlertBanner tone="danger" title="输入校验失败" description={createError} />}

          <FormField
            label="用户名"
            htmlFor="n-user"
            required
            hint="小写字母、数字、下划线或连字符，3–32 位"
          >
            <input
              id="n-user"
              name="username"
              type="text"
              required
              pattern="[a-z0-9][a-z0-9_-]{2,31}"
              autoCapitalize="none"
              spellCheck={false}
              className="h-9 w-full rounded-lg border border-[var(--line-2)] bg-[var(--paper)] px-3 text-sm text-[var(--ink)] focus:border-[var(--accent)] focus:outline-none"
            />
          </FormField>

          <FormField label="初始密码" htmlFor="n-pass" required hint="至少 8 位">
            <input
              id="n-pass"
              name="password"
              type="password"
              required
              minLength={8}
              autoComplete="new-password"
              className="h-9 w-full rounded-lg border border-[var(--line-2)] bg-[var(--paper)] px-3 text-sm text-[var(--ink)] focus:border-[var(--accent)] focus:outline-none"
            />
          </FormField>

          <FormField label="提醒邮箱" htmlFor="n-email" optional>
            <input
              id="n-email"
              name="email"
              type="text"
              placeholder="user@example.com"
              inputMode="email"
              className="h-9 w-full rounded-lg border border-[var(--line-2)] bg-[var(--paper)] px-3 text-sm text-[var(--ink)] placeholder:text-[var(--ink-3)] focus:border-[var(--accent)] focus:outline-none"
            />
          </FormField>

          <FormField label="备注" htmlFor="n-notes" optional>
            <input
              id="n-notes"
              name="notes"
              type="text"
              className="h-9 w-full rounded-lg border border-[var(--line-2)] bg-[var(--paper)] px-3 text-sm text-[var(--ink)] focus:border-[var(--accent)] focus:outline-none"
            />
          </FormField>

          <FormField
            label="用户套餐"
            htmlFor="n-plan"
            hint="免费版仅在 PROXY / AUTO 使用不限量节点，专项组保留高质量节点"
          >
            <select
              id="n-plan"
              name="plan"
              defaultValue="free"
              className="h-9 w-full rounded-lg border border-[var(--line-2)] bg-[var(--paper)] px-2.5 text-sm text-[var(--ink)] focus:border-[var(--accent)] focus:outline-none"
            >
              <option value="free">免费版 (Free)</option>
              <option value="paid">付费版 (Paid)</option>
            </select>
          </FormField>

          <div className="grid grid-cols-1 gap-3 sm:grid-cols-3">
            <FormField label="月配额 GB" htmlFor="n-quota" hint="0 为不限">
              <input
                id="n-quota"
                name="quota_gb"
                type="number"
                defaultValue={100}
                min={0}
                step={1}
                className="h-9 w-full rounded-lg border border-[var(--line-2)] bg-[var(--paper)] px-3 text-sm text-[var(--ink)] focus:border-[var(--accent)] focus:outline-none"
              />
            </FormField>

            <FormField label="有效期天数" htmlFor="n-expire" hint="0 为不限">
              <input
                id="n-expire"
                name="expire_days"
                type="number"
                defaultValue={0}
                min={0}
                step={1}
                className="h-9 w-full rounded-lg border border-[var(--line-2)] bg-[var(--paper)] px-3 text-sm text-[var(--ink)] focus:border-[var(--accent)] focus:outline-none"
              />
            </FormField>

            <FormField label="重置日" htmlFor="n-reset" hint="每月 1–28 日">
              <input
                id="n-reset"
                name="reset_day"
                type="number"
                defaultValue={1}
                min={1}
                max={28}
                className="h-9 w-full rounded-lg border border-[var(--line-2)] bg-[var(--paper)] px-3 text-sm text-[var(--ink)] focus:border-[var(--accent)] focus:outline-none"
              />
            </FormField>
          </div>

          <div className="flex items-center justify-end gap-2 border-t border-[var(--line)] pt-4">
            <button
              type="button"
              onClick={() => setCreateOpen(false)}
              className="inline-flex h-9 items-center justify-center rounded-lg border border-[var(--line-2)] bg-[var(--paper)] px-4 text-xs font-semibold text-[var(--ink-2)] hover:bg-[var(--paper-2)]"
            >
              取消
            </button>
            <button
              type="submit"
              disabled={createSubmitting}
              className="inline-flex h-9 items-center justify-center gap-1.5 rounded-lg bg-[var(--accent)] px-4 text-xs font-semibold text-[var(--accent-fg)] hover:bg-[var(--accent-hover)] disabled:cursor-not-allowed disabled:opacity-50"
            >
              <UiIcon name={createSubmitting ? "loader" : "plus"} size={14} className={createSubmitting ? "animate-spin" : undefined} />
              <span>{createSubmitting ? "创建中..." : "创建用户"}</span>
            </button>
          </div>
        </form>
      </SideDrawer>
    </AppShell>
  );
};

export default AdminPage;
