"""Public & reference SSR pages: login, landing, clients, docs."""

from __future__ import annotations

from typing import Any, Dict, List, Optional, Sequence, Tuple

import clients
from ui.shell import VISIBLE_BRAND, _shell

_CLIENTS = ('Clash / Mihomo', 'Sing-Box', 'Shadowrocket', 'Stash', 'Surge', 'Quantumult X')

_DOC_SECTIONS: Sequence[Tuple[str, str, Sequence[Tuple[str, str]]]] = (
    ('formats', '订阅端点与格式', (
        ('GET /sub/<token>', 'Clash / Mihomo YAML（默认）。full 模式无剔除时为网关客户端导出的字节级镜像，whitelist 或中继模式按策略裁剪。'),
        ('GET /sub/<token>?fmt=singbox', 'Sing-Box JSON（1.12+ 新版 schema：策略组、中继链 detour、规则集全量转换；vless/vmess/trojan/ss/anytls/tuic/hysteria2/http/socks5，mieru 无对应自动省略）。'),
        ('GET /sub/<token>?fmt=surge', 'Surge CONF（托管配置，策略组/中继 underlying-proxy/规则全量转换；ss/vmess/trojan/http/socks5/tuic/hysteria2，vless/anytls/mieru 无 Surge 对应自动省略）。'),
        ('GET /sub/<token>?fmt=qx', 'Quantumult X（server_local + 策略组 + filter_local 规则；ss/vmess/trojan/http/socks5，中继链与 reality 节点省略）。'),
        ('GET /sub/<token>?fmt=uri', 'URI 列表（v2rayN 风格 base64，vless/vmess/trojan/ss/hysteria2/tuic/anytls）。'),
    )),
    ('auth', '导出认证模型', (
        ('下载 /sub/download', '登录会话直接导出 yml/JSON，不需要订阅链接，文件名带用户名。'),
        ('签名导出 /sub/export?u&e&k&s', '用于兼容旧版令牌或按需签名导出——使用 HMAC(secret.key, export:uid:exp:token_id) 签名链接（自生成起 30 天有效）；重置订阅链接换 token_id 即全废，深链泄露可即时吊销。'),
        ('token /sub/<token>', '长期订阅凭据：支持在用户中心随时查看、复制与扫码导入（旧版随机令牌仅展示一次），重置即失效。'),
    )),
    ('align', '对齐机制（与 3x-ui）', (
        ('字节镜像', 'full 模式 /sub 输出 = gateway 客户端导出逐字节复制（mixed-port/tun/dns 与站长自用一致）；仅在节点池有死亡节点时去掉这些节点及其策略组成员。'),
        ('10 分钟对齐拉取', 'cron 触发 gateway /sub/clash 重生成（指纹不变秒回），面板改节点/规则后 ≤10 分钟自动传导。'),
        ('边界', 'rules-reconciler 的 user-rules 只进网关运行时，不进客户端导出（站长自用设备同样如此）。'),
    )),
    ('status', '节点状态数据', (
        ('/nodes/api', '站点自维护节点池（可用/存疑/死亡/未纳管），经网关 controller 逐节点真实链路探测；死亡节点自动移出订阅。只含名称/协议/延迟/状态，永不含 server 地址与凭据。'),
        ('节点池状态机', '可用 10 分钟/次，连续 3 次失败→存疑；存疑 30 分钟/次，连续 2 次成功→可用，连续 10 次失败→死亡；死亡每天复测，成功→存疑。失败需两次尝试确认，网关侧故障触发熔断不计数；剔除后少于 25% 时不剔除。'),
        ('对齐徽章', '与 3x-ui 对齐状态 = 本站输出 sha256 与 gateway mango-clash.meta.json 比对。'),
    )),
    ('clients', '客户端下载镜像', (
        ('GET /clients', '登录后可见（未登录 303 到 /login，侧栏与首页对匿名访客不出现入口）：按平台列出推荐客户端（Clash Verge Rev / FlClash / Clash Meta for Android / sing-box / v2rayN / v2rayNG）与 iOS App Store 客户端，每个安装包给出本站镜像与 GitHub 官方下载两个入口。'),
        ('镜像同步', 'scripts/client-mirror.py 在下载站侧每 6 小时读取各项目 GitHub latest release，按目录逐字节镜像到版本化路径（新版本 = 新路径，CDN 无需清缓存），校验大小与 GitHub sha256 digest 后原子落盘，每个应用保留最近 2 个版本。'),
        ('manifest.json', '镜像清单（版本/文件/大小/sha256/镜像与 GitHub 链接），本站每 10 分钟拉取并持久化；镜像链接必须位于清单目录下、GitHub 链接必须属于对应仓库，否则丢弃。清单缺失时页面自动回落到 GitHub 发布页。'),
    )),
    ('ops', '运维端点', (
        ('GET /health', '存活/节点数/scope/对齐状态（无鉴权，无敏感信息）。'),
        ('state_backup.py pack', '全状态 tar 包（排除 backups/logs），供容器回收前离线拷贝。'),
        ('bootstrap.sh', '容器重建后一键恢复运行时（目录/权限/supervisor/cron）。'),
    )),
)

_API_SPECS: List[Dict[str, Any]] = [
    {
        'id': 'clash',
        'title': 'Clash / Mihomo YAML',
        'method': 'GET',
        'endpoint': '/sub/<token>',
        'paramsTitle': '查询参数',
        'params': [
            {'name': 'fmt', 'type': 'string', 'meta': 'default: clash', 'required': False,
             'description': '目标格式（留空或 clash 返回 Mihomo YAML 配置）。'},
        ],
        'responsesTitle': '响应说明',
        'responses': [
            {'status': '200', 'tone': 'success', 'label': '返回 Mihomo YAML 配置',
             'schema': 'text/yaml; charset=utf-8',
             'body': 'mixed-port: 7890\nmode: rule\nproxies:\n  - name: "节点示例"\n    type: vless'},
            {'status': '401', 'tone': 'error', 'label': '令牌无效、已到期、停用或流量超限',
             'schema': 'application/json',
             'body': '{"error":"unauthorized"}'},
        ],
        'languages': [
            {'id': 'cli', 'label': 'curl',
             'sample': 'curl -fsSLI "https://<domain>/sub/<token>"'},
        ],
        'responseTitle': 'YAML 响应片段',
    },
    {
        'id': 'singbox',
        'title': 'Sing-Box JSON (1.12+)',
        'method': 'GET',
        'endpoint': '/sub/<token>?fmt=singbox',
        'paramsTitle': '查询参数',
        'params': [
            {'name': 'fmt', 'type': 'string', 'meta': 'enum: singbox', 'required': True,
             'description': '指定为 singbox 输出 1.12+ 新版 JSON schema。'},
        ],
        'responsesTitle': '响应说明',
        'responses': [
            {'status': '200', 'tone': 'success', 'label': '返回 Sing-Box JSON 配置',
             'schema': 'application/json; charset=utf-8',
             'body': '{\n  "outbounds": [\n    { "type": "selector", "tag": "🚀 节点选择" }\n  ],\n  "route": { "auto_detect_interface": true }\n}'},
            {'status': '401', 'tone': 'error', 'label': '令牌无效或服务受限',
             'schema': 'application/json',
             'body': '{"error":"unauthorized"}'},
        ],
        'languages': [
            {'id': 'cli', 'label': 'curl',
             'sample': 'curl -fsSL "https://<domain>/sub/<token>?fmt=singbox" | jq \'.outbounds | length\''},
        ],
        'responseTitle': 'JSON 响应片段',
    },
    {
        'id': 'surge',
        'title': 'Surge CONF',
        'method': 'GET',
        'endpoint': '/sub/<token>?fmt=surge',
        'paramsTitle': '查询参数',
        'params': [
            {'name': 'fmt', 'type': 'string', 'meta': 'enum: surge', 'required': True,
             'description': '指定为 surge 输出托管配置（含策略组、underlying-proxy 中继与规则）。'},
        ],
        'responsesTitle': '响应说明',
        'responses': [
            {'status': '200', 'tone': 'success', 'label': '返回 Surge 托管配置文件',
             'schema': 'text/plain; charset=utf-8',
             'body': '[General]\nloglevel = notify\n\n[Proxy]\n节点示例 = trojan, ...'},
            {'status': '401', 'tone': 'error', 'label': '令牌无效或服务受限',
             'schema': 'application/json',
             'body': '{"error":"unauthorized"}'},
        ],
        'languages': [
            {'id': 'cli', 'label': 'curl',
             'sample': 'curl -fsSL "https://<domain>/sub/<token>?fmt=surge"'},
        ],
        'responseTitle': 'CONF 响应片段',
    },
    {
        'id': 'qx',
        'title': 'Quantumult X',
        'method': 'GET',
        'endpoint': '/sub/<token>?fmt=qx',
        'paramsTitle': '查询参数',
        'params': [
            {'name': 'fmt', 'type': 'string', 'meta': 'enum: qx', 'required': True,
             'description': '指定为 qx 输出 server_local、策略组与 filter_local 规则。'},
        ],
        'responsesTitle': '响应说明',
        'responses': [
            {'status': '200', 'tone': 'success', 'label': '返回 Quantumult X 配置',
             'schema': 'text/plain; charset=utf-8',
             'body': '[server_local]\nshadowsocks=...\n\n[policy]\nstatic=Proxy, ...'},
            {'status': '401', 'tone': 'error', 'label': '令牌无效或服务受限',
             'schema': 'application/json',
             'body': '{"error":"unauthorized"}'},
        ],
        'languages': [
            {'id': 'cli', 'label': 'curl',
             'sample': 'curl -fsSL "https://<domain>/sub/<token>?fmt=qx"'},
        ],
        'responseTitle': 'QX 响应片段',
    },
    {
        'id': 'uri',
        'title': 'URI 列表 (Base64)',
        'method': 'GET',
        'endpoint': '/sub/<token>?fmt=uri',
        'paramsTitle': '查询参数',
        'params': [
            {'name': 'fmt', 'type': 'string', 'meta': 'enum: uri', 'required': True,
             'description': '指定为 uri 输出 v2rayN / v2rayNG 兼容 Base64 URI 列表。'},
        ],
        'responsesTitle': '响应说明',
        'responses': [
            {'status': '200', 'tone': 'success', 'label': '返回 Base64 编码节点 URI 列表',
             'schema': 'text/plain; charset=utf-8',
             'body': 'vless://...\ntrojan://...\nhysteria2://...'},
            {'status': '401', 'tone': 'error', 'label': '令牌无效或服务受限',
             'schema': 'application/json',
             'body': '{"error":"unauthorized"}'},
        ],
        'languages': [
            {'id': 'cli', 'label': 'curl',
             'sample': 'curl -fsSL "https://<domain>/sub/<token>?fmt=uri" | base64 -d'},
        ],
        'responseTitle': '解码后 URI 示例',
    },
]


def login_page(csrf: str, error: str = '', username: str = '') -> str:
    payload = {
        'page': 'login',
        'csrf': str(csrf or ''),
        'error': str(error or ''),
        'username': str(username or ''),
        'brandName': VISIBLE_BRAND,
    }
    return _shell(f'{VISIBLE_BRAND} · 登录', payload)


def landing_page(node_count: int, regions: List[Dict[str, Any]],
                 role: str = 'anon', logout_csrf: str = '',
                 pool_showcase: Optional[Dict[str, Any]] = None) -> str:
    """Public landing: emit sanitized bootstrap payload only (no /clients or internal strings)."""
    norm_role = role if role in ('user', 'admin') else 'anon'
    safe_regions: List[Dict[str, Any]] = []
    for r in regions or ():
        entry: Dict[str, Any] = {
            'region': str(r.get('region') or ''),
            'count': int(r.get('count') or 0),
        }
        if r.get('flag'):
            entry['flag'] = str(r['flag'])
        safe_regions.append(entry)
    payload = {
        'page': 'landing',
        'role': norm_role,
        'logoutCsrf': str(logout_csrf or '') if norm_role in ('user', 'admin') else '',
        'nodeCount': int(node_count or 0),
        'regions': safe_regions,
        'clients': list(_CLIENTS),
        'formatCount': 5,
        'poolShowcase': pool_showcase,
    }
    return _shell(f'{VISIBLE_BRAND} · 受邀订阅', payload)


def clients_page(manifest: Dict[str, Any], *, mirror_enabled: bool = False,
                 role: str = 'user', logout_csrf: str = '', device: str = '') -> str:
    """Members-only client download page."""
    view = clients.platform_view(manifest)
    if device and any(p['key'] == device for p in view):
        view.sort(key=lambda p: p['key'] != device)
    norm_role = role if role in ('user', 'admin') else 'user'
    manifest_payload = {
        'generated': float((manifest or {}).get('generated') or 0),
        'apps': (manifest or {}).get('apps') or {},
    }
    payload = {
        'page': 'clients',
        'role': norm_role,
        'logoutCsrf': str(logout_csrf or ''),
        'manifest': manifest_payload,
        'platforms': view,
        'mirrorEnabled': bool(mirror_enabled),
        'device': str(device or ''),
    }
    return _shell(f'{VISIBLE_BRAND} · 客户端下载', payload)


def docs_page(role: str = 'user', logout_csrf: str = '') -> str:
    norm_role = role if role in ('user', 'admin') else 'user'
    sections = [
        {
            'key': key,
            'title': title,
            'items': [{'endpoint': ep, 'description': desc} for ep, desc in items],
        }
        for key, title, items in _DOC_SECTIONS
    ]
    payload = {
        'page': 'docs',
        'role': norm_role,
        'logoutCsrf': str(logout_csrf or ''),
        'sections': sections,
        'apiSpecs': _API_SPECS,
    }
    return _shell(f'{VISIBLE_BRAND} · 技术文档', payload)
