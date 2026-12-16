import type { TailLogLine } from "../awesome-ui/LiveTailLogConsole";
import type { TagTone } from "../awesome-ui/Tag";
import type { PoolManageNode } from "../../types/ippool";

export type SubFilterBucket = "all" | "enabled" | "warning" | "disabled";

export interface BatchProbeSummary {
  probed: number;
  ok_count: number;
  failed_count: number;
  expired_slots: number[];
  dead_slots: number[];
  auto_disabled_slots: number[];
  checked_at: string;
}

export interface PendingConfirm {
  title: string;
  description: string;
  confirmText: string;
  tone: "danger" | "warning" | "default";
  requireText?: string;
  run: () => Promise<void>;
}

export interface TargetProbePreset {
  id: "google" | "openai" | "claude";
  label: string;
  shortLabel: string;
  target_url: string;
}

export const TARGET_PROBE_PRESETS: readonly TargetProbePreset[] = [
  {
    id: "google",
    label: "Google 204",
    shortLabel: "Google",
    target_url: "https://www.google.com/generate_204",
  },
  {
    id: "openai",
    label: "OpenAI API",
    shortLabel: "OpenAI",
    target_url: "https://api.openai.com/v1/models",
  },
  {
    id: "claude",
    label: "Claude API",
    shortLabel: "Claude",
    target_url: "https://www.anthropic.com",
  },
] as const;

export const INPUT_CLASS =
  "w-full rounded-xl border border-[var(--line-2)] bg-[var(--surface-opaque)] px-3 py-2 text-xs text-[var(--ink)] placeholder:text-[var(--ink-3)] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--accent)]";

const REGION_LABEL: Record<string, string> = {
  hk: "HK · 香港",
  tw: "TW · 台湾",
  mo: "MO · 中国澳门",
  jp: "JP · 日本",
  sg: "SG · 新加坡",
  kr: "KR · 韩国",
  us: "US · 美国",
  "us-west": "US-W · 美西",
  "us-east": "US-E · 美东",
  "us-central": "US-C · 美中",
  "us-w": "US-W · 美西",
  "us-e": "US-E · 美东",
  "us-c": "US-C · 美中",
  de: "DE · 德国",
  nl: "NL · 荷兰",
  gb: "GB · 英国",
  uk: "UK · 英国",
  fr: "FR · 法国",
  ca: "CA · 加拿大",
  au: "AU · 澳大利亚",
  in: "IN · 印度",
  id: "ID · 印尼",
  th: "TH · 泰国",
  vn: "VN · 越南",
  my: "MY · 马来西亚",
  ph: "PH · 菲律宾",
  pl: "PL · 波兰",
  it: "IT · 意大利",
  es: "ES · 西班牙",
  pt: "PT · 葡萄牙",
  ch: "CH · 瑞士",
  se: "SE · 瑞典",
  no: "NO · 挪威",
  fi: "FI · 芬兰",
  dk: "DK · 丹麦",
  ie: "IE · 爱尔兰",
  at: "AT · 奥地利",
  be: "BE · 比利时",
  cz: "CZ · 捷克",
  ro: "RO · 罗马尼亚",
  hu: "HU · 匈牙利",
  gr: "GR · 希腊",
  tr: "TR · 土耳其",
  ru: "RU · 俄罗斯",
  ua: "UA · 乌克兰",
  br: "BR · 巴西",
  ar: "AR · 阿根廷",
  mx: "MX · 墨西哥",
  cl: "CL · 智利",
  za: "ZA · 南非",
  ae: "AE · 阿联酋",
  il: "IL · 以色列",
  sa: "SA · 沙特",
  nz: "NZ · 新西兰",
  cm: "CM · 喀麦隆",
  eu: "EU · 欧洲",
  cn: "CN · 中国",
  misc: "MISC · 其他地区",
  global: "GLOBAL · 全球",
};

export function labelRegion(reg: string): string {
  const key = (reg || "").toLowerCase();
  return REGION_LABEL[key] || key.toUpperCase();
}

export function formatDuration(seconds: number | undefined): string {
  const val = Number(seconds || 0);
  if (!val) return "—";
  if (val >= 86400) return `${Math.round(val / 86400)} 天`;
  if (val >= 3600) return `${Math.round(val / 3600)} 小时`;
  if (val >= 60) return `${Math.round(val / 60)} 分钟`;
  return `${val} 秒`;
}

export function classifyLogLevel(line: string): TailLogLine["level"] {
  const upper = line.toUpperCase();
  if (upper.includes("FAIL") || upper.includes("ERROR") || upper.includes("DEAD")) return "error";
  if (
    upper.includes("WARN") ||
    upper.includes("FROZEN") ||
    upper.includes("SKIP") ||
    upper.includes("SUSPECT")
  ) {
    return "warn";
  }
  if (upper.includes("DEPLOYED") || upper.includes("SUCCEEDED") || upper.includes("REVIVED")) {
    return "success";
  }
  return "info";
}

export function statusTone(status: string): TagTone {
  switch ((status || "").toLowerCase()) {
    case "healthy":
    case "alive":
      return "emerald";
    case "degraded":
    case "half_open":
    case "suspect":
      return "amber";
    case "dead":
      return "rose";
    default:
      return "neutral";
  }
}

export function isResidentialOrStandalone(
  node: Pick<PoolManageNode, "egress_type" | "tier" | "source" | "tags">
): boolean {
  const egress = (node.egress_type || "").toLowerCase();
  const tier = (node.tier || "").toLowerCase();
  const src = (node.source || "").toLowerCase();
  const tags = node.tags || [];
  if (egress === "residential" || tier === "premium") return true;
  if (tags.some((t) => ["residential", "home", "isp"].includes(String(t).toLowerCase()))) return true;
  return Boolean(src) && !/^s\d+$/.test(src);
}

export async function apiJson<T>(
  url: string,
  csrf: string,
  init?: RequestInit & { jsonBody?: unknown }
): Promise<T> {
  const headers: Record<string, string> = {
    Accept: "application/json",
  };
  if (csrf) headers["X-CSRF-Token"] = csrf;
  let body: BodyInit | undefined = init?.body ?? undefined;
  if (init?.jsonBody !== undefined) {
    headers["Content-Type"] = "application/json";
    body = JSON.stringify(init.jsonBody);
  }
  const resp = await fetch(url, {
    credentials: "same-origin",
    ...init,
    headers: { ...headers, ...(init?.headers as Record<string, string> | undefined) },
    body,
  });
  const text = await resp.text();
  let parsed: Record<string, unknown> = {};
  try {
    parsed = text ? (JSON.parse(text) as Record<string, unknown>) : {};
  } catch {
    parsed = {};
  }
  if (!resp.ok) {
    const msg =
      (typeof parsed.detail === "string" && parsed.detail) ||
      (typeof parsed.error === "string" && parsed.error) ||
      `请求失败 (${resp.status})`;
    throw new Error(msg);
  }
  return parsed as T;
}
