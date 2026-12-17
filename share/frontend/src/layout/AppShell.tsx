import React, { useCallback, useEffect, useMemo, useState } from "react";
import { SiteAmbientBackdrop } from "../components/SiteAmbientBackdrop";
import { SideNav, type SideNavGroup } from "../components/awesome-ui/SideNav";
import { ThemeToggle } from "../components/awesome-ui/ThemeToggle";
import { SideDrawer } from "../components/awesome-ui/SideDrawer";
import { BottomTabBar, type BottomTab } from "../components/awesome-ui/BottomTabBar";
import { CommandPalette, type CommandItem } from "../components/awesome-ui/CommandPalette";
import { UiIcon, type UiIconName } from "../components/awesome-ui/UiIcon";
import { ToastProvider } from "../lib/toast";
import type { UserRole } from "../types/bootstrap";

export interface AppShellCommand extends CommandItem {
  href?: string;
  onSelect?: () => void;
}

export interface AppShellProps {
  role: UserRole;
  active?: string;
  logoutCsrf?: string;
  narrow?: boolean;
  extraCommands?: AppShellCommand[];
  onNavSelect?: (id: string) => boolean | void;
  navCounts?: Partial<Record<string, number>>;
  children: React.ReactNode;
}

interface NavRoute {
  id: string;
  label: string;
  href: string;
  icon: UiIconName;
  group: "导航" | "管理" | "IP-Pool 运维";
  hint?: string;
  shortcut?: string;
}

const ANON_ROUTES: NavRoute[] = [
  { id: "landing", label: "首页", href: "/", icon: "home", group: "导航", hint: "服务概览与地区节点" },
  { id: "login", label: "登录", href: "/login", icon: "log-in", group: "导航", hint: "受邀用户登录入口" },
];

const MEMBER_ROUTES: NavRoute[] = [
  { id: "landing", label: "首页", href: "/", icon: "home", group: "导航", hint: "服务概览与地区节点" },
  { id: "dashboard", label: "用户中心", href: "/dashboard", icon: "user", group: "导航", hint: "订阅链接、配额与一键导入" },
  { id: "ippool", label: "实时数据看板", href: "/ippool", icon: "activity", group: "导航", hint: "全局 IP-Pool 实时健康、延迟趋势与站点优势" },
  { id: "nodes", label: "节点现状", href: "/nodes", icon: "globe", group: "导航", hint: "节点池实时可用性与延迟" },
  { id: "clients", label: "客户端下载", href: "/clients", icon: "download", group: "导航", hint: "各平台客户端镜像与官方包" },
  { id: "docs", label: "接入文档", href: "/docs", icon: "file-text", group: "导航", hint: "订阅格式、对齐机制与接口" },
];

const ADMIN_ROUTES: NavRoute[] = [
  ...MEMBER_ROUTES.filter((r) => r.id !== "ippool"),
  { id: "admin", label: "用户与配额", href: "/admin", icon: "users", group: "管理", hint: "账号配额、到期与重置" },
  { id: "admin-showcase", label: "全站数据看板", href: "/admin?tab=showcase", icon: "sparkles", group: "管理", hint: "全局 IP-Pool 脱敏实时健康与地区看板" },
  { id: "audit", label: "审计流水", href: "/admin/audit", icon: "history", group: "管理", hint: "管理员操作与安全事件日志" },
  { id: "admin-overview", label: "池态势可视化", href: "/admin?tab=overview", icon: "activity", group: "IP-Pool 运维", hint: "健康分布、地区延迟与绑定容量" },
  { id: "admin-subscriptions", label: "订阅源自动维护", href: "/admin?tab=subscriptions", icon: "layers", group: "IP-Pool 运维", hint: "导入预检、死链清理与槽位管理" },
  { id: "admin-automation", label: "自动巡检与刷新", href: "/admin?tab=automation", icon: "zap", group: "IP-Pool 运维", hint: "全池探活、动态池刷新与脱敏日志" },
  { id: "admin-share", label: "共享出口治理", href: "/admin?tab=share", icon: "sliders", group: "IP-Pool 运维", hint: "mode=share 白名单/黑名单与即时同步" },
  { id: "admin-diagnostics", label: "健康事件与对账", href: "/admin?tab=diagnostics", icon: "shield", group: "IP-Pool 运维", hint: "Backbone 对账与近期健康事件流" },
];

const MOBILE_TAB_IDS_MEMBER = ["dashboard", "ippool", "nodes", "clients", "docs"] as const;
const MOBILE_TAB_IDS_ADMIN = ["dashboard", "nodes", "clients", "admin", "admin-overview"] as const;

const MOBILE_SHORT_LABELS: Record<string, string> = {
  dashboard: "中心",
  nodes: "节点",
  clients: "客户端",
  docs: "文档",
  admin: "管理",
  "admin-overview": "IP池",
};

function getRoutesForRole(role: UserRole): NavRoute[] {
  if (role === "admin") return ADMIN_ROUTES;
  if (role === "user") return MEMBER_ROUTES;
  return ANON_ROUTES;
}

const AppShellInner: React.FC<AppShellProps> = ({
  role,
  active,
  logoutCsrf = "",
  narrow = false,
  extraCommands = [],
  onNavSelect,
  navCounts,
  children,
}) => {
  const [drawerOpen, setDrawerOpen] = useState(false);
  const [paletteOpen, setPaletteOpen] = useState(false);

  const authed = role === "user" || role === "admin";
  const routes = useMemo(() => getRoutesForRole(role), [role]);

  const routeMap = useMemo(() => {
    const map = new Map<string, NavRoute>();
    for (const r of routes) map.set(r.id, r);
    return map;
  }, [routes]);

  const navGroups = useMemo<SideNavGroup[]>(() => {
    const groupOrder: NavRoute["group"][] = ["导航", "管理", "IP-Pool 运维"];
    const groups: SideNavGroup[] = [];
    for (const title of groupOrder) {
      const items = routes
        .filter((r) => r.group === title)
        .map(({ id, label, icon }) => ({
          id,
          label,
          icon,
          count: navCounts?.[id],
        }));
      if (items.length > 0) {
        groups.push({ title, items });
      }
    }
    return groups;
  }, [routes, navCounts]);

  const commandItems = useMemo<CommandItem[]>(() => {
    const navCommands: CommandItem[] = routes.map((r) => ({
      id: r.id,
      label: r.label,
      hint: r.hint || r.href,
      icon: r.icon,
      group: r.group,
      shortcut: r.shortcut,
    }));
    const extras: CommandItem[] = extraCommands.map(({ id, label, hint, icon, group, shortcut }) => ({
      id,
      label,
      hint,
      icon,
      group: group || "快捷操作",
      shortcut,
    }));
    return [...navCommands, ...extras];
  }, [routes, extraCommands]);

  const bottomTabs = useMemo<BottomTab[]>(() => {
    if (!authed) return [];
    const ids = role === "admin" ? MOBILE_TAB_IDS_ADMIN : MOBILE_TAB_IDS_MEMBER;
    return ids
      .map((id) => routeMap.get(id))
      .filter((r): r is NavRoute => Boolean(r))
      .map((r) => ({
        id: r.id,
        label: r.id === "ippool" ? "看板" : MOBILE_SHORT_LABELS[r.id] || r.label,
        icon: r.icon,
      }));
  }, [authed, role, routeMap]);

  const bottomActive = useMemo(() => {
    if (role === "admin") {
      if (
        active === "admin-overview" ||
        active === "admin-subscriptions" ||
        active === "admin-automation" ||
        active === "admin-share" ||
        active === "admin-diagnostics"
      ) {
        return "admin-overview";
      }
      if (active === "admin-showcase") {
        return "admin";
      }
    }
    return active;
  }, [role, active]);

  const navigateById = useCallback(
    (id: string) => {
      const extra = extraCommands.find((c) => c.id === id);
      if (extra) {
        if (extra.onSelect) {
          extra.onSelect();
          return;
        }
        if (extra.href) {
          window.location.assign(extra.href);
          return;
        }
      }
      if (onNavSelect?.(id) === true) {
        return;
      }
      const route = routeMap.get(id);
      if (route) {
        window.location.assign(route.href);
      }
    },
    [extraCommands, onNavSelect, routeMap]
  );

  useEffect(() => {
    const onKeyDown = (event: KeyboardEvent) => {
      if ((event.metaKey || event.ctrlKey) && event.key.toLowerCase() === "k") {
        event.preventDefault();
        setPaletteOpen((prev) => !prev);
      }
    };
    document.addEventListener("keydown", onKeyDown);
    return () => document.removeEventListener("keydown", onKeyDown);
  }, []);

  const renderBrand = (onClick?: () => void) => (
    <a
      href="/"
      onClick={onClick}
      className="inline-flex items-center gap-2.5 text-[15px] font-bold tracking-tight text-[var(--ink)] hover:no-underline"
    >
      <img
        src="/brand/mango-connect-mark.png"
        alt=""
        width={28}
        height={28}
        decoding="async"
        className="h-7 w-7 shrink-0 object-contain"
      />
      <span>mango-connect</span>
    </a>
  );

  const renderAuthAction = () =>
    authed ? (
      <form method="post" action="/logout" className="w-full">
        <input type="hidden" name="csrf" value={logoutCsrf} />
        <button
          type="submit"
          className="flex w-full items-center gap-2 rounded-xl px-2.5 py-2 text-xs font-medium text-[var(--ink-2)] transition-colors hover:bg-[var(--surface-2)] hover:text-[var(--ink)]"
        >
          <UiIcon name="log-out" size={14} className="text-[var(--ink-3)]" />
          <span>退出登录</span>
        </button>
      </form>
    ) : (
      <a
        href="/login"
        className="flex w-full items-center gap-2 rounded-xl px-2.5 py-2 text-xs font-medium text-[var(--ink-2)] transition-colors hover:bg-[var(--surface-2)] hover:text-[var(--ink)] hover:no-underline"
      >
        <UiIcon name="log-in" size={14} className="text-[var(--ink-3)]" />
        <span>受邀登录</span>
      </a>
    );

  const sidebarContent = (inDrawer: boolean) => (
    <div className="flex h-full flex-col gap-5">
      <div className="flex flex-col gap-3 px-1">
        {!inDrawer && renderBrand()}
        <button
          type="button"
          onClick={() => {
            if (inDrawer) setDrawerOpen(false);
            setPaletteOpen(true);
          }}
          className="flex w-full items-center justify-between gap-2 rounded-xl border border-[var(--line)] bg-[var(--surface)] px-2.5 py-1.5 text-xs text-[var(--ink-3)] transition-colors hover:border-[var(--line-2)] hover:text-[var(--ink)]"
        >
          <span className="inline-flex items-center gap-2">
            <UiIcon name="search" size={13} />
            <span>快捷跳转</span>
          </span>
          <kbd className="font-mono-code rounded border border-[var(--line)] bg-[var(--paper)] px-1.5 py-0.5 text-[10px] text-[var(--ink-3)]">
            ⌘K
          </kbd>
        </button>
      </div>

      <SideNav
        groups={navGroups}
        activeId={active}
        onNavigate={(id) => {
          if (inDrawer) setDrawerOpen(false);
          navigateById(id);
        }}
        className="!border-0 !bg-transparent !p-0 !shadow-none"
      />

      <div className="mt-auto flex flex-col gap-2.5 border-t border-[var(--line)] pt-4">
        <ThemeToggle className="w-full justify-between" />
        {renderAuthAction()}
      </div>
    </div>
  );

  return (
    <div className="relative min-h-screen bg-transparent text-[var(--ink)]">
      <SiteAmbientBackdrop variant="workspace" />

      <div className="relative z-10 grid min-h-screen grid-cols-1 lg:grid-cols-[236px_minmax(0,1fr)]">
        {/* Desktop slim sticky sidebar */}
        <aside className="hidden lg:sticky lg:top-0 lg:flex lg:h-screen lg:flex-col lg:overflow-y-auto lg:border-r lg:border-[var(--line)] lg:bg-[var(--surface)]/72 lg:px-4 lg:py-6 mc-glass-chrome">
          {sidebarContent(false)}
        </aside>

        {/* Main column */}
        <div className="min-w-0">
          {/* Mobile top bar */}
          <header className="sticky top-0 z-20 flex items-center justify-between gap-3 border-b border-[var(--line)] bg-[var(--paper-solid)] px-4 py-3 shadow-xs lg:hidden">
            {renderBrand()}
            <div className="flex items-center gap-2">
              <button
                type="button"
                onClick={() => setPaletteOpen(true)}
                aria-label="快捷搜索"
                className="inline-flex h-9 w-9 items-center justify-center rounded-xl border border-[var(--line)] bg-[var(--surface)] text-[var(--ink-2)] transition-colors hover:text-[var(--ink)]"
              >
                <UiIcon name="search" size={16} />
              </button>
              <button
                id="mobile-menu-button"
                type="button"
                onClick={() => setDrawerOpen(true)}
                aria-label="打开导航菜单"
                className="inline-flex h-9 items-center justify-center gap-1.5 rounded-xl border border-[var(--line)] bg-[var(--surface)] px-3 text-xs font-semibold text-[var(--ink)] transition-colors hover:bg-[var(--surface-2)]"
              >
                <UiIcon name="menu" size={16} />
                <span>菜单</span>
              </button>
            </div>
          </header>

          <main
            className={`mx-auto px-4 pt-6 sm:px-8 lg:px-10 lg:py-9 ${
              authed ? "pb-24 lg:pb-12" : "pb-12"
            } ${narrow ? "max-w-[680px]" : "max-w-[1140px]"}`}
          >
            {children}
          </main>
        </div>
      </div>

      {/* Mobile navigation drawer */}
      <SideDrawer
        isOpen={drawerOpen}
        onClose={() => setDrawerOpen(false)}
        side="left"
        size="sm"
        title="mango-connect"
        description="受邀代理订阅与节点控制台"
      >
        {sidebarContent(true)}
      </SideDrawer>

      {/* Mobile bottom tab bar on authed pages */}
      {authed && bottomTabs.length > 0 && (
        <div className="fixed inset-x-3 bottom-3 z-30 lg:hidden">
          <BottomTabBar
            tabs={bottomTabs}
            active={bottomActive}
            label="快捷导航"
            onChange={(id) => navigateById(id)}
            className="!bg-[var(--surface-opaque)] !backdrop-blur-xl shadow-[var(--shadow-lift)] mc-glass-chrome"
          />
        </div>
      )}

      {/* Global Cmd+K / Ctrl+K command palette */}
      <CommandPalette
        isOpen={paletteOpen}
        items={commandItems}
        onClose={() => setPaletteOpen(false)}
        onSelect={(item) => navigateById(item.id)}
      />
    </div>
  );
};

export const AppShell: React.FC<AppShellProps> = (props) => (
  <ToastProvider>
    <AppShellInner {...props} />
  </ToastProvider>
);

export default AppShell;
