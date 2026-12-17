import type { UserRole } from "./bootstrap";

export interface PoolHealthEventRecord {
  name: string;
  source: string;
  status: string;
  pool_status: string;
  share_status: string;
  at: string;
  recorded_at?: string;
  latency_ms?: number | null;
  reason?: string;
}

export interface ExportSelectedNode {
  name: string;
  region: string;
  status: string;
  share_status?: string;
  quality_score: number;
  export_score?: number;
  latency_ms?: number | null;
  egress_type?: string;
  tier?: string;
  source?: string;
  share_policy?: "allow" | "deny" | "auto" | string;
}

export interface PoolTrendsPayload {
  ok?: boolean;
  contract_version?: string;
  generated_at?: string;
  hours?: number;
  bucket_minutes?: number;
  labels: string[];
  probe_total: number[];
  probe_ok: number[];
  health_rate_pct: number[];
  avg_latency_ms: Array<number | null>;
  p50_latency_ms?: Array<number | null>;
  p90_latency_ms?: Array<number | null>;
  circuit_transitions: number[];
  circuit_opens: number[];
  summary?: {
    hours?: number;
    bucket_minutes?: number;
    current_health_rate_pct?: number;
    delta_health_rate_pct?: number;
    current_avg_latency_ms?: number | null;
    current_p50_latency_ms?: number | null;
    current_p90_latency_ms?: number | null;
    total_probes?: number;
    total_circuit_transitions?: number;
    total_circuit_opens?: number;
    ok_probes?: number;
    avg_health_rate_pct?: number;
    avg_latency_ms?: number | null;
  } & Record<string, unknown>;
}

export type TelemetryTrendsSummary = NonNullable<PoolTrendsPayload["summary"]>;
export type TelemetryTrendsResponse = PoolTrendsPayload;

export interface RefreshRunSummary {
  run_id?: string;
  finished_at?: string;
  timestamp?: string;
  mode: string;
  target_slots?: number[] | null;
  sources_count?: number;
  proxies_merged?: number;
  alive_count?: number;
  deployed_count?: number;
  alive?: number;
  merged?: number;
  duration_s?: number | null;
  reused?: number;
  new?: number;
  released?: number;
  geo_fixed?: number;
  dangling_cleaned?: number;
  rc?: number | null;
  zero_alive_slots?: number[];
}

export interface BackboneEntrySummary {
  entry_id: string;
  region?: string;
  protocol?: string;
  health?: string;
  enabled?: boolean;
  published?: boolean;
  health_checked_at?: string | null;
  latency_ms?: number | null;
  weight?: number;
  tags?: string[];
}

export interface BackboneLatencyPair {
  entry_id: string;
  exit_node?: string;
  target?: string;
  region?: string;
  rtt_ms?: number | null;
  loss_rate?: number | null;
  latency_ms?: number | null;
  measured_at?: string | null;
}

export interface TombstoneRecord {
  name?: string;
  node_name?: string;
  reason?: string;
  evicted_at?: string | null;
  created_at?: string | null;
}

export type NodeSortOption =
  | "policy"
  | "score"
  | "latency"
  | "bindings"
  | "failures"
  | "name";

export type NodePresetOption = "" | "residential_standalone" | "bound" | "degraded" | "disabled";

export interface ShareExportSummary {
  count: number;
  eligible: number;
  qualified: number;
  limit?: number;
  generation: number;
  membership_hash: string;
  regions: Record<string, number>;
  sources?: Record<string, number>;
  share_allow_nodes: string[];
  share_deny_nodes: string[];
  selected_nodes?: ExportSelectedNode[];
  p50_latency_ms?: number | null;
  p90_latency_ms?: number | null;
  avg_latency_ms?: number | null;
}

export interface PoolObservabilitySummary {
  generated_at: string;
  contract_version: string;
  pool_health: {
    total_nodes: number;
    by_status: Record<string, number>;
    share_mapped: Record<string, number>;
  };
  regions: Record<string, { total: number; healthy: number; avg_latency_ms: number | null }>;
  egress_types: Record<string, number>;
  tiers: Record<string, number>;
  share_export: ShareExportSummary;
  bindings: {
    total: number;
    by_region: Record<string, number>;
    by_service?: Record<string, number>;
  };
  quarantines: {
    active_nodes: number;
    by_service: Record<string, number>;
  };
  tombstones?: {
    total: number;
    recent: TombstoneRecord[];
  };
  backbone: {
    entries_total: number;
    entries_published: number;
    latency_pairs: number;
    entries?: BackboneEntrySummary[];
    top_latency?: BackboneLatencyPair[];
    reconcile: {
      date_utc?: string | null;
      reconcile_scope?: string;
      ingress_total_bytes: number;
      exit_total_bytes: number;
      drift_bytes: number;
      drift_ratio: number;
      min_drift_bytes?: number;
      alert: boolean;
    } | null;
  };
  health_events: {
    buffered: number;
    capacity: number;
    counts_by_source: Record<string, Record<string, number>>;
    recent: PoolHealthEventRecord[];
  };
}

export interface SubscriptionUserinfo {
  upload_bytes: number;
  download_bytes: number;
  used_bytes: number;
  total_bytes: number;
  remaining_bytes: number | null;
  expire_ts: number;
}

export interface SubscriptionPreflightResult {
  ok: boolean;
  url_masked: string;
  url_fingerprint: string;
  duplicate_of: number | null;
  http_status: number | null;
  format: string | null;
  raw_count: number;
  valid_count: number;
  filtered_info_count: number;
  filtered_junk_count: number;
  protocols: Record<string, number>;
  regions: Record<string, number>;
  sample_names: string[];
  userinfo: SubscriptionUserinfo | null;
  error: string | null;
  checked_at: string;
}

export interface SubscriptionSource {
  slot: number;
  env_key: string;
  tag: string;
  enabled: boolean;
  disabled_reason: string | null;
  url_masked: string;
  url_fingerprint: string;
  relay: string;
  label: string;
  notes: string;
  region_override: string;
  fail_streak: number;
  zero_healthy_streak?: number;
  last_healthy_at?: string | null;
  slot_count: number;
  live_nodes: {
    total: number;
    healthy: number;
    degraded: number;
    dead: number;
    avg_latency_ms: number | null;
    regions: Record<string, number>;
  };
  last_probe: Partial<SubscriptionPreflightResult> | null;
  created_at: string | null;
  updated_at: string | null;
}

export interface SubscriptionMaintenancePolicy {
  sub_death_after?: number;
  probe_interval_s?: number;
  sick_probe_interval_s?: number;
  janitor_interval_s?: number;
  janitor_freeze_hours?: number;
  janitor_evict_days?: number;
}

export interface SubscriptionRegistryData {
  contract_version?: string;
  summary: {
    total_sources: number;
    enabled_sources: number;
    disabled_sources: number;
    warning_sources: number;
    total_live_nodes: number;
    healthy_live_nodes: number;
  };
  maintenance_policy?: SubscriptionMaintenancePolicy;
  sources: SubscriptionSource[];
  available_relays: string[];
}

export interface SubscriptionRefreshJob {
  id: string;
  target: string;
  trigger: string;
  slots?: number[] | null;
  status: string;
  return_code: number | null;
  started_at: string;
  finished_at: string | null;
  log_lines: string[];
}

export interface HygieneCandidate {
  slot: number;
  env_key: string;
  label?: string;
  url_masked?: string;
  fail_streak?: number;
  zero_healthy_streak?: number;
  healthy_nodes?: number;
  reasons: string[];
  action?: string;
  disabled_reason?: string | null;
  created_at?: string | null;
}

export interface HygieneReport {
  contract_version?: string;
  dry_run: boolean;
  evaluated?: number;
  candidate_count?: number;
  disabled_count?: number;
  disabled_slots?: number[];
  would_disable_slots?: number[];
  skipped_too_new?: Array<HygieneCandidate | number>;
  skipped_guardrail?: Array<HygieneCandidate | number>;
  candidates: HygieneCandidate[];
  remaining_enabled?: number;
  checked_at?: string;
}

export interface QuarantineRecord {
  ban_id: string;
  service: string;
  node_name: string;
  exit_ip?: string;
  isp?: string;
  reason: string;
  quarantined_until?: string | null;
  released_at?: string | null;
  created_at?: string;
}

export interface QuarantinesPayload {
  ok: boolean;
  active: QuarantineRecord[];
  history: QuarantineRecord[];
  total_active: number;
}

export interface SingleProbeResult {
  node_name: string;
  target_url?: string | null;
  success: boolean;
  exit_ip?: string | null;
  latency_ms: number;
  error?: string | null;
  country_code?: string | null;
}

export type ProbeResult = SingleProbeResult;

export interface RehomeNodeResult {
  ok?: boolean;
  node_name: string;
  rehomed_count: number;
  leases_rehomed_count?: number;
  allocations_rehomed_count?: number;
  rehome_blocked_count?: number;
}

export interface SubscriptionJobsPayload {
  running: boolean;
  active_job: SubscriptionRefreshJob | null;
  jobs: SubscriptionRefreshJob[];
  cron_log_tail: string[];
  recent_runs?: RefreshRunSummary[];
}

export type PoolJobsPayload = SubscriptionJobsPayload;

export interface PoolAdminOverview {
  ok: boolean;
  generated_at: string;
  pool_reachable: boolean;
  can_manage: boolean;
  error: string;
  summary: PoolObservabilitySummary | null;
  subscriptions: SubscriptionRegistryData | null;
  jobs: SubscriptionJobsPayload | null;
  local: {
    uptime_s?: number;
    pool_feed?: {
      enabled?: boolean;
      status?: string;
      count?: number;
      limit?: number;
      min_score?: number;
      contract?: string;
      fetched_at?: string | null;
      error?: string;
    } & Record<string, unknown>;
    node_pool?: Record<string, unknown>;
    usage_outbox?: {
      enabled?: boolean;
      pending?: number;
      quarantined?: number;
      pending_events?: number;
      sent_events?: number;
      failed_events?: number;
    } & Record<string, unknown>;
  };
}

export interface PoolManageNode {
  name: string;
  region: string;
  status: string;
  share_status: string;
  egress_type: string;
  tier: string;
  quality_score: number;
  latency_ms: number | null;
  consecutive_failures: number;
  share_policy: "allow" | "deny" | "auto" | string;
  source: string;
  exit_ip: string;
  vendor_name: string;
  tags: string[];
  bindings_count?: number;
  relay_mode?: string;
  fault_domain?: string;
  circuit_state?: string;
  last_error?: string | null;
  last_probed_at?: string | null;
  is_quarantined?: boolean;
}

export interface IpPoolBootstrap {
  page: "ippool";
  role: "admin";
  actor?: string;
  logoutCsrf: string;
  csrf: string;
  overview: PoolAdminOverview;
}

export interface PublicPoolRegionStat {
  code: string;
  label: string;
  total: number;
  healthy: number;
  health_rate_pct: number;
  avg_latency_ms: number | null;
  p50_latency_ms?: number | null;
  p90_latency_ms?: number | null;
}

export interface PublicShareRegionItem {
  code: string;
  label: string;
  count: number;
}

export interface PublicEgressMixItem {
  key: string;
  label: string;
  count: number;
}

export interface PublicPoolShowcase {
  ok: boolean;
  pool_reachable: boolean;
  generated_at: string;
  pool_health: {
    total_nodes: number;
    healthy_nodes: number;
    degraded_nodes: number;
    health_rate_pct: number;
  };
  share_export: {
    count: number;
    limit: number;
    qualified: number;
    eligible: number;
    region_count: number;
    regions: PublicShareRegionItem[];
    p50_latency_ms?: number | null;
    p90_latency_ms?: number | null;
    avg_latency_ms?: number | null;
  };
  region_count: number;
  avg_latency_ms: number | null;
  p50_latency_ms?: number | null;
  p90_latency_ms?: number | null;
  regions: PublicPoolRegionStat[];
  egress_mix: PublicEgressMixItem[];
  local_sync: {
    status: string;
    count: number;
    limit: number;
    share_node_count: number;
  };
}

export type PoolShowcaseData = PublicPoolShowcase;

export interface PublicPoolTrends {
  ok: boolean;
  generated_at: string;
  hours: number;
  bucket_minutes: number;
  labels: string[];
  health_rate_pct: number[];
  avg_latency_ms: Array<number | null>;
  p50_latency_ms?: Array<number | null>;
  p90_latency_ms?: Array<number | null>;
  summary: {
    current_health_rate_pct: number | null;
    delta_health_rate_pct: number | null;
    current_avg_latency_ms: number | null;
    current_p50_latency_ms?: number | null;
    current_p90_latency_ms?: number | null;
    avg_latency_ms?: number | null;
    total_probes: number;
    ok_probes: number;
  };
  error?: string;
}

export interface IpPoolPublicBootstrap {
  page: "ippool-public";
  role: UserRole;
  logoutCsrf: string;
  showcase: PublicPoolShowcase;
}

export type IpPoolSectionId =
  | "overview"
  | "subscriptions"
  | "automation"
  | "share"
  | "diagnostics";
