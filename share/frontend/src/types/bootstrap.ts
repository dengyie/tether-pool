import type { IpPoolBootstrap, IpPoolPublicBootstrap, PublicPoolShowcase } from "./ippool";

export type UserRole = "anon" | "user" | "admin";

export interface ClientLink {
  name: string;
  href: string;
  key?: string;
}

export interface QrTarget {
  key: string;
  label: string;
  payload: string;
  desc: string;
  svg: string;
}

export interface UserSummary {
  id: string;
  username: string;
  role: UserRole | string;
  plan?: "free" | "paid" | string;
  status: string;
  quotaBytes: number;
  usedBytes: number;
  expireTs: number;
  cycleStart: number;
  resetDay: number;
  email?: string;
  notes?: string;
}

export interface DailyPoint {
  date: string;
  up: number;
  down: number;
}

export interface NodeUsageRow {
  node: string;
  up: number;
  down: number;
}

export interface PoolNode {
  name: string;
  type: string;
  status?: "alive" | "suspect" | "dead" | "pending" | "unmanaged" | string;
  alive?: boolean;
  delay?: number | null;
  fails?: number;
  udp?: boolean;
  source?: string;
  region?: string;
  group?: string;
  tags?: string[];
}

export interface PoolCounts {
  alive: number;
  suspect: number;
  dead: number;
  pending: number;
  unmanaged: number;
  total: number;
  avgDelay: number;
}

export interface ClientAppFileMirror {
  name: string;
  size: number;
  sha256: string;
  url: string;
  github_url: string;
}

export interface ClientAppFile {
  label: string;
  mirror?: ClientAppFileMirror | null;
}

export interface ClientApp {
  id?: string;
  name: string;
  recommended?: boolean;
  blurb: string;
  fmt: string;
  store?: boolean;
  price?: string;
  url?: string;
  version?: string;
  published?: string;
  repo_url?: string;
  releases_url?: string;
  files?: ClientAppFile[];
}

export interface ClientPlatform {
  key: string;
  label: string;
  apps: ClientApp[];
}

export interface DocEndpoint {
  endpoint: string;
  description: string;
}

export interface DocSection {
  key: string;
  title: string;
  items: DocEndpoint[];
}

export interface ApiSpecParam {
  name: string;
  type: string;
  meta?: string;
  required?: boolean;
  description: string;
}

export interface ApiSpecResponse {
  status: string;
  tone?: "success" | "error" | "info" | "warning";
  label: string;
  schema: string;
  body: string;
}

export interface ApiSpecLanguage {
  id: string;
  label: string;
  sample: string;
}

export interface ApiSpec {
  id: string;
  title: string;
  method: string;
  endpoint: string;
  paramsTitle?: string;
  params?: ApiSpecParam[];
  responsesTitle?: string;
  responses?: ApiSpecResponse[];
  languages?: ApiSpecLanguage[];
  responseTitle?: string;
}

export interface AdminUserRow {
  id: string;
  username: string;
  role: UserRole | string;
  plan?: "free" | "paid" | string;
  status: string;
  email: string;
  notes: string;
  quotaBytes: number;
  usedBytes: number;
  expireTs: number;
  resetDay: number;
  lastUsed: number;
}

export interface AuditEntry {
  at: number;
  actor: string;
  action: string;
  target: string;
  ip: string;
  detail?: Record<string, unknown>;
}

export interface LandingRegion {
  region: string;
  count: number;
  flag?: string;
}

export type PageBootstrap =
  | {
      page: "landing";
      role: UserRole;
      logoutCsrf: string;
      nodeCount: number;
      regions: LandingRegion[];
      clients: string[];
      formatCount: number;
      poolShowcase?: PublicPoolShowcase | null;
    }
  | {
      page: "login";
      csrf: string;
      error: string;
      username: string;
      brandName: string;
    }
  | {
      page: "dashboard";
      role: UserRole;
      logoutCsrf: string;
      csrf: string;
      user: UserSummary;
      statusReason: string;
      subUrl: string;
      subKind: string;
      exportUrl: string;
      clientLinks: ClientLink[];
      qrTargets: QrTarget[];
      nodeCount: number;
      lastUsed: number;
      cycleStart: number;
      nextReset: string;
      resetDay: number;
      msg: string;
      err: string;
      poolShowcase?: PublicPoolShowcase | null;
    }
  | {
      page: "reveal";
      role: UserRole;
      logoutCsrf: string;
      url: string;
      back: string;
      titleNote: string;
      clientLinks: ClientLink[];
      qrTargets: QrTarget[];
    }
  | {
      page: "usage";
      role: UserRole;
      actorRole: UserRole | string;
      logoutCsrf: string;
      csrf: string;
      isAdmin: boolean;
      targetName: string;
      user: UserSummary;
      statusReason: string;
      days: number;
      detail: {
        total: { up: number; down: number };
        daily: DailyPoint[];
        by_node: NodeUsageRow[];
      };
      msg: string;
      err: string;
      poolShowcase?: PublicPoolShowcase | null;
    }
  | {
      page: "nodes";
      role: UserRole;
      logoutCsrf: string;
      nodes: PoolNode[];
      error: string;
      aligned: boolean | null;
      alignedAt: string;
      pool_p50_latency_ms?: number | null;
      pool_p90_latency_ms?: number | null;
      poolShowcase?: PublicPoolShowcase | null;
    }
  | {
      page: "clients";
      role: UserRole;
      logoutCsrf: string;
      manifest: { generated?: number; apps?: Record<string, unknown> };
      platforms: ClientPlatform[];
      mirrorEnabled: boolean;
      device: string;
    }
  | {
      page: "docs";
      role: UserRole;
      logoutCsrf: string;
      sections: DocSection[];
      apiSpecs: ApiSpec[];
    }
  | {
      page: "admin";
      role: UserRole;
      logoutCsrf: string;
      csrf: string;
      users: AdminUserRow[];
      expiring: AdminUserRow[];
      nearQuota: AdminUserRow[];
      q: string;
      msg: string;
      err: string;
      totalCount: number;
      activeCount: number;
      poolShowcase?: PublicPoolShowcase | null;
    }
  | {
      page: "audit";
      role: UserRole;
      logoutCsrf: string;
      entries: AuditEntry[];
      q: string;
    }
  | IpPoolBootstrap
  | IpPoolPublicBootstrap;
