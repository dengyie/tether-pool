import "./setup";
import React from "react";
import { describe, it, expect, vi, beforeEach } from "vitest";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import App from "../App";
import { AppShell } from "../layout/AppShell";
import type { IpPoolBootstrap } from "../types/ippool";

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
        pool_feed: { status: "fresh", count: 30, contract: "clash-export.v1" },
        usage_outbox: { pending_events: 0, sent_events: 15, failed_events: 0 },
      },
    },
    ...overrides,
  };
}

describe("Isolated IP-Pool Console & Relative Clash Isolation", () => {
  beforeEach(() => {
    vi.restoreAllMocks();
  });

  it("exposes /ippool link ONLY to admins inside AppShell and hides it from member/anon", () => {
    const { rerender } = render(
      <AppShell role="anon" active="landing">
        <div>anon</div>
      </AppShell>
    );
    expect(screen.queryByText("IP-Pool 运维台")).not.toBeInTheDocument();

    rerender(
      <AppShell role="user" active="dashboard" logoutCsrf="c">
        <div>member</div>
      </AppShell>
    );
    expect(screen.queryByText("IP-Pool 运维台")).not.toBeInTheDocument();

    rerender(
      <AppShell role="admin" active="admin" logoutCsrf="c">
        <div>admin</div>
      </AppShell>
    );
    expect(screen.getAllByText("独立工作台").length).toBeGreaterThanOrEqual(1);
    expect(screen.getAllByText("IP-Pool 运维台").length).toBeGreaterThanOrEqual(1);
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
    expect(screen.getByText("IP-Pool 自治维护与可视化控制台")).toBeInTheDocument();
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
        expect(screen.getByText("clash-25947-sub-000")).toBeInTheDocument();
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
  });
});
