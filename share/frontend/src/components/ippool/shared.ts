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

export const REGION_LABELS: Record<string, string> = {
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
  co: "CO · 哥伦比亚",
  pe: "PE · 秘鲁",
  za: "ZA · 南非",
  ae: "AE · 阿联酋",
  il: "IL · 以色列",
  sa: "SA · 沙特",
  nz: "NZ · 新西兰",
  cm: "CM · 喀麦隆",
  // Cold & extended regions (Asia-Pacific / Central Asia / Middle East / CIS / Europe / Americas / Africa)
  bd: "BD · 孟加拉",
  kz: "KZ · 哈萨克斯坦",
  pk: "PK · 巴基斯坦",
  kh: "KH · 柬埔寨",
  la: "LA · 老挝",
  mm: "MM · 缅甸",
  lk: "LK · 斯里兰卡",
  np: "NP · 尼泊尔",
  mn: "MN · 蒙古",
  uz: "UZ · 乌兹别克斯坦",
  kg: "KG · 吉尔吉斯斯坦",
  tj: "TJ · 塔吉克斯坦",
  tm: "TM · 土库曼斯坦",
  az: "AZ · 阿塞拜疆",
  am: "AM · 亚美尼亚",
  ge: "GE · 格鲁吉亚",
  bn: "BN · 文莱",
  mv: "MV · 马尔代夫",
  bt: "BT · 不丹",
  af: "AF · 阿富汗",
  kp: "KP · 朝鲜",
  gt: "GT · 危地马拉",
  py: "PY · 巴拉圭",
  ec: "EC · 厄瓜多尔",
  ve: "VE · 委内瑞拉",
  pa: "PA · 巴拿马",
  cr: "CR · 哥斯达黎加",
  uy: "UY · 乌拉圭",
  bo: "BO · 玻利维亚",
  do: "DO · 多米尼加",
  hn: "HN · 洪都拉斯",
  sv: "SV · 萨尔瓦多",
  ni: "NI · 尼加拉瓜",
  pr: "PR · 波多黎各",
  jm: "JM · 牙买加",
  bs: "BS · 巴哈马",
  tt: "TT · 特立尼达和多巴哥",
  cu: "CU · 古巴",
  ht: "HT · 海地",
  bz: "BZ · 伯利兹",
  gy: "GY · 圭亚那",
  sr: "SR · 苏里南",
  hr: "HR · 克罗地亚",
  lv: "LV · 拉脱维亚",
  sk: "SK · 斯洛伐克",
  al: "AL · 阿尔巴尼亚",
  lt: "LT · 立陶宛",
  bg: "BG · 保加利亚",
  ee: "EE · 爱沙尼亚",
  si: "SI · 斯洛文尼亚",
  rs: "RS · 塞尔维亚",
  lu: "LU · 卢森堡",
  is: "IS · 冰岛",
  md: "MD · 摩尔多瓦",
  by: "BY · 白俄罗斯",
  ba: "BA · 波黑",
  me: "ME · 黑山",
  mk: "MK · 北马其顿",
  cy: "CY · 塞浦路斯",
  mt: "MT · 马耳他",
  mc: "MC · 摩纳哥",
  li: "LI · 列支敦士登",
  ad: "AD · 安道尔",
  sm: "SM · 圣马力诺",
  gi: "GI · 直布罗陀",
  xk: "XK · 科索沃",
  fo: "FO · 法罗群岛",
  gl: "GL · 格陵兰",
  ly: "LY · 利比亚",
  ke: "KE · 肯尼亚",
  eg: "EG · 埃及",
  ng: "NG · 尼日利亚",
  ma: "MA · 摩洛哥",
  qa: "QA · 卡塔尔",
  kw: "KW · 科威特",
  bh: "BH · 巴林",
  om: "OM · 阿曼",
  jo: "JO · 约旦",
  lb: "LB · 黎巴嫩",
  iq: "IQ · 伊拉克",
  ir: "IR · 伊朗",
  ye: "YE · 也门",
  sy: "SY · 叙利亚",
  ps: "PS · 巴勒斯坦",
  tn: "TN · 突尼斯",
  dz: "DZ · 阿尔及利亚",
  gh: "GH · 加纳",
  et: "ET · 埃塞俄比亚",
  tz: "TZ · 坦桑尼亚",
  ug: "UG · 乌干达",
  ao: "AO · 安哥拉",
  sn: "SN · 塞内加尔",
  ci: "CI · 科特迪瓦",
  mu: "MU · 毛里求斯",
  na: "NA · 纳米比亚",
  zw: "ZW · 津巴布韦",
  zm: "ZM · 赞比亚",
  bw: "BW · 博茨瓦纳",
  mz: "MZ · 莫桑比克",
  mg: "MG · 马达加斯加",
  rw: "RW · 卢旺达",
  sd: "SD · 苏丹",
  so: "SO · 索马里",
  dj: "DJ · 吉布提",
  fj: "FJ · 斐济",
  pg: "PG · 巴布亚新几内亚",
  gu: "GU · 关岛",
  aq: "AQ · 南极洲",
  eu: "EU · 欧洲",
  cn: "CN · 中国",
  misc: "MISC · 其他地区",
  other: "OTHER · 其他地区",
  unknown: "UNKNOWN · 未知地区",
  global: "GLOBAL · 全球",
};

export function labelRegion(reg: string): string {
  const key = (reg || "").trim().toLowerCase();
  if (!key) return "";
  return REGION_LABELS[key] || REGION_LABELS[key.replace(/_/g, "-")] || key.toUpperCase();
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
