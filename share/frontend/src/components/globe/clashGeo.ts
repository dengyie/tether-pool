import { ATLAS_COUNTRY_IDS } from "./worldAtlasData";

export type ClashFocusZone = "all" | "apac" | "eu-us";

export interface LandingRegionInput {
  region: string;
  count: number;
  flag?: string;
}

export interface ClashGeoMeta {
  region: string;
  code: string;
  lon: number;
  lat: number;
  zone: Exclude<ClashFocusZone, "all">;
  atlasId: number;
  policyHint: string;
}

export interface MappedGlobeRegion {
  region: string;
  count: number;
  flag?: string;
  sharePct: number;
  meta: ClashGeoMeta;
}

export interface PartitionedLandingRegions {
  mapped: MappedGlobeRegion[];
  unmapped: LandingRegionInput[];
  mappedNodeCount: number;
  unmappedNodeCount: number;
}

export interface ClashRoutingArc {
  id: string;
  from: MappedGlobeRegion;
  to: MappedGlobeRegion;
  phase: number;
}

export const GLOBE_GRID = 96;
export const GLOBE_PITCH = 4;
export const GLOBE_SIZE = GLOBE_GRID * GLOBE_PITCH;
export const GLOBE_RADIUS = 44;

const RAD = Math.PI / 180;

export const CLASH_REGION_GEO: Record<string, ClashGeoMeta> = {
  香港: {
    region: "香港",
    code: "HK",
    lon: 114.17,
    lat: 22.32,
    zone: "apac",
    atlasId: 0,
    policyHint: "亚太低延迟枢纽 · 优先承载日常网页与即时通讯分流",
  },
  日本: {
    region: "日本",
    code: "JP",
    lon: 139.69,
    lat: 35.69,
    zone: "apac",
    atlasId: ATLAS_COUNTRY_IDS.JP,
    policyHint: "东亚骨干出口 · 适配流媒体解锁与自动测速策略组",
  },
  新加坡: {
    region: "新加坡",
    code: "SG",
    lon: 103.82,
    lat: 1.35,
    zone: "apac",
    atlasId: 0,
    policyHint: "东南亚中枢节点 · 平衡海外开发接口与亚太互联链路",
  },
  台湾: {
    region: "台湾",
    code: "TW",
    lon: 121.56,
    lat: 25.04,
    zone: "apac",
    atlasId: ATLAS_COUNTRY_IDS.TW,
    policyHint: "华语区高带宽出口 · 按区域自动归入节点选择组",
  },
  韩国: {
    region: "韩国",
    code: "KR",
    lon: 126.98,
    lat: 37.56,
    zone: "apac",
    atlasId: ATLAS_COUNTRY_IDS.KR,
    policyHint: "东北亚直连节点 · 经网关定时探测保持可用状态",
  },
  中国: {
    region: "中国",
    code: "CN",
    lon: 116.4,
    lat: 39.9,
    zone: "apac",
    atlasId: ATLAS_COUNTRY_IDS.CN,
    policyHint: "中继接入入口 · 与 3x-ui 订阅规则及中继链协同分发",
  },
  美国: {
    region: "美国",
    code: "US",
    lon: -98.58,
    lat: 39.83,
    zone: "eu-us",
    atlasId: ATLAS_COUNTRY_IDS.US,
    policyHint: "北美主力节点池 · 支撑 AI 接口、云原生与多格式订阅导出",
  },
  英国: {
    region: "英国",
    code: "GB",
    lon: -1.4,
    lat: 52.4,
    zone: "eu-us",
    atlasId: ATLAS_COUNTRY_IDS.GB,
    policyHint: "西欧核心落点 · 自动兼容 Clash / Sing-Box / Surge 规则",
  },
  德国: {
    region: "德国",
    code: "DE",
    lon: 10.45,
    lat: 51.16,
    zone: "eu-us",
    atlasId: ATLAS_COUNTRY_IDS.DE,
    policyHint: "中欧骨干机房 · 并入统一节点池与实时健康度探测",
  },
  荷兰: {
    region: "荷兰",
    code: "NL",
    lon: 5.29,
    lat: 52.13,
    zone: "eu-us",
    atlasId: ATLAS_COUNTRY_IDS.NL,
    policyHint: "欧洲互联节点 · 适合欧美业务分流与负载均衡策略组",
  },
  法国: {
    region: "法国",
    code: "FR",
    lon: 2.21,
    lat: 46.23,
    zone: "eu-us",
    atlasId: ATLAS_COUNTRY_IDS.FR,
    policyHint: "西欧辅助落点 · 与主订阅输出池保持同频更新",
  },
  加拿大: {
    region: "加拿大",
    code: "CA",
    lon: -106.35,
    lat: 56.13,
    zone: "eu-us",
    atlasId: ATLAS_COUNTRY_IDS.CA,
    policyHint: "北美北部备份节点池 · 按地区自动聚合与健康筛选",
  },
  澳大利亚: {
    region: "澳大利亚",
    code: "AU",
    lon: 133.77,
    lat: -25.27,
    zone: "apac",
    atlasId: ATLAS_COUNTRY_IDS.AU,
    policyHint: "大洋洲节点落点 · 提供南半球区域访问路由选择",
  },
  印度: {
    region: "印度",
    code: "IN",
    lon: 78.96,
    lat: 20.59,
    zone: "apac",
    atlasId: ATLAS_COUNTRY_IDS.IN,
    policyHint: "南亚服务节点 · 自动纳入多客户端规则集与分流分组",
  },
  俄罗斯: {
    region: "俄罗斯",
    code: "RU",
    lon: 90.0,
    lat: 60.0,
    zone: "eu-us",
    atlasId: ATLAS_COUNTRY_IDS.RU,
    policyHint: "欧亚跨境节点 · 支持按地区筛选与健康探测剔除",
  },
  马来西亚: {
    region: "马来西亚",
    code: "MY",
    lon: 101.98,
    lat: 4.21,
    zone: "apac",
    atlasId: ATLAS_COUNTRY_IDS.MY,
    policyHint: "东南亚节点 · 与新加坡区域协同提供低抖动链路",
  },
  澳门: {
    region: "澳门",
    code: "MO",
    lon: 113.54,
    lat: 22.2,
    zone: "apac",
    atlasId: 0,
    policyHint: "粤港澳节点 · 区域策略组自动归类输出",
  },
  韩国首尔: {
    region: "韩国首尔",
    code: "KR",
    lon: 126.98,
    lat: 37.56,
    zone: "apac",
    atlasId: ATLAS_COUNTRY_IDS.KR,
    policyHint: "东北亚直连节点 · 自动接入地区策略组",
  },
  瑞士: {
    region: "瑞士",
    code: "CH",
    lon: 8.23,
    lat: 46.82,
    zone: "eu-us",
    atlasId: ATLAS_COUNTRY_IDS.CH,
    policyHint: "阿尔卑斯中立网络节点 · 低拥堵欧洲直连出口",
  },
  越南: {
    region: "越南",
    code: "VN",
    lon: 105.83,
    lat: 21.03,
    zone: "apac",
    atlasId: ATLAS_COUNTRY_IDS.VN,
    policyHint: "中南半岛互联节点 · 东南亚局部访问与多协议出口",
  },
  土耳其: {
    region: "土耳其",
    code: "TR",
    lon: 28.98,
    lat: 41.01,
    zone: "eu-us",
    atlasId: ATLAS_COUNTRY_IDS.TR,
    policyHint: "欧亚交界枢纽节点 · 支持区域流媒体与通用分流",
  },
  泰国: {
    region: "泰国",
    code: "TH",
    lon: 100.5,
    lat: 13.76,
    zone: "apac",
    atlasId: ATLAS_COUNTRY_IDS.TH,
    policyHint: "东南亚节点池 · 协同亚太策略组负载均衡",
  },
  印度尼西亚: {
    region: "印度尼西亚",
    code: "ID",
    lon: 106.85,
    lat: -6.21,
    zone: "apac",
    atlasId: ATLAS_COUNTRY_IDS.ID,
    policyHint: "海岛东南节点 · 纳入多协议统一规则输出",
  },
  菲律宾: {
    region: "菲律宾",
    code: "PH",
    lon: 120.98,
    lat: 14.6,
    zone: "apac",
    atlasId: ATLAS_COUNTRY_IDS.PH,
    policyHint: "东亚南向节点 · 自动纳管健康检测与剔除机制",
  },
  巴西: {
    region: "巴西",
    code: "BR",
    lon: -46.63,
    lat: -23.55,
    zone: "eu-us",
    atlasId: ATLAS_COUNTRY_IDS.BR,
    policyHint: "南美骨干节点 · 拓展美洲跨境策略覆盖范围",
  },
};

const FLAG_TO_REGION: Record<string, string> = {
  "🇺🇸": "美国",
  "🇯🇵": "日本",
  "🇭🇰": "香港",
  "🇹🇼": "台湾",
  "🇸🇬": "新加坡",
  "🇬🇧": "英国",
  "🇰🇷": "韩国",
  "🇦🇺": "澳大利亚",
  "🇨🇦": "加拿大",
  "🇩🇪": "德国",
  "🇮🇳": "印度",
  "🇳🇱": "荷兰",
  "🇨🇳": "中国",
  "🇨🇭": "瑞士",
  "🇻🇳": "越南",
  "🇫🇷": "法国",
  "🇷🇺": "俄罗斯",
  "🇹🇷": "土耳其",
  "🇲🇾": "马来西亚",
  "🇹🇭": "泰国",
  "🇮🇩": "印度尼西亚",
  "🇵🇭": "菲律宾",
  "🇧🇷": "巴西",
  "🇲🇴": "澳门",
};

export { matchRegionSearch } from "../../lib/regionSearch";

export function resolveClashGeo(region: string, flag?: string): ClashGeoMeta | null {
  const cleanRegion = (region || "").trim();
  if (cleanRegion && CLASH_REGION_GEO[cleanRegion]) {
    return CLASH_REGION_GEO[cleanRegion];
  }
  const cleanFlag = (flag || "").trim();
  if (cleanFlag && FLAG_TO_REGION[cleanFlag]) {
    const mappedName = FLAG_TO_REGION[cleanFlag];
    return CLASH_REGION_GEO[mappedName] ?? null;
  }
  return null;
}

export function partitionLandingRegions(
  regions: LandingRegionInput[],
  totalNodes: number
): PartitionedLandingRegions {
  const denom = totalNodes > 0 ? totalNodes : regions.reduce((sum, item) => sum + Math.max(0, item.count), 0);
  const mapped: MappedGlobeRegion[] = [];
  const unmapped: LandingRegionInput[] = [];
  let mappedNodeCount = 0;
  let unmappedNodeCount = 0;

  for (const item of regions) {
    const count = Math.max(0, Number(item.count) || 0);
    const meta = resolveClashGeo(item.region, item.flag);
    if (meta) {
      mappedNodeCount += count;
      mapped.push({
        region: item.region,
        count,
        flag: item.flag,
        sharePct: denom > 0 ? Math.min(100, Math.round((count / denom) * 1000) / 10) : 0,
        meta,
      });
    } else {
      unmappedNodeCount += count;
      unmapped.push({ region: item.region, count, flag: item.flag });
    }
  }

  return { mapped, unmapped, mappedNodeCount, unmappedNodeCount };
}

export function buildClashRoutingArcs(mapped: MappedGlobeRegion[]): ClashRoutingArc[] {
  if (mapped.length < 2) return [];
  const priority = ["香港", "新加坡", "中国", "日本", "美国"];
  let hub: MappedGlobeRegion | undefined;
  for (const name of priority) {
    hub = mapped.find((m) => m.region === name);
    if (hub) break;
  }
  if (!hub) hub = mapped[0];

  const targets = mapped
    .filter((m) => m.region !== hub!.region)
    .slice(0, 8);

  return targets.map((to, index) => ({
    id: `${hub!.region}->${to.region}`,
    from: hub!,
    to,
    phase: (index * 0.19) % 1,
  }));
}

export interface SphereCell {
  x: number;
  y: number;
  col: number;
  row: number;
  nx: number;
  ny: number;
  nz: number;
  shade: number;
}

export function createSphereCells(): SphereCell[] {
  const cells: SphereCell[] = [];
  for (let row = 0; row < GLOBE_GRID; row += 1) {
    for (let col = 0; col < GLOBE_GRID; col += 1) {
      const nx = (col + 0.5 - GLOBE_GRID / 2) / GLOBE_RADIUS;
      const ny = (GLOBE_GRID / 2 - row - 0.5) / GLOBE_RADIUS;
      const depth = 1 - nx * nx - ny * ny;
      if (depth <= 0) continue;
      const nz = Math.sqrt(depth);
      cells.push({
        x: col * GLOBE_PITCH,
        y: row * GLOBE_PITCH,
        col,
        row,
        nx,
        ny,
        nz,
        shade: 0.48 + 0.52 * nz,
      });
    }
  }
  return cells;
}

export interface ProjectedPoint {
  x: number;
  y: number;
  z: number;
  visible: boolean;
}

export function rotateVec3(
  vx: number,
  vy: number,
  vz: number,
  centerLon: number,
  centerLat: number
): ProjectedPoint {
  const dlon = RAD * centerLon;
  const sinL = Math.sin(dlon);
  const cosL = Math.cos(dlon);
  const sinP = Math.sin(centerLat * RAD);
  const cosP = Math.cos(centerLat * RAD);

  // Rotate world around Y axis by -centerLon so (lon = centerLon) faces +Z
  const rx = vx * cosL - vz * sinL;
  const ry0 = vy;
  const rz0 = vx * sinL + vz * cosL;

  // Rotate around X axis by centerLat
  const ry = ry0 * cosP - rz0 * sinP;
  const rz = ry0 * sinP + rz0 * cosP;

  return {
    x: (GLOBE_GRID / 2 + rx * GLOBE_RADIUS) * GLOBE_PITCH,
    y: (GLOBE_GRID / 2 - ry * GLOBE_RADIUS) * GLOBE_PITCH,
    z: rz,
    visible: rz > 0,
  };
}

export function latLonToVec3(lon: number, lat: number): [number, number, number] {
  const rLon = lon * RAD;
  const rLat = lat * RAD;
  const cosLat = Math.cos(rLat);
  return [cosLat * Math.sin(rLon), Math.sin(rLat), cosLat * Math.cos(rLon)];
}

export function projectLatLon(
  lon: number,
  lat: number,
  centerLon: number,
  centerLat: number
): ProjectedPoint {
  const [vx, vy, vz] = latLonToVec3(lon, lat);
  return rotateVec3(vx, vy, vz, centerLon, centerLat);
}

export function sampleGreatCircleArc(
  fromLon: number,
  fromLat: number,
  toLon: number,
  toLat: number,
  centerLon: number,
  centerLat: number,
  steps = 28,
  arcLift = 0.14
): ProjectedPoint[] {
  const [ax, ay, az] = latLonToVec3(fromLon, fromLat);
  const [bx, by, bz] = latLonToVec3(toLon, toLat);
  const dot = Math.max(-1, Math.min(1, ax * bx + ay * by + az * bz));
  const omega = Math.acos(dot);
  const sinOmega = Math.sin(omega);

  const pts: ProjectedPoint[] = [];
  for (let i = 0; i <= steps; i += 1) {
    const t = i / steps;
    let px: number;
    let py: number;
    let pz: number;
    if (sinOmega < 1e-4) {
      px = ax + (bx - ax) * t;
      py = ay + (by - ay) * t;
      pz = az + (bz - az) * t;
    } else {
      const k0 = Math.sin((1 - t) * omega) / sinOmega;
      const k1 = Math.sin(t * omega) / sinOmega;
      px = k0 * ax + k1 * bx;
      py = k0 * ay + k1 * by;
      pz = k0 * az + k1 * bz;
    }
    const norm = Math.hypot(px, py, pz) || 1;
    const lift = 1 + Math.sin(Math.PI * t) * arcLift;
    pts.push(
      rotateVec3(
        (px / norm) * lift,
        (py / norm) * lift,
        (pz / norm) * lift,
        centerLon,
        centerLat
      )
    );
  }
  return pts;
}

export function shortestAngleDelta(fromDeg: number, toDeg: number): number {
  let d = ((toDeg - fromDeg + 180) % 360 + 360) % 360 - 180;
  if (d < -180) d += 360;
  return d;
}

export function formatCoords(lon: number, lat: number): string {
  const ns = lat >= 0 ? "N" : "S";
  const ew = lon >= 0 ? "E" : "W";
  return `${Math.abs(lat).toFixed(1)}°${ns} · ${Math.abs(lon).toFixed(1)}°${ew}`;
}
