"""Canonical region aliases, flag converters, Chinese labels, and Clash groups shared by pool and share."""

from __future__ import annotations

from typing import Dict, Optional

REGION_ALIASES: Dict[str, str] = {
    "hongkong": "hk", "hong-kong": "hk", "hong_kong": "hk",
    "tokyo": "jp", "osaka": "jp", "japan": "jp",
    "singapore": "sg", "germany": "de",
    "netherlands": "nl", "amsterdam": "nl", "india": "in",
    "france": "fr", "italy": "it", "taiwan": "tw", "china": "cn",
    "russia": "ru", "australia": "au", "united-kingdom": "gb",
    "united_kingdom": "gb", "uk": "gb", "britain": "gb", "korea": "kr",
    "south-korea": "kr", "south_korea": "kr", "vietnam": "vn",
    "switzerland": "ch", "norway": "no", "canada": "ca", "brazil": "br",
    "mexico": "mx", "turkey": "tr", "poland": "pl", "sweden": "se",
    "finland": "fi", "spain": "es", "malaysia": "my", "thailand": "th",
    "indonesia": "id", "philippines": "ph", "romania": "ro", "ukraine": "ua",
    "ireland": "ie", "austria": "at", "belgium": "be", "denmark": "dk",
    "czech": "cz", "israel": "il", "argentina": "ar", "chile": "cl",
    "colombia": "co", "peru": "pe", "south-africa": "za", "uae": "ae",
    "united-states": "us", "united_states": "us", "usa": "us",
    "bangladesh": "bd", "kazakhstan": "kz", "guatemala": "gt",
    "paraguay": "py", "ecuador": "ec", "croatia": "hr", "libya": "ly",
    "pakistan": "pk", "kenya": "ke", "venezuela": "ve", "latvia": "lv",
    "lithuania": "lt", "slovakia": "sk", "hungary": "hu", "albania": "al",
    "greece": "gr", "bulgaria": "bg", "estonia": "ee", "slovenia": "si",
    "serbia": "rs", "luxembourg": "lu", "iceland": "is", "moldova": "md",
    "new-zealand": "nz", "new_zealand": "nz", "portugal": "pt",
    "saudi": "sa", "egypt": "eg", "nigeria": "ng", "morocco": "ma",
    "cameroon": "cm", "macau": "mo", "macao": "mo", "cambodia": "kh",
    "myanmar": "mm", "laos": "la", "sri-lanka": "lk", "nepal": "np",
    "panama": "pa", "uruguay": "uy", "costa-rica": "cr",
}

_US_SUBREGIONS = frozenset({"us", "us-west", "us-east", "us-central"})
_REGIONAL_INDICATOR_BASE = 0x1F1E6
_REGIONAL_INDICATOR_MAX = 0x1F1FF

EU_ISO_CODES = frozenset({
    "ru", "ua", "de", "nl", "gb", "uk", "fr", "it", "es", "pt", "pl", "ch",
    "se", "no", "fi", "dk", "ie", "at", "be", "cz", "ro", "hu", "gr", "bg",
    "lt", "lv", "ee", "sk", "si", "hr", "al", "rs", "ba", "me", "mk", "lu",
    "is", "md", "eu",
})

SEA_SA_ISO_CODES = frozenset({
    "id", "th", "vn", "my", "ph", "in", "bd", "pk", "kh", "la", "mm", "lk", "np",
})

AMERICAS_NON_US_ISO_CODES = frozenset({
    "ca", "mx", "br", "ar", "cl", "co", "pe", "ve", "ec", "gt", "py", "pa", "cr", "uy",
})

REGION_ZH_NAMES: Dict[str, str] = {
    "hk": "香港",
    "tw": "台湾",
    "mo": "澳门",
    "jp": "日本",
    "sg": "新加坡",
    "kr": "韩国",
    "us": "美国",
    "us-west": "美国-美西",
    "us-east": "美国-美东",
    "us-central": "美国-美中",
    "us-w": "美国-美西",
    "us-e": "美国-美东",
    "us-c": "美国-美中",
    # Europe
    "de": "德国",
    "nl": "荷兰",
    "gb": "英国",
    "uk": "英国",
    "fr": "法国",
    "it": "意大利",
    "es": "西班牙",
    "pt": "葡萄牙",
    "pl": "波兰",
    "ch": "瑞士",
    "se": "瑞典",
    "no": "挪威",
    "fi": "芬兰",
    "dk": "丹麦",
    "ie": "爱尔兰",
    "at": "奥地利",
    "be": "比利时",
    "cz": "捷克",
    "ro": "罗马尼亚",
    "hu": "匈牙利",
    "gr": "希腊",
    "bg": "保加利亚",
    "lt": "立陶宛",
    "lv": "拉脱维亚",
    "ee": "爱沙尼亚",
    "sk": "斯洛伐克",
    "si": "斯洛文尼亚",
    "hr": "克罗地亚",
    "al": "阿尔巴尼亚",
    "rs": "塞尔维亚",
    "ba": "波黑",
    "me": "黑山",
    "mk": "北马其顿",
    "lu": "卢森堡",
    "is": "冰岛",
    "md": "摩尔多瓦",
    "ua": "乌克兰",
    "ru": "俄罗斯",
    "eu": "欧洲",
    # SE / South Asia
    "id": "印尼",
    "th": "泰国",
    "vn": "越南",
    "my": "马来西亚",
    "ph": "菲律宾",
    "in": "印度",
    "bd": "孟加拉",
    "pk": "巴基斯坦",
    "kh": "柬埔寨",
    "la": "老挝",
    "mm": "缅甸",
    "lk": "斯里兰卡",
    "np": "尼泊尔",
    # Americas (non-US)
    "ca": "加拿大",
    "mx": "墨西哥",
    "br": "巴西",
    "ar": "阿根廷",
    "cl": "智利",
    "co": "哥伦比亚",
    "pe": "秘鲁",
    "ve": "委内瑞拉",
    "ec": "厄瓜多尔",
    "gt": "危地马拉",
    "py": "巴拉圭",
    "pa": "巴拿马",
    "cr": "哥斯达黎加",
    "uy": "乌拉圭",
    # Oceania / Middle East / Central Asia / Africa / Misc
    "au": "澳大利亚",
    "nz": "新西兰",
    "tr": "土耳其",
    "il": "以色列",
    "ae": "阿联酋",
    "sa": "沙特",
    "kz": "哈萨克斯坦",
    "za": "南非",
    "ke": "肯尼亚",
    "ly": "利比亚",
    "eg": "埃及",
    "ng": "尼日利亚",
    "ma": "摩洛哥",
    "cm": "喀麦隆",
    "cn": "中国",
    "global": "全球",
    "misc": "其他",
    "unknown": "其他",
}


def canonical_region(value: Optional[str]) -> str:
    """Normalize known long country/city names to the pool ISO vocabulary."""
    normalized = (value or "").strip().lower()
    return REGION_ALIASES.get(normalized, normalized)


def regions_match(requested: Optional[str], actual: Optional[str]) -> bool:
    """Compare regions, allowing generic US to match an explicit US bucket."""
    requested_canonical = canonical_region(requested)
    actual_canonical = canonical_region(actual)
    if not requested_canonical or not actual_canonical:
        return requested_canonical == actual_canonical
    if requested_canonical == actual_canonical:
        return True
    return requested_canonical == "us" and actual_canonical in _US_SUBREGIONS


def iso_to_flag(iso2: Optional[str]) -> str:
    """Convert a 2-letter ASCII ISO code to its regional indicator flag emoji."""
    if not iso2 or not isinstance(iso2, str):
        return ""
    code = iso2.strip().upper()
    if len(code) != 2 or not code.isascii() or not code.isalpha():
        return ""
    return "".join(chr(_REGIONAL_INDICATOR_BASE + (ord(ch) - ord("A"))) for ch in code)


def flag_to_iso(flag: Optional[str]) -> str:
    """Convert a 2-char regional indicator flag emoji to uppercase ISO2, or ''."""
    if not flag or not isinstance(flag, str):
        return ""
    cleaned = flag.strip()
    if len(cleaned) != 2:
        return ""
    chars = []
    for ch in cleaned:
        cp = ord(ch)
        if not (_REGIONAL_INDICATOR_BASE <= cp <= _REGIONAL_INDICATOR_MAX):
            return ""
        chars.append(chr(ord("A") + (cp - _REGIONAL_INDICATOR_BASE)))
    return "".join(chars)


def region_display_tag(region: Optional[str]) -> str:
    """Format a canonical region into a flag + Chinese display tag."""
    canon = canonical_region(region) or "global"
    if canon == "global":
        return "🌐 全球"
    if canon in ("misc", "unknown"):
        return "🌐 其他"
    if canon == "eu":
        return "🇪🇺 欧洲"
    iso2 = (
        "us" if canon.startswith("us-")
        else ("gb" if canon == "uk"
              else (canon if len(canon) == 2 and canon.isascii() and canon.isalpha() else ""))
    )
    flag = iso_to_flag(iso2) or "🌐"
    zh = REGION_ZH_NAMES.get(canon) or canon.upper()
    return f"{flag} {zh}"


def region_clash_group(region: Optional[str]) -> str:
    """Map a region string to a coarse Clash subscription proxy-group bucket."""
    canon = canonical_region(region)
    if canon == "hk":
        return "🇭🇰 香港"
    if canon == "jp":
        return "🇯🇵 日本"
    if canon == "sg":
        return "🇸🇬 新加坡"
    if canon == "us" or canon.startswith("us-"):
        return "🇺🇸 美国"
    if canon == "tw":
        return "🇹🇼 台湾"
    if canon == "kr":
        return "🇰🇷 韩国"
    if canon == "eu" or canon.startswith("eu-") or canon in EU_ISO_CODES:
        return "🇪🇺 欧洲"
    if canon in SEA_SA_ISO_CODES:
        return "🌏 东南亚/南亚"
    if canon in AMERICAS_NON_US_ISO_CODES:
        return "🌎 美洲"
    return "🌍 其他地区"
