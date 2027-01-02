import "./setup";
import React from "react";
import { describe, it, expect, vi, beforeEach } from "vitest";
import { render, screen, fireEvent, waitFor, within, act } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import App from "../App";
import { AppShell } from "../layout/AppShell";
import { QrImportCard } from "../components/QrImportCard";
import { ATLAS_COUNTRY_IDS, ATLAS_HEIGHT, ATLAS_WIDTH, decodeWorldAtlas } from "../components/globe/worldAtlasData";
import { buildClashRoutingArcs, partitionLandingRegions, projectLatLon } from "../components/globe/clashGeo";
import { ClashNodeGlobe } from "../components/globe/ClashNodeGlobe";
import { PoolShowcaseBoard } from "../components/showcase/PoolShowcaseBoard";
import { mountBootstrapApp } from "../lib/bootstrapMount";
import { calcPercentile, fmtLatencyMs } from "../lib/format";
import { detectNodeRegion, matchRegionSearch } from "../lib/regionSearch";
import { classifyNodeSource } from "../pages/NodesPage";
// @ts-expect-error Vite raw query for static chunk-isolation verification in Vitest
import nodesPageSource from "../pages/NodesPage.tsx?raw";
// @ts-expect-error Vite raw query for static chunk-isolation verification in Vitest
import dashboardPageSource from "../pages/DashboardPage.tsx?raw";
// @ts-expect-error Vite raw query for static chunk-isolation verification in Vitest
import landingPageSource from "../pages/LandingPage.tsx?raw";
import type { PageBootstrap, QrTarget } from "../types/bootstrap";
import type { PublicPoolShowcase } from "../types/ippool";

const SAMPLE_SVG =
  '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 10 10"><rect width="10" height="10" fill="#000"/></svg>';

const SEVEN_QR_TARGETS: QrTarget[] = [
  { key: "clash", label: "Clash / Mihomo", payload: "https://sub.example.test/sub/tok123?fmt=clash", desc: "Clash 系列客户端", svg: SAMPLE_SVG },
  { key: "singbox", label: "Sing-Box", payload: "https://sub.example.test/sub/tok123?fmt=singbox", desc: "Sing-Box JSON 订阅", svg: SAMPLE_SVG },
  { key: "surge", label: "Surge", payload: "https://sub.example.test/sub/tok123?fmt=surge", desc: "Surge 托管配置", svg: SAMPLE_SVG },
  { key: "qx", label: "Quantumult X", payload: "https://sub.example.test/sub/tok123?fmt=qx", desc: "Quantumult X 订阅", svg: SAMPLE_SVG },
  { key: "shadowrocket", label: "Shadowrocket", payload: "sub://aHR0cHM6Ly9zdWIuZXhhbXBsZS50ZXN0", desc: "小火箭扫码导入", svg: SAMPLE_SVG },
  { key: "v2rayng", label: "v2rayNG", payload: "https://sub.example.test/sub/tok123?fmt=uri", desc: "v2rayNG 通用订阅", svg: SAMPLE_SVG },
  { key: "uri", label: "通用 URI", payload: "https://sub.example.test/sub/tok123?fmt=uri&raw=1", desc: "Base64 URI 列表", svg: SAMPLE_SVG },
];

const SAMPLE_CLIENT_LINKS = [
  { key: "clash", name: "Clash Verge Rev", href: "clash://install-config?url=https%3A%2F%2Fsub.example.test%2Fsub%2Ftok123" },
  { key: "shadowrocket", name: "Shadowrocket", href: "shadowrocket://add/sub://example" },
  { key: "singbox", name: "Sing-Box", href: "sing-box://import-remote-profile?url=https%3A%2F%2Fsub.example.test%2Fsub%2Ftok123" },
];

const SAMPLE_POOL_SHOWCASE: PublicPoolShowcase = {
  ok: true,
  pool_reachable: true,
  generated_at: "2026-12-16T12:00:00Z",
  pool_health: {
    total_nodes: 1200,
    healthy_nodes: 1080,
    degraded_nodes: 45,
    health_rate_pct: 90,
  },
  share_export: {
    count: 100,
    limit: 100,
    qualified: 420,
    eligible: 1080,
    region_count: 8,
    regions: [
      { code: "hk", label: "香港", count: 24 },
      { code: "jp", label: "日本", count: 22 },
      { code: "sg", label: "新加坡", count: 18 },
      { code: "us", label: "美国", count: 16 },
    ],
  },
  region_count: 14,
  avg_latency_ms: 58.4,
  regions: [
    { code: "hk", label: "香港", total: 320, healthy: 304, health_rate_pct: 95, avg_latency_ms: 36.2 },
    { code: "jp", label: "日本", total: 280, healthy: 252, health_rate_pct: 90, avg_latency_ms: 52.8 },
    { code: "sg", label: "新加坡", total: 210, healthy: 189, health_rate_pct: 90, avg_latency_ms: 48.1 },
  ],
  egress_mix: [
    { key: "clash_proxy", label: "动态双栈精选", count: 1080 },
    { key: "direct_vps", label: "自建专线直出", count: 80 },
    { key: "residential", label: "家宽静态", count: 40 },
  ],
  local_sync: {
    status: "fresh",
    count: 100,
    limit: 100,
    share_node_count: 108,
  },
};

function mockClipboard() {
  const writeText = vi.fn().mockResolvedValue(undefined);
  Object.defineProperty(navigator, "clipboard", {
    configurable: true,
    writable: true,
    value: { writeText },
  });
  return writeText;
}

beforeEach(() => {
  window.history.replaceState(null, "", "/");
  vi.spyOn(HTMLFormElement.prototype, "submit").mockImplementation(() => undefined);
});

describe("1. All 10 Pages Render Cleanly & Interactive Flows", () => {
  describe("LandingPage", () => {
    const baseLanding: Omit<Extract<PageBootstrap, { page: "landing" }>, "role"> = {
      page: "landing",
      logoutCsrf: "csrf-landing",
      nodeCount: 18,
      regions: [
        { region: "香港", count: 6 },
        { region: "日本", count: 8 },
        { region: "新加坡", count: 4 },
      ],
      clients: ["Clash Verge Rev", "FlClash", "Shadowrocket"],
      formatCount: 5,
    };

    it("renders anon landing in PublicShell with flagship hero stage, region matrix, client ecosystem, /login & /docs CTAs, and strict anon isolation", async () => {
      const user = userEvent.setup();
      const assignSpy = vi.fn();
      vi.stubGlobal("location", { ...window.location, assign: assignSpy });

      render(<App bootstrap={{ ...baseLanding, role: "anon" }} />);

      // PublicShell top Navbar + FooterSection, NO 248px sidebar
      expect(document.querySelector("[data-side-nav]")).not.toBeInTheDocument();
      expect(document.querySelector("header nav")).toBeInTheDocument();
      expect(document.querySelector("footer")).toBeInTheDocument();

      // Flagship hero stage & 3D Globe
      const heroStage = document.querySelector("[data-hero-stage]") as HTMLElement;
      expect(heroStage).toBeInTheDocument();
      expect(heroStage.querySelector("[data-clash-globe]")).toBeInTheDocument();
      expect(within(heroStage).getByText("全球节点拓扑地球")).toBeInTheDocument();
      expect(screen.getByRole("heading", { level: 1 })).toHaveTextContent(
        /私有节点矩阵.*逐字节同步交付/
      );
      expect(
        screen.getByText(/受邀制节点订阅，配置下载与节点现状都在统一控制台内闭环管理/)
      ).toBeInTheDocument();

      // Absent for anon (strict security assertions)
      expect(document.querySelectorAll('a[href="/clients"]').length).toBe(0);
      expect(screen.queryByText("进入用户中心")).not.toBeInTheDocument();
      expect(document.body.textContent).not.toMatch(/mango-share/i);

      // /login & /docs & /ippool CTAs + nav link + invite hint
      const loginCta = within(heroStage).getByRole("button", { name: "立即登录" });
      const docsCta = within(heroStage).getByRole("button", { name: "接入文档" });
      const showcaseCta = within(heroStage).getByRole("button", { name: "查看实时数据看板" });
      expect(loginCta).toBeInTheDocument();
      expect(docsCta).toBeInTheDocument();
      expect(showcaseCta).toBeInTheDocument();
      expect(document.querySelector('header a[href="/login"]')).toBeInTheDocument();
      expect(document.querySelector('header a[href="/ippool"]')).toBeInTheDocument();
      expect(document.querySelector('footer a[href="/ippool"]')).toBeInTheDocument();
      expect(document.querySelectorAll('a[href="/admin"]').length).toBe(0);
      expect(screen.getByText("未获取受邀账号？联系分享者获取登录凭据。")).toBeInTheDocument();

      await user.click(loginCta);
      expect(assignSpy).toHaveBeenCalledWith("/login");
      await user.click(docsCta);
      expect(assignSpy).toHaveBeenCalledWith("/docs");
      await user.click(showcaseCta);
      expect(assignSpy).toHaveBeenCalledWith("/ippool");

      // Region matrix, live topology overview & client ecosystem
      const regionsSection = document.getElementById("regions") as HTMLElement;
      expect(regionsSection).toBeInTheDocument();
      expect(within(regionsSection).getByText("覆盖地区与节点分布矩阵")).toBeInTheDocument();
      expect(within(regionsSection).getByText("实时订阅拓扑概览")).toBeInTheDocument();
      expect(regionsSection.querySelector("[data-globe-section]")).toBeInTheDocument();
      expect(regionsSection.querySelector("[data-clash-globe]")).not.toBeInTheDocument();
      expect(within(regionsSection).getAllByText("香港").length).toBeGreaterThanOrEqual(1);
      expect(within(regionsSection).getAllByText("日本").length).toBeGreaterThanOrEqual(1);
      expect(within(regionsSection).getAllByText("新加坡").length).toBeGreaterThanOrEqual(1);

      const logoCloud = document.querySelector("[data-logocloud]") as HTMLElement;
      expect(logoCloud).toBeInTheDocument();
      expect(within(logoCloud).getByText("Clash Verge Rev")).toBeInTheDocument();
      expect(within(logoCloud).getByText("FlClash")).toBeInTheDocument();
      expect(within(logoCloud).getByText("Shadowrocket")).toBeInTheDocument();

      // StatsBand, Stepper, BentoFeatureGrid (UiIcons, zero emojis)
      expect(document.querySelector("[data-stats-band]")).toBeInTheDocument();
      expect(screen.getByText("受邀接入流程")).toBeInTheDocument();
      expect(screen.getByText("账号登录")).toBeInTheDocument();

      const bentoGrid = document.querySelector("[data-bento-grid]") as HTMLElement;
      expect(bentoGrid).toBeInTheDocument();
      expect(bentoGrid.querySelectorAll("[data-bento-icon] svg").length).toBe(4);
      expect(bentoGrid.textContent).not.toMatch(/[\u{1F300}-\u{1FAFF}\u{2600}-\u{27BF}]/u);
    });

    it("renders user landing with PublicShell top nav & footer links (/dashboard, /nodes, /clients, /docs) and working CTAs", async () => {
      const user = userEvent.setup();
      const assignSpy = vi.fn();
      vi.stubGlobal("location", { ...window.location, assign: assignSpy });

      render(<App bootstrap={{ ...baseLanding, role: "user" }} />);

      expect(document.querySelector("[data-side-nav]")).not.toBeInTheDocument();
      const heroStage = document.querySelector("[data-hero-stage]") as HTMLElement;
      expect(heroStage).toBeInTheDocument();

      const primaryCta = within(heroStage).getByRole("button", { name: "进入用户中心" });
      const docsCta = within(heroStage).getByRole("button", { name: "接入文档" });
      expect(primaryCta).toBeInTheDocument();
      expect(docsCta).toBeInTheDocument();
      expect(heroStage.querySelector('a[href="/clients"]')).toHaveTextContent("下载客户端");
      expect(heroStage.querySelector('a[href="/nodes"]')).toHaveTextContent("节点现状");

      expect(document.querySelector('header nav a[href="/dashboard"]')).toBeInTheDocument();
      expect(document.querySelector('header nav a[href="/nodes"]')).toBeInTheDocument();
      expect(document.querySelector('header nav a[href="/clients"]')).toBeInTheDocument();
      expect(document.querySelector('header nav a[href="/docs"]')).toBeInTheDocument();
      expect(document.querySelector('footer a[href="/dashboard"]')).toBeInTheDocument();
      expect(document.querySelector('footer a[href="/nodes"]')).toBeInTheDocument();
      expect(document.querySelector('footer a[href="/clients"]')).toBeInTheDocument();
      expect(document.querySelector('footer a[href="/docs"]')).toBeInTheDocument();

      await user.click(primaryCta);
      expect(assignSpy).toHaveBeenCalledWith("/dashboard");
      await user.click(docsCta);
      expect(assignSpy).toHaveBeenCalledWith("/docs");
    });

    it("renders admin landing with /dashboard, /nodes, /clients, and admin nav/footer routes", async () => {
      const user = userEvent.setup();
      const assignSpy = vi.fn();
      vi.stubGlobal("location", { ...window.location, assign: assignSpy });

      render(<App bootstrap={{ ...baseLanding, role: "admin" }} />);

      const heroStage = document.querySelector("[data-hero-stage]") as HTMLElement;
      const primaryCta = within(heroStage).getByRole("button", { name: "进入用户中心" });
      expect(primaryCta).toBeInTheDocument();
      expect(within(heroStage).getByRole("button", { name: "接入文档" })).toBeInTheDocument();
      expect(document.querySelector('header nav a[href="/dashboard"]')).toBeInTheDocument();
      expect(document.querySelector('header nav a[href="/nodes"]')).toBeInTheDocument();
      expect(document.querySelector('header nav a[href="/clients"]')).toBeInTheDocument();
      expect(document.querySelector('header nav a[href="/admin"]')).toBeInTheDocument();
      expect(document.querySelector('header nav a[href="/admin?tab=showcase"]')).toBeInTheDocument();
      expect(document.querySelector('footer a[href="/admin"]')).toBeInTheDocument();
      expect(document.querySelector('footer a[href="/admin?tab=showcase"]')).toBeInTheDocument();
      expect(document.querySelector('footer a[href="/admin?tab=overview"]')).toBeInTheDocument();
      expect(document.querySelector('footer a[href="/admin/audit"]')).toBeInTheDocument();
      expect(screen.getAllByText("管理中心").length).toBeGreaterThanOrEqual(1);

      await user.click(within(heroStage).getByRole("button", { name: "查看实时数据看板" }));
      expect(assignSpy).toHaveBeenCalledWith("/admin?tab=showcase");

      await user.click(primaryCta);
      expect(assignSpy).toHaveBeenCalledWith("/dashboard");
    });

    it("renders ClashNodeGlobe with atlas/routing math, syncs region selection with matrix cards, and preserves anon guard", async () => {
      const user = userEvent.setup();

      // 1. World atlas & geo engine unit invariants
      const atlas = decodeWorldAtlas();
      expect(atlas.length).toBe(ATLAS_WIDTH * ATLAS_HEIGHT);
      expect(atlas.includes(0)).toBe(true);
      expect(atlas.includes(1)).toBe(true);
      expect(atlas.includes(ATLAS_COUNTRY_IDS.US)).toBe(true);
      expect(atlas.includes(ATLAS_COUNTRY_IDS.JP)).toBe(true);
      expect(atlas.includes(ATLAS_COUNTRY_IDS.CN)).toBe(true);
      expect(atlas.includes(ATLAS_COUNTRY_IDS.CH)).toBe(true);
      expect(atlas.includes(ATLAS_COUNTRY_IDS.VN)).toBe(true);

      const partitioned = partitionLandingRegions(
        [
          { region: "香港", count: 19 },
          { region: "美国", count: 26 },
          { region: "专用线路", count: 1 },
          { region: "其他", count: 41 },
        ],
        87
      );
      expect(partitioned.mapped.map((r) => r.region)).toEqual(["香港", "美国"]);
      expect(partitioned.unmapped.map((r) => r.region)).toEqual(["专用线路", "其他"]);
      expect(partitioned.mappedNodeCount + partitioned.unmappedNodeCount).toBe(87);
      const arcs = buildClashRoutingArcs(partitioned.mapped);
      expect(arcs.length).toBe(1);
      expect(arcs[0].from.region).toBe("香港");
      expect(arcs[0].to.region).toBe("美国");

      const front = projectLatLon(114.17, 22.32, 114.17, 22.32);
      const back = projectLatLon(-65.83, -22.32, 114.17, 22.32);
      expect(front.visible).toBe(true);
      expect(back.visible).toBe(false);

      // 2. Interactive ClashGlobeSection on anon LandingPage
      render(
        <App
          bootstrap={{
            page: "landing",
            role: "anon",
            logoutCsrf: "",
            nodeCount: 87,
            regions: [
              { region: "其他", count: 41 },
              { region: "美国", count: 26 },
              { region: "香港", count: 19 },
              { region: "专用线路", count: 1 },
            ],
            clients: ["Clash / Mihomo", "Sing-Box"],
            formatCount: 5,
          }}
        />
      );

      const globeSection = document.querySelector("[data-globe-section]") as HTMLElement;
      expect(globeSection).toBeInTheDocument();
      expect(document.querySelector("[data-clash-globe]")).toBeInTheDocument();
      expect(within(globeSection).getByText("专用线路 · 1")).toBeInTheDocument();
      expect(within(globeSection).getByText("其他 · 41")).toBeInTheDocument();

      // Switch region via pill button
      const hkBtn = globeSection.querySelector('[data-globe-region-btn="香港"]') as HTMLButtonElement;
      await user.click(hkBtn);
      expect(hkBtn).toHaveAttribute("aria-pressed", "true");
      const inspector = globeSection.querySelector("[data-globe-inspector]") as HTMLElement;
      expect(inspector).toHaveTextContent("香港");
      expect(inspector).toHaveTextContent("19 个可用节点");
      expect(within(inspector).getByRole("link", { name: "登录查看实时延迟" })).toHaveAttribute(
        "href",
        "/login"
      );

      // Click 欧美节点 focus preset
      await user.click(within(globeSection).getByRole("radio", { name: "欧美节点" }));
      expect(globeSection.querySelector('[data-globe-region-btn="美国"]')).toBeInTheDocument();
      expect(globeSection.querySelector('[data-globe-region-btn="香港"]')).not.toBeInTheDocument();

      // Click back to 全部地区, pause spin & toggle arcs
      await user.click(within(globeSection).getByRole("radio", { name: "全部地区" }));
      const pauseBtn = screen.getByRole("button", { name: "暂停自转" });
      await user.click(pauseBtn);
      expect(screen.getByRole("button", { name: "继续自转" })).toHaveAttribute("aria-pressed", "true");
      const arcsBtn = screen.getByRole("button", { name: "隐藏路由连线" });
      await user.click(arcsBtn);
      expect(screen.getByRole("button", { name: "显示路由连线" })).toHaveAttribute("aria-pressed", "false");

      // Strict anon isolation preserved inside globe section
      expect(document.querySelectorAll('a[href="/clients"]').length).toBe(0);
      expect(screen.queryByText("进入用户中心")).not.toBeInTheDocument();
      expect(document.body.textContent).not.toMatch(/mango-share/i);
    });

    it("links ClashGlobeSection inspector to /nodes?q=<region> when authenticated", async () => {
      const user = userEvent.setup();

      render(
        <App
          bootstrap={{
            page: "landing",
            role: "user",
            logoutCsrf: "csrf",
            nodeCount: 45,
            regions: [
              { region: "香港", count: 19 },
              { region: "日本", count: 26 },
            ],
            clients: ["Clash / Mihomo"],
            formatCount: 5,
          }}
        />
      );

      const globeSection = document.querySelector("[data-globe-section]") as HTMLElement;
      const jpBtn = globeSection.querySelector('[data-globe-region-btn="日本"]') as HTMLButtonElement;
      await user.click(jpBtn);
      const inspector = globeSection.querySelector("[data-globe-inspector]") as HTMLElement;
      expect(within(inspector).getByRole("link", { name: "查看实时节点延迟" })).toHaveAttribute(
        "href",
        `/nodes?q=${encodeURIComponent("日本")}`
      );
    });

    it("restarts ClashNodeGlobe animation loop after pausing on resume or rotate controls", async () => {
      const user = userEvent.setup();
      const noop = () => undefined;
      const mockCtx = new Proxy(
        {
          save: noop,
          restore: noop,
          setTransform: noop,
          clearRect: noop,
          beginPath: noop,
          closePath: noop,
          arc: noop,
          moveTo: noop,
          lineTo: noop,
          quadraticCurveTo: noop,
          fill: noop,
          stroke: noop,
          fillText: noop,
          setLineDash: noop,
          measureText: (t: string) => ({ width: t.length * 6 }),
          createRadialGradient: () => ({ addColorStop: noop }),
          createLinearGradient: () => ({ addColorStop: noop }),
          canvas: { width: 420, height: 420, dataset: {} },
        },
        { get: (target, prop) => (prop in target ? (target as Record<string | symbol, unknown>)[prop] : noop) }
      );
      vi.spyOn(HTMLCanvasElement.prototype, "getContext").mockReturnValue(
        mockCtx as unknown as CanvasRenderingContext2D
      );
      let rafSeq = 0;
      const rafState = { queued: null as FrameRequestCallback | null };
      const rafSpy = vi.spyOn(window, "requestAnimationFrame").mockImplementation((cb) => {
        rafSeq += 1;
        rafState.queued = cb;
        return rafSeq;
      });
      vi.spyOn(window, "cancelAnimationFrame").mockImplementation(() => {
        rafState.queued = null;
      });

      const { mapped } = partitionLandingRegions([
        { region: "日本", count: 12 },
        { region: "美国", count: 8 },
      ], 20);
      render(
        <ClashNodeGlobe
          mappedRegions={mapped}
          selectedRegion="日本"
          hoveredRegion={null}
          showArcs
          onSelect={noop}
          onHover={noop}
        />
      );

      // Pause globe spin -> RAF stops scheduling new animation loops
      await user.click(screen.getByRole("button", { name: "暂停自转" }));
      expect(rafState.queued).toBeNull();
      rafSpy.mockClear();

      // Rotate while paused: targetRef transition must re-enter requestAnimationFrame
      await user.click(screen.getByRole("button", { name: "向右旋转地球" }));
      expect(rafSpy).toHaveBeenCalledTimes(1);

      // Let the finite target transition settle until RAF goes idle (queued === null)
      for (let i = 0; i < 40 && rafState.queued; i += 1) {
        const cb = rafState.queued;
        rafState.queued = null;
        cb((i + 1) * 80);
      }
      expect(rafState.queued).toBeNull();

      // Resume continuous spin from idle: must re-enter requestAnimationFrame
      rafSpy.mockClear();
      await user.click(screen.getByRole("button", { name: "继续自转" }));
      expect(rafSpy).toHaveBeenCalledTimes(1);
    });

    it("enriches StatsBand with real poolShowcase health & latency when poolShowcase is reachable", () => {
      render(
        <App
          bootstrap={{
            ...baseLanding,
            role: "anon",
            poolShowcase: SAMPLE_POOL_SHOWCASE,
          }}
        />
      );

      const band = document.querySelector("[data-stats-band]") as HTMLElement;
      expect(band).toBeInTheDocument();
      expect(band).toHaveTextContent("全池健康出口");
      expect(band).toHaveTextContent("底池容量 1200 · 健康率 90%");
      expect(band).toHaveTextContent("Clash 精选出口 100 / 100");
      expect(band).toHaveTextContent("全池平均探测延迟 58 ms");
      expect(band).toHaveTextContent("Clash / Sing-Box / Surge / QX / URI");
      expect(band).not.toHaveTextContent("款客户端");

      const howItWorks = document.getElementById("how-it-works") as HTMLElement;
      expect(howItWorks).toBeInTheDocument();
      expect(howItWorks.className).not.toContain("mc-section-lazy");
    });
  });

  describe("LoginPage", () => {
    it("renders login form with csrf, error banner, username/password fields, and no theme toggle or /clients", () => {
      render(
        <App
          bootstrap={{
            page: "login",
            csrf: "login-csrf-token",
            error: "用户名或密码错误",
            username: "alice",
            brandName: "mango-connect",
          }}
        />
      );

      const form = document.querySelector('form[method="post"][action="/login"]');
      expect(form).toBeInTheDocument();

      const csrfInput = form?.querySelector('input[name="csrf"]') as HTMLInputElement;
      expect(csrfInput).toBeInTheDocument();
      expect(csrfInput.value).toBe("login-csrf-token");

      expect(screen.getByText("无法登录")).toBeInTheDocument();
      expect(screen.getByText("用户名或密码错误")).toBeInTheDocument();

      const usernameInput = document.getElementById("f-user") as HTMLInputElement;
      const passwordInput = document.getElementById("f-pass") as HTMLInputElement;
      expect(usernameInput).toBeInTheDocument();
      expect(usernameInput).toHaveAttribute("name", "username");
      expect(usernameInput.value).toBe("alice");
      expect(passwordInput).toBeInTheDocument();
      expect(passwordInput).toHaveAttribute("name", "password");
      expect(passwordInput.type).toBe("password");

      expect(screen.getByText(/受邀制私有节点订阅 · 3x-ui 逐字节对齐/)).toBeInTheDocument();
      expect(document.querySelector('[data-mode="dark"]')).not.toBeInTheDocument();
      expect(document.querySelector('a[href="/clients"]')).not.toBeInTheDocument();
    });

    it("disables the submit button after the first login submission", async () => {
      const user = userEvent.setup();
      render(
        <App
          bootstrap={{
            page: "login",
            csrf: "login-csrf-token",
            error: "",
            username: "",
            brandName: "mango-connect",
          }}
        />
      );

      await user.type(document.getElementById("f-user") as HTMLInputElement, "alice");
      await user.type(document.getElementById("f-pass") as HTMLInputElement, "password");
      const button = screen.getByRole("button", { name: "登录" });
      await user.click(button);
      expect(button).toBeDisabled();
      expect(button).toHaveAttribute("aria-busy", "true");
      expect(button).toHaveTextContent("正在登录…");
    });
  });

  describe("DashboardPage", () => {
    const dashboardData: Extract<PageBootstrap, { page: "dashboard" }> = {
      page: "dashboard",
      role: "user",
      logoutCsrf: "logout-csrf",
      csrf: "dash-csrf",
      user: {
        id: "u-1",
        username: "alice",
        role: "user",
        status: "active",
        quotaBytes: 100 * 1024 ** 3,
        usedBytes: 25 * 1024 ** 3,
        expireTs: Math.floor(Date.now() / 1000) + 20 * 86400,
        cycleStart: Math.floor(Date.now() / 1000) - 10 * 86400,
        resetDay: 1,
        email: "alice@example.test",
      },
      statusReason: "",
      subUrl: "https://sub.example.test/sub/tok123",
      subKind: "token",
      exportUrl: "/sub/download",
      clientLinks: SAMPLE_CLIENT_LINKS,
      qrTargets: SEVEN_QR_TARGETS,
      nodeCount: 16,
      lastUsed: Math.floor(Date.now() / 1000) - 3600,
      cycleStart: Math.floor(Date.now() / 1000) - 10 * 86400,
      nextReset: "2026-06-01",
      resetDay: 1,
      msg: "",
      err: "",
    };

    it("renders ProfileHeader, 4 StatCards, UsageMeter + ActivityRings, ResourceList, OnboardingChecklist, single LiquidGlass with flat QrImportCard, regen ConfirmDialog, and password form", async () => {
      const user = userEvent.setup();
      const writeText = mockClipboard();

      render(<App bootstrap={dashboardData} />);

      // ProfileHeader (username, role/status tags, shortcut links, no h-24 cover or -mt-8 overlap)
      const profileHeading = screen.getByRole("heading", { level: 1, name: "alice" });
      expect(profileHeading).toBeInTheDocument();
      const profileCard = profileHeading.closest(".rounded-2xl") as HTMLElement;
      expect(profileCard).toBeInTheDocument();
      expect(profileCard.querySelector(".h-24")).not.toBeInTheDocument();
      expect(profileCard.querySelector(".-mt-8")).not.toBeInTheDocument();
      expect(profileCard.innerHTML).not.toMatch(/\bh-24\b|-mt-8/);
      expect(screen.getByText("成员")).toBeInTheDocument();
      expect(screen.getByText("免费版")).toBeInTheDocument();
      expect(screen.getAllByText("状态正常").length).toBeGreaterThanOrEqual(1);
      const shortcutNav = screen.getByRole("navigation", { name: "快捷入口" });
      expect(shortcutNav.querySelector('a[href="/ippool"]')).toBeInTheDocument();
      expect(shortcutNav.querySelector('a[href="/dashboard/usage"]')).toBeInTheDocument();
      expect(shortcutNav.querySelector('a[href="/nodes"]')).toBeInTheDocument();

      // Standby showcase panel rendered cleanly when poolShowcase is absent
      const standbyShowcase = document.querySelector("[data-showcase-standby]") as HTMLElement;
      expect(standbyShowcase).toBeInTheDocument();
      expect(within(standbyShowcase).getByRole("link", { name: "节点现状" })).toHaveAttribute("href", "/nodes");
      expect(within(standbyShowcase).getByRole("link", { name: "打开数据看板" })).toHaveAttribute("href", "/ippool");

      // 4 StatCards + UsageMeter + ActivityRings
      expect(screen.getByText("本期用量")).toBeInTheDocument();
      expect(screen.getByText("到期时间")).toBeInTheDocument();
      expect(screen.getByText("下次重置")).toBeInTheDocument();
      expect(screen.getAllByText(/分享节点/).length).toBeGreaterThanOrEqual(2);
      expect(screen.getByText("本期流量配额")).toBeInTheDocument();

      const activityRings = document.querySelector("[data-activity-rings]") as HTMLElement;
      expect(activityRings).toBeInTheDocument();
      expect(within(activityRings).getByText("本期已用流量")).toBeInTheDocument();
      expect(within(activityRings).getByText("当月周期进度")).toBeInTheDocument();
      expect(within(activityRings).getByText("分享节点覆盖")).toBeInTheDocument();
      expect(within(activityRings).getByText("可用节点")).toBeInTheDocument();
      expect(within(activityRings).queryByText("100%")).not.toBeInTheDocument();

      // ResourceList format downloads (?fmt=) + Download yml + client links
      const resourceList = document.querySelector("[data-resource-list]") as HTMLElement;
      expect(resourceList).toBeInTheDocument();
      expect(within(resourceList).getByText("Sing-Box JSON")).toBeInTheDocument();
      expect(document.querySelector('a[href="/sub/download?fmt=singbox"]')).toBeInTheDocument();
      expect(document.querySelector('a[href="/sub/download?fmt=surge"]')).toBeInTheDocument();
      expect(document.querySelector('a[href="/sub/download?fmt=qx"]')).toBeInTheDocument();
      expect(document.querySelector('a[href="/sub/download?fmt=uri"]')).toBeInTheDocument();

      const downloadLink = document.querySelector('a[href="/sub/download"]');
      expect(downloadLink).toBeInTheDocument();
      expect(downloadLink).toHaveTextContent("下载 yml");
      expect(screen.getByText("Clash Verge Rev")).toBeInTheDocument();

      // OnboardingChecklist
      expect(screen.getByText("快速上手指南")).toBeInTheDocument();
      expect(screen.getByText("安装客户端")).toBeInTheDocument();
      expect(screen.getByText("导入订阅链接")).toBeInTheDocument();
      expect(screen.getByText("验证节点连通性")).toBeInTheDocument();

      // Single LiquidGlass around #sub-url & flat QrImportCard (no nested glass!)
      const glassPanes = document.querySelectorAll(".liquid-glass-pane");
      expect(glassPanes.length).toBe(1);
      const subUrlInput = document.getElementById("sub-url") as HTMLInputElement;
      expect(subUrlInput).toBeInTheDocument();
      expect(subUrlInput).toHaveAttribute("readonly");
      expect(subUrlInput.value).toBe("https://sub.example.test/sub/tok123");
      expect(glassPanes[0].contains(subUrlInput)).toBe(true);

      const qrBox = document.querySelector("[data-qr-box]") as HTMLElement;
      expect(qrBox).toBeInTheDocument();
      expect(glassPanes[0].contains(qrBox)).toBe(true);
      expect(qrBox.querySelectorAll(".liquid-glass-pane").length).toBe(0);

      const copyBtn = screen.getByRole("button", { name: "复制" });
      await user.click(copyBtn);
      expect(writeText).toHaveBeenCalledWith("https://sub.example.test/sub/tok123");
      expect(await screen.findByText("订阅链接已复制")).toBeInTheDocument();

      // 7 QR targets
      expect(document.querySelectorAll("[data-qr-tab]").length).toBe(7);

      // ConfirmDialog on reset token + submits form
      const submitSpy = vi.spyOn(HTMLFormElement.prototype, "submit");
      await user.click(screen.getByRole("button", { name: "重置订阅链接" }));
      const dialog = screen.getByRole("dialog", { name: "确认重置订阅链接？" });
      expect(dialog).toBeInTheDocument();

      await user.click(within(dialog).getByRole("button", { name: "确认重置" }));
      expect(submitSpy).toHaveBeenCalledTimes(1);

      // Password change form
      const pwForm = document.querySelector('form[method="post"][action="/dashboard/password"]');
      expect(pwForm).toBeInTheDocument();
      expect(pwForm?.querySelector('input[name="old_password"]')).toBeInTheDocument();
      expect(pwForm?.querySelector('input[name="new_password"]')).toBeInTheDocument();
    });

    it("renders unlimited quota (quotaBytes=0, usedBytes=15_000_000_000) with real used bytes, 无限流量, zero 19 GB / 100% fabrication, /sub/download?fmt= links, QrImportCard, and clean ProfileHeader", () => {
      render(
        <App
          bootstrap={{
            ...dashboardData,
            user: {
              ...dashboardData.user,
              quotaBytes: 0,
              usedBytes: 15_000_000_000,
            },
          }}
        />
      );

      // Unlimited quota labels & real formatted bytes (15_000_000_000 / 1024^3 = 13.97 -> "14.0 GB")
      expect(screen.getAllByText(/无限流量/).length).toBeGreaterThanOrEqual(2);
      expect(screen.getByText("14.0 GB")).toBeInTheDocument();
      expect(screen.getByText(/已用 14\.0 GB · 无限流量配额/)).toBeInTheDocument();

      // Never fabricated "19 GB" or fabricated "100%" on node/quota rings
      expect(document.body.textContent).not.toContain("19 GB");
      const activityRings = document.querySelector("[data-activity-rings]") as HTMLElement;
      expect(activityRings).toBeInTheDocument();
      expect(within(activityRings).getByText("无限流量")).toBeInTheDocument();
      expect(within(activityRings).getByText("可用节点")).toBeInTheDocument();
      expect(within(activityRings).getByText("13.97")).toBeInTheDocument();
      expect(within(activityRings).queryByText("100%")).not.toBeInTheDocument();
      expect(document.body.textContent).not.toContain("100%");

      // /sub/download?fmt= links & QrImportCard
      expect(document.querySelector('a[href="/sub/download?fmt=singbox"]')).toBeInTheDocument();
      expect(document.querySelector('a[href="/sub/download?fmt=surge"]')).toBeInTheDocument();
      expect(document.querySelector('a[href="/sub/download?fmt=qx"]')).toBeInTheDocument();
      expect(document.querySelector('a[href="/sub/download?fmt=uri"]')).toBeInTheDocument();
      expect(document.querySelector("[data-qr-box]")).toBeInTheDocument();
      expect(document.body.innerHTML).not.toContain("?target=");

      // ProfileHeader has no overlapping h-24 cover or -mt-8 avatar bisection
      const profileHeading = screen.getByRole("heading", { level: 1, name: "alice" });
      const profileCard = profileHeading.closest(".rounded-2xl") as HTMLElement;
      expect(profileCard).toBeInTheDocument();
      expect(profileCard.querySelector(".h-24")).not.toBeInTheDocument();
      expect(profileCard.querySelector(".-mt-8")).not.toBeInTheDocument();
      expect(profileCard.innerHTML).not.toMatch(/\bh-24\b|-mt-8/);
    });

    it("renders DashboardPoolShowcasePanel with real poolShowcase metrics for member & admin shortcuts", () => {
      const { rerender } = render(
        <App
          bootstrap={{
            ...dashboardData,
            role: "user",
            poolShowcase: SAMPLE_POOL_SHOWCASE,
          }}
        />
      );

      const panel = document.querySelector("[data-dashboard-pool-showcase]") as HTMLElement;
      expect(panel).toBeInTheDocument();
      expect(within(panel).getByText("引擎在线")).toBeInTheDocument();
      expect(within(panel).getByText("全局 IP-Pool 引擎")).toBeInTheDocument();
      expect(within(panel).getByText("1080 / 1200")).toBeInTheDocument();
      expect(within(panel).getByText("100 / 100")).toBeInTheDocument();
      expect(within(panel).getByText("58 ms")).toBeInTheDocument();
      expect(panel.querySelector('a[href="/ippool"]')).toBeInTheDocument();
      expect(panel.querySelector('a[href="/admin?tab=overview"]')).not.toBeInTheDocument();
      expect(panel.querySelector("[data-target-gauge]")).toBeInTheDocument();
      expect(panel.querySelector("[data-segment-breakdown]")).toBeInTheDocument();
      // Keeps single LiquidGlass pane on DashboardPage
      expect(document.querySelectorAll(".liquid-glass-pane").length).toBe(1);

      rerender(
        <App
          bootstrap={{
            ...dashboardData,
            role: "admin",
            user: { ...dashboardData.user, role: "admin" },
            poolShowcase: SAMPLE_POOL_SHOWCASE,
          }}
        />
      );
      const adminPanel = document.querySelector("[data-dashboard-pool-showcase]") as HTMLElement;
      expect(adminPanel.querySelector('a[href="/admin?tab=overview"]')).toBeInTheDocument();
      expect(adminPanel.querySelector('a[href="/admin?tab=showcase"]')).toBeInTheDocument();
      expect(adminPanel.querySelector('a[href="/ippool"]')).not.toBeInTheDocument();
      const shortcutNav = screen.getByRole("navigation", { name: "快捷入口" });
      expect(shortcutNav.querySelector('a[href="/admin?tab=overview"]')).toBeInTheDocument();
      expect(shortcutNav.querySelector('a[href="/admin?tab=showcase"]')).toBeInTheDocument();
    });
  });

  describe("RevealPage", () => {
    it("renders single PageHeader with back=/dashboard (返回用户中心), Stepper, single outer LiquidGlass, reveal-url, reveal-copy, QrImportCard, and ClientImportTiles", async () => {
      const user = userEvent.setup();
      const writeText = mockClipboard();
      const assignSpy = vi.fn();
      vi.stubGlobal("location", { ...window.location, assign: assignSpy });

      render(
        <App
          bootstrap={{
            page: "reveal",
            role: "user",
            logoutCsrf: "logout-csrf",
            url: "https://sub.example.test/sub/new-token-xyz",
            back: "/dashboard",
            titleNote: "新令牌",
            clientLinks: SAMPLE_CLIENT_LINKS,
            qrTargets: SEVEN_QR_TARGETS,
          }}
        />
      );

      expect(document.querySelectorAll("[data-page-header]").length).toBe(1);
      const backBtn = screen.getByRole("button", { name: "返回用户中心" });
      expect(backBtn).toBeInTheDocument();
      expect(screen.queryByRole("button", { name: "返回管理后台" })).not.toBeInTheDocument();

      expect(screen.getByText("链接已生成")).toBeInTheDocument();
      expect(screen.getByText("复制或扫码导入")).toBeInTheDocument();
      expect(screen.getByText("在客户端刷新节点")).toBeInTheDocument();

      const glassPanes = document.querySelectorAll(".liquid-glass-pane");
      expect(glassPanes.length).toBe(1);

      const revealInput = document.getElementById("reveal-url") as HTMLInputElement;
      expect(revealInput).toBeInTheDocument();
      expect(revealInput).toHaveAttribute("readonly");
      expect(revealInput.value).toBe("https://sub.example.test/sub/new-token-xyz");
      expect(glassPanes[0].contains(revealInput)).toBe(true);

      const copyBtn = document.getElementById("reveal-copy") as HTMLButtonElement;
      expect(copyBtn).toBeInTheDocument();
      expect(glassPanes[0].contains(copyBtn)).toBe(true);
      await user.click(copyBtn);
      expect(writeText).toHaveBeenCalledWith("https://sub.example.test/sub/new-token-xyz");
      expect(await screen.findByText("订阅链接已复制")).toBeInTheDocument();

      const qrBox = document.querySelector("[data-qr-box]") as HTMLElement;
      const deepLinks = document.querySelector(".deep-links") as HTMLElement;
      expect(qrBox).toBeInTheDocument();
      expect(glassPanes[0].contains(qrBox)).toBe(true);
      expect(qrBox.querySelectorAll(".liquid-glass-pane").length).toBe(0);
      expect(deepLinks).toBeInTheDocument();
      expect(glassPanes[0].contains(deepLinks)).toBe(true);
      expect(within(deepLinks).getByText("Shadowrocket")).toBeInTheDocument();

      await user.click(backBtn);
      expect(assignSpy).toHaveBeenCalledWith("/dashboard");
    });

    it("renders context-aware back link 返回管理后台 when back=/admin", async () => {
      const user = userEvent.setup();
      const assignSpy = vi.fn();
      vi.stubGlobal("location", { ...window.location, assign: assignSpy });

      render(
        <App
          bootstrap={{
            page: "reveal",
            role: "admin",
            logoutCsrf: "logout-csrf",
            url: "https://sub.example.test/sub/new-token-xyz",
            back: "/admin",
            titleNote: "新令牌",
            clientLinks: SAMPLE_CLIENT_LINKS,
            qrTargets: SEVEN_QR_TARGETS,
          }}
        />
      );

      const backBtn = screen.getByRole("button", { name: "返回管理后台" });
      expect(backBtn).toBeInTheDocument();
      expect(screen.queryByRole("button", { name: "返回用户中心" })).not.toBeInTheDocument();

      await user.click(backBtn);
      expect(assignSpy).toHaveBeenCalledWith("/admin");
    });
  });

  describe("UsagePage", () => {
    const baseUsage: Extract<PageBootstrap, { page: "usage" }> = {
      page: "usage",
      role: "user",
      actorRole: "admin",
      logoutCsrf: "logout-csrf",
      csrf: "usage-csrf",
      isAdmin: true,
      targetName: "alice",
      user: {
        id: "u-1",
        username: "alice",
        role: "user",
        status: "active",
        quotaBytes: 50 * 1024 ** 3,
        usedBytes: 12 * 1024 ** 3,
        expireTs: 0,
        cycleStart: 1700000000,
        resetDay: 1,
      },
      statusReason: "",
      days: 14,
      detail: {
        total: { up: 2 * 1024 ** 3, down: 10 * 1024 ** 3 },
        daily: [
          { date: "2026-05-01", up: 1024 ** 3, down: 4 * 1024 ** 3 },
          { date: "2026-05-02", up: 1024 ** 3, down: 6 * 1024 ** 3 },
        ],
        by_node: [
          { node: "HK-01", up: 1024 ** 3, down: 7 * 1024 ** 3 },
          { node: "JP-02", up: 1024 ** 3, down: 3 * 1024 ** 3 },
        ],
      },
      msg: "",
      err: "",
    };

    it("renders targetName heading without tebi text, charts, sr-only table, admin user switcher, and switches timeframe via fetch", async () => {
      const user = userEvent.setup();
      const fetchMock = vi.fn().mockResolvedValue({
        ok: true,
        json: async () => ({
          ok: true,
          total: { up: 5 * 1024 ** 3, down: 20 * 1024 ** 3 },
          daily: [
            { date: "2026-04-15", up: 2 * 1024 ** 3, down: 8 * 1024 ** 3 },
            { date: "2026-05-01", up: 3 * 1024 ** 3, down: 12 * 1024 ** 3 },
          ],
          by_node: [{ node: "SG-03", up: 5 * 1024 ** 3, down: 20 * 1024 ** 3 }],
        }),
      });
      vi.stubGlobal("fetch", fetchMock);

      render(<App bootstrap={baseUsage} />);

      expect(document.querySelectorAll("[data-page-header]").length).toBe(1);
      expect(screen.getByRole("heading", { level: 1, name: "alice" })).toBeInTheDocument();
      expect(document.body.textContent).not.toMatch(/tebi/i);
      expect(document.body.textContent).not.toMatch(/\b(KiB|MiB|GiB|TiB)\b/);

      // Charts + HabitStreakGrid + RankList + DataTable + accessible daily table
      expect(document.querySelector("[data-metric-line-chart]")).toBeInTheDocument();
      expect(document.querySelector("[data-spend-trend-chart]")).toBeInTheDocument();
      expect(document.querySelector("[data-habit-grid]")).toBeInTheDocument();
      expect(document.querySelector("[data-usage-donut]")).toBeInTheDocument();
      expect(document.querySelector("[data-rank-list]")).toBeInTheDocument();
      expect(screen.getByText("按节点明细")).toBeInTheDocument();

      const srTable = document.querySelector("table.sr-only");
      expect(srTable).toBeInTheDocument();
      expect(srTable).toHaveTextContent("2026-05-01");
      expect(srTable).toHaveTextContent("2026-05-02");

      // Admin user switcher form
      const switcherForm = document.querySelector('form[method="get"][action="/dashboard/usage"]');
      expect(switcherForm).toBeInTheDocument();
      expect(switcherForm?.querySelector('input[name="u"]')).toBeInTheDocument();

      // Single TimeframePicker switching days via fetch
      const pickers = document.querySelectorAll("[data-timeframe-picker]");
      expect(pickers.length).toBe(1);
      const picker = pickers[0] as HTMLElement;
      const preset30 = picker.querySelector('[data-preset="30天"]') as HTMLButtonElement;
      await user.click(preset30);

      await waitFor(() => {
        expect(fetchMock).toHaveBeenCalledWith(
          "/api/usage?days=30&u=alice",
          expect.objectContaining({ credentials: "same-origin" })
        );
      });
      expect(await screen.findByText("近 30 天合计")).toBeInTheDocument();
      expect(screen.getAllByText("SG-03").length).toBeGreaterThan(0);
    });

    it("renders empty states for empty or zero-filled daily/node arrays without tebi or KiB/MiB/GiB units and hides admin switcher when isAdmin is false", () => {
      render(
        <App
          bootstrap={{
            ...baseUsage,
            isAdmin: false,
            actorRole: "user",
            detail: {
              total: { up: 0, down: 0 },
              daily: [
                { date: "2026-05-01", up: 0, down: 0 },
                { date: "2026-05-02", up: 0, down: 0 },
              ],
              by_node: [{ node: "HK-01", up: 0, down: 0 }],
            },
          }}
        />
      );

      expect(screen.getByText("暂无每日流量记录")).toBeInTheDocument();
      expect(screen.getByText("暂无节点流量记录")).toBeInTheDocument();
      expect(document.querySelector("[data-metric-line-chart]")).not.toBeInTheDocument();
      expect(document.querySelector("[data-spend-trend-chart]")).not.toBeInTheDocument();
      expect(document.querySelector("[data-usage-donut]")).not.toBeInTheDocument();
      expect(document.querySelector('form[action="/dashboard/usage"]')).not.toBeInTheDocument();
      expect(document.body.textContent).not.toMatch(/tebi/i);
      expect(document.body.textContent).not.toMatch(/\b(KiB|MiB|GiB|TiB)\b/);
    });
  });

  describe("NodesPage", () => {
    const nodesData: Extract<PageBootstrap, { page: "nodes" }> = {
      page: "nodes",
      role: "user",
      logoutCsrf: "logout-csrf",
      error: "",
      aligned: true,
      alignedAt: "2026-05-01T10:00:00Z",
      nodes: [
        { name: "HK-BGP-01", type: "vless", status: "alive", alive: true, delay: 45, udp: true },
        { name: "JP-Tokyo-02", type: "trojan", status: "suspect", alive: false, delay: 320, fails: 3, udp: false },
        { name: "US-LA-03", type: "vmess", status: "dead", alive: false, delay: null, udp: false },
        { name: "SG-New-04", type: "hysteria2", status: "pending", alive: false, delay: null, udp: true },
      ],
    };

    it("filters by status tabs & search, toggles grid/table view, opens SideDrawer inspector, and refreshes via /nodes/api", async () => {
      const user = userEvent.setup();
      const fetchMock = vi.fn().mockResolvedValue({
        ok: true,
        json: async () => ({
          ok: true,
          nodes: [
            { name: "HK-BGP-01", type: "vless", status: "alive", alive: true, delay: 38, udp: true },
            { name: "JP-Tokyo-02", type: "trojan", status: "alive", alive: true, delay: 95, udp: true },
          ],
          error: null,
        }),
      });
      vi.stubGlobal("fetch", fetchMock);

      render(<App bootstrap={nodesData} />);

      // Single PageHeader & single "节点现状" heading, StatusIndicator, MetricStrip, SegmentBreakdownBars
      expect(document.querySelectorAll("[data-page-header]").length).toBe(1);
      expect(screen.getAllByRole("heading", { name: "节点现状" }).length).toBe(1);
      expect(screen.getByText("部分可用")).toBeInTheDocument();
      expect(document.querySelector("[data-metric-strip]")).toBeInTheDocument();
      expect(document.querySelector("[data-segment-breakdown]")).toBeInTheDocument();

      // Grid initially shows all 4 nodes
      expect(document.getElementById("nodes-grid")).toBeInTheDocument();
      expect(screen.getByText("HK-BGP-01")).toBeInTheDocument();
      expect(screen.getByText("SG-New-04")).toBeInTheDocument();

      // Pill Tabs filtering
      const statusTablist = screen.getByRole("tablist", { name: "按节点状态筛选" });
      await user.click(within(statusTablist).getByRole("tab", { name: /可用/ }));
      expect(screen.getByText("HK-BGP-01")).toBeInTheDocument();
      expect(screen.queryByText("JP-Tokyo-02")).not.toBeInTheDocument();

      await user.click(within(statusTablist).getByRole("tab", { name: /存疑/ }));
      expect(screen.getByText("JP-Tokyo-02")).toBeInTheDocument();

      await user.click(within(statusTablist).getByRole("tab", { name: /死亡/ }));
      expect(screen.getByText("US-LA-03")).toBeInTheDocument();

      await user.click(within(statusTablist).getByRole("tab", { name: /未探测/ }));
      expect(screen.getByText("SG-New-04")).toBeInTheDocument();

      await user.click(within(statusTablist).getByRole("tab", { name: /全部/ }));

      // Search filtering
      const searchInput = document.querySelector("[data-toolbar-search]") as HTMLInputElement;
      await user.type(searchInput, "Tokyo");
      expect(screen.getByText("JP-Tokyo-02")).toBeInTheDocument();
      expect(screen.queryByText("HK-BGP-01")).not.toBeInTheDocument();

      await user.clear(searchInput);

      // Grid vs Table toggle + DataTable row click opens SideDrawer inspector
      await user.click(document.querySelector('[data-view-mode="list"]') as HTMLElement);
      expect(document.getElementById("nodes-grid")).not.toBeInTheDocument();
      const nodesTable = document.querySelector("table") as HTMLElement;
      expect(nodesTable).toBeInTheDocument();
      const firstBodyRow = nodesTable.querySelector("tbody tr") as HTMLElement;
      expect(firstBodyRow).toBeInTheDocument();
      await user.click(firstBodyRow);
      const tableDrawer = screen.getByRole("dialog", { name: "HK-BGP-01" });
      expect(tableDrawer).toBeInTheDocument();
      await user.click(within(tableDrawer).getByRole("button", { name: "关闭" }));
      expect(screen.queryByRole("dialog", { name: "HK-BGP-01" })).not.toBeInTheDocument();

      await user.click(document.querySelector('[data-view-mode="grid"]') as HTMLElement);
      expect(document.getElementById("nodes-grid")).toBeInTheDocument();

      // Clicking a node opens SideDrawer inspector with EventTagGrid
      await user.click(screen.getByText("HK-BGP-01"));
      const drawer = screen.getByRole("dialog", { name: "HK-BGP-01" });
      expect(drawer).toBeInTheDocument();
      expect(drawer.querySelector("[data-tag-grid]")).toBeInTheDocument();
      expect(within(drawer).getByText("探测策略说明")).toBeInTheDocument();
      await user.click(within(drawer).getByRole("button", { name: "关闭" }));

      // Manual refresh polling /nodes/api + updating counts
      await user.click(screen.getByRole("button", { name: "刷新" }));
      await waitFor(() => {
        expect(fetchMock).toHaveBeenCalledWith(
          "/nodes/api",
          expect.objectContaining({ credentials: "same-origin" })
        );
      });
      expect(await screen.findByText("节点状态已刷新")).toBeInTheDocument();
      expect(within(statusTablist).getByRole("tab", { name: /可用/ })).toHaveTextContent("可用2");
    });

    it("initializes filter from ?q= deep-link with region synonym matching and cleans URL on reset", async () => {
      const user = userEvent.setup();
      const origSearch = window.location.search;
      window.history.replaceState(null, "", `/nodes?q=${encodeURIComponent("日本")}`);
      try {
        render(
          <App
            bootstrap={{
              page: "nodes",
              role: "user",
              logoutCsrf: "logout-csrf",
              nodes: [
                { name: "[ip-pool] aws-tokyo-warp-01", type: "wireguard", status: "alive", delay: 88, fails: 0, udp: true },
                { name: "[tomorin] JP Osaka Oracle IPv6", type: "vless", status: "alive", delay: 112, fails: 0, udp: true },
                { name: "[tomorin] CH BRN Buyvm IPv6", type: "trojan", status: "alive", delay: 185, fails: 0, udp: false },
              ],
              aligned: true,
              alignedAt: "2026-12-08T01:00:00Z",
              error: "",
            }}
          />
        );

        const searchInput = document.querySelector("[data-toolbar-search]") as HTMLInputElement;
        expect(searchInput.value).toBe("日本");
        expect(screen.getByText("[ip-pool] aws-tokyo-warp-01")).toBeInTheDocument();
        expect(screen.getByText("[tomorin] JP Osaka Oracle IPv6")).toBeInTheDocument();
        expect(screen.queryByText("[tomorin] CH BRN Buyvm IPv6")).not.toBeInTheDocument();

        await user.click(screen.getByRole("button", { name: "重置筛选" }));
        expect(searchInput.value).toBe("");
        expect(window.location.search).toBe("");
        expect(screen.getByText("[tomorin] CH BRN Buyvm IPv6")).toBeInTheDocument();
      } finally {
        window.history.replaceState(null, "", origSearch || "/");
      }
    });

    it("matches special-line prefixes (home-*, tebi*) and prevents freebatch -> 法国 false positives", () => {
      expect(matchRegionSearch("[自建] home-nas", "vless", "专用线路")).toBe(true);
      expect(matchRegionSearch("[自建] tebi01-relay", "vless", "专用线路")).toBe(true);
      expect(matchRegionSearch("[自建] 🏠home-win-mesh", "vless", "专用线路")).toBe(true);
      expect(matchRegionSearch("[ip-pool] clash-26805-freebatch-04", "vmess", "法国")).toBe(false);
    });
  });

  describe("ClientsPage", () => {
    const clientsData: Extract<PageBootstrap, { page: "clients" }> = {
      page: "clients",
      role: "user",
      logoutCsrf: "logout-csrf",
      manifest: { generated: 1714560000, apps: { flclash: {} } },
      mirrorEnabled: true,
      device: "android",
      platforms: [
        {
          key: "android",
          label: "Android",
          apps: [
            {
              id: "flclash",
              name: "FlClash",
              recommended: true,
              blurb: "基于 Clash.Meta 内核的多平台客户端",
              fmt: "Clash YAML",
              version: "v0.8.80",
              files: [
                {
                  label: "Android arm64-v8a APK",
                  mirror: {
                    name: "FlClash-arm64.apk",
                    size: 28 * 1024 ** 2,
                    sha256: "abc123def456",
                    url: "/mirror/FlClash-arm64.apk",
                    github_url: "https://github.com/example/flclash/releases/download/v0.8.80/FlClash-arm64.apk",
                  },
                },
              ],
            },
          ],
        },
        {
          key: "ios",
          label: "iOS",
          apps: [
            {
              id: "shadowrocket",
              name: "Shadowrocket",
              recommended: true,
              blurb: "老牌 iOS 规则代理工具",
              fmt: "URI / Clash",
              store: true,
              price: "$2.99",
              url: "https://apps.apple.com/us/app/shadowrocket/id932747118",
            },
          ],
        },
      ],
    };

    it("pins matching device platform, switches platform tabs, renders mirror vs GitHub links, Android guide, and iOS App Store notice", async () => {
      const user = userEvent.setup();
      render(<App bootstrap={clientsData} />);

      // Device match initially selects android & shows tag
      expect(screen.getByText("已按你的设备置顶")).toBeInTheDocument();
      expect(screen.getByText("FlClash")).toBeInTheDocument();
      expect(screen.queryByText("Shadowrocket")).not.toBeInTheDocument();

      // Mirror & GitHub links
      expect(document.querySelector('a[href="/mirror/FlClash-arm64.apk"]')).toHaveTextContent("镜像下载");
      expect(
        document.querySelector('a[href="https://github.com/example/flclash/releases/download/v0.8.80/FlClash-arm64.apk"]')
      ).toHaveTextContent("GitHub");

      // Stepper + McpConnectPanel (uses ?fmt=, zero ?target=, no emojis) + Android guide & iOS App Store notice
      expect(screen.getByText("快速上手流程")).toBeInTheDocument();
      expect(screen.getByText("下载并安装客户端")).toBeInTheDocument();
      const mcpPanel = document.querySelector("[data-mcp-panel]") as HTMLElement;
      expect(mcpPanel).toBeInTheDocument();
      expect(mcpPanel.textContent).not.toMatch(/[\u{1F300}-\u{1FAFF}\u{2600}-\u{27BF}]/u);
      expect(mcpPanel.textContent).toContain("?fmt=clash");

      await user.click(mcpPanel.querySelector('[data-mcp-tab="shadowrocket"]') as HTMLElement);
      expect(mcpPanel.textContent).toContain("?fmt=uri");

      await user.click(mcpPanel.querySelector('[data-mcp-tab="singbox"]') as HTMLElement);
      expect(mcpPanel.textContent).toContain("?fmt=singbox");
      expect(mcpPanel.textContent).toContain("?fmt=surge");
      expect(mcpPanel.textContent).toContain("?fmt=qx");
      expect(document.body.innerHTML).not.toContain("?target=");

      expect(screen.getByText("Android 安装指引")).toBeInTheDocument();
      expect(screen.getByText("iOS 下载提示：需使用非国区 Apple ID")).toBeInTheDocument();

      // Switch segmentation tab to "all" & "ios"
      const group = screen.getByRole("radiogroup", { name: "按操作系统筛选客户端" });
      await user.click(within(group).getByRole("radio", { name: /全部平台/ }));
      expect(screen.getByText("Shadowrocket")).toBeInTheDocument();
      expect(screen.getByText("FlClash")).toBeInTheDocument();

      await user.click(within(group).getByRole("radio", { name: /iOS/ }));
      expect(screen.getByText("Shadowrocket")).toBeInTheDocument();
      expect(screen.queryByText("FlClash")).not.toBeInTheDocument();
    });
  });

  describe("DocsPage", () => {
    const docsData: Extract<PageBootstrap, { page: "docs" }> = {
      page: "docs",
      role: "user",
      logoutCsrf: "logout-csrf",
      sections: [
        {
          key: "sub",
          title: "订阅端点",
          items: [
            { endpoint: "GET /sub/<token>?fmt=clash", description: "导出 Clash / Mihomo YAML 配置" },
          ],
        },
      ],
      apiSpecs: [
        {
          id: "clash",
          title: "Clash / Mihomo YAML",
          method: "GET",
          endpoint: "https://sub.example.test/sub/<token>?fmt=clash",
          params: [{ name: "fmt", type: "string", required: true, description: "目标格式 clash" }],
          responses: [{ status: "200", tone: "success", label: "YAML 配置", schema: "text/yaml", body: "mixed-port: 7890" }],
          languages: [{ id: "cli", label: "CLI", sample: "curl -fsSL https://sub.example.test/sub/tok?fmt=clash" }],
        },
        {
          id: "singbox",
          title: "Sing-Box JSON",
          method: "GET",
          endpoint: "https://sub.example.test/sub/<token>?fmt=singbox",
          params: [{ name: "fmt", type: "string", required: true, description: "目标格式 singbox" }],
          responses: [{ status: "200", tone: "success", label: "JSON 配置", schema: "application/json", body: '{"outbounds":[]}' }],
          languages: [{ id: "cli", label: "CLI", sample: "curl -fsSL https://sub.example.test/sub/tok?fmt=singbox" }],
        },
      ],
    };

    it("renders DocsPageLayout keeping [data-docspage-toc] alongside [data-api-code-path], uses ?fmt= with zero ?target=, and switches ApiReferenceViewer specs without /pets bug", async () => {
      const user = userEvent.setup();
      const writeText = mockClipboard();
      render(<App bootstrap={docsData} />);

      expect(document.querySelector("[data-docspage]")).toBeInTheDocument();
      expect(document.querySelector("[data-docspage-toc]")).toBeInTheDocument();
      expect(document.querySelector("[data-api-code-path]")).toBeInTheDocument();
      expect(document.querySelector("[data-api-code-path]")).toHaveTextContent("/sub/<token>?fmt=clash");
      const toc = screen.getByRole("navigation", { name: "文档目录" });
      expect(within(toc).getByText("订阅端点")).toBeInTheDocument();
      expect(document.querySelector(".endpoint code")).toHaveTextContent(
        "GET /sub/<token>?fmt=clash"
      );
      expect(document.body.innerHTML).not.toContain("?target=");

      // Copy page button works cleanly (no dead buttons)
      const copyPageBtn = document.querySelector("[data-docspage-copy]") as HTMLButtonElement;
      expect(copyPageBtn).toBeInTheDocument();
      await user.click(copyPageBtn);
      expect(writeText).toHaveBeenCalled();

      // Initial ApiReferenceViewer spec
      expect(document.querySelector("[data-api-viewer]")).toBeInTheDocument();
      expect(document.querySelector("[data-api-endpoint]")).toHaveTextContent(
        "https://sub.example.test/sub/<token>?fmt=clash"
      );
      expect(document.body.textContent).not.toMatch(/\/pets|petstore/i);

      // Switch spec to Sing-Box JSON
      const specGroup = screen.getByRole("radiogroup", { name: "选择订阅格式接口规范" });
      await user.click(within(specGroup).getByRole("radio", { name: "Sing-Box JSON" }));

      expect(document.querySelector("[data-api-endpoint]")).toHaveTextContent(
        "https://sub.example.test/sub/<token>?fmt=singbox"
      );
      expect(document.querySelector("[data-api-code-path]")).toHaveTextContent("/sub/<token>?fmt=singbox");
      expect(document.querySelector("[data-docspage-toc]")).toBeInTheDocument();
      expect(document.querySelector("[data-api-json]")).toHaveTextContent('{"outbounds":[]}');
      expect(document.body.textContent).not.toMatch(/\/pets|petstore/i);
      expect(document.body.innerHTML).not.toContain("?target=");
    });
  });

  describe("AdminPage", () => {
    const nowSec = Math.floor(Date.now() / 1000);
    const adminData: Extract<PageBootstrap, { page: "admin" }> = {
      page: "admin",
      role: "admin",
      logoutCsrf: "logout-csrf",
      csrf: "admin-csrf",
      q: "",
      msg: "",
      err: "",
      totalCount: 2,
      activeCount: 1,
      expiring: [
        {
          id: "u-1",
          username: "alice",
          role: "user",
          status: "active",
          email: "alice@example.test",
          notes: "VIP",
          quotaBytes: 100 * 1024 ** 3,
          usedBytes: 90 * 1024 ** 3,
          expireTs: nowSec + 3 * 86400,
          resetDay: 1,
          lastUsed: nowSec - 600,
        },
      ],
      nearQuota: [
        {
          id: "u-1",
          username: "alice",
          role: "user",
          status: "active",
          email: "alice@example.test",
          notes: "VIP",
          quotaBytes: 100 * 1024 ** 3,
          usedBytes: 90 * 1024 ** 3,
          expireTs: nowSec + 3 * 86400,
          resetDay: 1,
          lastUsed: nowSec - 600,
        },
      ],
      users: [
        {
          id: "u-1",
          username: "alice",
          role: "user",
          status: "active",
          email: "alice@example.test",
          notes: "VIP",
          quotaBytes: 100 * 1024 ** 3,
          usedBytes: 90 * 1024 ** 3,
          expireTs: nowSec + 3 * 86400,
          resetDay: 1,
          lastUsed: nowSec - 600,
        },
        {
          id: "u-2",
          username: "bob",
          role: "user",
          status: "disabled",
          email: "bob@example.test",
          notes: "",
          quotaBytes: 50 * 1024 ** 3,
          usedBytes: 5 * 1024 ** 3,
          expireTs: 0,
          resetDay: 15,
          lastUsed: 0,
        },
      ],
    };

    it("renders banners, flush StatusCountTabs & search, clean .table-wrap rows, Manage SideDrawer with password masking + ConfirmDialog, IP-Pool tab switch, and Create User drawer", async () => {
      const user = userEvent.setup();
      vi.stubGlobal(
        "fetch",
        vi.fn(async (input: RequestInfo | URL) => {
          const url = String(input);
          if (url === "/ippool/api/overview") {
            return new Response(
              JSON.stringify({
                ok: true,
                generated_at: "2026-12-16T12:00:00Z",
                pool_reachable: false,
                can_manage: true,
                error: "offline in test",
                summary: null,
                subscriptions: null,
                jobs: null,
                local: {},
              }),
              { status: 200 }
            );
          }
          return new Response(JSON.stringify({}), { status: 200 });
        })
      );
      render(<App bootstrap={adminData} />);

      const workspaceTablist = screen.getByRole("tablist", { name: "管理工作区切换" });
      expect(within(workspaceTablist).getByRole("tab", { name: /用户与配额/ })).toHaveAttribute("aria-selected", "true");
      expect(within(workspaceTablist).getByRole("tab", { name: "池态势可视化" })).toBeInTheDocument();
      expect(within(workspaceTablist).getByRole("tab", { name: "订阅源自动维护" })).toBeInTheDocument();
      expect(within(workspaceTablist).getByRole("tab", { name: "自动巡检与刷新" })).toBeInTheDocument();
      expect(within(workspaceTablist).getByRole("tab", { name: "共享出口治理" })).toBeInTheDocument();
      expect(within(workspaceTablist).getByRole("tab", { name: "健康事件与对账" })).toBeInTheDocument();
      expect(within(workspaceTablist).getByRole("tab", { name: "全站数据看板" })).toBeInTheDocument();

      const pageHeader = document.querySelector("[data-page-header]") as HTMLElement;
      expect(within(pageHeader).queryByRole("button", { name: "IP-Pool 运维台" })).not.toBeInTheDocument();
      await user.click(within(workspaceTablist).getByRole("tab", { name: "池态势可视化" }));

      await waitFor(() => {
        expect(within(workspaceTablist).getByRole("tab", { name: "池态势可视化" })).toHaveAttribute("aria-selected", "true");
        expect(document.querySelector("[data-ippool-ops-workspace]")).toBeInTheDocument();
      });
      expect(screen.queryByRole("tablist", { name: "IP-Pool 运维模块切换" })).not.toBeInTheDocument();
      expect(document.querySelector('a[href="/ippool"]')).not.toBeInTheDocument();

      await user.click(within(workspaceTablist).getByRole("tab", { name: /用户与配额/ }));
      expect(within(workspaceTablist).getByRole("tab", { name: /用户与配额/ })).toHaveAttribute("aria-selected", "true");

      // Warning banners
      expect(screen.getAllByText("7 天内到期").length).toBeGreaterThanOrEqual(1);
      expect(screen.getByText("流量已达 85%")).toBeInTheDocument();

      // Flush StatusCountTabs & users table
      expect(document.querySelector("[data-status-count-tabs]")).toBeInTheDocument();
      const tableWrap = document.querySelector(".table-wrap") as HTMLElement;
      expect(tableWrap).toBeInTheDocument();
      expect(within(tableWrap).getByText("alice")).toBeInTheDocument();
      expect(within(tableWrap).getByText("bob")).toBeInTheDocument();

      // Status filter
      await user.click(document.querySelector('[data-status-tab="disabled"]') as HTMLElement);
      expect(within(tableWrap).getByText("bob")).toBeInTheDocument();
      expect(within(tableWrap).queryByText("alice")).not.toBeInTheDocument();

      await user.click(document.querySelector('[data-status-tab="all"]') as HTMLElement);

      // Search filter
      const searchInput = document.querySelector("[data-toolbar-search]") as HTMLInputElement;
      await user.type(searchInput, "alice");
      expect(within(tableWrap).getByText("alice")).toBeInTheDocument();
      expect(within(tableWrap).queryByText("bob")).not.toBeInTheDocument();

      // Clean table row with 明细 & 管理 buttons
      const detailLink = within(tableWrap).getByRole("link", { name: "明细" });
      expect(detailLink).toHaveAttribute("href", "/dashboard/usage?u=alice");
      const manageBtn = within(tableWrap).getByRole("button", { name: "管理 alice" });
      expect(manageBtn).toHaveTextContent("管理");

      // Clicking 管理 opens "管理账号 · alice" SideDrawer
      await user.click(manageBtn);
      const manageDrawer = screen.getByRole("dialog", { name: "管理账号 · alice" });
      expect(manageDrawer).toBeInTheDocument();

      // Action select + reset-password masks input[name="value"] as password
      const actionSelect = within(manageDrawer).getByLabelText("为 alice 选择操作");
      await user.selectOptions(actionSelect, "reset-password");
      const valueInput = within(manageDrawer).getByLabelText("alice 操作参数") as HTMLInputElement;
      expect(valueInput).toHaveAttribute("name", "value");
      expect(valueInput.type).toBe("password");

      // Clicking 执行操作 opens ConfirmDialog
      await user.click(within(manageDrawer).getByRole("button", { name: "执行操作" }));
      const confirmDialog = screen.getByRole("dialog", { name: "确认执行「重置密码」" });
      expect(confirmDialog).toBeInTheDocument();
      await user.click(within(confirmDialog).getByRole("button", { name: "取消" }));

      // Close Manage drawer before opening Create User drawer
      await user.click(within(manageDrawer).getByRole("button", { name: "关闭抽屉" }));
      expect(screen.queryByRole("dialog", { name: "管理账号 · alice" })).not.toBeInTheDocument();

      // Clicking 新建用户 opens Create User SideDrawer (PageHeader already renders plus icon, no duplicate "+ ")
      const createBtn = within(pageHeader).getByRole("button", { name: "新建用户" });
      expect(createBtn).toHaveTextContent(/^新建用户$/);
      await user.click(createBtn);
      const createDrawer = screen.getByRole("dialog", { name: "新建用户" });
      expect(createDrawer).toBeInTheDocument();
      expect(createDrawer.querySelector('form[method="post"][action="/admin/users"]')).toBeInTheDocument();
      const planCreateSelect = createDrawer.querySelector('select[name="plan"]') as HTMLSelectElement;
      expect(planCreateSelect).toBeInTheDocument();
      expect(planCreateSelect.value).toBe("free");
    });

    it("shows plan badges, switches non-admin plan via set-plan, and blocks downgrading admin inline", async () => {
      const user = userEvent.setup();
      const mixedAdminData: Extract<PageBootstrap, { page: "admin" }> = {
        ...adminData,
        users: [
          { ...adminData.users[0], plan: "free" },
          { ...adminData.users[1], role: "admin", plan: "paid" },
        ],
      };
      render(<App bootstrap={mixedAdminData} />);
      const tableWrap = document.querySelector(".table-wrap") as HTMLElement;
      expect(within(tableWrap).getByText("免费版")).toBeInTheDocument();
      expect(within(tableWrap).getByText("付费版")).toBeInTheDocument();

      // Switch alice free -> paid
      await user.click(within(tableWrap).getByRole("button", { name: "管理 alice" }));
      const aliceDrawer = screen.getByRole("dialog", { name: "管理账号 · alice" });
      await user.selectOptions(within(aliceDrawer).getByLabelText("为 alice 选择操作"), "set-plan");
      const alicePlanSelect = within(aliceDrawer).getByLabelText("alice 操作参数") as HTMLSelectElement;
      expect(alicePlanSelect.value).toBe("paid");
      await user.click(within(aliceDrawer).getByRole("button", { name: "执行操作" }));
      const confirmDialog = screen.getByRole("dialog", { name: "确认执行「切换套餐 (Free/Paid)」" });
      expect(confirmDialog.textContent).toContain("付费版 (Paid)");
      await user.click(within(confirmDialog).getByRole("button", { name: "取消" }));
      await user.click(within(aliceDrawer).getByRole("button", { name: "关闭抽屉" }));

      // Admin user defaults to paid and blocks downgrade to free inline
      const adminName = mixedAdminData.users[1].username;
      await user.click(within(tableWrap).getByRole("button", { name: `管理 ${adminName}` }));
      const ownerDrawer = screen.getByRole("dialog", { name: `管理账号 · ${adminName}` });
      await user.selectOptions(within(ownerDrawer).getByLabelText(`为 ${adminName} 选择操作`), "set-plan");
      const ownerPlanSelect = within(ownerDrawer).getByLabelText(`${adminName} 操作参数`) as HTMLSelectElement;
      expect(ownerPlanSelect.value).toBe("paid");
      await user.selectOptions(ownerPlanSelect, "free");
      await user.click(within(ownerDrawer).getByRole("button", { name: "执行操作" }));
      expect(within(ownerDrawer).getByText("管理员账号固定为付费版，不可降级为免费版")).toBeInTheDocument();
      expect(screen.queryByRole("dialog", { name: /确认执行/ })).not.toBeInTheDocument();
    });

    it("formats adjust-quota +10 as +10 GB (never ++10 GB) and validates negative quota inline without calling fetch", async () => {
      const user = userEvent.setup();
      const fetchSpy = vi.fn();
      vi.stubGlobal("fetch", fetchSpy);

      render(<App bootstrap={adminData} />);

      const tableWrap = document.querySelector(".table-wrap") as HTMLElement;
      await user.click(within(tableWrap).getByRole("button", { name: "管理 alice" }));
      const manageDrawer = screen.getByRole("dialog", { name: "管理账号 · alice" });

      const actionSelect = within(manageDrawer).getByLabelText("为 alice 选择操作");
      const valueInput = within(manageDrawer).getByLabelText("alice 操作参数") as HTMLInputElement;

      // 1) Invalid negative set-quota shows inline validation error and never calls fetch
      await user.selectOptions(actionSelect, "set-quota");
      await user.type(valueInput, "-5");
      await user.click(within(manageDrawer).getByRole("button", { name: "执行操作" }));

      expect(within(manageDrawer).getByText("配额不能小于 0 GB（0 表示不限量）")).toBeInTheDocument();
      expect(valueInput).toHaveAttribute("aria-invalid", "true");
      expect(screen.queryByRole("dialog", { name: /确认执行/ })).not.toBeInTheDocument();
      expect(fetchSpy).not.toHaveBeenCalled();

      // 2) adjust-quota resulting in < 0 GB shows inline error without calling fetch
      await user.selectOptions(actionSelect, "adjust-quota");
      await user.type(valueInput, "-200");
      await user.click(within(manageDrawer).getByRole("button", { name: "执行操作" }));

      expect(within(manageDrawer).getByText(/调整后配额不能小于 0 GB/)).toBeInTheDocument();
      expect(valueInput).toHaveAttribute("aria-invalid", "true");
      expect(screen.queryByRole("dialog", { name: /确认执行/ })).not.toBeInTheDocument();
      expect(fetchSpy).not.toHaveBeenCalled();

      // 3) adjust-quota with +10 renders "+10 GB" and never "++10 GB"
      await user.clear(valueInput);
      await user.type(valueInput, "+10");
      expect(within(manageDrawer).getByText(/\+10 GB（当前 100 GB → 110 GB）/)).toBeInTheDocument();
      expect(manageDrawer.textContent).not.toContain("++10 GB");

      await user.click(within(manageDrawer).getByRole("button", { name: "执行操作" }));
      const confirmDialog = screen.getByRole("dialog", { name: "确认执行「增减配额 (GB)」" });
      expect(confirmDialog.textContent).toContain("+10 GB（调整为 110 GB）");
      expect(confirmDialog.textContent).not.toContain("++10 GB");
      expect(fetchSpy).not.toHaveBeenCalled();
    });

    it("renders MetricStrip telemetry in users tab, activates overview tab on click, supports ?tab=ippool legacy deep-link, and switches to showcase tab", async () => {
      const user = userEvent.setup();
      const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
        const url = String(input);
        if (url === "/ippool/api/overview") {
          return new Response(
            JSON.stringify({
              ok: true,
              generated_at: "2026-12-16T12:00:00Z",
              pool_reachable: false,
              can_manage: true,
              error: "",
              summary: null,
              subscriptions: null,
              jobs: null,
              local: {},
            }),
            { status: 200 }
          );
        }
        if (url.startsWith("/ippool/api/public/trends")) {
          return new Response(
            JSON.stringify({
              ok: true,
              generated_at: "2026-12-16T12:00:00Z",
              hours: 24,
              bucket_minutes: 60,
              labels: ["00:00", "12:00"],
              health_rate_pct: [88, 90],
              avg_latency_ms: [60, 58],
              summary: {
                current_health_rate_pct: 90,
                delta_health_rate_pct: 2,
                current_avg_latency_ms: 58,
                total_probes: 200,
                ok_probes: 180,
              },
            }),
            { status: 200 }
          );
        }
        return new Response(JSON.stringify({}), { status: 200 });
      });
      vi.stubGlobal("fetch", fetchMock);

      const { unmount } = render(
        <App bootstrap={{ ...adminData, poolShowcase: SAMPLE_POOL_SHOWCASE }} />
      );

      const telemetry = document.querySelector("[data-admin-pool-telemetry]") as HTMLElement;
      expect(telemetry).toBeInTheDocument();
      expect(telemetry).toHaveTextContent("1080 / 1200");
      expect(telemetry).toHaveTextContent("58 ms");

      // Switch to showcase tab
      const workspaceTablist = screen.getByRole("tablist", { name: "管理工作区切换" });
      await user.click(within(workspaceTablist).getByRole("tab", { name: "全站数据看板" }));
      const board = document.querySelector("[data-pool-showcase-board]") as HTMLElement;
      expect(board).toBeInTheDocument();
      expect(within(board).getByText("全局 IP-Pool 实时数据看板")).toBeInTheDocument();

      // Switch back and click MetricStrip to activate overview (池态势可视化) tab
      await user.click(within(workspaceTablist).getByRole("tab", { name: /用户与配额/ }));
      await user.click(document.querySelector('[data-admin-pool-telemetry] [data-metric-index="0"]') as HTMLElement);
      await waitFor(() => {
        expect(within(workspaceTablist).getByRole("tab", { name: "池态势可视化" })).toHaveAttribute("aria-selected", "true");
        expect(document.querySelector("[data-ippool-ops-workspace]")).toBeInTheDocument();
        expect(fetchMock).toHaveBeenCalledWith("/ippool/api/overview", expect.anything());
      });
      expect(screen.queryByRole("tablist", { name: "IP-Pool 运维模块切换" })).not.toBeInTheDocument();
      unmount();

      // Supports ?tab=ippool legacy initial query activation -> maps to overview (池态势可视化)
      window.history.replaceState(null, "", "/admin?tab=ippool");
      try {
        render(<App bootstrap={{ ...adminData, poolShowcase: SAMPLE_POOL_SHOWCASE }} />);
        await waitFor(() => {
          expect(screen.getByRole("tab", { name: "池态势可视化" })).toHaveAttribute("aria-selected", "true");
          expect(document.querySelector("[data-ippool-ops-workspace]")).toBeInTheDocument();
        });
      } finally {
        window.history.replaceState(null, "", "/");
      }
    });
  });

  describe("IpPoolPublicPage", () => {
    it("renders anon showcase in PublicShell with TargetGauge, HealthDonutStats, BentoFeatureGrid, interactive 24h/72h/7d trends, manual refresh, and strict isolation", async () => {
      const user = userEvent.setup();
      const trendRequests: Array<{ url: string; signal?: AbortSignal | null }> = [];

      const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = String(input);
        if (url.startsWith("/ippool/api/public/trends")) {
          trendRequests.push({ url, signal: init?.signal });
          const hours = url.includes("hours=168") ? 168 : url.includes("hours=72") ? 72 : 24;
          return new Response(
            JSON.stringify({
              ok: true,
              generated_at: "2026-12-16T12:00:00Z",
              hours,
              bucket_minutes: hours === 168 ? 360 : hours === 72 ? 180 : 60,
              labels: ["00:00", "08:00", "16:00"],
              health_rate_pct: [88, 90, hours === 168 ? 93 : 91],
              avg_latency_ms: [62, 59, hours === 72 ? 54 : 57],
              summary: {
                current_health_rate_pct: hours === 168 ? 93 : 91,
                delta_health_rate_pct: 3.0,
                current_avg_latency_ms: hours === 72 ? 54 : 57,
                total_probes: 300,
                ok_probes: 273,
              },
            }),
            { status: 200 }
          );
        }
        if (url === "/ippool/api/public/overview") {
          return new Response(
            JSON.stringify({
              ...SAMPLE_POOL_SHOWCASE,
              avg_latency_ms: 51.0,
            }),
            { status: 200 }
          );
        }
        return new Response(JSON.stringify({}), { status: 200 });
      });
      vi.stubGlobal("fetch", fetchMock);

      render(
        <App
          bootstrap={{
            page: "ippool-public",
            role: "anon",
            logoutCsrf: "",
            showcase: SAMPLE_POOL_SHOWCASE,
          }}
        />
      );

      // PublicShell isolation: Navbar + Footer, zero SideNav, zero /clients or /admin
      expect(document.querySelector("[data-side-nav]")).not.toBeInTheDocument();
      expect(document.querySelector("header nav")).toBeInTheDocument();
      expect(document.querySelector("footer")).toBeInTheDocument();
      expect(document.querySelectorAll('a[href="/clients"]').length).toBe(0);
      expect(document.querySelectorAll('a[href="/admin"]').length).toBe(0);
      expect(screen.getByRole("link", { name: "登录订阅" })).toHaveAttribute("href", "/login");

      // Core KPIs, 2x TargetGauge, HealthDonutStats, SegmentBreakdownBars, RankList, Regions table, BentoFeatureGrid
      const gauges = document.querySelectorAll("[data-target-gauge]");
      expect(gauges).toHaveLength(2);
      expect(gauges[0].querySelector("[data-gauge-needle]")).toBeInTheDocument();
      expect(gauges[0].querySelector("[data-gauge-value]")).toHaveTextContent("90%");
      expect(gauges[1].querySelector("[data-gauge-value]")).toHaveTextContent("100 条");

      expect(document.querySelector("[data-health-donut-stats]")).toBeInTheDocument();
      expect(document.querySelectorAll("[data-segment-breakdown]").length).toBeGreaterThanOrEqual(2);
      expect(document.querySelector("[data-rank-list]")).toBeInTheDocument();
      expect(document.querySelector("[data-public-regions-table]")).toBeInTheDocument();
      expect(document.querySelector("[data-bento-grid]")).toBeInTheDocument();
      expect(document.body.textContent).not.toMatch(/[\u{1F300}-\u{1FAFF}\u{2600}-\u{27BF}]/u);

      // Initial 24h trends loaded + interactive 72h / 7d switches
      await waitFor(() => {
        expect(trendRequests.some((r) => r.url === "/ippool/api/public/trends?hours=24")).toBe(true);
      });
      const healthChart = document.querySelector('[data-public-trend-chart="health"]') as HTMLElement;
      await waitFor(() => {
        expect(within(healthChart).getByText("91%")).toBeInTheDocument();
      });

      await user.click(within(healthChart).getByRole("tab", { name: "72h" }));
      await waitFor(() => {
        expect(trendRequests.some((r) => r.url === "/ippool/api/public/trends?hours=72")).toBe(true);
      });
      await user.click(within(healthChart).getByRole("tab", { name: "7d" }));
      await waitFor(() => {
        expect(trendRequests.some((r) => r.url === "/ippool/api/public/trends?hours=168")).toBe(true);
      });
      await waitFor(() => {
        expect(within(healthChart).getByText("93%")).toBeInTheDocument();
      });

      // Manual refresh button calls /ippool/api/public/overview
      await user.click(screen.getByRole("button", { name: "刷新看板" }));
      await waitFor(() => {
        expect(fetchMock).toHaveBeenCalledWith("/ippool/api/public/overview", expect.anything());
      });
    });

    it("renders AppShell for authenticated member & clean offline fallback when pool_reachable is false", () => {
      const { rerender } = render(
        <App
          bootstrap={{
            page: "ippool-public",
            role: "user",
            logoutCsrf: "logout-csrf",
            showcase: SAMPLE_POOL_SHOWCASE,
          }}
        />
      );

      expect(document.querySelector("[data-side-nav]")).toBeInTheDocument();
      expect(screen.getByRole("link", { name: "返回用户中心" })).toHaveAttribute("href", "/dashboard");

      rerender(
        <App
          bootstrap={{
            page: "ippool-public",
            role: "admin",
            logoutCsrf: "logout-csrf",
            showcase: SAMPLE_POOL_SHOWCASE,
          }}
        />
      );
      expect(screen.getByRole("link", { name: "管理运维台" })).toHaveAttribute(
        "href",
        "/admin?tab=overview"
      );

      rerender(
        <App
          bootstrap={{
            page: "ippool-public",
            role: "anon",
            logoutCsrf: "",
            showcase: {
              ...SAMPLE_POOL_SHOWCASE,
              ok: false,
              pool_reachable: false,
              avg_latency_ms: null,
            },
          }}
        />
      );

      expect(screen.getByText("实时节点池暂未响应")).toBeInTheDocument();
      expect(screen.getByText("节点池遥测暂处于离线状态")).toBeInTheDocument();
      expect(document.querySelectorAll("[data-target-gauge]")).toHaveLength(0);
    });

    it("PoolShowcaseBoard fetches overview once when initialShowcase is null and neither re-fetches nor aborts manual overview refresh on trendRange switches", async () => {
      const user = userEvent.setup();
      let overviewCalls = 0;
      const overviewSignals: Array<AbortSignal | null | undefined> = [];
      let resolveManualOverview!: (resp: Response) => void;

      const fetchMock = vi.fn((input: RequestInfo | URL, init?: RequestInit) => {
        const url = String(input);
        if (url === "/ippool/api/public/overview") {
          overviewCalls += 1;
          overviewSignals.push(init?.signal);
          if (overviewCalls === 2) {
            return new Promise<Response>((resolve) => {
              resolveManualOverview = resolve;
            });
          }
          return Promise.resolve(
            new Response(JSON.stringify(SAMPLE_POOL_SHOWCASE), { status: 200 })
          );
        }
        if (url.startsWith("/ippool/api/public/trends")) {
          const hours = url.includes("hours=168") ? 168 : url.includes("hours=72") ? 72 : 24;
          return Promise.resolve(
            new Response(
              JSON.stringify({
                ok: true,
                generated_at: "2026-12-16T12:00:00Z",
                hours,
                bucket_minutes: hours === 168 ? 360 : hours === 72 ? 180 : 60,
                labels: ["00:00", "12:00"],
                health_rate_pct: [88, 90],
                avg_latency_ms: [60, 58],
                summary: {
                  current_health_rate_pct: 90,
                  delta_health_rate_pct: 2,
                  current_avg_latency_ms: 58,
                  total_probes: 200,
                  ok_probes: 180,
                },
              }),
              { status: 200 }
            )
          );
        }
        return Promise.resolve(new Response(JSON.stringify({}), { status: 200 }));
      });
      vi.stubGlobal("fetch", fetchMock);

      render(<PoolShowcaseBoard initialShowcase={null} role="admin" embeddedInAdmin />);

      await waitFor(() => {
        expect(overviewCalls).toBe(1);
        expect(document.querySelector('[data-public-trend-chart="health"]')).toBeInTheDocument();
      });

      const healthChart = document.querySelector('[data-public-trend-chart="health"]') as HTMLElement;
      await user.click(within(healthChart).getByRole("tab", { name: "72h" }));
      await waitFor(() => {
        expect(fetchMock).toHaveBeenCalledWith(
          "/ippool/api/public/trends?hours=72",
          expect.anything()
        );
      });
      expect(overviewCalls).toBe(1);

      // Start an in-flight manual overview refresh, then switch trendRange to 7d before it resolves
      await user.click(screen.getByRole("button", { name: "刷新看板" }));
      expect(overviewCalls).toBe(2);
      expect(overviewSignals[1]?.aborted).toBe(false);

      await user.click(within(healthChart).getByRole("tab", { name: "7d" }));
      expect(overviewCalls).toBe(2);
      expect(overviewSignals[1]?.aborted).toBe(false);

      await act(async () => {
        resolveManualOverview(
          new Response(
            JSON.stringify({ ...SAMPLE_POOL_SHOWCASE, avg_latency_ms: 49.0 }),
            { status: 200 }
          )
        );
      });

      await waitFor(() => {
        expect(screen.getByText("49 ms")).toBeInTheDocument();
      });
      expect(overviewCalls).toBe(2);
    });
  });

  describe("AuditPage", () => {
    const auditEntry = {
      at: 1714560000,
      actor: "admin",
      action: "user.create",
      target: "alice",
      ip: "198.51.100.10",
      detail: { quota_gb: 100 },
    };

    it("renders category Tabs, AuditLogTable with trend bars & zero greyed page-2 rows, filters by category/search, and opens SideDrawer with EventTagGrid & JSON CodeBlock", async () => {
      const user = userEvent.setup();
      render(
        <App
          bootstrap={{
            page: "audit",
            role: "admin",
            logoutCsrf: "logout-csrf",
            q: "",
            entries: [
              auditEntry,
              {
                at: 1714561000,
                actor: "admin",
                action: "token.regen",
                target: "bob",
                ip: "198.51.100.11",
                detail: { reason: "leaked" },
              },
            ],
          }}
        />
      );

      // Category Tabs
      const catTablist = screen.getByRole("tablist", { name: "审计事件分类" });
      expect(within(catTablist).getByRole("tab", { name: /全部/ })).toBeInTheDocument();
      expect(within(catTablist).getByRole("tab", { name: /用户管理/ })).toBeInTheDocument();

      // AuditLogTable + trend bars + clean rows (no greyed page-2 rows)
      expect(document.querySelector("[data-audit-table]")).toBeInTheDocument();
      expect(document.querySelectorAll("[data-audit-trend-bar]").length).toBe(7);
      const initialRows = document.querySelectorAll("[data-audit-row]");
      expect(initialRows.length).toBe(2);
      initialRows.forEach((row) => {
        expect(row.className).not.toMatch(/opacity-/);
      });
      expect(screen.getByText("user.create")).toBeInTheDocument();
      expect(screen.getByText("token.regen")).toBeInTheDocument();

      // Category tab filtering
      await user.click(within(catTablist).getByRole("tab", { name: /用户管理/ }));
      expect(screen.getByText("user.create")).toBeInTheDocument();
      expect(screen.queryByText("token.regen")).not.toBeInTheDocument();
      await user.click(within(catTablist).getByRole("tab", { name: /全部/ }));

      // Search filtering
      const searchInput = document.querySelector("[data-toolbar-search]") as HTMLInputElement;
      await user.type(searchInput, "alice");
      expect(screen.getByText("user.create")).toBeInTheDocument();
      expect(screen.queryByText("token.regen")).not.toBeInTheDocument();

      // Clicking row opens SideDrawer with EventTagGrid + formatted JSON CodeBlock
      const row = document.querySelector("[data-audit-row]") as HTMLElement;
      await user.click(row);
      const drawer = screen.getByRole("dialog", { name: "审计条目详情" });
      expect(drawer).toBeInTheDocument();
      expect(drawer.querySelector("[data-tag-grid]")).toBeInTheDocument();
      expect(drawer.textContent).toContain('"action": "user.create"');
      expect(drawer.textContent).toContain('"quota_gb": 100');
    });

    it("renders empty state when entries is empty", () => {
      render(
        <App
          bootstrap={{
            page: "audit",
            role: "admin",
            logoutCsrf: "logout-csrf",
            q: "",
            entries: [],
          }}
        />
      );

      expect(screen.getByText("暂无记录")).toBeInTheDocument();
    });

    it("renders accurate pagination totalCount (本页 X / 共 Y 条事件) across pages/filters and builds clean exportUrl", async () => {
      const user = userEvent.setup();
      const assignSpy = vi.fn();

      const thirtyEntries = Array.from({ length: 30 }, (_, idx) => ({
        at: 1714560000 + idx * 60,
        actor: idx < 28 ? "admin" : "ops",
        action: idx < 26 ? "user.create" : "user.set-quota",
        target: idx === 0 ? "special-alice" : `user-${idx + 1}`,
        ip: "198.51.100.10",
        detail: { index: idx + 1 },
      }));

      // 1) Unfiltered pagination: 30 entries -> Page 1 (25/30), Page 2 (5/30)
      const firstRender = render(
        <App
          bootstrap={{
            page: "audit",
            role: "admin",
            logoutCsrf: "logout-csrf",
            q: "",
            entries: thirtyEntries,
          }}
        />
      );

      const countEl = () => document.querySelector("[data-audit-count]") as HTMLElement;
      expect(countEl()).toHaveTextContent("本页 25 / 共 30 条事件");

      await user.click(screen.getByRole("button", { name: "第 2 页" }));
      expect(countEl()).toHaveTextContent("本页 5 / 共 30 条事件");
      firstRender.unmount();

      // 2) Filtered pagination + clean exportUrl with action & actor query params
      const originalSearch = window.location.search;
      window.history.replaceState(null, "", "/admin/audit?action=user.create&actor=admin");
      vi.stubGlobal("location", {
        ...window.location,
        search: "?action=user.create&actor=admin",
        assign: assignSpy,
      });

      try {
        render(
          <App
            bootstrap={{
              page: "audit",
              role: "admin",
              logoutCsrf: "logout-csrf",
              q: "",
              entries: thirtyEntries,
            }}
          />
        );

        // action=user.create & actor=admin narrows 30 -> 26 entries
        expect(countEl()).toHaveTextContent("本页 25 / 共 26 条事件");

        await user.click(screen.getByRole("button", { name: "第 2 页" }));
        expect(countEl()).toHaveTextContent("本页 1 / 共 26 条事件");

        // Search filter further narrows 26 -> 1 entry ("共 1 条事件")
        const searchInput = document.querySelector("[data-toolbar-search]") as HTMLInputElement;
        await user.type(searchInput, "user-10");
        expect(countEl()).toHaveTextContent("共 1 条事件");

        // exportUrl matches active query filters (q + action + actor)
        await user.click(screen.getByRole("button", { name: "导出 CSV" }));
        expect(assignSpy).toHaveBeenCalledWith(
          "/admin/audit/export?q=user-10&action=user.create&actor=admin"
        );
      } finally {
        vi.unstubAllGlobals();
        window.history.replaceState(null, "", originalSearch || "/");
      }
    });
  });
});

describe("2. Global Chrome & Controls", () => {
  it("ThemeToggle switches dark / light / auto and updates html class, theme-color, datasets, and localStorage", async () => {
    const user = userEvent.setup();
    let meta = document.querySelector('meta[name="theme-color"]') as HTMLMetaElement | null;
    const createdMeta = !meta;
    if (!meta) {
      meta = document.createElement("meta");
      meta.name = "theme-color";
      meta.content = "#f4ebdc";
      document.head.appendChild(meta);
    }

    try {
      render(
        <AppShell role="user" active="dashboard" logoutCsrf="csrf">
          <div>content</div>
        </AppShell>
      );

      expect(document.querySelectorAll('[data-site-backdrop="workspace"].mc-backdrop')).toHaveLength(1);

      const darkBtn = document.querySelector('[data-mode="dark"]') as HTMLButtonElement;
      const lightBtn = document.querySelector('[data-mode="light"]') as HTMLButtonElement;
      const autoBtn = document.querySelector('[data-mode="auto"]') as HTMLButtonElement;

      await user.click(darkBtn);
      expect(document.documentElement.classList.contains("dark")).toBe(true);
      expect(document.documentElement.dataset.theme).toBe("dark");
      expect(document.documentElement.dataset.resolvedTheme).toBe("dark");
      expect(localStorage.getItem("mango-connect-theme")).toBe("dark");
      expect(meta.getAttribute("content")).toBe("#0a0a0c");
      expect(document.querySelectorAll('[data-site-backdrop="workspace"].mc-backdrop')).toHaveLength(1);

      await user.click(lightBtn);
      expect(document.documentElement.classList.contains("dark")).toBe(false);
      expect(document.documentElement.dataset.theme).toBe("light");
      expect(document.documentElement.dataset.resolvedTheme).toBe("light");
      expect(localStorage.getItem("mango-connect-theme")).toBe("light");
      expect(meta.getAttribute("content")).toBe("#f4ebdc");

      await user.click(autoBtn);
      expect(document.documentElement.classList.contains("dark")).toBe(false);
      expect(document.documentElement.dataset.theme).toBe("auto");
      expect(document.documentElement.dataset.resolvedTheme).toBe("light");
      expect(localStorage.getItem("mango-connect-theme")).toBe("auto");
      expect(meta.getAttribute("content")).toBe("#f4ebdc");
    } finally {
      if (createdMeta) meta?.remove();
    }
  });

  it("SiteAmbientBackdrop mounts exactly once per page with zero nested hero/auth duplicate canvases", () => {
    const rLanding = render(
      <App
        bootstrap={{
          page: "landing",
          role: "anon",
          logoutCsrf: "",
          nodeCount: 12,
          regions: [{ region: "香港", count: 12 }],
          clients: ["Clash / Mihomo"],
          formatCount: 5,
        }}
      />
    );
    const heroBackdrop = document.querySelector('[data-site-backdrop="hero"].mc-backdrop') as HTMLElement;
    expect(heroBackdrop).toBeInTheDocument();
    expect(document.querySelectorAll('[data-site-backdrop].mc-backdrop')).toHaveLength(1);
    expect(heroBackdrop.querySelectorAll("canvas")).toHaveLength(2);
    expect(document.querySelector("[data-hero-stage]")?.querySelectorAll(".mc-backdrop canvas")).toHaveLength(0);
    expect(document.querySelector("[data-hero-stage]")?.querySelectorAll("[data-clash-globe] canvas")).toHaveLength(1);
    rLanding.unmount();

    const rLogin = render(
      <App
        bootstrap={{
          page: "login",
          csrf: "c",
          error: "",
          username: "",
          brandName: "mango-connect",
        }}
      />
    );
    const loginBackdrop = document.querySelector('[data-site-backdrop="hero"].mc-backdrop') as HTMLElement;
    expect(loginBackdrop).toBeInTheDocument();
    expect(document.querySelectorAll('[data-site-backdrop].mc-backdrop')).toHaveLength(1);
    expect(loginBackdrop.querySelectorAll("canvas")).toHaveLength(2);
    expect(document.querySelector("[data-auth-media]")?.querySelectorAll("canvas")).toHaveLength(0);
    rLogin.unmount();

    render(
      <AppShell role="user" active="dashboard" logoutCsrf="csrf">
        <div>workspace</div>
      </AppShell>
    );
    const wsBackdrop = document.querySelector('[data-site-backdrop="workspace"].mc-backdrop') as HTMLElement;
    expect(wsBackdrop).toBeInTheDocument();
    expect(document.querySelectorAll('[data-site-backdrop].mc-backdrop')).toHaveLength(1);
    expect(wsBackdrop.querySelectorAll("canvas")).toHaveLength(2);
  });

  it("CommandPalette opens on Ctrl+K / Cmd+K and filters items cleanly", async () => {
    const user = userEvent.setup();

    render(
      <AppShell role="user" active="dashboard" logoutCsrf="csrf">
        <div>content</div>
      </AppShell>
    );

    // Open with Ctrl+K
    fireEvent.keyDown(document, { key: "k", ctrlKey: true });
    let dialog = screen.getByRole("dialog", { name: "命令面板" });
    expect(dialog).toBeInTheDocument();

    const input = within(dialog).getByPlaceholderText("搜索页面或快捷操作...");
    await user.type(input, "节点现状");

    const options = within(dialog).getAllByRole("option");
    expect(options.length).toBe(1);
    expect(options[0]).toHaveTextContent("节点现状");

    await user.clear(input);
    await user.type(input, "zzznomatch");
    expect(within(dialog).getByText("无匹配结果")).toBeInTheDocument();

    // Close via Escape, reopen with Cmd+K
    fireEvent.keyDown(document, { key: "Escape" });
    expect(screen.queryByRole("dialog", { name: "命令面板" })).not.toBeInTheDocument();

    fireEvent.keyDown(document, { key: "k", metaKey: true });
    dialog = screen.getByRole("dialog", { name: "命令面板" });
    expect(dialog).toBeInTheDocument();
  });

  it("QrImportCard switches tabs, copies payload via clipboard mock, and opens zoom Modal", async () => {
    const user = userEvent.setup();
    const writeText = mockClipboard();

    render(
      <AppShell role="user" active="dashboard" logoutCsrf="csrf">
        <QrImportCard targets={SEVEN_QR_TARGETS} />
      </AppShell>
    );

    // Initial panel is clash
    expect(document.querySelector('[data-qr-panel="clash"]')).toBeInTheDocument();

    // Switch tab to singbox
    await user.click(document.querySelector('[data-qr-tab="singbox"]') as HTMLElement);
    expect(document.querySelector('[data-qr-panel="singbox"]')).toBeInTheDocument();

    // Copy active payload
    await user.click(document.querySelector("[data-qr-copy]") as HTMLElement);
    expect(writeText).toHaveBeenCalledWith("https://sub.example.test/sub/tok123?fmt=singbox");

    // Open zoom Modal
    await user.click(screen.getByRole("button", { name: "放大二维码" }));
    const modal = screen.getByRole("dialog", { name: "Sing-Box · 扫码导入" });
    expect(modal).toBeInTheDocument();
  });

  it("mountBootstrapApp renders fallback error card when dynamic route chunk loading rejects", async () => {
    const host = document.createElement("div");
    document.body.appendChild(host);
    try {
      await act(async () => {
        await mountBootstrapApp(
          host,
          () => ({
            page: "login",
            csrf: "c",
            error: "",
            username: "",
            brandName: "mango-connect",
          }),
          async () => {
            throw new Error("chunk failed");
          }
        );
      });

      expect(await within(host).findByText("页面加载失败")).toBeInTheDocument();
      expect(within(host).getByText("chunk failed")).toBeInTheDocument();
      expect(within(host).getByRole("button", { name: "刷新重试" })).toBeInTheDocument();
      expect(within(host).getByRole("link", { name: "返回首页" })).toHaveAttribute("href", "/");
    } finally {
      host.remove();
    }
  });
});

describe("3. Wave 7 / M17 P50/P90 Prominence & Member /nodes Upgrades", () => {
  const CURATED_SHOWCASE: PublicPoolShowcase = {
    ...SAMPLE_POOL_SHOWCASE,
    avg_latency_ms: 1556.1,
    share_export: {
      ...SAMPLE_POOL_SHOWCASE.share_export,
      p50_latency_ms: 42.3,
      p90_latency_ms: 88.6,
      avg_latency_ms: 51.0,
    },
  };

  it("renders P50/P90 prominence across LandingPage, DashboardPage, AdminPage, and PoolShowcaseBoard + trends", async () => {
    const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url.startsWith("/ippool/api/public/trends")) {
        return new Response(
          JSON.stringify({
            ok: true,
            generated_at: "2026-12-17T00:00:00Z",
            hours: 24,
            bucket_minutes: 60,
            labels: ["00:00", "08:00", "16:00"],
            health_rate_pct: [90, 92, 94],
            avg_latency_ms: [1620, 1510, 1556],
            p50_latency_ms: [44, 41, 42],
            p90_latency_ms: [90, 86, 89],
            summary: {
              current_health_rate_pct: 94,
              delta_health_rate_pct: 4,
              current_avg_latency_ms: 1556,
              current_p50_latency_ms: 42,
              current_p90_latency_ms: 89,
              total_probes: 300,
              ok_probes: 282,
            },
          }),
          { status: 200 }
        );
      }
      return new Response(JSON.stringify({}), { status: 200 });
    });
    vi.stubGlobal("fetch", fetchMock);

    // 1) LandingPage telemetry strip & live overview card
    const landingView = render(
      <App
        bootstrap={{
          page: "landing",
          role: "anon",
          logoutCsrf: "",
          nodeCount: 100,
          regions: [{ region: "香港", count: 24 }, { region: "美国", count: 16 }],
          clients: ["Clash Verge Rev"],
          formatCount: 5,
          poolShowcase: CURATED_SHOWCASE,
        }}
      />
    );
    expect(document.querySelector("[data-stats-band]")).toHaveTextContent("精选 P50 42 ms · P90 89 ms");
    const landingLatency = document.querySelector("[data-landing-curated-latency]") as HTMLElement;
    expect(landingLatency).toBeInTheDocument();
    expect(landingLatency).toHaveTextContent("精选 P50 中位延迟");
    expect(landingLatency).toHaveTextContent("42 ms");
    expect(landingLatency).toHaveTextContent("P90 89 ms · 均值 1556 ms");
    landingView.unmount();

    // 2) DashboardPoolShowcasePanel
    const dashView = render(
      <App
        bootstrap={{
          page: "dashboard",
          role: "user",
          logoutCsrf: "logout-csrf",
          csrf: "dash-csrf",
          user: {
            id: "u-1",
            username: "alice",
            role: "user",
            status: "active",
            quotaBytes: 100 * 1024 ** 3,
            usedBytes: 10 * 1024 ** 3,
            expireTs: 0,
            cycleStart: 1700000000,
            resetDay: 1,
          },
          statusReason: "",
          subUrl: "https://sub.example.test/sub/tok123",
          subKind: "token",
          exportUrl: "/sub/download",
          clientLinks: SAMPLE_CLIENT_LINKS,
          qrTargets: SEVEN_QR_TARGETS,
          nodeCount: 100,
          lastUsed: 0,
          cycleStart: 1700000000,
          nextReset: "2026-12-31",
          resetDay: 1,
          msg: "",
          err: "",
          poolShowcase: CURATED_SHOWCASE,
        }}
      />
    );
    const dashPanel = document.querySelector("[data-dashboard-pool-showcase]") as HTMLElement;
    expect(dashPanel).toHaveTextContent("精选 P50 中位延迟");
    expect(dashPanel).toHaveTextContent("42 ms");
    expect(dashPanel).toHaveTextContent("P90 89 ms · 均值 1556 ms");
    // Compact SegmentBreakdownBars keeps wide colored bar track inside narrow 2-col dashboard card
    const dashBreakdown = dashPanel.querySelector("[data-segment-breakdown]") as HTMLElement;
    expect(dashBreakdown.className).toContain("p-4");
    const dashFirstRow = dashBreakdown.querySelector('[data-segment-index="0"]') as HTMLElement;
    expect(dashFirstRow.children[0].className).toContain("w-20");
    expect(dashFirstRow.children[1].className).toContain("min-w-[44px]");
    expect(dashFirstRow.children[2].className).toContain("whitespace-nowrap");
    dashView.unmount();

    // 3) AdminPage telemetry strip
    const adminView = render(
      <App
        bootstrap={{
          page: "admin",
          role: "admin",
          logoutCsrf: "logout-csrf",
          csrf: "admin-csrf",
          users: [],
          expiring: [],
          nearQuota: [],
          q: "",
          msg: "",
          err: "",
          totalCount: 0,
          activeCount: 0,
          poolShowcase: CURATED_SHOWCASE,
        }}
      />
    );
    const adminTelemetry = document.querySelector("[data-admin-pool-telemetry]") as HTMLElement;
    expect(adminTelemetry).toHaveTextContent("精选 P50 中位延迟");
    expect(adminTelemetry).toHaveTextContent("42 ms");
    expect(adminTelemetry).toHaveTextContent("P90 89 ms · 均值 1556 ms");
    adminView.unmount();

    // 4) PoolShowcaseBoard KPI + P50/P90 trend curves & summary badges
    render(<PoolShowcaseBoard initialShowcase={CURATED_SHOWCASE} role="anon" />);
    const board = document.querySelector("[data-pool-showcase-board]") as HTMLElement;
    expect(board).toHaveTextContent("精选 P50 中位延迟");
    expect(board).toHaveTextContent("P90 89 ms · 全池均值 1556 ms");

    const latencyChart = document.querySelector('[data-public-trend-chart="latency"]') as HTMLElement;
    await waitFor(() => {
      expect(latencyChart.querySelector("[data-metric-line-value]")).toHaveTextContent("42 ms");
    });
    expect(within(latencyChart).getByText("全球探测延迟趋势 (P50 / P90)")).toBeInTheDocument();
    const badges = latencyChart.querySelector("[data-metric-line-badges]") as HTMLElement;
    expect(badges).toHaveTextContent("P5042 ms");
    expect(badges).toHaveTextContent("P9089 ms");
    expect(badges).toHaveTextContent("均值1556 ms");
    const legend = latencyChart.querySelector("[data-metric-line-legend]") as HTMLElement;
    expect(legend).toHaveTextContent("P50 中位");
    expect(legend).toHaveTextContent("P90 分位");
    expect(legend).toHaveTextContent("24h 均值");
  });

  it("formats null, undefined, zero, and non-finite P50/P90 latencies as '—' and never '0 ms'", async () => {
    expect(fmtLatencyMs(null)).toBe("—");
    expect(fmtLatencyMs(undefined)).toBe("—");
    expect(fmtLatencyMs(0)).toBe("—");
    expect(fmtLatencyMs(-12)).toBe("—");
    expect(fmtLatencyMs(Number.NaN)).toBe("—");
    expect(fmtLatencyMs(Number.POSITIVE_INFINITY)).toBe("—");

    const nullShowcase: PublicPoolShowcase = {
      ...SAMPLE_POOL_SHOWCASE,
      avg_latency_ms: null,
      share_export: {
        ...SAMPLE_POOL_SHOWCASE.share_export,
        p50_latency_ms: null,
        p90_latency_ms: null,
        avg_latency_ms: null,
      },
    };

    const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url.startsWith("/ippool/api/public/trends")) {
        return new Response(
          JSON.stringify({
            ok: true,
            generated_at: "2026-12-17T00:00:00Z",
            hours: 24,
            bucket_minutes: 60,
            labels: ["00:00", "08:00"],
            health_rate_pct: [90, 92],
            avg_latency_ms: [null, null],
            p50_latency_ms: [null, null],
            p90_latency_ms: [null, null],
            summary: {
              current_health_rate_pct: 92,
              delta_health_rate_pct: 2,
              current_avg_latency_ms: null,
              current_p50_latency_ms: null,
              current_p90_latency_ms: null,
              total_probes: 20,
              ok_probes: 18,
            },
          }),
          { status: 200 }
        );
      }
      return new Response(JSON.stringify({}), { status: 200 });
    });
    vi.stubGlobal("fetch", fetchMock);

    render(<PoolShowcaseBoard initialShowcase={nullShowcase} role="anon" />);

    const board = document.querySelector("[data-pool-showcase-board]") as HTMLElement;
    expect(board).toHaveTextContent("精选 P50 中位延迟");
    expect(board).toHaveTextContent("P90 — · 全池均值 —");

    const latencyChart = document.querySelector('[data-public-trend-chart="latency"]') as HTMLElement;
    await waitFor(() => {
      expect(within(latencyChart).getByText("暂无延迟趋势样本")).toBeInTheDocument();
    });
    expect(latencyChart.querySelector("[data-metric-line-value]")).toHaveTextContent("—");
    expect(board.textContent).not.toContain("0 ms");
  });

  it("NodesPage renders SegmentedControl source filter, region chips, outlier-resistant P50 KPI, /ippool header link, and zero src/components/ippool imports", async () => {
    const user = userEvent.setup();

    // 1. Static chunk isolation guard
    expect(nodesPageSource).not.toMatch(/components\/ippool|IpPoolPage/);
    expect(dashboardPageSource).not.toMatch(/components\/ippool|IpPoolPage/);
    expect(landingPageSource).not.toMatch(/components\/ippool|IpPoolPage/);

    // 2. Unit assertions on classifyNodeSource, calcPercentile, detectNodeRegion
    expect(classifyNodeSource({ name: "[ip-pool] 🇭🇰 HK · a", type: "http" })).toBe("ip-pool");
    expect(classifyNodeSource({ name: "edge-1", type: "http", source: "ip-pool" })).toBe("ip-pool");
    expect(classifyNodeSource({ name: "edge-2", type: "vless", group: "IP-Pool 精选" })).toBe("ip-pool");
    expect(classifyNodeSource({ name: "[自建] 🇯🇵 日本-01", type: "vless" })).toBe("core");
    expect(calcPercentile([35, 12000, 55, 85, 145], 0.5)).toBe(85);
    expect(calcPercentile([null, 0, Number.NaN, -5], 0.5)).toBeNull();
    expect(detectNodeRegion({ name: "[ip-pool] 🇺🇸 US-W · node-2", type: "http" })).toBe("美国");

    const { rerender } = render(
      <App
        bootstrap={{
          page: "nodes",
          role: "user",
          logoutCsrf: "logout-csrf",
          error: "",
          aligned: true,
          alignedAt: "2026-12-17T01:00:00Z",
          nodes: [
            { name: "[ip-pool] 🇭🇰 HK · node-1", type: "http", source: "ip-pool", status: "alive", alive: true, delay: 35, udp: true },
            { name: "[ip-pool] 🇺🇸 US-W · node-2", type: "http", source: "ip-pool", status: "alive", alive: true, delay: 145, udp: true },
            { name: "[ip-pool] 🇯🇵 JP · node-3", type: "socks5", status: "alive", alive: true, delay: 55, udp: false },
            { name: "[自建] 🇯🇵 日本-东京-01", type: "vless", source: "core", status: "alive", alive: true, delay: 85, udp: true },
            { name: "[自建] 🇺🇸 美国-家宽-02", type: "trojan", group: "核心节点", status: "suspect", alive: false, delay: 12000, fails: 1, udp: true },
            { name: "[自建] 🇭🇰 香港-备用-03", type: "vless", status: "dead", alive: false, delay: null, udp: false },
          ],
        }}
      />
    );

    // PageHeader has 全局数据看板 -> /ippool link
    const boardLink = screen.getByRole("link", { name: "全局数据看板" });
    expect(boardLink).toHaveAttribute("href", "/ippool");

    // MetricStrip features outlier-resistant P50 median (85 ms instead of 2464 ms mean)
    const metricStrip = document.querySelector("[data-metric-strip]") as HTMLElement;
    expect(metricStrip).toHaveTextContent("P50 中位延迟");
    expect(metricStrip).toHaveTextContent("85 ms");
    const latencyValueEl = Array.from(metricStrip.querySelectorAll("span")).find(
      (el) => el.textContent === "85 ms"
    );
    expect(latencyValueEl).toBeTruthy();
    expect(latencyValueEl!.className).toContain("whitespace-nowrap");

    // SegmentedControl source filter: 全部 / IP-Pool 精选 / 自建与核心
    const sourceGroup = screen.getByRole("radiogroup", { name: "节点来源筛选" });
    const allRadio = within(sourceGroup).getByRole("radio", { name: /全部/ });
    const poolRadio = within(sourceGroup).getByRole("radio", { name: /IP-Pool 精选/ });
    const coreRadio = within(sourceGroup).getByRole("radio", { name: /自建与核心/ });
    expect(allRadio).toHaveAttribute("aria-checked", "true");

    await user.click(poolRadio);
    expect(poolRadio).toHaveAttribute("aria-checked", "true");
    expect(screen.getByText("[ip-pool] 🇭🇰 HK · node-1")).toBeInTheDocument();
    expect(screen.getByText("[ip-pool] 🇯🇵 JP · node-3")).toBeInTheDocument();
    expect(screen.queryByText("[自建] 🇯🇵 日本-东京-01")).not.toBeInTheDocument();
    // Median of [35, 55, 145] = 55 ms
    expect(metricStrip).toHaveTextContent("55 ms");

    await user.click(coreRadio);
    expect(coreRadio).toHaveAttribute("aria-checked", "true");
    expect(screen.getByText("[自建] 🇯🇵 日本-东京-01")).toBeInTheDocument();
    expect(screen.queryByText("[ip-pool] 🇭🇰 HK · node-1")).not.toBeInTheDocument();

    await user.click(allRadio);
    expect(screen.getByText("[ip-pool] 🇭🇰 HK · node-1")).toBeInTheDocument();
    expect(screen.getByText("[自建] 🇯🇵 日本-东京-01")).toBeInTheDocument();

    // Quick region toggle chips
    const regionChips = document.querySelector("[data-region-chips]") as HTMLElement;
    expect(regionChips).toBeInTheDocument();
    const usChip = regionChips.querySelector('[data-region-chip="美国"]') as HTMLButtonElement;
    expect(usChip).toBeInTheDocument();
    await user.click(usChip);
    expect(usChip).toHaveAttribute("aria-pressed", "true");
    expect(screen.getByText("[ip-pool] 🇺🇸 US-W · node-2")).toBeInTheDocument();
    expect(screen.getByText("[自建] 🇺🇸 美国-家宽-02")).toBeInTheDocument();
    expect(screen.queryByText("[ip-pool] 🇭🇰 HK · node-1")).not.toBeInTheDocument();

    // Toggle region chip off clears filter
    await user.click(usChip);
    expect(usChip).toHaveAttribute("aria-pressed", "false");
    expect(screen.getByText("[ip-pool] 🇭🇰 HK · node-1")).toBeInTheDocument();

    // Filtering to dead nodes (no positive delays) falls back to "—" and never "0 ms"
    const statusTablist = screen.getByRole("tablist", { name: "按节点状态筛选" });
    await user.click(within(statusTablist).getByRole("tab", { name: /死亡/ }));
    expect(metricStrip).toHaveTextContent("—");
    expect(metricStrip.textContent).not.toContain("0 ms");

    // Admin role on /nodes directs 全局数据看板 to unified /admin?tab=showcase
    rerender(
      <App
        bootstrap={{
          page: "nodes",
          role: "admin",
          logoutCsrf: "logout-csrf",
          error: "",
          aligned: true,
          alignedAt: "2026-12-17T01:00:00Z",
          nodes: [],
        }}
      />
    );
    expect(screen.getByRole("link", { name: "全局数据看板" })).toHaveAttribute(
      "href",
      "/admin?tab=showcase"
    );
  });

  it("updates pool_p50/p90 on /nodes/api refresh, aborts overlapping refreshes, and never renders 0 ms for zero-delay nodes", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    try {
      let resolveFirst!: (resp: Response) => void;
      const signals: Array<AbortSignal | null | undefined> = [];
      let callIdx = 0;

      const fetchMock = vi.fn((input: RequestInfo | URL, init?: RequestInit) => {
        const url = String(input);
        if (url === "/nodes/api") {
          callIdx += 1;
          signals.push(init?.signal);
          if (callIdx === 1) {
            return new Promise<Response>((resolve) => {
              resolveFirst = resolve;
            });
          }
          return Promise.resolve(
            new Response(
              JSON.stringify({
                ok: true,
                nodes: [
                  {
                    name: "[ip-pool] 🇭🇰 HK · pending-after-refresh",
                    type: "http",
                    source: "ip-pool",
                    status: "pending",
                    alive: false,
                    delay: 0,
                  },
                ],
                pool_p50_latency_ms: 73,
                pool_p90_latency_ms: 142,
                error: null,
              }),
              { status: 200 }
            )
          );
        }
        return Promise.resolve(new Response(JSON.stringify({}), { status: 200 }));
      });
      vi.stubGlobal("fetch", fetchMock);

      const { unmount } = render(
        <App
          bootstrap={{
            page: "nodes",
            role: "user",
            logoutCsrf: "logout-csrf",
            error: "",
            aligned: true,
            alignedAt: "2026-12-17T01:00:00Z",
            pool_p50_latency_ms: 48,
            pool_p90_latency_ms: 95,
            nodes: [
              {
                name: "[ip-pool] 🇭🇰 HK · zero-delay",
                type: "http",
                source: "ip-pool",
                status: "alive",
                alive: true,
                delay: 0,
              },
              {
                name: "[自建] 🇺🇸 US · dead-1",
                type: "vless",
                status: "dead",
                alive: false,
                delay: null,
              },
            ],
          }}
        />
      );

      const strip = document.querySelector("[data-metric-strip]") as HTMLElement;
      expect(strip).toHaveTextContent("48 ms");
      expect(strip).toHaveTextContent("P90 95 ms");
      // Alive node with delay: 0 renders fallback "未测" and never "0 ms"
      expect(document.body.textContent).not.toContain("0 ms");

      // 1) Manual refresh starts request #1 (remains pending)
      fireEvent.click(screen.getByRole("button", { name: "刷新" }));
      expect(callIdx).toBe(1);
      expect(signals[0]?.aborted).toBe(false);

      // 2) 15s auto-poll overlaps -> aborts request #1 and updates live pool_p50/p90
      await act(async () => {
        await vi.advanceTimersByTimeAsync(15050);
      });
      expect(callIdx).toBe(2);
      expect(signals[0]?.aborted).toBe(true);
      await waitFor(() => {
        expect(strip).toHaveTextContent("73 ms");
        expect(strip).toHaveTextContent("P90 142 ms");
      });
      expect(screen.getByText("[ip-pool] 🇭🇰 HK · pending-after-refresh")).toBeInTheDocument();
      expect(document.body.textContent).not.toContain("0 ms");

      // 3) Late resolution of stale request #1 must NOT overwrite fresher state
      await act(async () => {
        resolveFirst(
          new Response(
            JSON.stringify({
              ok: true,
              nodes: [
                {
                  name: "[ip-pool] 🇸🇬 SG · stale-node",
                  type: "http",
                  source: "ip-pool",
                  status: "pending",
                  alive: false,
                  delay: null,
                },
              ],
              pool_p50_latency_ms: 999,
              pool_p90_latency_ms: 1999,
              error: null,
            }),
            { status: 200 }
          )
        );
        await Promise.resolve();
      });
      expect(strip).toHaveTextContent("73 ms");
      expect(strip).toHaveTextContent("P90 142 ms");
      expect(screen.queryByText("[ip-pool] 🇸🇬 SG · stale-node")).not.toBeInTheDocument();

      unmount();
    } finally {
      vi.useRealTimers();
    }
  });
});

describe("4. All-Qualified Mode (limit=0) UI Support", () => {
  const FULL_QUALIFIED_SHOWCASE: PublicPoolShowcase = {
    ...SAMPLE_POOL_SHOWCASE,
    share_export: {
      ...SAMPLE_POOL_SHOWCASE.share_export,
      count: 280,
      limit: 0,
      qualified: 320,
      p50_latency_ms: 42.3,
      p90_latency_ms: 88.6,
      avg_latency_ms: 51.0,
    },
    local_sync: {
      status: "fresh",
      count: 280,
      limit: 0,
      share_node_count: 288,
    },
  };

  it("renders limit=0 all-qualified labels and TargetGauge math across PoolShowcaseBoard, DashboardPoolShowcasePanel, AdminPage, and LandingPage", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL) => {
        const url = String(input);
        if (url.startsWith("/ippool/api/public/trends")) {
          return new Response(
            JSON.stringify({
              ok: true,
              generated_at: "2026-12-17T00:00:00Z",
              hours: 24,
              bucket_minutes: 60,
              labels: ["00:00", "12:00"],
              health_rate_pct: [90, 92],
              avg_latency_ms: [55, 51],
              p50_latency_ms: [44, 42],
              p90_latency_ms: [90, 89],
              summary: {
                current_health_rate_pct: 92,
                delta_health_rate_pct: 2,
                current_avg_latency_ms: 51,
                current_p50_latency_ms: 42,
                current_p90_latency_ms: 89,
                total_probes: 200,
                ok_probes: 184,
              },
            }),
            { status: 200 }
          );
        }
        return new Response(JSON.stringify({}), { status: 200 });
      })
    );

    // 1) PoolShowcaseBoard with limit=0 (280 / 320 qualified)
    const boardView = render(<PoolShowcaseBoard initialShowcase={FULL_QUALIFIED_SHOWCASE} role="anon" />);
    const board = document.querySelector("[data-pool-showcase-board]") as HTMLElement;
    expect(board).toHaveTextContent("本地同步 280 条（全量达标）");
    expect(board).toHaveTextContent("/ 全量达标");
    expect(board).toHaveTextContent("全量达标 Clash 精选出口 + 全球地区 url-test 自动测速分组");
    expect(board).not.toHaveTextContent("百条 Clash");
    expect(board).not.toHaveTextContent("/ 0");

    const gauges = board.querySelectorAll("[data-target-gauge]");
    expect(gauges).toHaveLength(2);
    expect(gauges[1]).toHaveAttribute("aria-label", "Clash 达标入池率: 280 条 / 320 条");
    expect(gauges[1]).toHaveTextContent("Clash 达标入池率");
    expect(gauges[1]).toHaveTextContent("全量达标模式 · 已入池 280 / 合格 320 条");

    // Zero count & zero qualified edge case -> TargetGauge target clamps to Math.max(1, 0, 0) = 1
    boardView.rerender(
      <PoolShowcaseBoard
        initialShowcase={{
          ...FULL_QUALIFIED_SHOWCASE,
          share_export: {
            ...FULL_QUALIFIED_SHOWCASE.share_export,
            count: 0,
            limit: 0,
            qualified: 0,
          },
          local_sync: {
            status: "stale",
            count: 0,
            limit: 0,
            share_node_count: 0,
          },
        }}
        role="anon"
      />
    );
    const zeroGauges = document.querySelectorAll("[data-target-gauge]");
    expect(zeroGauges[1]).toHaveAttribute("aria-label", "Clash 达标入池率: 0 条 / 1 条");
    boardView.unmount();

    // 2) DashboardPoolShowcasePanel with limit=0
    const dashView = render(
      <App
        bootstrap={{
          page: "dashboard",
          role: "user",
          logoutCsrf: "logout-csrf",
          csrf: "dash-csrf",
          user: {
            id: "u-1",
            username: "alice",
            role: "user",
            status: "active",
            quotaBytes: 100 * 1024 ** 3,
            usedBytes: 10 * 1024 ** 3,
            expireTs: 0,
            cycleStart: 1700000000,
            resetDay: 1,
          },
          statusReason: "",
          subUrl: "https://sub.example.test/sub/tok123",
          subKind: "token",
          exportUrl: "/sub/download",
          clientLinks: SAMPLE_CLIENT_LINKS,
          qrTargets: SEVEN_QR_TARGETS,
          nodeCount: 280,
          lastUsed: 0,
          cycleStart: 1700000000,
          nextReset: "2026-12-31",
          resetDay: 1,
          msg: "",
          err: "",
          poolShowcase: FULL_QUALIFIED_SHOWCASE,
        }}
      />
    );
    const dashPanel = document.querySelector("[data-dashboard-pool-showcase]") as HTMLElement;
    expect(dashPanel).toHaveTextContent("全量达标 Clash 精选出口 + 全球地区 url-test 自动测速分组");
    expect(dashPanel).toHaveTextContent("280 条");
    expect(dashPanel).toHaveTextContent("合格 320 · 全量达标");
    expect(dashPanel).toHaveTextContent("本地共享同步：280 条（全量达标）");
    expect(dashPanel).not.toHaveTextContent("百条 Clash");
    expect(dashPanel).not.toHaveTextContent("/ 0");
    dashView.unmount();

    // 3) AdminPage MetricStrip (online limit=0 and offline limit=0)
    const adminBase = {
      page: "admin" as const,
      role: "admin" as const,
      logoutCsrf: "logout-csrf",
      csrf: "admin-csrf",
      users: [],
      expiring: [],
      nearQuota: [],
      q: "",
      msg: "",
      err: "",
      totalCount: 0,
      activeCount: 0,
    };
    const adminView = render(<App bootstrap={{ ...adminBase, poolShowcase: FULL_QUALIFIED_SHOWCASE }} />);
    const adminOnlineStrip = document.querySelector("[data-admin-pool-telemetry]") as HTMLElement;
    expect(adminOnlineStrip).toHaveTextContent("280 条");
    expect(adminOnlineStrip).toHaveTextContent("合格 320 · 全量达标");
    expect(adminOnlineStrip).not.toHaveTextContent("/ 0");

    adminView.rerender(
      <App
        bootstrap={{
          ...adminBase,
          poolShowcase: {
            ...FULL_QUALIFIED_SHOWCASE,
            ok: false,
            pool_reachable: false,
          },
        }}
      />
    );
    const adminOfflineStrip = document.querySelector("[data-admin-pool-telemetry]") as HTMLElement;
    expect(adminOfflineStrip).toHaveTextContent("本地同步缓存");
    expect(adminOfflineStrip).toHaveTextContent("280 条");
    expect(adminOfflineStrip).not.toHaveTextContent("/ 0");
    adminView.unmount();

    // 4) LandingPage StatsBand with limit=0
    render(
      <App
        bootstrap={{
          page: "landing",
          role: "anon",
          logoutCsrf: "",
          nodeCount: 280,
          regions: [{ region: "香港", count: 40 }],
          clients: ["Clash Verge Rev"],
          formatCount: 5,
          poolShowcase: FULL_QUALIFIED_SHOWCASE,
        }}
      />
    );
    const band = document.querySelector("[data-stats-band]") as HTMLElement;
    expect(band).toHaveTextContent("Clash 精选出口 280 条（全量达标） · 实时同步");
    expect(band).not.toHaveTextContent("/ 0");
  });
});
