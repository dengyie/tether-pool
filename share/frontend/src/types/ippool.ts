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
  share_export: {
    count: number;
    eligible: number;
    qualified: number;
    generation: number;
    membership_hash: string;
    regions: Record<string, number>;
    share_allow_nodes: string[];
    share_deny_nodes: string[];
  };
  bindings: {
    total: number;
    by_region: Record<string, number>;
  };
  quarantines: {
    active_nodes: number;
    by_service: Record<string, number>;
  };
  backbone: {
    entries_total: number;
    entries_published: number;
    latency_pairs: number;
    reconcile: {
      date_utc?: string | null;
      reconcile_scope?: string;
      ingress_total_bytes: number;
      exit_total_bytes: number;
      drift_bytes: number;
      drift_ratio: number;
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
  status: string;
  return_code: number | null;
  started_at: string;
  finished_at: string | null;
  log_lines: string[];
}

export interface SubscriptionJobsPayload {
  running: boolean;
  active_job: SubscriptionRefreshJob | null;
  jobs: SubscriptionRefreshJob[];
  cron_log_tail: string[];
}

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
    pool_feed?: Record<string, unknown>;
    node_pool?: Record<string, unknown>;
    usage_outbox?: Record<string, unknown>;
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
}

export interface IpPoolBootstrap {
  page: "ippool";
  role: "admin";
  actor?: string;
  logoutCsrf: string;
  csrf: string;
  overview: PoolAdminOverview;
}
