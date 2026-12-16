// Must stay synchronized with REGION_FLAGS / _LOWER_HINT_TO_REGION / special-line rules in src/render_rules.py

interface RegionSearchSyn {
  upper: string[];
  lower: string[];
  substring?: string[];
  emoji?: string;
}

const REGION_SEARCH_SYNONYMS: Record<string, RegionSearchSyn> = {
  日本: { upper: ["JP"], lower: ["日本", "jp", "tokyo", "osaka", "japan", "narita"], emoji: "🇯🇵" },
  香港: { upper: ["HK"], lower: ["香港", "hk", "hongkong", "hong-kong"], emoji: "🇭🇰" },
  美国: {
    upper: ["US"],
    lower: [
      "美国",
      "usa",
      "nyc",
      "losangeles",
      "los-angeles",
      "seattle",
      "sanjose",
      "san-jose",
      "silicon",
      "dallas",
      "chicago",
      "miami",
      "ashburn",
      "lasvegas",
      "las-vegas",
      "las",
    ],
    emoji: "🇺🇸",
  },
  新加坡: { upper: ["SG"], lower: ["新加坡", "sg", "singapore"], emoji: "🇸🇬" },
  台湾: { upper: ["TW"], lower: ["台湾", "tw", "taipei", "taiwan"], emoji: "🇹🇼" },
  韩国: { upper: ["KR"], lower: ["韩国", "kr", "seoul", "korea"], emoji: "🇰🇷" },
  英国: { upper: ["GB", "UK"], lower: ["英国", "uk", "london"], emoji: "🇬🇧" },
  德国: { upper: ["DE"], lower: ["德国", "frankfurt", "germany"], emoji: "🇩🇪" },
  荷兰: { upper: ["NL"], lower: ["荷兰", "nl", "amsterdam", "netherlands"], emoji: "🇳🇱" },
  中国: { upper: ["CN"], lower: ["中国"], emoji: "🇨🇳" },
  瑞士: { upper: ["CH"], lower: ["瑞士", "zurich", "bern", "brn", "switzerland"], emoji: "🇨🇭" },
  越南: { upper: ["VN"], lower: ["越南", "vn", "hanoi", "vietnam", "hochiminh"], emoji: "🇻🇳" },
  法国: { upper: ["FR"], lower: ["法国", "paris", "france"], emoji: "🇫🇷" },
  加拿大: { upper: ["CA"], lower: ["加拿大", "toronto", "vancouver", "canada"], emoji: "🇨🇦" },
  澳大利亚: { upper: ["AU"], lower: ["澳大利亚", "sydney", "melbourne", "australia"], emoji: "🇦🇺" },
  印度: { upper: ["IN"], lower: ["印度", "india", "mumbai"], emoji: "🇮🇳" },
  俄罗斯: { upper: ["RU"], lower: ["俄罗斯", "moscow", "russia"], emoji: "🇷🇺" },
  土耳其: { upper: ["TR"], lower: ["土耳其", "istanbul", "turkey"], emoji: "🇹🇷" },
  马来西亚: { upper: ["MY"], lower: ["马来西亚", "kualalumpur", "malaysia"], emoji: "🇲🇾" },
  泰国: { upper: ["TH"], lower: ["泰国", "bangkok", "thailand"], emoji: "🇹🇭" },
  印度尼西亚: { upper: ["ID"], lower: ["印度尼西亚", "jakarta", "indonesia"], emoji: "🇮🇩" },
  菲律宾: { upper: ["PH"], lower: ["菲律宾", "manila", "philippines"], emoji: "🇵🇭" },
  巴西: { upper: ["BR"], lower: ["巴西", "saopaulo", "brazil"], emoji: "🇧🇷" },
  澳门: { upper: ["MO"], lower: ["澳门"], emoji: "🇲🇴" },
  专用线路: {
    upper: [],
    lower: [],
    substring: ["专用线路", "家宽", "内网", "专线", "easytier", "tebi", "pxed", "mesh", "home-"],
  },
};

function hasToken(text: string, token: string): boolean {
  const escaped = token.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
  return new RegExp(`(?<![A-Za-z0-9])${escaped}(?![A-Za-z0-9])`).test(text);
}

function matchesRegionSyn(text: string, syn: RegionSearchSyn): boolean {
  if (syn.emoji && text.includes(syn.emoji)) return true;
  for (const tok of syn.upper) {
    if (hasToken(text, tok)) return true;
  }
  const lowText = text.toLowerCase();
  if (syn.substring) {
    for (const sub of syn.substring) {
      if (lowText.includes(sub)) return true;
    }
  }
  for (const hint of syn.lower) {
    if (hint.endsWith("-")) {
      if (lowText.includes(hint)) return true;
    } else if (/^[a-z0-9-]+$/i.test(hint)) {
      if (hasToken(lowText, hint)) return true;
    } else if (lowText.includes(hint)) {
      return true;
    }
  }
  return false;
}

/**
 * Matches a proxy node against a plain substring query or Chinese/ISO/city region synonym.
 */
export function matchRegionSearch(nodeName: string, nodeType: string, rawQuery: string): boolean {
  const q = rawQuery.trim();
  if (!q) return true;
  const lowQ = q.toLowerCase();
  if (nodeName.toLowerCase().includes(lowQ) || nodeType.toLowerCase().includes(lowQ)) {
    return true;
  }
  const syn = REGION_SEARCH_SYNONYMS[q];
  return syn ? matchesRegionSyn(nodeName, syn) : false;
}

const REGION_CODE_LABELS: Record<string, string> = {
  hk: "香港",
  jp: "日本",
  sg: "新加坡",
  tw: "台湾",
  kr: "韩国",
  us: "美国",
  "us-west": "美国",
  "us-east": "美国",
  "us-central": "美国",
  gb: "英国",
  uk: "英国",
  de: "德国",
  nl: "荷兰",
  fr: "法国",
  ca: "加拿大",
  au: "澳大利亚",
  ch: "瑞士",
  in: "印度",
  vn: "越南",
  th: "泰国",
  id: "印度尼西亚",
  ph: "菲律宾",
  my: "马来西亚",
  br: "巴西",
  tr: "土耳其",
  ru: "俄罗斯",
  mo: "澳门",
  cn: "中国",
  it: "意大利",
  es: "西班牙",
  pl: "波兰",
  ro: "罗马尼亚",
  se: "瑞典",
  fi: "芬兰",
  no: "挪威",
  mx: "墨西哥",
  cm: "喀麦隆",
};

const REGION_DETECT_ORDER = [
  "香港",
  "日本",
  "新加坡",
  "美国",
  "台湾",
  "韩国",
  "英国",
  "德国",
  "荷兰",
  "法国",
  "加拿大",
  "澳大利亚",
  "瑞士",
  "印度",
  "越南",
  "泰国",
  "印度尼西亚",
  "菲律宾",
  "马来西亚",
  "巴西",
  "土耳其",
  "俄罗斯",
  "澳门",
  "中国",
  "专用线路",
] as const;

/**
 * Resolves a concise Chinese region label from node metadata or name/group tokens.
 */
export function detectNodeRegion(node: {
  name?: string;
  type?: string;
  region?: string;
  group?: string;
}): string | null {
  const rawRegion = String(node.region || "").trim().toLowerCase();
  if (rawRegion && REGION_CODE_LABELS[rawRegion]) {
    return REGION_CODE_LABELS[rawRegion];
  }
  const name = String(node.name || "");
  const group = String(node.group || "");
  const combined = group ? `${group} ${name}` : name;
  const low = combined.toLowerCase();

  for (const label of REGION_DETECT_ORDER) {
    const syn = REGION_SEARCH_SYNONYMS[label];
    if (syn && matchesRegionSyn(combined, syn)) return label;
  }
  if (hasToken(combined, "PL") || low.includes("poland")) return "波兰";
  if (hasToken(combined, "IT") || low.includes("italy") || low.includes("milan")) return "意大利";
  if (hasToken(combined, "ES") || low.includes("spain") || low.includes("madrid")) return "西班牙";
  if (hasToken(combined, "RO") || low.includes("romania")) return "罗马尼亚";
  return null;
}
