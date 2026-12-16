import React, { useCallback, useEffect, useMemo, useState } from "react";
import { SiteAmbientBackdrop } from "../components/SiteAmbientBackdrop";
import { SideNav, type SideNavGroup } from "../components/awesome-ui/SideNav";
import { ThemeToggle } from "../components/awesome-ui/ThemeToggle";
import { SideDrawer } from "../components/awesome-ui/SideDrawer";
import { CommandPalette, type CommandItem } from "../components/awesome-ui/CommandPalette";
import { UiIcon, type UiIconName } from "../components/awesome-ui/UiIcon";
import { ToastProvider } from "../lib/toast";

export type IpPoolSectionId =
  | "overview"
  | "subscriptions"
  | "automation"
  | "share"
  | "diagnostics";

interface PoolSectionMeta {
  id: IpPoolSectionId;
  label: string;
  icon: UiIconName;
  group: "池态势" | "自动维护" | "联动与诊断";
  hint: string;
}

const POOL_SECTIONS: PoolSectionMeta[] = [
  { id: "overview", label: "池态势可视化", icon: "activity", group: "池态势", hint: "健康分布、地区延迟与绑定容量" },
  { id: "subscriptions", label: "订阅源自动维护", icon: "layers", group: "自动维护", hint: "导入预检、死链清理与槽位管理" },
  { id: "automation", label: "自动巡检与刷新", icon: "zap", group: "自动维护", hint: "全池探活、动态池刷新与脱敏日志" },
  { id: "share", label: "共享出口治理", icon: "sliders", group: "联动与诊断", hint: "mode=share 白名单/黑名单与即时同步" },
  { id: "diagnostics", label: "健康事件与对账", icon: "shield", group: "联动与诊断", hint: "Backbone 对账与近期健康事件流" },
];

export interface PoolConsoleShellProps {
  activeSection: IpPoolSectionId;
  onSectionChange: (section: IpPoolSectionId) => void;
  warningCount?: number;
  runningJob?: boolean;
  logoutCsrf?: string;
  actor?: string;
  children: React.ReactNode;
}

const PoolConsoleShellInner: React.FC<PoolConsoleShellProps> = ({
  activeSection,
  onSectionChange,
  warningCount = 0,
  runningJob = false,
  logoutCsrf = "",
  actor = "",
  children,
}) => {
  const [drawerOpen, setDrawerOpen] = useState(false);
  const [paletteOpen, setPaletteOpen] = useState(false);

  const navGroups = useMemo<SideNavGroup[]>(() => {
    const groups: ("池态势" | "自动维护" | "联动与诊断")[] = ["池态势", "自动维护", "联动与诊断"];
    return groups.map((title) => ({
      title,
      items: POOL_SECTIONS.filter((s) => s.group === title).map((s) => ({
        id: s.id,
        label: s.label,
        icon: s.icon,
        count:
          s.id === "subscriptions" && warningCount > 0
            ? warningCount
            : s.id === "automation" && runningJob
              ? 1
              : undefined,
      })),
    }));
  }, [warningCount, runningJob]);

  const commandItems = useMemo<CommandItem[]>(
    () => [
      ...POOL_SECTIONS.map((s) => ({
        id: s.id,
        label: s.label,
        hint: s.hint,
        icon: s.icon,
        group: s.group,
      })),
      {
        id: "__back_clash",
        label: "返回 Clash 站点管理",
        hint: "/admin",
        icon: "arrow-left",
        group: "站点切换",
      },
      {
        id: "__back_dashboard",
        label: "用户中心",
        hint: "/dashboard",
        icon: "user",
        group: "站点切换",
      },
    ],
    []
  );

  const handleNav = useCallback(
    (id: string) => {
      if (id === "__back_clash") {
        window.location.assign("/admin");
        return;
      }
      if (id === "__back_dashboard") {
        window.location.assign("/dashboard");
        return;
      }
      onSectionChange(id as IpPoolSectionId);
      setDrawerOpen(false);
    },
    [onSectionChange]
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

  const renderBrand = () => (
    <div className="flex items-center justify-between gap-2">
      <a
        href="/ippool"
        className="inline-flex items-center gap-2.5 text-[15px] font-bold tracking-tight text-[var(--ink)] hover:no-underline"
      >
        <span className="flex h-7 w-7 shrink-0 items-center justify-center rounded-xl bg-[var(--accent)] text-[var(--accent-fg)] shadow-xs">
          <UiIcon name="layers" size={15} />
        </span>
        <span className="truncate">TetherPool</span>
      </a>
      <span className="rounded-full border border-[var(--line-2)] bg-[var(--accent-wash)] px-2 py-0.5 text-[10px] font-semibold text-[var(--accent-ink)]">
        IP-Pool
      </span>
    </div>
  );

  const sidebarContent = (inDrawer: boolean) => (
    <div className="flex h-full flex-col gap-5">
      <div className="flex flex-col gap-3 px-1">
        {!inDrawer && renderBrand()}
        <p className="text-[11px] leading-snug text-[var(--ink-3)]">
          独立 IP 池自治工作台 · 与 Clash 用户端隔离运行
          {actor ? ` (${actor})` : ""}
        </p>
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
            <span>快速定位</span>
          </span>
          <kbd className="font-mono-code rounded border border-[var(--line)] bg-[var(--paper)] px-1.5 py-0.5 text-[10px] text-[var(--ink-3)]">
            ⌘K
          </kbd>
        </button>
      </div>

      <SideNav
        groups={navGroups}
        activeId={activeSection}
        onNavigate={handleNav}
        className="!border-0 !bg-transparent !p-0 !shadow-none"
      />

      <div className="mt-auto flex flex-col gap-2.5 border-t border-[var(--line)] pt-4">
        <a
          href="/admin"
          className="flex w-full items-center justify-between gap-2 rounded-xl border border-[var(--line-2)] bg-[var(--surface)] px-3 py-2 text-xs font-semibold text-[var(--ink)] transition-colors hover:bg-[var(--surface-2)] hover:no-underline"
        >
          <span className="inline-flex items-center gap-2">
            <UiIcon name="arrow-left" size={13} className="text-[var(--accent)]" />
            <span>返回 Clash 站点</span>
          </span>
          <UiIcon name="external-link" size={12} className="text-[var(--ink-3)]" />
        </a>
        <a
          href="/dashboard"
          className="flex w-full items-center justify-between gap-2 rounded-xl border border-[var(--line)] bg-[var(--paper)] px-3 py-2 text-xs font-medium text-[var(--ink-2)] transition-colors hover:bg-[var(--surface-2)] hover:text-[var(--ink)] hover:no-underline"
        >
          <span className="inline-flex items-center gap-2">
            <UiIcon name="user" size={13} className="text-[var(--accent)]" />
            <span>用户中心</span>
          </span>
          <UiIcon name="external-link" size={12} className="text-[var(--ink-3)]" />
        </a>
        <ThemeToggle className="w-full justify-between" />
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
      </div>
    </div>
  );

  return (
    <div data-pool-console className="relative min-h-screen bg-transparent text-[var(--ink)]">
      <SiteAmbientBackdrop variant="workspace" />

      <div className="relative z-10 grid min-h-screen grid-cols-1 lg:grid-cols-[248px_minmax(0,1fr)]">
        <aside className="hidden lg:sticky lg:top-0 lg:flex lg:h-screen lg:flex-col lg:overflow-y-auto lg:border-r lg:border-[var(--line)] lg:bg-[var(--surface)]/78 lg:px-4 lg:py-6 mc-glass-chrome">
          {sidebarContent(false)}
        </aside>

        <div className="min-w-0">
          <header className="sticky top-0 z-20 flex items-center justify-between gap-3 border-b border-[var(--line)] bg-[var(--paper-solid)] px-4 py-3 shadow-xs lg:hidden">
            {renderBrand()}
            <div className="flex items-center gap-2">
              <a
                href="/admin"
                className="inline-flex h-9 items-center gap-1 rounded-xl border border-[var(--line)] bg-[var(--surface)] px-2.5 text-xs font-medium text-[var(--ink-2)] hover:text-[var(--ink)] hover:no-underline"
              >
                <UiIcon name="arrow-left" size={13} />
                <span>Clash</span>
              </a>
              <button
                type="button"
                onClick={() => setDrawerOpen(true)}
                aria-label="打开工作台菜单"
                className="inline-flex h-9 items-center gap-1.5 rounded-xl border border-[var(--line)] bg-[var(--surface)] px-3 text-xs font-semibold text-[var(--ink)] transition-colors hover:bg-[var(--surface-2)]"
              >
                <UiIcon name="menu" size={15} />
                <span>菜单</span>
              </button>
            </div>
          </header>

          <main className="mx-auto max-w-[1180px] px-4 py-6 sm:px-8 lg:px-10 lg:py-9">
            {children}
          </main>
        </div>
      </div>

      <SideDrawer
        isOpen={drawerOpen}
        onClose={() => setDrawerOpen(false)}
        side="left"
        size="sm"
        title="TetherPool · IP 池运维台"
        description="与 Clash 原站页面独立隔离"
      >
        {sidebarContent(true)}
      </SideDrawer>

      <CommandPalette
        isOpen={paletteOpen}
        items={commandItems}
        onClose={() => setPaletteOpen(false)}
        onSelect={(item) => handleNav(item.id)}
      />
    </div>
  );
};

export const PoolConsoleShell: React.FC<PoolConsoleShellProps> = (props) => (
  <ToastProvider>
    <PoolConsoleShellInner {...props} />
  </ToastProvider>
);

export default PoolConsoleShell;
