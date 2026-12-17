import React, { useCallback, useEffect, useMemo, useState } from "react";
import { SiteAmbientBackdrop } from "../components/SiteAmbientBackdrop";
import { Navbar, type NavbarLink } from "../components/awesome-ui/Navbar";
import { FooterSection, type FooterColumn } from "../components/awesome-ui/FooterSection";
import { ThemeToggle } from "../components/awesome-ui/ThemeToggle";
import { SideDrawer } from "../components/awesome-ui/SideDrawer";
import { CommandPalette, type CommandItem } from "../components/awesome-ui/CommandPalette";
import { UiIcon, type UiIconName } from "../components/awesome-ui/UiIcon";
import { ToastProvider } from "../lib/toast";
import type { UserRole } from "../types/bootstrap";

export interface PublicShellCommand extends CommandItem {
  href?: string;
  onSelect?: () => void;
}

export interface PublicShellProps {
  role: UserRole;
  logoutCsrf?: string;
  activeHref?: string;
  extraCommands?: PublicShellCommand[];
  footerColumns?: FooterColumn[];
  children: React.ReactNode;
}

interface PublicRoute {
  id: string;
  label: string;
  href: string;
  icon: UiIconName;
  group: "导航" | "管理";
  hint?: string;
}

const ANON_NAV_LINKS: NavbarLink[] = [
  { id: "features", label: "特性概览", href: "#features" },
  { id: "regions", label: "覆盖地区", href: "#regions" },
  { id: "how-it-works", label: "接入流程", href: "#how-it-works" },
  { id: "ippool", label: "实时数据看板", href: "/ippool" },
];

const ANON_ROUTES: PublicRoute[] = [
  { id: "features", label: "特性概览", href: "#features", icon: "sparkles", group: "导航", hint: "核心特性与多端兼容" },
  { id: "regions", label: "覆盖地区", href: "#regions", icon: "globe", group: "导航", hint: "可用地区与节点分布" },
  { id: "how-it-works", label: "接入流程", href: "#how-it-works", icon: "layers", group: "导航", hint: "三步完成客户端导入" },
  { id: "ippool", label: "实时数据看板", href: "/ippool", icon: "activity", group: "导航", hint: "全局 IP-Pool 实时健康、延迟趋势与站点优势" },
  { id: "login", label: "登录", href: "/login", icon: "log-in", group: "导航", hint: "受邀用户登录入口" },
];

const MEMBER_NAV_LINKS: NavbarLink[] = [
  { id: "dashboard", label: "用户中心", href: "/dashboard" },
  { id: "ippool", label: "实时数据看板", href: "/ippool" },
  { id: "nodes", label: "节点现状", href: "/nodes" },
  { id: "clients", label: "客户端下载", href: "/clients" },
  { id: "docs", label: "技术文档", href: "/docs" },
];

const ADMIN_NAV_LINKS: NavbarLink[] = [
  ...MEMBER_NAV_LINKS.map((link) =>
    link.id === "ippool" ? { ...link, href: "/admin?tab=showcase" } : link
  ),
  { id: "admin", label: "管理中心", href: "/admin" },
];

const MEMBER_ROUTES: PublicRoute[] = [
  { id: "dashboard", label: "用户中心", href: "/dashboard", icon: "user", group: "导航", hint: "订阅链接、配额与一键导入" },
  { id: "ippool", label: "实时数据看板", href: "/ippool", icon: "activity", group: "导航", hint: "全局 IP-Pool 实时健康、延迟趋势与站点优势" },
  { id: "nodes", label: "节点现状", href: "/nodes", icon: "globe", group: "导航", hint: "节点池实时可用性与延迟" },
  { id: "clients", label: "客户端下载", href: "/clients", icon: "download", group: "导航", hint: "各平台客户端镜像与官方包" },
  { id: "docs", label: "技术文档", href: "/docs", icon: "file-text", group: "导航", hint: "订阅格式、对齐机制与接口" },
];

const ADMIN_ROUTES: PublicRoute[] = [
  ...MEMBER_ROUTES.map((route) =>
    route.id === "ippool" ? { ...route, href: "/admin?tab=showcase" } : route
  ),
  { id: "admin", label: "管理中心", href: "/admin", icon: "users", group: "管理", hint: "账号配额、IP-Pool 运维与数据看板" },
  { id: "admin-ippool", label: "IP-Pool 运维", href: "/admin?tab=overview", icon: "sliders", group: "管理", hint: "出口池态势、订阅维护与共享治理" },
  { id: "audit", label: "审计流水", href: "/admin/audit", icon: "history", group: "管理", hint: "管理员操作与安全事件日志" },
];

const ANON_FOOTER_COLUMNS: FooterColumn[] = [
  {
    title: "服务导览",
    links: [
      { label: "特性概览", href: "#features" },
      { label: "覆盖地区", href: "#regions" },
      { label: "接入流程", href: "#how-it-works" },
      { label: "实时数据看板", href: "/ippool" },
    ],
  },
  {
    title: "受邀入口",
    links: [{ label: "用户登录", href: "/login" }],
  },
];

const AUTHED_FOOTER_COLUMNS: FooterColumn[] = [
  {
    title: "控制台",
    links: [
      { label: "用户中心", href: "/dashboard" },
      { label: "实时数据看板", href: "/ippool" },
      { label: "节点现状", href: "/nodes" },
      { label: "客户端下载", href: "/clients" },
    ],
  },
  {
    title: "技术支持",
    links: [{ label: "技术文档", href: "/docs" }],
  },
];

const PublicShellInner: React.FC<PublicShellProps> = ({
  role,
  logoutCsrf = "",
  activeHref = "/",
  extraCommands = [],
  footerColumns,
  children,
}) => {
  const [drawerOpen, setDrawerOpen] = useState(false);
  const [paletteOpen, setPaletteOpen] = useState(false);

  const authed = role === "user" || role === "admin";
  const navLinks = useMemo(() => {
    const raw =
      role === "admin" ? ADMIN_NAV_LINKS : role === "user" ? MEMBER_NAV_LINKS : ANON_NAV_LINKS;
    if (activeHref === "/") return raw;
    return raw.map((link) =>
      link.href?.startsWith("#") ? { ...link, href: `/${link.href}` } : link
    );
  }, [role, activeHref]);

  const routes = useMemo(() => {
    const raw = role === "admin" ? ADMIN_ROUTES : role === "user" ? MEMBER_ROUTES : ANON_ROUTES;
    if (activeHref === "/") return raw;
    return raw.map((r) => (r.href.startsWith("#") ? { ...r, href: `/${r.href}` } : r));
  }, [role, activeHref]);

  const resolvedFooterColumns = useMemo(() => {
    if (footerColumns) return footerColumns;
    const normalizeCols = (cols: FooterColumn[]): FooterColumn[] =>
      activeHref === "/"
        ? cols
        : cols.map((col) => ({
            ...col,
            links: col.links.map((l) =>
              l.href?.startsWith("#") ? { ...l, href: `/${l.href}` } : l
            ),
          }));
    if (role === "admin") {
      const adminAuthCols = AUTHED_FOOTER_COLUMNS.map((col) => ({
        ...col,
        links: col.links.map((l) =>
          l.href === "/ippool" ? { ...l, href: "/admin?tab=showcase" } : l
        ),
      }));
      return normalizeCols([
        ...adminAuthCols,
        {
          title: "管理后台",
          links: [
            { label: "管理中心", href: "/admin" },
            { label: "IP-Pool 运维", href: "/admin?tab=overview" },
            { label: "审计流水", href: "/admin/audit" },
          ],
        },
      ]);
    }
    if (authed) return normalizeCols(AUTHED_FOOTER_COLUMNS);
    return normalizeCols(ANON_FOOTER_COLUMNS);
  }, [activeHref, authed, footerColumns, role]);

  const commandItems = useMemo<CommandItem[]>(() => {
    const base: CommandItem[] = routes.map((r) => ({
      id: r.id,
      label: r.label,
      hint: r.hint || r.href,
      icon: r.icon,
      group: r.group,
    }));
    const extras: CommandItem[] = extraCommands.map(({ id, label, hint, icon, group, shortcut }) => ({
      id,
      label,
      hint,
      icon,
      group: group || "快捷操作",
      shortcut,
    }));
    return [...base, ...extras];
  }, [routes, extraCommands]);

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
      const route = routes.find((r) => r.id === id);
      if (route) {
        if (route.href.startsWith("#")) {
          const el = document.querySelector(route.href);
          el?.scrollIntoView({ behavior: "smooth" });
        } else {
          window.location.assign(route.href);
        }
      }
    },
    [extraCommands, routes]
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

  const brandNode = (
    <a
      href="/"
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

  const rightSlot = (
    <div className="flex items-center gap-2">
      <ThemeToggle compact />
      {authed && (
        <form method="post" action="/logout" className="hidden sm:block">
          <input type="hidden" name="csrf" value={logoutCsrf} />
          <button
            type="submit"
            className="inline-flex items-center gap-1 rounded-xl border border-[var(--line)] bg-[var(--surface)] px-2.5 py-1.5 text-xs font-medium text-[var(--ink-2)] transition-colors hover:bg-[var(--surface-2)] hover:text-[var(--ink)]"
          >
            <UiIcon name="log-out" size={13} />
            <span>退出</span>
          </button>
        </form>
      )}
      <button
        type="button"
        onClick={() => setDrawerOpen(true)}
        aria-label="打开导航菜单"
        className="inline-flex h-8 w-8 items-center justify-center rounded-xl border border-[var(--line)] bg-[var(--surface)] text-[var(--ink)] md:hidden"
      >
        <UiIcon name="menu" size={15} />
      </button>
    </div>
  );

  return (
    <div className="relative flex min-h-screen flex-col bg-transparent text-[var(--ink)]">
      <SiteAmbientBackdrop variant="hero" />

      <header className="sticky top-0 z-30">
        <Navbar
          brand="mango-connect"
          brandHref="/"
          brandNode={brandNode}
          links={navLinks}
          activeHref={activeHref}
          ctaText={authed ? "进入用户中心" : "登录"}
          ctaHref={authed ? "/dashboard" : "/login"}
          rightSlot={rightSlot}
        />
      </header>

      <main className="relative z-10 mx-auto w-full max-w-[1080px] flex-1 px-4 py-8 sm:px-8 sm:py-12">
        {children}
      </main>

      <div className="relative z-10">
        <FooterSection
          brand="mango-connect"
          brandLogo="/brand/mango-connect-mark.png"
          tagline="仅限受邀用户使用的私有代理订阅与节点分发控制台。"
          columns={resolvedFooterColumns}
          copyright={`© ${new Date().getFullYear()} mango-connect · 受邀制私有订阅服务`}
        />
      </div>

      <SideDrawer
        isOpen={drawerOpen}
        onClose={() => setDrawerOpen(false)}
        side="right"
        size="sm"
        title="mango-connect"
        description="受邀制私有订阅服务"
      >
        <div className="flex flex-col gap-3">
          <nav className="flex flex-col gap-1">
            {navLinks.map((link) => (
              <a
                key={link.id ?? link.label}
                href={link.href ?? "#"}
                onClick={() => setDrawerOpen(false)}
                className="rounded-xl px-3 py-2 text-sm font-medium text-[var(--ink)] transition-colors hover:bg-[var(--surface-2)] hover:no-underline"
              >
                {link.label}
              </a>
            ))}
          </nav>
          <div className="mt-2 border-t border-[var(--line)] pt-3">
            <a
              href={authed ? "/dashboard" : "/login"}
              className="flex w-full items-center justify-center rounded-xl bg-[var(--accent)] px-4 py-2 text-xs font-semibold text-[var(--accent-fg)] hover:bg-[var(--accent-hover)] hover:no-underline"
            >
              {authed ? "进入用户中心" : "登录"}
            </a>
            {authed && (
              <form method="post" action="/logout" className="mt-2">
                <input type="hidden" name="csrf" value={logoutCsrf} />
                <button
                  type="submit"
                  className="flex w-full items-center justify-center gap-1.5 rounded-xl border border-[var(--line)] bg-[var(--surface)] px-3 py-2 text-xs font-medium text-[var(--ink-2)] hover:bg-[var(--surface-2)]"
                >
                  <UiIcon name="log-out" size={13} />
                  <span>退出登录</span>
                </button>
              </form>
            )}
          </div>
        </div>
      </SideDrawer>

      <CommandPalette
        isOpen={paletteOpen}
        items={commandItems}
        onClose={() => setPaletteOpen(false)}
        onSelect={(item) => navigateById(item.id)}
      />
    </div>
  );
};

export const PublicShell: React.FC<PublicShellProps> = (props) => (
  <ToastProvider>
    <PublicShellInner {...props} />
  </ToastProvider>
);

export default PublicShell;
