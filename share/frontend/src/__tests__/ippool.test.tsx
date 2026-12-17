import "./setup";
import React from "react";
import { describe, it, expect, vi, beforeEach, afterEach } from "vitest";
import { render, screen, fireEvent, waitFor, within, act } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import App from "../App";
import { AppShell } from "../layout/AppShell";
import MetricLineChart from "../components/awesome-ui/MetricLineChart";
import { TargetGauge } from "../components/awesome-ui/TargetGauge";
import { Tabs } from "../components/awesome-ui/Tabs";
import { AnimatedCounter } from "../components/awesome-ui/AnimatedCounter";
import { HygieneDrawer, NodeInspectorDrawer } from "../components/ippool/SubscriptionDrawers";
import { labelRegion } from "../components/ippool/shared";
import type { IpPoolBootstrap, PoolManageNode, ProbeResult, SingleProbeResult } from "../types/ippool";

function makeBootstrap(overrides?: Partial<IpPoolBootstrap>): IpPoolBootstrap {
  return {
    page: "ippool",
    role: "admin",
    actor: "admin1",
    logoutCsrf: "logout-csrf-1",
    csrf: "csrf-ippool-1",
    overview: {
      ok: true,
      generated_at: "2026-12-15T00:00:00Z",
      pool_reachable: true,
      can_manage: true,
      error: "",
      summary: {
        generated_at: "2026-12-15T00:00:00Z",
        contract_version: "health-events.v1",
        pool_health: {
          total_nodes: 120,
          by_status: { healthy: 96, degraded: 8, half_open: 2, dead: 10, unprobed: 2, disabled: 2 },
          share_mapped: { alive: 96, suspect: 10, dead: 10, unmanaged: 4 },
        },
        regions: {
          hk: { total: 40, healthy: 34, avg_latency_ms: 42.3 },
          jp: { total: 50, healthy: 42, avg_latency_ms: 78.1 },
          sg: { total: 30, healthy: 20, avg_latency_ms: 66.5 },
        },
        egress_types: { clash_proxy: 112, direct_vps: 8 },
        tiers: { standard: 112, premium: 8 },
        share_export: {
          count: 30,
          eligible: 96,
          qualified: 74,
          generation: 18,
          membership_hash: "feedhash1",
          regions: { hk: 10, jp: 12, sg: 8 },
          share_allow_nodes: ["clash-25947-sub-000"],
          share_deny_nodes: [],
          selected_nodes: [
            {
              name: "clash-25947-sub-000",
              region: "hk",
              status: "healthy",
              share_status: "alive",
              quality_score: 92.0,
              latency_ms: 41.2,
              egress_type: "clash_proxy",
              tier: "standard",
              source: "s12",
              share_policy: "allow",
            },
          ],
        },
        bindings: { total: 45, by_region: { hk: 25, jp: 20 } },
        quarantines: { active_nodes: 1, by_service: { backbone: 1 } },
        backbone: {
          entries_total: 4,
          entries_published: 4,
          latency_pairs: 12,
          reconcile: {
            date_utc: "2026-12-15",
            ingress_total_bytes: 102400,
            exit_total_bytes: 102000,
            drift_bytes: 400,
            drift_ratio: 0.0039,
            alert: false,
          },
        },
        health_events: {
          buffered: 1,
          capacity: 500,
          counts_by_source: { pool: { alive: 1 } },
          recent: [
            {
              name: "clash-25947-sub-000",
              source: "pool",
              status: "healthy",
              pool_status: "healthy",
              share_status: "alive",
              at: "2026-12-15T00:00:00Z",
              latency_ms: 41.2,
              reason: "probe_ok",
            },
            {
              name: "share-node-1",
              source: "share",
              status: "suspect",
              pool_status: "degraded",
              share_status: "suspect",
              at: "2026-12-15T00:05:00Z",
              latency_ms: 88.0,
              reason: "alive->suspect",
            },
          ],
        },
      },
      subscriptions: {
        contract_version: "subscriptions.v1",
        summary: {
          total_sources: 2,
          enabled_sources: 1,
          disabled_sources: 1,
          warning_sources: 0,
          total_live_nodes: 48,
          healthy_live_nodes: 42,
        },
        maintenance_policy: {
          sub_death_after: 3,
          probe_interval_s: 300,
          sick_probe_interval_s: 60,
          janitor_freeze_hours: 24,
          janitor_evict_days: 7,
        },
        sources: [
          {
            slot: 12,
            env_key: "SUB12_URL",
            tag: "s12",
            enabled: true,
            disabled_reason: null,
            url_masked: "https://vendor12.example.test/••••#abcdef",
            url_fingerprint: "abcdef123456",
            relay: "",
            label: "Vendor12",
            notes: "APAC Primary",
            region_override: "",
            fail_streak: 0,
            zero_healthy_streak: 4,
            last_healthy_at: null,
            slot_count: 48,
            live_nodes: { total: 48, healthy: 42, degraded: 2, dead: 4, avg_latency_ms: 61.5, regions: { hk: 20, jp: 28 } },
            last_probe: null,
            created_at: null,
            updated_at: null,
          },
          {
            slot: 14,
            env_key: "SUB14_URL",
            tag: "s14",
            enabled: false,
            disabled_reason: "DISABLED_DEAD_20261209",
            url_masked: "https://dead14.example.test/••••#112233",
            url_fingerprint: "112233445566",
            relay: "SKYWARD-RELAY",
            label: "DeadVendor14",
            notes: "",
            region_override: "",
            fail_streak: 3,
            slot_count: 0,
            live_nodes: { total: 0, healthy: 0, degraded: 0, dead: 0, avg_latency_ms: null, regions: {} },
            last_probe: null,
            created_at: null,
            updated_at: null,
          },
        ],
        available_relays: ["SKYWARD-RELAY"],
      },
      jobs: {
        running: false,
        active_job: null,
        jobs: [],
        cron_log_tail: ["[04:30:00] deployed: 48 sub nodes, verified listening=48"],
      },
      local: {
        uptime_s: 38 * 3600,
        pool_feed: { status: "fresh", count: 30, contract: "clash-export.v1" },
        usage_outbox: { enabled: true, pending: 0, quarantined: 0 },
      },
    },
    ...overrides,
  };
}

describe("Isolated IP-Pool Console & Relative Clash Isolation", () => {
  beforeEach(() => {
    vi.restoreAllMocks();
    window.history.replaceState(null, "", "/");
  });

  afterEach(() => {
    window.history.replaceState(null, "", "/");
  });

  it("exposes unified IP-Pool ops group ONLY to admins while exposing public showcase route to members inside AppShell and hiding both from anon", () => {
    const { rerender } = render(
      <AppShell role="anon" active="landing">
        <div>anon</div>
      </AppShell>
    );
    expect(screen.queryByText("IP-Pool 运维")).not.toBeInTheDocument();
    expect(screen.queryByText("池态势可视化")).not.toBeInTheDocument();
    expect(screen.queryByText("实时数据看板")).not.toBeInTheDocument();
    expect(document.querySelector('[data-bottomtab-item="ippool"]')).not.toBeInTheDocument();
    expect(document.querySelector('[data-bottomtab-item="admin-overview"]')).not.toBeInTheDocument();

    rerender(
      <AppShell role="user" active="dashboard" logoutCsrf="c">
        <div>member</div>
      </AppShell>
    );
    expect(screen.queryByText("IP-Pool 运维")).not.toBeInTheDocument();
    expect(screen.queryByText("独立工作台")).not.toBeInTheDocument();
    expect(screen.queryByText("池态势可视化")).not.toBeInTheDocument();
    expect(screen.getAllByText("实时数据看板").length).toBeGreaterThanOrEqual(1);
    const memberIpTab = document.querySelector('[data-bottomtab-item="ippool"]') as HTMLElement;
    expect(memberIpTab).toBeInTheDocument();
    expect(memberIpTab).toHaveTextContent("看板");
    const memberStickyHeader = document.querySelector("header.sticky") as HTMLElement;
    expect(memberStickyHeader.className).toContain("bg-[var(--paper-solid)]");
    expect(memberStickyHeader.className).not.toContain("mc-glass-chrome");

    rerender(
      <AppShell role="admin" active="admin" logoutCsrf="c">
        <div>admin</div>
      </AppShell>
    );
    expect(screen.queryByText("独立工作台")).not.toBeInTheDocument();
    expect(screen.getAllByText("IP-Pool 运维").length).toBeGreaterThanOrEqual(1);
    expect(screen.getAllByText("池态势可视化").length).toBeGreaterThanOrEqual(1);
    expect(screen.getAllByText("订阅源自动维护").length).toBeGreaterThanOrEqual(1);
    expect(screen.getAllByText("自动巡检与刷新").length).toBeGreaterThanOrEqual(1);
    expect(screen.getAllByText("共享出口治理").length).toBeGreaterThanOrEqual(1);
    expect(screen.getAllByText("健康事件与对账").length).toBeGreaterThanOrEqual(1);
    const mobileIpTab = document.querySelector('[data-bottomtab-item="admin-overview"]') as HTMLElement;
    expect(mobileIpTab).toBeInTheDocument();
    expect(mobileIpTab).toHaveTextContent("IP池");

    rerender(
      <AppShell role="admin" active="admin-subscriptions" logoutCsrf="c">
        <div>admin subs</div>
      </AppShell>
    );
    expect(document.querySelector('[data-bottomtab-item="admin-overview"]')).toHaveAttribute(
      "aria-current",
      "page"
    );

    rerender(
      <AppShell role="admin" active="admin-showcase" logoutCsrf="c">
        <div>admin showcase</div>
      </AppShell>
    );
    expect(document.querySelector('[data-bottomtab-item="admin"]')).toHaveAttribute(
      "aria-current",
      "page"
    );
  });

  it("renders IpPoolPage inside unified AppShell with donuts, preflight import, probe-all, and share governance", async () => {
    const user = userEvent.setup();
    const bootstrap = makeBootstrap();

    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      if (url === "/ippool/api/subscriptions/preflight") {
        return new Response(
          JSON.stringify({
            ok: true,
            url_masked: "https://newsub.example.test/••••#998877",
            url_fingerprint: "998877665544",
            duplicate_of: null,
            http_status: 200,
            format: "clash_yaml",
            raw_count: 14,
            valid_count: 12,
            filtered_info_count: 2,
            filtered_junk_count: 0,
            protocols: { vless: 12 },
            regions: { jp: 12 },
            sample_names: ["JP-01"],
            userinfo: null,
            error: null,
            checked_at: "2026-12-15T00:00:00Z",
          }),
          { status: 200 }
        );
      }
      if (url === "/ippool/api/subscriptions" && init?.method === "POST") {
        return new Response(
          JSON.stringify({
            source: {
              slot: 15,
              env_key: "SUB15_URL",
              tag: "s15",
              enabled: true,
              url_masked: "https://newsub.example.test/••••#998877",
              label: "newsub.example.test",
            },
          }),
          { status: 201 }
        );
      }
      if (url === "/ippool/api/subscriptions/probe-all") {
        return new Response(
          JSON.stringify({
            probed: 1,
            ok_count: 1,
            failed_count: 0,
            expired_slots: [],
            dead_slots: [],
            auto_disabled_slots: [],
            checked_at: "2026-12-15T00:01:00Z",
          }),
          { status: 200 }
        );
      }
      if (url.startsWith("/ippool/api/nodes?") || url === "/ippool/api/nodes") {
        return new Response(
          JSON.stringify({
            ok: true,
            total: 1,
            page: 1,
            page_size: 20,
            total_pages: 1,
            regions: ["hk"],
            sources: ["s12"],
            items: [
              {
                name: "clash-25947-sub-000",
                region: "hk",
                status: "healthy",
                share_status: "alive",
                egress_type: "clash_proxy",
                tier: "standard",
                quality_score: 92.0,
                latency_ms: 41.2,
                consecutive_failures: 0,
                share_policy: "allow",
                source: "s12",
                exit_ip: "1.2.3.4",
                vendor_name: "s12-HK-01",
                tags: ["clash", "sub", "s12", "share_allow"],
              },
            ],
          }),
          { status: 200 }
        );
      }
      if (url === "/ippool/api/nodes/share-policy") {
        return new Response(JSON.stringify({ name: "clash-25947-sub-000", policy: "deny" }), { status: 200 });
      }
      if (url === "/ippool/api/overview") {
        return new Response(JSON.stringify(bootstrap.overview), { status: 200 });
      }
      return new Response(JSON.stringify({}), { status: 200 });
    });
    vi.stubGlobal("fetch", fetchMock);

    render(<App bootstrap={bootstrap} />);

    // Unified AppShell sidebar + data-pool-console container + solid opaque mobile sticky header
    const consoleRoot = document.querySelector("[data-pool-console]") as HTMLElement;
    expect(consoleRoot).toBeInTheDocument();
    const sideNav = document.querySelector("[data-side-nav]") as HTMLElement;
    expect(sideNav).toBeInTheDocument();
    expect(within(sideNav).getByText("IP-Pool 运维")).toBeInTheDocument();
    expect(sideNav.querySelector('[data-nav-id="admin"]')).toBeInTheDocument();
    expect(sideNav.querySelector('[data-nav-id="dashboard"]')).toBeInTheDocument();
    const mobileHeader = document.querySelector("header.sticky") as HTMLElement;
    expect(mobileHeader).toBeInTheDocument();
    expect(mobileHeader.className).toContain("bg-[var(--paper-solid)]");
    expect(mobileHeader.className).not.toContain("mc-glass-chrome");
    expect(screen.getByText("IP-Pool 运维控制台")).toBeInTheDocument();

    // Overview charts rendered cleanly with CSS var colors
    const donuts = document.querySelectorAll("[data-donut-card]");
    expect(donuts.length).toBe(3);

    // Switch to Subscriptions section
    await user.click(screen.getByRole("button", { name: /订阅源自动维护/ }));
    expect(screen.getByText("Vendor12")).toBeInTheDocument();
    expect(screen.getByText("https://vendor12.example.test/••••#abcdef")).toBeInTheDocument();

    // Run batch probe-all
    await user.click(screen.getByRole("button", { name: "全量巡检" }));
    await waitFor(
      () => {
        expect(screen.getByText(/全量巡检完成：共检测 1 源/)).toBeInTheDocument();
      },
      { timeout: 4000 }
    );

    // Open import drawer, preflight & import
    await user.click(screen.getAllByRole("button", { name: "导入订阅" })[0]);
    const urlInput = screen.getByLabelText(/订阅链接/);
    await user.type(urlInput, "https://newsub.example.test/sub?token=abc");
    await user.click(screen.getByRole("button", { name: "预检解析" }));
    await waitFor(
      () => {
        expect(document.querySelector("[data-preflight-card]")).toBeInTheDocument();
      },
      { timeout: 4000 }
    );
    expect(within(document.querySelector("[data-preflight-card]") as HTMLElement).getByText("12")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "确认导入并入池" }));
    await waitFor(
      () => {
        expect(fetchMock).toHaveBeenCalledWith(
          "/ippool/api/subscriptions",
          expect.objectContaining({ method: "POST" })
        );
        expect(fetchMock).toHaveBeenCalledWith(
          "/ippool/api/subscriptions/refresh",
          expect.objectContaining({
            method: "POST",
            body: expect.stringContaining('"slots":[15]'),
          })
        );
        expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
      },
      { timeout: 4000 }
    );

    // Switch to Share Governance tab & update share policy
    await user.click(screen.getByRole("button", { name: /共享出口治理/ }));
    await waitFor(
      () => {
        expect(fetchMock).toHaveBeenCalledWith(
          expect.stringContaining("/ippool/api/nodes"),
          expect.anything()
        );
      },
      { timeout: 4000 }
    );
    await waitFor(
      () => {
        expect(screen.getAllByText("clash-25947-sub-000").length).toBeGreaterThanOrEqual(1);
      },
      { timeout: 4000 }
    );
    await user.click(screen.getByRole("button", { name: "屏蔽" }));
    await waitFor(
      () => {
        expect(fetchMock).toHaveBeenCalledWith(
          "/ippool/api/nodes/share-policy",
          expect.objectContaining({ method: "POST" })
        );
      },
      { timeout: 4000 }
    );
  }, 15000);

  it("supports URL hash routing, targeted slot refresh, HygieneDrawer, Top-30 preview, batch policy, NodeInspectorDrawer, quarantines, and outbox cutover board", async () => {
    const user = userEvent.setup();
    window.history.replaceState(null, "", "/ippool#diagnostics");
    const bootstrap = makeBootstrap();

    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      if (url === "/ippool/api/quarantines") {
        return new Response(
          JSON.stringify({
            ok: true,
            total_active: 1,
            active: [
              {
                ban_id: "ban-active-1",
                service: "grok",
                node_name: "clash-25947-sub-000",
                exit_ip: "203.0.113.5",
                isp: "Cloudflare",
                reason: "http_405",
                quarantined_until: "2099-01-01T00:00:00Z",
              },
            ],
            history: [],
          }),
          { status: 200 }
        );
      }
      if (url === "/ippool/api/quarantines/release") {
        return new Response(JSON.stringify({ success: true, released: 1 }), { status: 200 });
      }
      if (url === "/ippool/api/subscriptions/hygiene") {
        const body = init?.body ? JSON.parse(String(init.body)) : {};
        return new Response(
          JSON.stringify({
            dry_run: Boolean(body.dry_run),
            candidates: [
              {
                slot: 12,
                env_key: "SUB12_URL",
                label: "Vendor12",
                url_masked: "https://vendor12.example.test/••••#abcdef",
                fail_streak: 0,
                zero_healthy_streak: 4,
                reasons: ["zero_healthy_streak"],
              },
            ],
            disabled_slots: body.dry_run ? [] : [12],
            disabled_count: body.dry_run ? 0 : 1,
            skipped_too_new: [99],
            skipped_guardrail: [],
            remaining_enabled: 5,
          }),
          { status: 200 }
        );
      }
      if (url === "/ippool/api/subscriptions/refresh") {
        return new Response(
          JSON.stringify({ job: { id: "job-slot-12", target: "sub", slots: [12] } }),
          { status: 202 }
        );
      }
      if (url.startsWith("/ippool/api/nodes?") || url === "/ippool/api/nodes") {
        return new Response(
          JSON.stringify({
            ok: true,
            total: 2,
            page: 1,
            page_size: 20,
            total_pages: 1,
            regions: ["hk", "jp"],
            sources: ["s12", "home"],
            items: [
              {
                name: "clash-25947-sub-000",
                region: "hk",
                status: "healthy",
                share_status: "alive",
                egress_type: "clash_proxy",
                tier: "standard",
                quality_score: 92.0,
                latency_ms: 41.2,
                consecutive_failures: 0,
                share_policy: "allow",
                source: "s12",
                exit_ip: "1.2.3.4",
                vendor_name: "s12-HK-01",
                tags: ["clash", "sub", "s12"],
              },
              {
                name: "home-jp-res",
                region: "jp",
                status: "degraded",
                share_status: "suspect",
                egress_type: "residential",
                tier: "premium",
                quality_score: 88.5,
                latency_ms: 55.0,
                consecutive_failures: 2,
                share_policy: "auto",
                source: "home",
                exit_ip: "198.51.100.8",
                vendor_name: "JP-Home",
                tags: ["residential", "home"],
              },
            ],
          }),
          { status: 200 }
        );
      }
      if (url === "/ippool/api/nodes/share-policy/batch") {
        return new Response(JSON.stringify({ updated_count: 2 }), { status: 200 });
      }
      if (url === "/ippool/api/nodes/probe") {
        return new Response(
          JSON.stringify({
            node_name: "home-jp-res",
            success: true,
            exit_ip: "198.51.100.8",
            latency_ms: 51.4,
            country_code: "JP",
          }),
          { status: 200 }
        );
      }
      if (url === "/ippool/api/nodes/reset-circuit") {
        return new Response(JSON.stringify({ message: "reset" }), { status: 200 });
      }
      if (url === "/ippool/api/overview") {
        return new Response(JSON.stringify(bootstrap.overview), { status: 200 });
      }
      return new Response(JSON.stringify({}), { status: 200 });
    });
    vi.stubGlobal("fetch", fetchMock);

    render(<App bootstrap={bootstrap} />);

    // Initial section comes from #diagnostics hash -> Outbox cutover board + quarantines + event pills
    const cutoverBoard = document.querySelector("[data-outbox-cutover-board]") as HTMLElement;
    expect(cutoverBoard).toBeInTheDocument();
    expect(cutoverBoard).toHaveTextContent("38.0h / 48.0h");
    expect(cutoverBoard).toHaveTextContent("pending=0");

    await waitFor(() => {
      expect(screen.getByText("grok")).toBeInTheDocument();
      expect(screen.getByText("http_405")).toBeInTheDocument();
    });

    // Source filter pills in Health Events
    const sourceFilterGroup = screen.getByRole("group", { name: "按来源筛选健康事件" });
    await user.click(within(sourceFilterGroup).getByRole("button", { name: "share" }));
    expect(screen.getByText("share-node-1")).toBeInTheDocument();
    expect(screen.queryByText("probe_ok")).not.toBeInTheDocument();

    // Release quarantine via ConfirmDialog
    await user.click(screen.getByRole("button", { name: "解除隔离" }));
    const relDialog = screen.getByRole("dialog", { name: "解除隔离 · clash-25947-sub-000" });
    await user.click(within(relDialog).getByRole("button", { name: "确认解除" }));
    await waitFor(() => {
      expect(fetchMock).toHaveBeenCalledWith(
        "/ippool/api/quarantines/release",
        expect.objectContaining({ method: "POST" })
      );
    });

    // Switch to Subscriptions via hashchange event -> check zero_healthy_streak tag, targeted refresh, & HygieneDrawer
    act(() => {
      window.history.replaceState(null, "", "/ippool#subscriptions");
      window.dispatchEvent(new HashChangeEvent("hashchange"));
    });
    await waitFor(() => {
      expect(screen.getByText("连续零健康 4 轮")).toBeInTheDocument();
    });

    // Open HygieneDrawer -> previews dry_run=true, then executes dry_run=false
    await user.click(screen.getByRole("button", { name: "死源体检 / 批量清理" }));
    const hygDialog = await screen.findByRole("dialog", { name: "订阅源死链体检与安全清理" });
    await waitFor(() => {
      expect(within(hygDialog).getByText("zero_healthy_streak")).toBeInTheDocument();
    });
    expect(within(hygDialog).getByText(/新生期保护跳过 1 源/)).toBeInTheDocument();
    await user.click(within(hygDialog).getByRole("button", { name: /确认软停用/ }));
    await waitFor(() => {
      expect(fetchMock).toHaveBeenCalledWith(
        "/ippool/api/subscriptions/hygiene",
        expect.objectContaining({
          method: "POST",
          body: expect.stringContaining('"dry_run":false'),
        })
      );
    });
    await user.click(within(hygDialog).getByRole("button", { name: "关闭抽屉" }));

    // Per-source targeted refresh passes slots: [12]
    await user.click(screen.getAllByRole("button", { name: "仅刷新" })[0]);
    await waitFor(() => {
      expect(fetchMock).toHaveBeenCalledWith(
        "/ippool/api/subscriptions/refresh",
        expect.objectContaining({
          method: "POST",
          body: expect.stringContaining('"slots":[12]'),
        })
      );
    });
    expect(window.location.hash).toBe("#automation");

    // Switch to Share Governance -> Top-30 preview, residential filter, batch policy, NodeInspectorDrawer
    await user.click(screen.getByRole("button", { name: /共享出口治理/ }));
    expect(window.location.hash).toBe("#share");
    await waitFor(() => {
      expect(screen.getByText("home-jp-res")).toBeInTheDocument();
    });

    const previewSection = document.querySelector("[data-share-export-preview]") as HTMLElement;
    expect(previewSection).toBeInTheDocument();
    expect(within(previewSection).getByText("clash-25947-sub-000")).toBeInTheDocument();

    // Residential / standalone preset filters out s12 clash_proxy node
    await user.click(screen.getByRole("button", { name: /家宽 \/ 独立节点/ }));
    await waitFor(() => {
      expect(screen.getByText("home-jp-res")).toBeInTheDocument();
    });
    expect(screen.queryByRole("checkbox", { name: "选择节点 clash-25947-sub-000" })).not.toBeInTheDocument();

    // Select node & trigger batch share-policy
    await user.click(screen.getByRole("checkbox", { name: "选择节点 home-jp-res" }));
    const batchBar = document.querySelector("[data-batch-toolbar]") as HTMLElement;
    expect(batchBar).toHaveTextContent("已选 1 个节点");
    await user.click(within(batchBar).getByRole("button", { name: "批量白名单" }));
    await waitFor(() => {
      expect(fetchMock).toHaveBeenCalledWith(
        "/ippool/api/nodes/share-policy/batch",
        expect.objectContaining({
          method: "POST",
          body: expect.stringContaining('"policy":"allow"'),
        })
      );
    });

    // Open NodeInspectorDrawer & test single probe + reset circuit
    await user.click(screen.getByRole("button", { name: "详情" }));
    const inspDialog = await screen.findByRole("dialog", { name: "节点详情 · home-jp-res" });
    await user.click(within(inspDialog).getByRole("button", { name: "单点即时探活" }));
    await waitFor(() => {
      expect(within(inspDialog).getByText("探活成功")).toBeInTheDocument();
    });
    const probeBox = inspDialog.querySelector("[data-single-probe-result]") as HTMLElement;
    expect(within(probeBox).getByText("198.51.100.8")).toBeInTheDocument();
    await user.click(within(inspDialog).getByRole("button", { name: "重置熔断" }));
    await waitFor(() => {
      expect(fetchMock).toHaveBeenCalledWith(
        "/ippool/api/nodes/reset-circuit",
        expect.objectContaining({ method: "POST" })
      );
    });
  }, 15000);

  it("HygieneDrawer excludes skipped_guardrail slots from actionableCount, disables confirm when would_disable_slots is empty, and shows 护栏保留 tag", async () => {
    const user = userEvent.setup();
    const onRunHygiene = vi
      .fn()
      .mockResolvedValueOnce({
        dry_run: true,
        evaluated: 6,
        candidate_count: 1,
        disabled_count: 0,
        disabled_slots: [],
        would_disable_slots: [],
        skipped_too_new: [],
        skipped_guardrail: [12],
        remaining_enabled: 5,
        candidates: [
          {
            slot: 12,
            env_key: "SUB12_URL",
            label: "GuardedVendor12",
            reasons: ["zero_healthy_streak"],
            action: "skipped_guardrail",
          },
        ],
      })
      .mockResolvedValueOnce({
        dry_run: true,
        evaluated: 7,
        candidate_count: 2,
        disabled_count: 0,
        disabled_slots: [],
        would_disable_slots: [3],
        skipped_too_new: [],
        skipped_guardrail: [12],
        remaining_enabled: 5,
        candidates: [
          {
            slot: 3,
            env_key: "SUB3_URL",
            label: "DeadVendor3",
            reasons: ["fail_streak"],
            action: "would_disable",
          },
          {
            slot: 12,
            env_key: "SUB12_URL",
            label: "GuardedVendor12",
            reasons: ["zero_healthy_streak"],
            action: "skipped_guardrail",
          },
        ],
      });

    render(
      <HygieneDrawer
        isOpen
        canManage
        onClose={vi.fn()}
        onRunHygiene={onRunHygiene}
      />
    );

    const dialog = await screen.findByRole("dialog", { name: "订阅源死链体检与安全清理" });
    await waitFor(() => {
      expect(within(dialog).getByText("GuardedVendor12")).toBeInTheDocument();
    });

    // Empty would_disable_slots -> 0 actionable even though candidates.length === 1
    const zeroBtn = within(dialog).getByRole("button", { name: /确认软停用/ });
    expect(zeroBtn).toHaveTextContent("确认软停用 (0 源)");
    expect(zeroBtn).toBeDisabled();
    const zeroRow = dialog.querySelector('[data-hygiene-candidate="12"]') as HTMLElement;
    expect(within(zeroRow).getByText("护栏保留")).toBeInTheDocument();
    const reportBox = dialog.querySelector("[data-hygiene-report]") as HTMLElement;
    expect(reportBox.textContent).toContain("0待停用候选");

    // Re-preview with would_disable_slots: [3] + skipped_guardrail: [12]
    await user.click(within(dialog).getByRole("button", { name: "重新预览体检" }));
    await waitFor(() => {
      expect(within(dialog).getByText("DeadVendor3")).toBeInTheDocument();
    });

    const oneBtn = within(dialog).getByRole("button", { name: /确认软停用/ });
    expect(oneBtn).toHaveTextContent("确认软停用 (1 源)");
    expect(oneBtn).toBeEnabled();
    expect(reportBox.textContent).toContain("1待停用候选");
    const slot3Row = dialog.querySelector('[data-hygiene-candidate="3"]') as HTMLElement;
    const slot12Row = dialog.querySelector('[data-hygiene-candidate="12"]') as HTMLElement;
    expect(within(slot3Row).queryByText("护栏保留")).not.toBeInTheDocument();
    expect(within(slot12Row).getByText("护栏保留")).toBeInTheDocument();
  });

  it("NodeInspectorDrawer discards stale async probe/reset completions when switching from Node A to Node B", async () => {
    const user = userEvent.setup();
    const nodeA: PoolManageNode = {
      name: "node-alpha",
      region: "hk",
      status: "degraded",
      share_status: "suspect",
      egress_type: "clash_proxy",
      tier: "standard",
      quality_score: 70,
      latency_ms: 120,
      consecutive_failures: 2,
      share_policy: "auto",
      source: "s1",
      exit_ip: "198.51.100.1",
      vendor_name: "Alpha",
      tags: ["s1"],
    };
    const nodeB: PoolManageNode = {
      ...nodeA,
      name: "node-beta",
      region: "jp",
      exit_ip: "198.51.100.2",
      vendor_name: "Beta",
    };

    let resolveProbeA!: (v: SingleProbeResult) => void;
    let resolveResetA!: () => void;
    const onProbeNode = vi.fn(
      () =>
        new Promise<SingleProbeResult>((resolve) => {
          resolveProbeA = resolve;
        })
    );
    const onResetCircuit = vi.fn(
      () =>
        new Promise<void>((resolve) => {
          resolveResetA = resolve;
        })
    );

    const { rerender } = render(
      <NodeInspectorDrawer
        node={nodeA}
        canManage
        updatingPolicy={false}
        onClose={vi.fn()}
        onSharePolicy={vi.fn()}
        onProbeNode={onProbeNode}
        onResetCircuit={onResetCircuit}
      />
    );

    // Trigger both probe & reset on Node A while pending
    await user.click(screen.getByRole("button", { name: "单点即时探活" }));
    await user.click(screen.getByRole("button", { name: "重置熔断" }));
    expect(onProbeNode).toHaveBeenCalledWith("node-alpha");
    expect(onResetCircuit).toHaveBeenCalledWith("node-alpha");

    // Switch inspected node to Node B mid-flight
    rerender(
      <NodeInspectorDrawer
        node={nodeB}
        canManage
        updatingPolicy={false}
        onClose={vi.fn()}
        onSharePolicy={vi.fn()}
        onProbeNode={onProbeNode}
        onResetCircuit={onResetCircuit}
      />
    );

    const dialogB = screen.getByRole("dialog", { name: "节点详情 · node-beta" });
    expect(within(dialogB).getByRole("button", { name: "单点即时探活" })).toBeEnabled();
    expect(within(dialogB).getByRole("button", { name: "重置熔断" })).toBeEnabled();

    // Now resolve stale Node A completions
    await act(async () => {
      resolveProbeA({
        node_name: "node-alpha",
        success: true,
        exit_ip: "198.51.100.1",
        latency_ms: 42,
      });
      resolveResetA();
    });

    expect(dialogB.querySelector("[data-single-probe-result]")).not.toBeInTheDocument();
    expect(within(dialogB).queryByText("探活成功")).not.toBeInTheDocument();
    expect(within(dialogB).queryByText("198.51.100.1")).not.toBeInTheDocument();
    expect(within(dialogB).queryByText("熔断器已重置为 healthy")).not.toBeInTheDocument();
  });

  it("IpPoolPage debounces node search input, passes AbortSignal, and discards out-of-order responses; Cutover Board honors min_drift_bytes", async () => {
    const user = userEvent.setup();
    window.history.replaceState(null, "", "/ippool#diagnostics");
    const bootstrap = makeBootstrap({
      overview: {
        ...makeBootstrap().overview,
        local: {
          uptime_s: 49 * 3600,
          pool_feed: { status: "fresh", count: 30, contract: "clash-export.v1" },
          usage_outbox: { enabled: true, pending: 0, quarantined: 0 },
        },
        summary: {
          ...makeBootstrap().overview.summary!,
          backbone: {
            entries_total: 4,
            entries_published: 4,
            latency_pairs: 12,
            reconcile: {
              date_utc: "2026-12-15",
              ingress_total_bytes: 1000,
              exit_total_bytes: 600,
              drift_bytes: 400,
              drift_ratio: 0.4,
              min_drift_bytes: 65536,
              alert: true,
            },
          },
        },
      },
    });

    const seenNodeCalls: Array<{ url: string; signal?: AbortSignal | null }> = [];
    let resolveSlowFirst!: (r: Response) => void;
    let nodeFetchSeq = 0;

    const fetchMock = vi.fn((input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      if (url === "/ippool/api/quarantines") {
        return Promise.resolve(
          new Response(JSON.stringify({ ok: true, total_active: 0, active: [], history: [] }), { status: 200 })
        );
      }
      if (url.startsWith("/ippool/api/nodes")) {
        nodeFetchSeq += 1;
        seenNodeCalls.push({ url, signal: init?.signal });
        if (nodeFetchSeq === 2) {
          return new Promise<Response>((resolve) => {
            resolveSlowFirst = resolve;
          });
        }
        const qMatch = url.match(/[?&]q=([^&]+)/);
        const qVal = qMatch ? decodeURIComponent(qMatch[1]) : "";
        return Promise.resolve(
          new Response(
            JSON.stringify({
              ok: true,
              total: 1,
              page: 1,
              page_size: 20,
              total_pages: 1,
              regions: ["hk", "jp"],
              sources: ["s12"],
              items: [
                {
                  name: qVal ? `matched-${qVal}` : "initial-node",
                  region: "jp",
                  status: "healthy",
                  share_status: "alive",
                  egress_type: "clash_proxy",
                  tier: "standard",
                  quality_score: 90,
                  latency_ms: 40,
                  consecutive_failures: 0,
                  share_policy: "auto",
                  source: "s12",
                  exit_ip: "203.0.113.9",
                  vendor_name: "JP",
                  tags: ["s12"],
                },
              ],
            }),
            { status: 200 }
          )
        );
      }
      return Promise.resolve(new Response(JSON.stringify({}), { status: 200 }));
    });
    vi.stubGlobal("fetch", fetchMock);

    render(<App bootstrap={bootstrap} />);

    // Diagnostics Cutover Board reads min_drift_bytes=65536 -> 噪底门槛 >= 64 KiB and marks ready
    const cutoverBoard = document.querySelector("[data-outbox-cutover-board]") as HTMLElement;
    expect(cutoverBoard).toHaveTextContent("噪底门槛 >= 64 KiB");
    expect(cutoverBoard).toHaveTextContent("满足切桥门禁");

    // Navigate to Share Governance
    await user.click(screen.getByRole("button", { name: /共享出口治理/ }));
    await waitFor(() => {
      expect(screen.getByText("initial-node")).toBeInTheDocument();
    });
    expect(seenNodeCalls).toHaveLength(1);
    expect(seenNodeCalls[0].signal).toBeInstanceOf(AbortSignal);

    // Typing intermediate characters must NOT immediately fire fetch on every keystroke
    const searchInput = screen.getByPlaceholderText("搜索节点名 / vendor / 出口 IP…");
    await user.type(searchInput, "alpha");
    expect(seenNodeCalls).toHaveLength(1);

    // Wait for ~300ms debounce to fire single request with q=alpha (seq=2, slow)
    await waitFor(
      () => {
        expect(seenNodeCalls).toHaveLength(2);
      },
      { timeout: 2000 }
    );
    expect(seenNodeCalls[1].url).toContain("q=alpha");
    expect(seenNodeCalls[1].signal?.aborted).toBe(false);

    // Immediately change region filter before slow q=alpha finishes -> aborts seq=2, fires seq=3
    await user.selectOptions(screen.getByLabelText("筛选地区"), "jp");
    await waitFor(() => {
      expect(seenNodeCalls).toHaveLength(3);
    });
    expect(seenNodeCalls[1].signal?.aborted).toBe(true);
    await waitFor(() => {
      expect(screen.getByText("matched-alpha")).toBeInTheDocument();
    });

    // Stale seq=2 resolving late must NOT overwrite newer state
    await act(async () => {
      resolveSlowFirst(
        new Response(
          JSON.stringify({
            ok: true,
            total: 1,
            page: 1,
            page_size: 20,
            total_pages: 1,
            regions: ["hk"],
            sources: ["s12"],
            items: [
              {
                name: "stale-should-never-render",
                region: "hk",
                status: "dead",
                share_status: "dead",
                egress_type: "clash_proxy",
                tier: "standard",
                quality_score: 10,
                latency_ms: null,
                consecutive_failures: 5,
                share_policy: "deny",
                source: "s12",
                exit_ip: "",
                vendor_name: "Stale",
                tags: [],
              },
            ],
          }),
          { status: 200 }
        )
      );
    });
    expect(screen.queryByText("stale-should-never-render")).not.toBeInTheDocument();
    expect(screen.getByText("matched-alpha")).toBeInTheDocument();
  });

  it("Wave 5 Overview renders MetricLineChart trends with 72h/7d range switches, bindings.by_service, and Automation recent_runs cards", async () => {
    const user = userEvent.setup();
    const base = makeBootstrap();
    const bootstrap = makeBootstrap({
      overview: {
        ...base.overview,
        summary: {
          ...base.overview.summary!,
          bindings: {
            total: 45,
            by_region: { hk: 25, jp: 20 },
            by_service: { grok: 22, zcode: 15, default: 8 },
          },
        },
        jobs: {
          ...base.overview.jobs!,
          recent_runs: [
            {
              finished_at: "2026-12-16T04:30:00Z",
              mode: "targeted",
              target_slots: [12],
              sources_count: 1,
              proxies_merged: 48,
              alive_count: 42,
              deployed_count: 42,
              reused: 40,
              new: 6,
              released: 2,
              geo_fixed: 3,
              dangling_cleaned: 1,
              duration_s: 18.4,
              rc: 0,
              zero_alive_slots: [],
            },
          ],
        },
      },
    });

    const trendUrls: string[] = [];
    const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url.startsWith("/ippool/api/trends")) {
        trendUrls.push(url);
        const hours = url.includes("hours=168") ? 168 : url.includes("hours=72") ? 72 : 24;
        return new Response(
          JSON.stringify({
            ok: true,
            contract_version: "health-events.v1",
            generated_at: "2026-12-16T00:00:00Z",
            hours,
            bucket_minutes: hours === 168 ? 360 : hours === 72 ? 180 : 60,
            labels: ["00:00", "06:00", "12:00"],
            probe_total: [100, 100, 100],
            probe_ok: [92, 95, hours === 168 ? 99 : 98],
            health_rate_pct: [92, 95, hours === 168 ? 99 : 98],
            avg_latency_ms: [60, 55, 48],
            circuit_transitions: [2, 1, 0],
            circuit_opens: [1, 0, 0],
            summary: {
              hours,
              bucket_minutes: hours === 168 ? 360 : hours === 72 ? 180 : 60,
              current_health_rate_pct: hours === 168 ? 99 : 98,
              delta_health_rate_pct: 3.0,
              current_avg_latency_ms: 48,
              total_probes: 300,
              total_circuit_transitions: 3,
              total_circuit_opens: 1,
            },
          }),
          { status: 200 }
        );
      }
      return new Response(JSON.stringify({}), { status: 200 });
    });
    vi.stubGlobal("fetch", fetchMock);

    render(<App bootstrap={bootstrap} />);

    // Initial 24h trends fetch & MetricLineChart render
    await waitFor(() => {
      expect(trendUrls.some((u) => u.includes("hours=24"))).toBe(true);
    });
    const healthChart = document.querySelector('[data-trend-chart="health"]') as HTMLElement;
    expect(within(healthChart).getByText("探活健康率趋势")).toBeInTheDocument();
    await waitFor(() => {
      expect(within(healthChart).getByText("98%")).toBeInTheDocument();
    });

    // Switch range to 72h & 7d
    await user.click(within(healthChart).getByRole("tab", { name: "72h" }));
    await waitFor(() => {
      expect(trendUrls.some((u) => u.includes("hours=72"))).toBe(true);
    });
    await user.click(within(healthChart).getByRole("tab", { name: "7d" }));
    await waitFor(() => {
      expect(trendUrls.some((u) => u.includes("hours=168"))).toBe(true);
    });
    await waitFor(() => {
      expect(within(healthChart).getByText("99%")).toBeInTheDocument();
    });

    // bindings.by_service breakdown & regions table
    const svcBox = document.querySelector("[data-bindings-by-service]") as HTMLElement;
    expect(svcBox).toHaveTextContent("grok");
    expect(svcBox).toHaveTextContent("zcode");
    expect(document.querySelector("[data-regions-table]")).toBeInTheDocument();

    // Switch to Automation -> recent_runs structured cards
    await user.click(screen.getByRole("button", { name: /自动巡检与刷新/ }));
    const runsSection = document.querySelector("[data-recent-runs]") as HTMLElement;
    expect(runsSection).toBeInTheDocument();
    expect(within(runsSection).getByText("targeted")).toBeInTheDocument();
    expect(within(runsSection).getByText("rc=0")).toBeInTheDocument();
    expect(within(runsSection).getByText("18.4s")).toBeInTheDocument();
    expect(within(runsSection).getByText("42 / 48")).toBeInTheDocument();
    expect(within(runsSection).getByText("40 / 6 / 2")).toBeInTheDocument();
  });

  it("Wave 5 ShareGovernance sorts/filters nodes, displays bindings_count/fault_domain, Diagnostics shows Backbone & Tombstones revive, and NodeInspector runs target probe with race guard + toggle/rehome", async () => {
    const user = userEvent.setup();
    window.history.replaceState(null, "", "/ippool#diagnostics");
    const base = makeBootstrap();
    const bootstrap = makeBootstrap({
      overview: {
        ...base.overview,
        summary: {
          ...base.overview.summary!,
          tombstones: {
            total: 1,
            recent: [
              {
                name: "evicted-old-01",
                reason: "dead_7d_janitor",
                evicted_at: "2026-12-16T02:00:00Z",
              },
            ],
          },
          backbone: {
            ...base.overview.summary!.backbone,
            entries: [
              {
                entry_id: "entry-hk-01",
                region: "hk",
                protocol: "vless",
                health: "healthy",
                enabled: true,
                published: true,
                health_checked_at: "2026-12-16T08:50:00Z",
              },
            ],
            top_latency: [
              {
                entry_id: "entry-hk-01",
                exit_node: "home-jp-res",
                rtt_ms: 39.4,
                loss_rate: 0.02,
                measured_at: "2026-12-16T08:55:00Z",
              },
            ],
          },
        },
      },
    });

    const nodeCalls: string[] = [];
    const postCalls: Array<{ url: string; body: Record<string, unknown> }> = [];
    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      if (url === "/ippool/api/quarantines") {
        return new Response(JSON.stringify({ ok: true, total_active: 0, active: [], history: [] }), { status: 200 });
      }
      if (url.startsWith("/ippool/api/nodes?")) {
        nodeCalls.push(url);
        return new Response(
          JSON.stringify({
            ok: true,
            total: 1,
            page: 1,
            page_size: 20,
            total_pages: 1,
            regions: ["jp"],
            sources: ["home"],
            items: [
              {
                name: "home-jp-res",
                region: "jp",
                status: "healthy",
                share_status: "alive",
                egress_type: "residential",
                tier: "premium",
                quality_score: 94.0,
                latency_ms: 35.0,
                consecutive_failures: 0,
                share_policy: "auto",
                source: "home",
                exit_ip: "198.51.100.8",
                vendor_name: "JP-Home",
                tags: ["residential", "home"],
                bindings_count: 5,
                relay_mode: "direct_only",
                fault_domain: "rack-jp-9",
                circuit_state: "healthy",
                last_error: null,
                last_probed_at: "2026-12-16T09:00:00Z",
                is_quarantined: true,
              },
            ],
          }),
          { status: 200 }
        );
      }
      if (init?.method === "POST") {
        const body = init.body ? (JSON.parse(String(init.body)) as Record<string, unknown>) : {};
        postCalls.push({ url, body });
        if (url === "/ippool/api/nodes/probe-target") {
          return new Response(
            JSON.stringify({
              node_name: body.name,
              target_url: body.target_url,
              success: true,
              exit_ip: "198.51.100.8",
              latency_ms: 142.0,
            }),
            { status: 200 }
          );
        }
        if (url === "/ippool/api/nodes/rehome") {
          return new Response(
            JSON.stringify({ ok: true, node_name: body.name, rehomed_count: 5, rehome_blocked_count: 0 }),
            { status: 200 }
          );
        }
        if (url === "/ippool/api/nodes/toggle") {
          return new Response(
            JSON.stringify({ ok: true, enabled: body.enabled, node: { name: body.name, status: "disabled" } }),
            { status: 200 }
          );
        }
        if (url === "/ippool/api/nodes/revive") {
          return new Response(
            JSON.stringify({ ok: true, node: { name: body.name, status: "unprobed" } }),
            { status: 200 }
          );
        }
      }
      if (url === "/ippool/api/overview") {
        return new Response(JSON.stringify(bootstrap.overview), { status: 200 });
      }
      return new Response(JSON.stringify({}), { status: 200 });
    });
    vi.stubGlobal("fetch", fetchMock);

    render(<App bootstrap={bootstrap} />);

    // Diagnostics: Backbone topology + Tombstones revive flow
    const bbTopo = document.querySelector("[data-backbone-topology]") as HTMLElement;
    expect(within(bbTopo).getAllByText("entry-hk-01").length).toBeGreaterThanOrEqual(1);
    expect(within(bbTopo).getByText("已发布")).toBeInTheDocument();
    expect(within(bbTopo).getByText("2.0%")).toBeInTheDocument();
    expect(within(bbTopo).getByText("39 ms")).toBeInTheDocument();

    const tombPanel = document.querySelector("[data-tombstones-panel]") as HTMLElement;
    expect(within(tombPanel).getByText("evicted-old-01")).toBeInTheDocument();
    await user.click(within(tombPanel).getByRole("button", { name: "尝试复活" }));
    const reviveDialog = await screen.findByRole("dialog", { name: "复活墓碑节点 · evicted-old-01" });
    await user.click(within(reviveDialog).getByRole("button", { name: "确认复活" }));
    await waitFor(() => {
      expect(postCalls.some((c) => c.url === "/ippool/api/nodes/revive" && c.body.name === "evicted-old-01")).toBe(true);
    });

    // ShareGovernance: bindings_count, fault_domain, relay_mode, sort dropdown & preset buttons
    await user.click(screen.getByRole("button", { name: /共享出口治理/ }));
    await waitFor(() => {
      expect(screen.getByText("绑定 5")).toBeInTheDocument();
    });
    expect(screen.getByText("rack-jp-9")).toBeInTheDocument();
    expect(screen.getByText("direct_only")).toBeInTheDocument();

    await user.selectOptions(screen.getByLabelText("排序方式"), "bindings");
    await waitFor(() => {
      expect(nodeCalls.some((u) => u.includes("sort=bindings"))).toBe(true);
    });
    await user.click(screen.getByRole("button", { name: /有绑定节点/ }));
    await waitFor(() => {
      expect(nodeCalls.some((u) => u.includes("preset=bound"))).toBe(true);
    });

    // NodeInspectorDrawer: target probe, rehome ConfirmDialog, disable ConfirmDialog
    await user.click(screen.getByRole("button", { name: "详情" }));
    const inspDialog = await screen.findByRole("dialog", { name: "节点详情 · home-jp-res" });
    expect(inspDialog.querySelector("[data-node-bindings-count]")).toHaveTextContent("5");
    expect(within(inspDialog).getByText("服务隔离中")).toBeInTheDocument();

    await user.click(within(inspDialog).getByRole("button", { name: "OpenAI" }));
    await waitFor(() => {
      expect(
        postCalls.some(
          (c) =>
            c.url === "/ippool/api/nodes/probe-target" &&
            c.body.target_url === "https://api.openai.com/v1/models"
        )
      ).toBe(true);
    });
    await waitFor(() => {
      expect(within(inspDialog).getByText("目标可达")).toBeInTheDocument();
    });

    // Trigger disable with bindings_count=5 -> opens ConfirmDialog warning
    await user.click(within(inspDialog).getByRole("button", { name: "停用节点" }));
    const disableDialog = await screen.findByRole("dialog", { name: "确认停用节点 · home-jp-res" });
    expect(disableDialog).toHaveTextContent("5 个活跃租约绑定");
    await user.click(within(disableDialog).getByRole("button", { name: "确认停用并迁移" }));
    await waitFor(() => {
      expect(
        postCalls.some(
          (c) => c.url === "/ippool/api/nodes/toggle" && c.body.name === "home-jp-res" && c.body.enabled === false
        )
      ).toBe(true);
    });

    // Trigger rehome -> opens ConfirmDialog showing bindings_count
    await user.click(within(inspDialog).getByRole("button", { name: "迁移租约 (Rehome)" }));
    const rehomeDialog = await screen.findByRole("dialog", { name: "迁移节点租约 · home-jp-res" });
    await user.click(within(rehomeDialog).getByRole("button", { name: "确认迁移租约" }));
    await waitFor(() => {
      expect(postCalls.some((c) => c.url === "/ippool/api/nodes/rehome" && c.body.name === "home-jp-res")).toBe(true);
    });
  }, 15000);

  it("NodeInspectorDrawer discards stale async target probe completion when switching from Node A to Node B", async () => {
    const user = userEvent.setup();
    const nodeA: PoolManageNode = {
      name: "node-alpha",
      region: "hk",
      status: "healthy",
      share_status: "alive",
      egress_type: "clash_proxy",
      tier: "standard",
      quality_score: 85,
      latency_ms: 45,
      consecutive_failures: 0,
      share_policy: "auto",
      source: "s1",
      exit_ip: "198.51.100.1",
      vendor_name: "Alpha",
      tags: ["s1"],
      bindings_count: 2,
    };
    const nodeB: PoolManageNode = { ...nodeA, name: "node-beta", exit_ip: "198.51.100.2" };

    let resolveTargetA!: (v: ProbeResult) => void;
    const onProbeTarget = vi.fn(
      () =>
        new Promise<ProbeResult>((resolve) => {
          resolveTargetA = resolve;
        })
    );

    const { rerender } = render(
      <NodeInspectorDrawer
        node={nodeA}
        canManage
        updatingPolicy={false}
        onClose={vi.fn()}
        onSharePolicy={vi.fn()}
        onProbeNode={vi.fn()}
        onResetCircuit={vi.fn()}
        onProbeTarget={onProbeTarget}
      />
    );

    await user.click(screen.getByRole("button", { name: "Claude" }));
    expect(onProbeTarget).toHaveBeenCalledWith("node-alpha", "https://www.anthropic.com");

    rerender(
      <NodeInspectorDrawer
        node={nodeB}
        canManage
        updatingPolicy={false}
        onClose={vi.fn()}
        onSharePolicy={vi.fn()}
        onProbeNode={vi.fn()}
        onResetCircuit={vi.fn()}
        onProbeTarget={onProbeTarget}
      />
    );

    const dialogB = screen.getByRole("dialog", { name: "节点详情 · node-beta" });
    expect(within(dialogB).getByRole("button", { name: "Claude" })).toBeEnabled();

    await act(async () => {
      resolveTargetA({
        node_name: "node-alpha",
        target_url: "https://www.anthropic.com",
        success: true,
        exit_ip: "198.51.100.1",
        latency_ms: 110,
      });
    });

    expect(dialogB.querySelector("[data-target-probe-result]")).not.toBeInTheDocument();
    expect(within(dialogB).queryByText("目标可达")).not.toBeInTheDocument();
  });

  it("MetricLineChart renders distinct Y-axis ticks (2, 1, 0) on all-zero datasets and tolerates non-finite values", () => {
    const { rerender } = render(
      <MetricLineChart
        headline="熔断开启趋势"
        value="0 次"
        labels={["00:00", "06:00", "12:00"]}
        series={[
          { name: "熔断开启", color: "var(--bad)", values: [0, 0, 0] },
          { name: "状态跳变", color: "var(--warn)", values: [0, 0, 0] },
        ]}
      />
    );

    const tickTexts = Array.from(document.querySelectorAll("[data-metric-line-y-tick]")).map(
      (el) => el.textContent
    );
    expect(tickTexts).toEqual(["2", "1", "0"]);

    rerender(
      <MetricLineChart
        headline="异常样本趋势"
        value="0"
        labels={["00:00", "06:00", "12:00"]}
        series={[
          { name: "熔断开启", color: "var(--bad)", values: [Number.NaN, Number.POSITIVE_INFINITY, 0] },
        ]}
      />
    );
    const nanTickTexts = Array.from(document.querySelectorAll("[data-metric-line-y-tick]")).map(
      (el) => el.textContent
    );
    expect(nanTickTexts).toEqual(["2", "1", "0"]);
  });

  it("ShareGovernance renders dynamic export limit header, sorted region pills, 18-item collapse toggle, and uniform nodesTotal under residential_standalone", async () => {
    const user = userEvent.setup();
    window.history.replaceState(null, "", "/ippool#share");
    const base = makeBootstrap();
    const manyExportNodes = Array.from({ length: 24 }, (_, idx) => ({
      name: `exp-node-${String(idx + 1).padStart(2, "0")}`,
      region: idx < 10 ? "sg" : idx < 18 ? "hk" : "jp",
      status: "healthy",
      share_status: "alive",
      quality_score: 95 - idx,
      latency_ms: 40 + idx,
      egress_type: "clash_proxy",
      tier: "standard",
      source: "s12",
      share_policy: "auto" as const,
    }));
    const bootstrap = makeBootstrap({
      overview: {
        ...base.overview,
        summary: {
          ...base.overview.summary!,
          share_export: {
            ...base.overview.summary!.share_export,
            count: 24,
            qualified: 85,
            limit: 120,
            regions: { jp: 6, sg: 10, hk: 8 },
            selected_nodes: manyExportNodes,
          },
        },
        local: {
          ...base.overview.local,
          pool_feed: { status: "fresh", count: 24, limit: 120, min_score: 65, contract: "clash-export.v1" },
        },
      },
    });

    const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url.startsWith("/ippool/api/nodes")) {
        return new Response(
          JSON.stringify({
            ok: true,
            total: 150,
            page: 1,
            page_size: 100,
            total_pages: 2,
            regions: ["jp"],
            sources: ["home"],
            items: [
              {
                name: "home-jp-res",
                region: "jp",
                status: "healthy",
                share_status: "alive",
                egress_type: "residential",
                tier: "premium",
                quality_score: 92,
                latency_ms: 45,
                consecutive_failures: 0,
                share_policy: "auto",
                source: "home",
                exit_ip: "198.51.100.8",
                vendor_name: "JP-Home",
                tags: ["residential", "home"],
              },
            ],
          }),
          { status: 200 }
        );
      }
      return new Response(JSON.stringify({}), { status: 200 });
    });
    vi.stubGlobal("fetch", fetchMock);

    render(<App bootstrap={bootstrap} />);

    const preview = document.querySelector("[data-share-export-preview]") as HTMLElement;
    expect(preview).toHaveTextContent("当前共享导出预览 (共 24 / 上限 120 条)");

    // Region pills sorted descending: SG 10, HK 8, JP 6
    const pillLabels = Array.from(
      preview.querySelectorAll("[data-export-region-pills] > span")
    ).map((el) => el.textContent);
    expect(pillLabels).toEqual(["SG 10", "HK 8", "JP 6"]);

    // Collapsed to first 18 items by default
    expect(preview.querySelectorAll("[data-export-preview-item]")).toHaveLength(18);
    const toggleBtn = preview.querySelector("[data-export-preview-toggle]") as HTMLButtonElement;
    expect(toggleBtn).toHaveTextContent("展开全部 24 条导出节点");

    await user.click(toggleBtn);
    expect(preview.querySelectorAll("[data-export-preview-item]")).toHaveLength(24);
    expect(toggleBtn).toHaveTextContent("收起至前 18 条");

    await user.click(toggleBtn);
    expect(preview.querySelectorAll("[data-export-preview-item]")).toHaveLength(18);

    // Pagination footer uniformly reports nodesTotal even under residential_standalone preset
    await user.click(screen.getByRole("button", { name: /家宽 \/ 独立节点/ }));
    await waitFor(() => {
      expect(document.querySelector("[data-nodes-total-count]")).toHaveTextContent("共 150 条节点记录");
    });
  });

  it("TargetGauge renders pure SVG semicircle paths without opaque box cutout and rotates needle accurately", () => {
    render(
      <TargetGauge
        label="全局探活健康率"
        value={90}
        target={100}
        valueSuffix="%"
        remainingLabel="在线 90 / 总计 100"
      />
    );

    const gauge = document.querySelector("[data-target-gauge]") as HTMLElement;
    expect(gauge).toBeInTheDocument();
    const svgPaths = gauge.querySelectorAll("svg path");
    expect(svgPaths.length).toBeGreaterThanOrEqual(3);
    expect(gauge.querySelector(".rounded-t-full")).not.toBeInTheDocument();
    expect(gauge.querySelector("[data-gauge-needle]")).toHaveAttribute(
      "transform",
      "rotate(72.0 80 78)"
    );
    expect(gauge.querySelector("[data-gauge-value]")).toHaveTextContent("90%");
    expect(gauge).toHaveTextContent("在线 90 / 总计 100");
  });

  it("Tabs pills prevent vertical label wrapping and AnimatedCounter resolves below-fold & target updates immediately", () => {
    render(
      <Tabs
        variant="pills"
        ariaLabel="移动端标签测试"
        tabs={[
          { id: "users", label: "用户与配额管理" },
          { id: "ippool", label: "IP-Pool 运维台" },
        ]}
      />
    );

    const tablist = screen.getByRole("tablist", { name: "移动端标签测试" });
    expect(tablist.className).toContain("flex-nowrap");
    expect(tablist.className).toContain("overflow-x-auto");
    expect(tablist.className).toContain("max-w-full");
    for (const tab of within(tablist).getAllByRole("tab")) {
      expect(tab.className).toContain("whitespace-nowrap");
      expect(tab.className).toContain("shrink-0");
    }

    vi.spyOn(HTMLElement.prototype, "getBoundingClientRect").mockReturnValue({
      top: 2400,
      bottom: 2440,
      left: 0,
      right: 120,
      width: 120,
      height: 40,
      x: 0,
      y: 2400,
      toJSON: () => ({}),
    });

    const { rerender, container } = render(<AnimatedCounter target={42} suffix=" ms" />);
    expect(container.textContent).toBe("42 ms");

    rerender(<AnimatedCounter target={67} suffix=" ms" />);
    expect(container.textContent).toBe("67 ms");
  });

  it("Wave 7 OverviewSection & ShareGovernanceSection highlight P50/P90 telemetry and fall back gracefully to '—'", async () => {
    const user = userEvent.setup();
    const base = makeBootstrap();
    const bootstrap = makeBootstrap({
      overview: {
        ...base.overview,
        summary: {
          ...base.overview.summary!,
          share_export: {
            ...base.overview.summary!.share_export,
            p50_latency_ms: 38.4,
            p90_latency_ms: 74.2,
            avg_latency_ms: 48.0,
          },
        },
      },
    });

    const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url.startsWith("/ippool/api/trends")) {
        return new Response(
          JSON.stringify({
            ok: true,
            contract_version: "health-events.v1",
            generated_at: "2026-12-17T00:00:00Z",
            hours: 24,
            bucket_minutes: 60,
            labels: ["00:00", "08:00", "16:00"],
            probe_total: [100, 100, 100],
            probe_ok: [94, 96, 97],
            health_rate_pct: [94, 96, 97],
            avg_latency_ms: [160, 150, 145],
            p50_latency_ms: [45, 42, 39],
            p90_latency_ms: [88, 84, 76],
            circuit_transitions: [1, 0, 0],
            circuit_opens: [0, 0, 0],
            summary: {
              hours: 24,
              bucket_minutes: 60,
              current_health_rate_pct: 97,
              delta_health_rate_pct: 3.0,
              current_avg_latency_ms: 145,
              current_p50_latency_ms: 39,
              current_p90_latency_ms: 76,
              total_probes: 300,
              total_circuit_transitions: 1,
              total_circuit_opens: 0,
            },
          }),
          { status: 200 }
        );
      }
      if (url.startsWith("/ippool/api/nodes")) {
        return new Response(
          JSON.stringify({
            ok: true,
            total: 0,
            page: 1,
            page_size: 20,
            total_pages: 1,
            regions: [],
            sources: [],
            items: [],
          }),
          { status: 200 }
        );
      }
      return new Response(JSON.stringify({}), { status: 200 });
    });
    vi.stubGlobal("fetch", fetchMock);

    const view = render(<App bootstrap={bootstrap} />);

    // Overview MetricStrip & StatCard subtitle show P50 / P90
    const strip = document.querySelector("[data-metric-strip]") as HTMLElement;
    expect(strip).toHaveTextContent("精选 P50 中位延迟");
    expect(strip).toHaveTextContent("38 ms");
    expect(strip).toHaveTextContent("P90 74 ms · 均值 48 ms");
    expect(document.body.textContent).toContain("P50 38 ms · P90 74 ms");

    // Latency MetricLineChart displays P50 / P90 / 均值 curves & summary badges
    const latencyChart = document.querySelector('[data-trend-chart="latency"]') as HTMLElement;
    await waitFor(() => {
      expect(latencyChart.querySelector("[data-metric-line-value]")).toHaveTextContent("39 ms");
    });
    expect(within(latencyChart).getByText("探测延迟趋势 (P50 / P90)")).toBeInTheDocument();
    const badges = latencyChart.querySelector("[data-metric-line-badges]") as HTMLElement;
    expect(badges).toHaveTextContent("P5039 ms");
    expect(badges).toHaveTextContent("P9076 ms");
    expect(badges).toHaveTextContent("均值145 ms");
    const legend = latencyChart.querySelector("[data-metric-line-legend]") as HTMLElement;
    expect(legend).toHaveTextContent("P50 中位");
    expect(legend).toHaveTextContent("P90 分位");
    expect(legend).toHaveTextContent("24h 均值");

    // ShareGovernanceSection preview shows P50 / P90 tags
    await user.click(screen.getByRole("button", { name: /共享出口治理/ }));
    const preview = document.querySelector("[data-share-export-preview]") as HTMLElement;
    expect(preview).toHaveTextContent("P50 38 ms");
    expect(preview).toHaveTextContent("P90 74 ms");
    expect(preview).toHaveTextContent("导出均值 48 ms");

    view.unmount();

    // Null fallback check -> renders "—" and never "0 ms"
    const nullBootstrap = makeBootstrap({
      overview: {
        ...base.overview,
        summary: {
          ...base.overview.summary!,
          share_export: {
            ...base.overview.summary!.share_export,
            p50_latency_ms: null,
            p90_latency_ms: null,
            avg_latency_ms: null,
          },
        },
      },
    });
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL) => {
        const url = String(input);
        if (url.startsWith("/ippool/api/trends")) {
          return new Response(
            JSON.stringify({
              ok: true,
              labels: ["00:00", "12:00"],
              probe_total: [0, 0],
              probe_ok: [0, 0],
              health_rate_pct: [0, 0],
              avg_latency_ms: [null, null],
              p50_latency_ms: [null, null],
              p90_latency_ms: [null, null],
              circuit_transitions: [0, 0],
              circuit_opens: [0, 0],
              summary: {
                current_p50_latency_ms: null,
                current_p90_latency_ms: null,
                current_avg_latency_ms: null,
              },
            }),
            { status: 200 }
          );
        }
        return new Response(JSON.stringify({}), { status: 200 });
      })
    );
    window.history.replaceState(null, "", "/ippool#overview");
    render(<App bootstrap={nullBootstrap} />);
    const nullStrip = document.querySelector("[data-metric-strip]") as HTMLElement;
    expect(nullStrip).toHaveTextContent("精选 P50 中位延迟—");
    expect(nullStrip).toHaveTextContent("P90 —");
    const nullChart = document.querySelector('[data-trend-chart="latency"]') as HTMLElement;
    await waitFor(() => {
      expect(within(nullChart).getByText("暂无延迟趋势样本")).toBeInTheDocument();
    });
    expect(nullChart.querySelector("[data-metric-line-value]")).toHaveTextContent("—");
    expect(nullStrip.textContent).not.toContain("0 ms");
  });

  it("aligns MetricLineChart header range tabs separately from summaryBadges and maps extended region labels", () => {
    const headerChart = render(
      <MetricLineChart
        headline="平均延迟"
        value="380 ms"
        series={[
          { name: "P50 中位", color: "var(--accent)", values: [360, 380] },
          { name: "P90 分位", color: "var(--warn)", values: [810, 890] },
        ]}
        labels={["00:00", "12:00"]}
        ranges={["24h", "72h", "7d"]}
        defaultRange="24h"
        summaryBadges={[
          { label: "P50", value: "380 ms", tone: "ok" },
          { label: "P90", value: "890 ms", tone: "warn" },
          { label: "均值", value: "664 ms", tone: "neutral" },
        ]}
      />
    );

    const card = headerChart.container.querySelector("[data-metric-line-chart]") as HTMLElement;
    const header = card.querySelector("[data-metric-line-header]") as HTMLElement;
    const badges = card.querySelector("[data-metric-line-badges]") as HTMLElement;
    const ranges = header.querySelector("[data-metric-line-ranges]") as HTMLElement;

    expect(header).toBeInTheDocument();
    expect(ranges).toBeInTheDocument();
    expect(ranges.className).toContain("shrink-0");
    // summaryBadges live on their own compact flex-wrap row below [data-metric-line-header]
    expect(header.contains(badges)).toBe(false);
    expect(badges).toBeInTheDocument();

    // Verify extended _PUBLIC_REGION_LABELS parity in labelRegion()
    const expectedRegions: Array<[string, string]> = [
      ["id", "ID · 印尼"],
      ["th", "TH · 泰国"],
      ["us-west", "US-W · 美西"],
      ["us-east", "US-E · 美东"],
      ["us-central", "US-C · 美中"],
      ["mo", "MO · 中国澳门"],
      ["in", "IN · 印度"],
      ["vn", "VN · 越南"],
      ["my", "MY · 马来西亚"],
      ["ph", "PH · 菲律宾"],
      ["pl", "PL · 波兰"],
      ["it", "IT · 意大利"],
      ["es", "ES · 西班牙"],
      ["pt", "PT · 葡萄牙"],
      ["ch", "CH · 瑞士"],
      ["se", "SE · 瑞典"],
      ["no", "NO · 挪威"],
      ["fi", "FI · 芬兰"],
      ["dk", "DK · 丹麦"],
      ["ie", "IE · 爱尔兰"],
      ["at", "AT · 奥地利"],
      ["be", "BE · 比利时"],
      ["cz", "CZ · 捷克"],
      ["ro", "RO · 罗马尼亚"],
      ["hu", "HU · 匈牙利"],
      ["gr", "GR · 希腊"],
      ["tr", "TR · 土耳其"],
      ["ru", "RU · 俄罗斯"],
      ["ua", "UA · 乌克兰"],
      ["br", "BR · 巴西"],
      ["ar", "AR · 阿根廷"],
      ["mx", "MX · 墨西哥"],
      ["cl", "CL · 智利"],
      ["za", "ZA · 南非"],
      ["ae", "AE · 阿联酋"],
      ["il", "IL · 以色列"],
      ["sa", "SA · 沙特"],
      ["nz", "NZ · 新西兰"],
      ["cm", "CM · 喀麦隆"],
      ["eu", "EU · 欧洲"],
      ["misc", "MISC · 其他地区"],
    ];
    for (const [code, label] of expectedRegions) {
      expect(labelRegion(code)).toBe(label);
      expect(labelRegion(code.toUpperCase())).toBe(label);
    }
  });

  it("aborts stale 3s job-poll /ippool/api/overview calls on refreshOverview and renders zero/null avg_latency_ms as —", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    try {
      const base = makeBootstrap();
      const runningOverview: typeof base.overview = {
        ...base.overview,
        summary: {
          ...base.overview.summary!,
          regions: {
            hk: { total: 40, healthy: 34, avg_latency_ms: 0 },
          },
          share_export: {
            ...base.overview.summary!.share_export,
            p50_latency_ms: 52,
            p90_latency_ms: 108,
            avg_latency_ms: 88,
          },
        },
        subscriptions: {
          ...base.overview.subscriptions!,
          sources: base.overview.subscriptions!.sources.map((src, i) =>
            i === 0
              ? { ...src, live_nodes: { ...src.live_nodes, avg_latency_ms: 0 } }
              : src
          ),
        },
        jobs: {
          ...base.overview.jobs!,
          running: true,
        },
      };

      let resolveSlowPoll!: (resp: Response) => void;
      let overviewCount = 0;
      const overviewSignals: Array<AbortSignal | null | undefined> = [];

      vi.stubGlobal(
        "fetch",
        vi.fn((input: RequestInfo | URL, init?: RequestInit) => {
          const url = String(input);
          if (url === "/ippool/api/overview") {
            overviewCount += 1;
            overviewSignals.push(init?.signal);
            if (overviewCount === 1) {
              return new Promise<Response>((resolve) => {
                resolveSlowPoll = resolve;
              });
            }
            return Promise.resolve(
              new Response(
                JSON.stringify({
                  ...runningOverview,
                  summary: {
                    ...runningOverview.summary!,
                    share_export: {
                      ...runningOverview.summary!.share_export,
                      p50_latency_ms: 61,
                      p90_latency_ms: 120,
                    },
                  },
                  jobs: { ...runningOverview.jobs!, running: false },
                }),
                { status: 200 }
              )
            );
          }
          if (url.startsWith("/ippool/api/trends")) {
            return Promise.resolve(
              new Response(
                JSON.stringify({ ok: true, labels: [], probe_total: [], probe_ok: [], health_rate_pct: [], avg_latency_ms: [], circuit_transitions: [], circuit_opens: [] }),
                { status: 200 }
              )
            );
          }
          return Promise.resolve(new Response(JSON.stringify({}), { status: 200 }));
        })
      );

      window.history.replaceState(null, "", "/ippool#overview");
      const view = render(<App bootstrap={{ ...base, overview: runningOverview }} />);

      // OverviewSection region avg_latency_ms: 0 must render "—" and never standalone "0 ms"
      expect(document.body.textContent).not.toMatch(/(?:^|[^0-9])0\s*ms/);
      expect(document.querySelector("[data-metric-strip]")).toHaveTextContent("52 ms");

      // Advance 3s so background job-poll starts slow request #1
      await act(async () => {
        await vi.advanceTimersByTimeAsync(3050);
      });
      expect(overviewCount).toBe(1);
      expect(overviewSignals[0]?.aborted).toBe(false);

      // Manual refreshOverview() aborts slow poll #1 and sets P50 = 61 ms
      fireEvent.click(screen.getByRole("button", { name: "重新加载" }));
      expect(overviewSignals[0]?.aborted).toBe(true);
      expect(overviewCount).toBeGreaterThanOrEqual(2);
      await waitFor(() => {
        expect(document.querySelector("[data-metric-strip]")).toHaveTextContent("61 ms");
      });

      // Late resolution of stale poll #1 must NOT revert P50 to 999 ms
      await act(async () => {
        resolveSlowPoll(
          new Response(
            JSON.stringify({
              ...runningOverview,
              summary: {
                ...runningOverview.summary!,
                share_export: {
                  ...runningOverview.summary!.share_export,
                  p50_latency_ms: 999,
                  p90_latency_ms: 1999,
                },
              },
            }),
            { status: 200 }
          )
        );
        await Promise.resolve();
      });
      expect(document.querySelector("[data-metric-strip]")).toHaveTextContent("61 ms");
      expect(document.body.textContent).not.toContain("999 ms");

      // Check SubscriptionsSection source with avg_latency_ms: 0 also renders "—" instead of "0 ms"
      fireEvent.click(screen.getByRole("button", { name: /订阅源自动维护/ }));
      expect(document.body.textContent).toContain("平均延迟 —");
      expect(document.body.textContent).not.toMatch(/(?:^|[^0-9])0\s*ms/);

      view.unmount();
    } finally {
      vi.useRealTimers();
    }
  });

  it("AdminPage unifies all 7 tabs & IP-Pool sidebar items into one system without full reload, caches overview across switches, and resolves deep links", async () => {
    const user = userEvent.setup();
    const baseOverview = makeBootstrap().overview;
    let overviewCalls = 0;

    const assignSpy = vi.fn();
    const origLocation = window.location;
    vi.stubGlobal(
      "location",
      new Proxy(origLocation, {
        get(target, prop) {
          if (prop === "assign") return assignSpy;
          const val = Reflect.get(target, prop, target);
          return typeof val === "function" ? val.bind(target) : val;
        },
      })
    );

    const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url === "/ippool/api/overview") {
        overviewCalls += 1;
        return new Response(JSON.stringify(baseOverview), { status: 200 });
      }
      if (url.startsWith("/ippool/api/trends")) {
        return new Response(
          JSON.stringify({
            ok: true,
            labels: ["00:00", "12:00"],
            probe_total: [10, 10],
            probe_ok: [9, 10],
            health_rate_pct: [90, 100],
            avg_latency_ms: [45, 42],
            circuit_transitions: [0, 0],
            circuit_opens: [0, 0],
          }),
          { status: 200 }
        );
      }
      if (url.startsWith("/ippool/api/nodes")) {
        return new Response(
          JSON.stringify({
            ok: true,
            total: 0,
            page: 1,
            page_size: 20,
            total_pages: 1,
            regions: [],
            sources: [],
            items: [],
          }),
          { status: 200 }
        );
      }
      if (url === "/ippool/api/quarantines") {
        return new Response(
          JSON.stringify({ ok: true, total_active: 0, active: [], history: [] }),
          { status: 200 }
        );
      }
      return new Response(JSON.stringify({}), { status: 200 });
    });
    vi.stubGlobal("fetch", fetchMock);

    const adminBootstrap = {
      page: "admin" as const,
      role: "admin" as const,
      logoutCsrf: "logout-csrf",
      csrf: "admin-csrf",
      q: "alice",
      msg: "",
      err: "",
      totalCount: 1,
      activeCount: 1,
      expiring: [],
      nearQuota: [],
      users: [],
    };

    window.history.replaceState(null, "", "/admin?q=alice");
    const first = render(<App bootstrap={adminBootstrap} />);

    // Unified 7-tab bar + unified AppShell sidebar, zero 独立工作台, zero nested OPS_TABS, zero a[href="/ippool"]
    const workspaceTablist = screen.getByRole("tablist", { name: "管理工作区切换" });
    const expectedTabs = [
      /用户与配额/,
      /池态势可视化/,
      /订阅源自动维护/,
      /自动巡检与刷新/,
      /共享出口治理/,
      /健康事件与对账/,
      /全站数据看板/,
    ];
    for (const pat of expectedTabs) {
      expect(within(workspaceTablist).getByRole("tab", { name: pat })).toBeInTheDocument();
    }
    const sideNav = document.querySelector("[data-side-nav]") as HTMLElement;
    expect(within(sideNav).getByText("IP-Pool 运维")).toBeInTheDocument();
    expect(screen.queryByText("独立工作台")).not.toBeInTheDocument();
    expect(screen.queryByRole("tablist", { name: "IP-Pool 运维模块切换" })).not.toBeInTheDocument();
    expect(document.querySelector('a[href="/ippool"]')).not.toBeInTheDocument();

    // Clicking sidebar button switches in-place without calling assign, preserves ?q=alice, updates URL, and hides nested OPS_TABS
    const subNavBtn = sideNav.querySelector('[data-nav-id="admin-subscriptions"]') as HTMLButtonElement;
    await user.click(subNavBtn);

    await waitFor(() => {
      expect(document.querySelector("[data-ippool-ops-workspace]")).toBeInTheDocument();
      expect(screen.getByText("Vendor12")).toBeInTheDocument();
    });
    expect(overviewCalls).toBe(1);
    expect(assignSpy).not.toHaveBeenCalled();
    expect(window.location.search).toBe("?q=alice&tab=subscriptions");
    expect(subNavBtn).toHaveAttribute("aria-current", "page");
    expect(screen.queryByRole("tablist", { name: "IP-Pool 运维模块切换" })).not.toBeInTheDocument();
    expect(document.querySelector('a[href="/ippool"]')).not.toBeInTheDocument();
    const embeddedHeader = document.querySelector("[data-ippool-embedded-header]") as HTMLElement;
    expect(within(embeddedHeader).getByRole("heading", { name: "订阅源自动维护" })).toBeInTheDocument();

    // Switch through overview -> share -> diagnostics -> users -> diagnostics; overview remains cached (1 fetch)
    await user.click(within(workspaceTablist).getByRole("tab", { name: /池态势可视化/ }));
    expect(window.location.search).toBe("?q=alice&tab=overview");
    expect(sideNav.querySelector('[data-nav-id="admin-overview"]')).toHaveAttribute("aria-current", "page");

    await user.click(within(workspaceTablist).getByRole("tab", { name: /共享出口治理/ }));
    expect(window.location.search).toBe("?q=alice&tab=share");
    expect(sideNav.querySelector('[data-nav-id="admin-share"]')).toHaveAttribute("aria-current", "page");

    await user.click(within(workspaceTablist).getByRole("tab", { name: /健康事件与对账/ }));
    expect(window.location.search).toBe("?q=alice&tab=diagnostics");
    expect(sideNav.querySelector('[data-nav-id="admin-diagnostics"]')).toHaveAttribute("aria-current", "page");

    await user.click(within(workspaceTablist).getByRole("tab", { name: /用户与配额/ }));
    expect(window.location.search).toBe("?q=alice");
    expect(sideNav.querySelector('[data-nav-id="admin"]')).toHaveAttribute("aria-current", "page");

    await user.click(within(workspaceTablist).getByRole("tab", { name: /健康事件与对账/ }));
    await waitFor(() => {
      expect(document.querySelector("[data-outbox-cutover-board]")).toBeInTheDocument();
    });
    expect(overviewCalls).toBe(1);
    first.unmount();

    // Deep-link: ?tab=subscriptions
    window.history.replaceState(null, "", "/admin?tab=subscriptions");
    const subDeep = render(<App bootstrap={adminBootstrap} />);
    await waitFor(() => {
      expect(screen.getByRole("tab", { name: /订阅源自动维护/ })).toHaveAttribute("aria-selected", "true");
    });
    subDeep.unmount();

    // Legacy deep-link: ?tab=ippool -> overview
    window.history.replaceState(null, "", "/admin?tab=ippool");
    const legacyDeep = render(<App bootstrap={adminBootstrap} />);
    await waitFor(() => {
      expect(screen.getByRole("tab", { name: /池态势可视化/ })).toHaveAttribute("aria-selected", "true");
    });
    legacyDeep.unmount();

    // Legacy redirect deep-link: /admin?tab=overview#diagnostics -> diagnostics (hash wins!)
    window.history.replaceState(null, "", "/admin?tab=overview#diagnostics");
    const hashDeep = render(<App bootstrap={adminBootstrap} />);
    await waitFor(() => {
      expect(screen.getByRole("tab", { name: /健康事件与对账/ })).toHaveAttribute("aria-selected", "true");
    });
    hashDeep.unmount();
  }, 15000);

  it("renders ShareGovernance all-qualified mode (limit=0 & omitted fallback) without / 0 or 100 fallback, and maps all cold regions to Chinese", async () => {
    const coldRegions: Array<[string, string]> = [
      ["bd", "BD · 孟加拉"],
      ["kz", "KZ · 哈萨克斯坦"],
      ["gt", "GT · 危地马拉"],
      ["py", "PY · 巴拉圭"],
      ["ec", "EC · 厄瓜多尔"],
      ["hr", "HR · 克罗地亚"],
      ["ly", "LY · 利比亚"],
      ["pk", "PK · 巴基斯坦"],
      ["ke", "KE · 肯尼亚"],
      ["ve", "VE · 委内瑞拉"],
      ["lv", "LV · 拉脱维亚"],
      ["sk", "SK · 斯洛伐克"],
      ["al", "AL · 阿尔巴尼亚"],
      ["lt", "LT · 立陶宛"],
      ["bg", "BG · 保加利亚"],
      ["ee", "EE · 爱沙尼亚"],
      ["si", "SI · 斯洛文尼亚"],
      ["rs", "RS · 塞尔维亚"],
      ["lu", "LU · 卢森堡"],
      ["is", "IS · 冰岛"],
      ["md", "MD · 摩尔多瓦"],
      ["kh", "KH · 柬埔寨"],
      ["la", "LA · 老挝"],
      ["mm", "MM · 缅甸"],
      ["lk", "LK · 斯里兰卡"],
      ["np", "NP · 尼泊尔"],
      ["pa", "PA · 巴拿马"],
      ["cr", "CR · 哥斯达黎加"],
      ["uy", "UY · 乌拉圭"],
      ["eg", "EG · 埃及"],
      ["ng", "NG · 尼日利亚"],
      ["ma", "MA · 摩洛哥"],
      ["cm", "CM · 喀麦隆"],
      ["sa", "SA · 沙特"],
      ["nz", "NZ · 新西兰"],
      ["ae", "AE · 阿联酋"],
      ["il", "IL · 以色列"],
      ["co", "CO · 哥伦比亚"],
      ["ar", "AR · 阿根廷"],
      ["cl", "CL · 智利"],
      ["pe", "PE · 秘鲁"],
      ["za", "ZA · 南非"],
      ["us-w", "US-W · 美西"],
      ["us-e", "US-E · 美东"],
      ["us-c", "US-C · 美中"],
      ["hk", "HK · 香港"],
      ["tw", "TW · 台湾"],
      ["mo", "MO · 中国澳门"],
    ];
    for (const [code, expected] of coldRegions) {
      expect(labelRegion(code)).toBe(expected);
      expect(labelRegion(code.toUpperCase())).toBe(expected);
    }

    const base = makeBootstrap();
    const bootstrap = makeBootstrap({
      overview: {
        ...base.overview,
        summary: {
          ...base.overview.summary!,
          regions: {
            ...base.overview.summary!.regions,
            kz: { total: 6, healthy: 5, avg_latency_ms: 91.2 },
            bd: { total: 4, healthy: 3, avg_latency_ms: 118.4 },
          },
          share_export: {
            ...base.overview.summary!.share_export,
            count: 280,
            qualified: 310,
            limit: 0,
            regions: { hk: 120, jp: 100, kz: 60 },
          },
        },
        local: {
          ...base.overview.local,
          pool_feed: { status: "fresh", count: 280, limit: 0, contract: "clash-export.v1" },
        },
      },
    });

    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL) => {
        const url = String(input);
        if (url.startsWith("/ippool/api/trends")) {
          return new Response(
            JSON.stringify({
              ok: true,
              labels: ["00:00", "12:00"],
              probe_total: [10, 10],
              probe_ok: [9, 10],
              health_rate_pct: [90, 100],
              avg_latency_ms: [45, 42],
              circuit_transitions: [0, 0],
              circuit_opens: [0, 0],
            }),
            { status: 200 }
          );
        }
        if (url.startsWith("/ippool/api/nodes")) {
          return new Response(
            JSON.stringify({
              ok: true,
              total: 2,
              page: 1,
              page_size: 20,
              total_pages: 1,
              regions: ["kz", "bd"],
              sources: ["s12"],
              items: [
                {
                  name: "kz-node-01",
                  region: "kz",
                  status: "healthy",
                  share_status: "alive",
                  egress_type: "clash_proxy",
                  tier: "standard",
                  quality_score: 88,
                  latency_ms: 91,
                  consecutive_failures: 0,
                  share_policy: "auto",
                  source: "s12",
                  exit_ip: "198.51.100.31",
                  vendor_name: "KZ-01",
                  tags: ["s12"],
                },
                {
                  name: "bd-node-01",
                  region: "bd",
                  status: "healthy",
                  share_status: "alive",
                  egress_type: "clash_proxy",
                  tier: "standard",
                  quality_score: 84,
                  latency_ms: 118,
                  consecutive_failures: 0,
                  share_policy: "auto",
                  source: "s12",
                  exit_ip: "198.51.100.32",
                  vendor_name: "BD-01",
                  tags: ["s12"],
                },
              ],
            }),
            { status: 200 }
          );
        }
        return new Response(JSON.stringify({}), { status: 200 });
      })
    );

    window.history.replaceState(null, "", "/ippool#overview");
    const first = render(<App bootstrap={bootstrap} />);

    // Overview table shows cold-region Chinese labels
    const regionsTable = document.querySelector("[data-regions-table]") as HTMLElement;
    expect(regionsTable).toHaveTextContent("KZ · 哈萨克斯坦");
    expect(regionsTable).toHaveTextContent("BD · 孟加拉");

    // ShareGovernance preview renders 全量达标模式 (never / 0 or 上限 100) and Chinese region tags
    const user = userEvent.setup();
    await user.click(screen.getByRole("button", { name: /共享出口治理/ }));
    const preview = document.querySelector("[data-share-export-preview]") as HTMLElement;
    expect(preview).toHaveTextContent("当前共享导出预览 (共 280 条 · 全量达标模式)");
    expect(preview).not.toHaveTextContent("/ 0");
    expect(preview).not.toHaveTextContent("上限 100");
    await waitFor(() => {
      expect(screen.getAllByText("KZ · 哈萨克斯坦").length).toBeGreaterThanOrEqual(2);
      expect(screen.getAllByText("BD · 孟加拉").length).toBeGreaterThanOrEqual(2);
    });
    first.unmount();

    // Omitted limit in both summary.share_export and local.pool_feed falls back to 0 (never 100)
    const omittedLimitBootstrap = makeBootstrap();
    window.history.replaceState(null, "", "/ippool#share");
    render(<App bootstrap={omittedLimitBootstrap} />);
    const omittedPreview = document.querySelector("[data-share-export-preview]") as HTMLElement;
    expect(omittedPreview).toHaveTextContent("当前共享导出预览 (共 30 条 · 全量达标模式)");
    expect(omittedPreview).not.toHaveTextContent("上限 100");
    await waitFor(() => {
      expect(screen.getAllByText("KZ · 哈萨克斯坦").length).toBeGreaterThanOrEqual(2);
    });
  });
});
