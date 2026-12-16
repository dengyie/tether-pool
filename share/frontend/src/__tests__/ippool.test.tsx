import "./setup";
import React from "react";
import { describe, it, expect, vi, beforeEach, afterEach } from "vitest";
import { render, screen, waitFor, within, act } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import App from "../App";
import { AppShell } from "../layout/AppShell";
import { HygieneDrawer, NodeInspectorDrawer } from "../components/ippool/SubscriptionDrawers";
import type { IpPoolBootstrap, PoolManageNode, SingleProbeResult } from "../types/ippool";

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

  it("exposes /ippool link & mobile 5th tab ONLY to admins inside AppShell and hides it from member/anon", () => {
    const { rerender } = render(
      <AppShell role="anon" active="landing">
        <div>anon</div>
      </AppShell>
    );
    expect(screen.queryByText("IP-Pool 运维台")).not.toBeInTheDocument();
    expect(document.querySelector('[data-bottomtab-item="ippool"]')).not.toBeInTheDocument();

    rerender(
      <AppShell role="user" active="dashboard" logoutCsrf="c">
        <div>member</div>
      </AppShell>
    );
    expect(screen.queryByText("IP-Pool 运维台")).not.toBeInTheDocument();
    expect(document.querySelector('[data-bottomtab-item="ippool"]')).not.toBeInTheDocument();

    rerender(
      <AppShell role="admin" active="admin" logoutCsrf="c">
        <div>admin</div>
      </AppShell>
    );
    expect(screen.getAllByText("独立工作台").length).toBeGreaterThanOrEqual(1);
    expect(screen.getAllByText("IP-Pool 运维台").length).toBeGreaterThanOrEqual(1);
    const mobileIpTab = document.querySelector('[data-bottomtab-item="ippool"]') as HTMLElement;
    expect(mobileIpTab).toBeInTheDocument();
    expect(mobileIpTab).toHaveTextContent("IP池");
  });

  it("renders isolated PoolConsoleShell, donuts, preflight import, probe-all, and share governance", async () => {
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

    // Isolated shell brand + back link to Clash site
    expect(document.querySelector("[data-pool-console]")).toBeInTheDocument();
    expect(screen.getByText("IP-Pool 运维控制台")).toBeInTheDocument();
    expect(document.querySelector('a[href="/admin"]')).toBeInTheDocument();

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
});
