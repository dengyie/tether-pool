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
  if (!syn) return false;
  if (syn.emoji && nodeName.includes(syn.emoji)) return true;
  for (const tok of syn.upper) {
    if (hasToken(nodeName, tok)) return true;
  }
  const lowName = nodeName.toLowerCase();
  if (syn.substring) {
    for (const sub of syn.substring) {
      if (lowName.includes(sub)) return true;
    }
  }
  for (const hint of syn.lower) {
    if (hint.endsWith("-")) {
      if (lowName.includes(hint)) return true;
    } else if (/^[a-z0-9-]+$/i.test(hint)) {
      if (hasToken(lowName, hint)) return true;
    } else if (lowName.includes(hint)) {
      return true;
    }
  }
  return false;
}
