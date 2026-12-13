import React, { useMemo, useState } from "react";
import { AppShell } from "../layout/AppShell";
import { PageHeader } from "../components/awesome-ui/PageHeader";
import { AlertBanner } from "../components/awesome-ui/AlertBanner";
import { SegmentedControl, type SegmentOption } from "../components/awesome-ui/SegmentedControl";
import { SpotlightGlareCard } from "../components/awesome-ui/SpotlightGlareCard";
import { Tag } from "../components/awesome-ui/Tag";
import { CodeBlock } from "../components/awesome-ui/CodeBlock";
import { Stepper, type StepperStep } from "../components/awesome-ui/Stepper";
import McpConnectPanel, { type McpClientTab } from "../components/awesome-ui/McpConnectPanel";
import { Accordion, type AccordionItem } from "../components/awesome-ui/Accordion";
import { UiIcon } from "../components/awesome-ui/UiIcon";
import { fmtBytes, fmtTs } from "../lib/format";
import { copyText } from "../lib/clipboard";
import { useToast } from "../lib/toast";
import type { ClientApp, PageBootstrap } from "../types/bootstrap";

export interface ClientsPageProps {
  data: Extract<PageBootstrap, { page: "clients" }>;
}

const POST_INSTALL_STEPS: StepperStep[] = [
  {
    id: "install",
    label: "下载并安装客户端",
    description: "按当前系统选择推荐包",
  },
  {
    id: "import",
    label: "在用户中心一键导入",
    description: "点击导入或扫码添加订阅",
  },
  {
    id: "proxy",
    label: "开启系统代理",
    description: "启用连接并自动更新节点",
  },
];

const IMPORT_TABS: McpClientTab[] = [
  {
    id: "clash-verge",
    label: "Clash Verge Rev / FlClash",
    mark: "zap",
    steps: [
      "安装并打开 Clash Verge Rev（桌面端）或 FlClash（Android / 桌面端）。",
      "回到「用户中心」，点击对应客户端的「一键导入」按钮，或复制专属订阅链接粘贴到客户端「订阅 / 配置」页。",
      "等待配置拉取完成后，开启「系统代理」（桌面）或连接开关（移动端），即可自动同步节点与规则。",
    ],
    snippet: "clash://install-config?url=https://<domain>/sub/<token>?fmt=clash",
  },
  {
    id: "shadowrocket",
    label: "Shadowrocket (iOS)",
    mark: "globe",
    steps: [
      "使用非大陆区 Apple ID 在 App Store 安装 Shadowrocket 并打开一次完成初始化。",
      "回到「用户中心」，点击「Shadowrocket 一键导入」或使用相机/客户端扫描桌面端二维码。",
      "首次连接时允许系统添加 VPN 配置，建议在「订阅设置」中打开「打开时更新」。",
    ],
    snippet: "https://<domain>/sub/<token>?fmt=uri",
  },
  {
    id: "singbox",
    label: "Sing-Box / Surge / QX",
    mark: "terminal",
    steps: [
      "安装对应客户端后，在「用户中心」选择与客户端匹配的 ?fmt= 导出格式或直接点击一键导入。",
      "若客户端支持远程配置订阅，请将对应格式的订阅链接填入「远程配置 / Profile URL」并启用定时更新。",
      "如需在局域网或命令行验证配置，可在「技术文档」查看各 fmt 参数（clash / singbox / surge / qx / uri）说明。",
    ],
    snippet: [
      "# Sing-Box (1.12+ JSON)",
      "https://<domain>/sub/<token>?fmt=singbox",
      "",
      "# Surge 托管配置 / Quantumult X / 通用 URI",
      "https://<domain>/sub/<token>?fmt=surge",
      "https://<domain>/sub/<token>?fmt=qx",
      "https://<domain>/sub/<token>?fmt=uri",
    ].join("\n"),
  },
];

const ANDROID_GUIDE_ITEMS: AccordionItem[] = [
  {
    id: "arch",
    title: "1. 安装包架构如何选择（arm64-v8a / universal）",
    description: "主流现代 Android 手机请选择 arm64-v8a，体积更小",
    icon: "cpu",
    defaultOpen: true,
    content:
      "近 6 年主流 Android 手机与平板（骁龙 / 天玑 / 麒麟 64 位处理器）均优先下载 arm64-v8a 安装包；老旧 32 位设备或不确定处理器架构时，可下载 universal（通用版）APK。",
  },
  {
    id: "unknown-source",
    title: "2. 提示「禁止安装未知来源应用」",
    description: "浏览器首次安装 APK 需开启授权",
    icon: "shield",
    content:
      "系统弹出安全提示时点击「设置」→ 开启当前浏览器（或文件管理器）的「允许安装未知应用」权限后返回继续安装。国内定制系统如要求输入锁屏密码或关闭「纯净模式」，按提示短暂放行即可。",
  },
  {
    id: "vpn-permission",
    title: "3. 首次启动时的 VPN 连接授权弹窗",
    description: "系统级代理通道需要用户显式确认",
    icon: "lock",
    content:
      "首次点击连接按钮时，Android 会弹出「网络连接请求 / 创建 VPN 连接」，请点击「确定」或「允许」。若被系统拦截，请检查是否同时开启了其他 VPN 应用或系统省电拦截。",
  },
  {
    id: "battery",
    title: "4. 后台断流与电池优化白名单",
    description: "防止熄屏后系统强杀代理服务",
    icon: "zap",
    content:
      "建议在系统「应用管理 → 电池」中将客户端设为「无限制 / 允许后台高耗电」，并在最近任务界面下拉锁定客户端卡片，避免后台切换网络时断连。",
  },
  {
    id: "os-version",
    title: "5. 系统版本要求",
    description: "最低支持版本与兼容说明",
    icon: "smartphone",
    content:
      "FlClash、Clash Meta for Android 等现代内核客户端通常要求 Android 8.0（API 26）及以上系统；若旧设备无法安装，可尝试使用 v2rayNG。",
  },
];

const PostInstallGuide: React.FC = () => {
  const { pushToast } = useToast();

  const handleCopySnippet = async (client: McpClientTab) => {
    if (!client.snippet) return;
    const ok = await copyText(client.snippet);
    pushToast(ok ? `已复制 ${client.label} 示例内容` : "复制失败，请手动复制", ok ? "success" : "error");
  };

  return (
    <section className="space-y-5">
      <div className="rounded-2xl border border-[var(--line)] bg-[var(--surface)] mc-glass-card p-5 shadow-[var(--shadow)] sm:p-6">
        <div className="mb-4 flex flex-wrap items-center justify-between gap-2">
          <div>
            <h2 className="text-sm font-semibold text-[var(--ink)]">
              快速上手流程
            </h2>
            <p className="mt-0.5 text-xs text-[var(--ink-3)]">
              安装客户端后前往用户中心获取专属链接或扫码，即可完成配置同步。
            </p>
          </div>
          <Tag tone="amber" size="sm" label="3 步完成" icon="check-circle" />
        </div>
        <div className="overflow-x-auto pb-1">
          <Stepper
            steps={POST_INSTALL_STEPS}
            current={2}
            className="min-w-[460px]"
          />
        </div>
      </div>

      <McpConnectPanel
        title="安装后如何导入订阅"
        description="按客户端选择对应接入方式，所有协议参数均通过 ?fmt= 统一输出。"
        clients={IMPORT_TABS}
        onCopy={handleCopySnippet}
      />

      <AlertBanner
        tone="warning"
        title="iOS 下载提示：需使用非国区 Apple ID"
        description="Shadowrocket、Stash、Surge、Quantumult X 等工具未在中国大陆区 App Store 上架。请先在 App Store 切换至美区、港区或日区等非大陆区 Apple ID 后下载，安装完成后可切回原账号，不影响日常使用。"
      />

      <div className="space-y-2.5">
        <div className="flex items-center gap-2 text-sm font-semibold text-[var(--ink)]">
          <UiIcon name="smartphone" size={16} className="text-[var(--accent)]" />
          <h2>Android 安装指引</h2>
        </div>
        <Accordion items={ANDROID_GUIDE_ITEMS} />
      </div>
    </section>
  );
};

const AppDownloadCard: React.FC<{ app: ClientApp }> = ({ app }) => {
  const files = app.files ?? [];
  const checksumText = useMemo(() => {
    const lines = files
      .filter((f) => f.mirror?.sha256)
      .map((f) => `${f.mirror!.sha256}  ${f.mirror!.name}`);
    return lines.join("\n");
  }, [files]);

  const versionTag = app.store
    ? app.price || "App Store"
    : app.version
      ? app.published
        ? `${app.version} · ${app.published}`
        : app.version
      : undefined;

  return (
    <SpotlightGlareCard glareOpacity={0.18} className="!rounded-2xl">
      <div className="select-text flex h-full flex-col justify-between gap-4 p-5">
        <div className="space-y-3">
          {/* Header */}
          <div className="flex flex-wrap items-start justify-between gap-2">
            <div className="flex flex-wrap items-center gap-2">
              <h3 className="text-base font-semibold text-[var(--ink)]">
                {app.name}
              </h3>
              {app.recommended && (
                <Tag tone="emerald" size="sm" label="推荐" icon="star" />
              )}
            </div>
            {versionTag && (
              <Tag
                tone={app.store ? "amber" : "neutral"}
                size="sm"
                label={versionTag}
              />
            )}
          </div>

          <p className="text-xs leading-relaxed text-[var(--ink-2)]">
            {app.blurb}
          </p>

          <div className="flex flex-wrap items-center gap-1.5 text-[11px] text-[var(--ink-3)]">
            <span>支持格式：</span>
            <code className="font-mono-code rounded bg-[var(--paper)] px-1.5 py-0.5 text-[11px] text-[var(--ink)]">
              {app.fmt}
            </code>
          </div>

          {/* Store button or aligned download rows */}
          {app.store && app.url ? (
            <div className="pt-1">
              <a
                href={app.url}
                target="_blank"
                rel="noopener noreferrer"
                className="inline-flex items-center gap-1.5 rounded-xl bg-[var(--accent)] px-3.5 py-2 text-xs font-semibold text-[var(--accent-fg)] transition-colors hover:bg-[var(--accent-hover)] hover:no-underline"
              >
                <UiIcon name="external-link" size={13} />
                <span>前往 App Store{app.price ? ` (${app.price})` : ""}</span>
              </a>
            </div>
          ) : files.length > 0 ? (
            <ul className="divide-y divide-[var(--line)] overflow-hidden rounded-xl border border-[var(--line)] bg-[var(--paper)]">
              {files.map((file, idx) => {
                const mirror = file.mirror;
                return (
                  <li
                    key={`${file.label}-${idx}`}
                    className="flex flex-wrap items-center justify-between gap-2 px-3 py-2.5 text-xs"
                  >
                    <div className="min-w-0 flex-1">
                      <p className="truncate font-medium text-[var(--ink)]">
                        {file.label}
                      </p>
                      {mirror ? (
                        <p className="font-mono-code truncate text-[10.5px] text-[var(--ink-3)]">
                          {mirror.name}
                          {mirror.size > 0 ? ` · ${fmtBytes(mirror.size)}` : ""}
                        </p>
                      ) : null}
                    </div>
                    <div className="flex shrink-0 items-center gap-1.5">
                      {mirror ? (
                        <>
                          <a
                            href={mirror.url}
                            download
                            className="inline-flex items-center gap-1 rounded-lg bg-[var(--accent)] px-2.5 py-1 text-[11px] font-semibold text-[var(--accent-fg)] transition-colors hover:bg-[var(--accent-hover)] hover:no-underline"
                          >
                            <UiIcon name="download" size={12} />
                            <span>镜像下载</span>
                          </a>
                          {mirror.github_url && (
                            <a
                              href={mirror.github_url}
                              target="_blank"
                              rel="noopener noreferrer"
                              className="inline-flex items-center gap-1 rounded-lg border border-[var(--line)] bg-[var(--surface)] px-2.5 py-1 text-[11px] font-medium text-[var(--ink-2)] transition-colors hover:border-[var(--line-2)] hover:text-[var(--ink)] hover:no-underline"
                            >
                              <span>GitHub</span>
                              <UiIcon name="external-link" size={11} />
                            </a>
                          )}
                        </>
                      ) : app.releases_url ? (
                        <a
                          href={app.releases_url}
                          target="_blank"
                          rel="noopener noreferrer"
                          className="inline-flex items-center gap-1 rounded-lg border border-[var(--line)] bg-[var(--surface)] px-2.5 py-1 text-[11px] font-medium text-[var(--ink)] transition-colors hover:border-[var(--accent)] hover:no-underline"
                        >
                          <span>GitHub 发布页</span>
                          <UiIcon name="external-link" size={11} />
                        </a>
                      ) : null}
                    </div>
                  </li>
                );
              })}
            </ul>
          ) : (app.releases_url || app.url || app.repo_url) ? (
            <div className="pt-1">
              <a
                href={app.releases_url || app.url || app.repo_url}
                target="_blank"
                rel="noopener noreferrer"
                className="inline-flex items-center gap-1.5 rounded-xl border border-[var(--line)] bg-[var(--paper)] px-3.5 py-2 text-xs font-semibold text-[var(--ink)] transition-colors hover:border-[var(--accent)] hover:no-underline"
              >
                <UiIcon name="external-link" size={13} />
                <span>GitHub 发布页</span>
              </a>
            </div>
          ) : null}
        </div>

        {/* Collapsible SHA-256 + repo links */}
        {(checksumText || app.repo_url || app.releases_url) && (
          <div className="space-y-2 border-t border-[var(--line)] pt-3">
            {checksumText && (
              <details className="group">
                <summary className="flex cursor-pointer list-none items-center gap-1.5 text-[11px] font-medium text-[var(--ink-2)] hover:text-[var(--ink)]">
                  <UiIcon
                    name="chevron-right"
                    size={12}
                    className="transition-transform group-open:rotate-90"
                  />
                  <span>查看 SHA-256 校验值</span>
                </summary>
                <div className="mt-2">
                  <CodeBlock
                    language="text"
                    code={checksumText}
                    showCopy
                    className="!text-[11px]"
                  />
                </div>
              </details>
            )}

            {(app.repo_url || app.releases_url) && (
              <div className="flex flex-wrap items-center gap-3 text-[11px] text-[var(--ink-3)]">
                {app.repo_url && (
                  <a
                    href={app.repo_url}
                    target="_blank"
                    rel="noopener noreferrer"
                    className="inline-flex items-center gap-1 hover:text-[var(--ink)]"
                  >
                    <UiIcon name="git-branch" size={12} />
                    <span>项目仓库</span>
                  </a>
                )}
                {app.releases_url && (
                  <a
                    href={app.releases_url}
                    target="_blank"
                    rel="noopener noreferrer"
                    className="inline-flex items-center gap-1 hover:text-[var(--ink)]"
                  >
                    <UiIcon name="external-link" size={12} />
                    <span>全部历史版本</span>
                  </a>
                )}
              </div>
            )}
          </div>
        )}
      </div>
    </SpotlightGlareCard>
  );
};

export const ClientsPage: React.FC<ClientsPageProps> = ({ data }) => {
  const initialPlatform = useMemo(() => {
    if (data.device && data.platforms.some((p) => p.key === data.device)) {
      return data.device;
    }
    return "all";
  }, [data.device, data.platforms]);

  const [selectedPlatform, setSelectedPlatform] = useState<string>(initialPlatform);

  const hasManifestApps = Boolean(
    data.manifest?.apps && Object.keys(data.manifest.apps).length > 0
  );

  const segmentOptions = useMemo<SegmentOption[]>(() => {
    const totalApps = data.platforms.reduce((sum, p) => sum + p.apps.length, 0);
    return [
      { value: "all", label: "全部平台", badge: totalApps },
      ...data.platforms.map((p) => ({
        value: p.key,
        label: p.label,
        badge: p.apps.length,
      })),
    ];
  }, [data.platforms]);

  const visiblePlatforms = useMemo(() => {
    if (selectedPlatform === "all") return data.platforms;
    return data.platforms.filter((p) => p.key === selectedPlatform);
  }, [data.platforms, selectedPlatform]);

  return (
    <AppShell role={data.role} active="clients" logoutCsrf={data.logoutCsrf}>
      <div className="space-y-6">
        <PageHeader
          title="客户端下载"
          description="按平台挑一个客户端安装，再到用户中心「一键导入」订阅。桌面端推荐 Clash Verge Rev，Android 推荐 FlClash，iOS 推荐 Shadowrocket。"
          actions={[
            { label: "去用户中心导入", variant: "primary", icon: "arrow-right" },
          ]}
          onAction={() => window.location.assign("/dashboard")}
        />

        {hasManifestApps ? (
          <AlertBanner
            tone="success"
            title="站内安装包镜像已就绪"
            description={
              data.manifest.generated
                ? `最近同步时间：${fmtTs(data.manifest.generated)}，所有本地镜像包均附带 SHA-256 校验值与 GitHub 原链备份。`
                : "已启用本地镜像加速下载，所有镜像包均附带 SHA-256 校验值。"
            }
          />
        ) : data.mirrorEnabled ? (
          <AlertBanner
            tone="warning"
            title="镜像包同步中或暂不可用"
            description="当前本地镜像列表为空，以下将直接提供 GitHub Releases 官方下载链接，稍后刷新可重新获取加速镜像。"
          />
        ) : null}

        {/* Platform Filter */}
        <div className="overflow-x-auto pb-1">
          <SegmentedControl
            options={segmentOptions}
            value={selectedPlatform}
            onChange={(val) => setSelectedPlatform(val)}
            ariaLabel="按操作系统筛选客户端"
            className="min-w-max"
          />
        </div>

        {/* Platform Sections */}
        <div className="space-y-8">
          {visiblePlatforms.map((platform) => (
            <section
              key={platform.key}
              id={`p-${platform.key}`}
              className="scroll-mt-20 space-y-3"
            >
              <div className="flex flex-wrap items-center gap-2">
                <h2 className="text-base font-semibold text-[var(--ink)]">
                  {platform.label}
                </h2>
                <Tag
                  tone="neutral"
                  size="sm"
                  label={`${platform.apps.length} 款`}
                />
                {data.device === platform.key && (
                  <Tag tone="amber" size="sm" label="已按你的设备置顶" icon="star" />
                )}
              </div>

              <div className="grid grid-cols-1 gap-4 md:grid-cols-2">
                {platform.apps.map((app) => (
                  <AppDownloadCard
                    key={app.id || `${platform.key}-${app.name}`}
                    app={app}
                  />
                ))}
              </div>
            </section>
          ))}
        </div>

        {/* Post-install stepper, McpConnectPanel, iOS note & Android accordion */}
        <PostInstallGuide />
      </div>
    </AppShell>
  );
};

export default ClientsPage;
