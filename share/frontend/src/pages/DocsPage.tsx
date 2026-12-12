import React, { useMemo, useState } from "react";
import { AppShell } from "../layout/AppShell";
import { PageHeader } from "../components/awesome-ui/PageHeader";
import DocsPageLayout, {
  type DocsBlock,
  type DocsTocItem,
} from "../components/awesome-ui/DocsPageLayout";
import { SegmentedControl, type SegmentOption } from "../components/awesome-ui/SegmentedControl";
import { CodeBlock } from "../components/awesome-ui/CodeBlock";
import { Tag } from "../components/awesome-ui/Tag";
import ApiReferenceViewer, { type ApiParam } from "../components/awesome-ui/ApiReferenceViewer";
import { UiIcon, type UiIconName } from "../components/awesome-ui/UiIcon";
import { copyText } from "../lib/clipboard";
import { useToast } from "../lib/toast";
import type { PageBootstrap } from "../types/bootstrap";

export interface DocsPageProps {
  data: Extract<PageBootstrap, { page: "docs" }>;
}

const SECTION_ICONS: Record<string, UiIconName> = {
  formats: "layers",
  sub: "layers",
  auth: "key",
  align: "refresh",
  status: "activity",
  clients: "smartphone",
  ops: "terminal",
};

const SUBSCRIPTION_CLI_SNIPPET = `# 测试 Clash / Mihomo 订阅输出（查看响应头 Subscription-Userinfo 与节点数）
curl -fsSLI "https://<domain>/sub/<token>?fmt=clash"

# 获取 Sing-Box JSON 配置并校验出站数量
curl -fsSL "https://<domain>/sub/<token>?fmt=singbox" | jq '.outbounds | length'

# 获取 Surge / Quantumult X 托管配置
curl -fsSL "https://<domain>/sub/<token>?fmt=surge"
curl -fsSL "https://<domain>/sub/<token>?fmt=qx"

# 获取通用 Base64 URI 列表并解码预览
curl -fsSL "https://<domain>/sub/<token>?fmt=uri" | base64 -d`;

function scrollToSection(id: string) {
  const el = document.getElementById(id);
  el?.scrollIntoView({ behavior: "smooth" });
}

const DocsContent: React.FC<DocsPageProps> = ({ data }) => {
  const { pushToast } = useToast();
  const [activeAnchor, setActiveAnchor] = useState<string>("doc-overview");
  const [selectedSpecId, setSelectedSpecId] = useState<string>(
    data.apiSpecs[0]?.id ?? ""
  );

  const specOptions = useMemo<SegmentOption[]>(
    () =>
      data.apiSpecs.map((spec) => ({
        value: spec.id,
        label: spec.title || spec.id,
      })),
    [data.apiSpecs]
  );

  const activeSpec = useMemo(
    () =>
      data.apiSpecs.find((s) => s.id === selectedSpecId) ?? data.apiSpecs[0],
    [data.apiSpecs, selectedSpecId]
  );

  const tocItems = useMemo<DocsTocItem[]>(
    () => [
      { id: "doc-overview", label: "架构与接入概览" },
      ...data.sections.map((sec) => ({
        id: `doc-${sec.key}`,
        label: sec.title,
      })),
      ...(data.apiSpecs.length > 0
        ? [{ id: "api-reference", label: "订阅接口参考 (/sub)" }]
        : []),
      { id: "doc-snippets", label: "命令行验证示例" },
    ],
    [data.sections, data.apiSpecs.length]
  );

  const docsBlocks = useMemo<DocsBlock[]>(() => {
    const cards = data.sections.slice(0, 4).map((sec) => ({
      title: sec.title,
      description: sec.items[0]?.description || `${sec.items.length} 条端点与规范说明`,
      icon: SECTION_ICONS[sec.key] ?? "file-text",
      href: `#doc-${sec.key}`,
    }));

    const blocks: DocsBlock[] = [
      {
        type: "callout",
        tone: "info",
        title: "受邀制私有订阅架构",
        text: "所有订阅输出均与 3x-ui 面板逐字节对齐，并自动附带 Subscription-Userinfo 响应头以向客户端同步已用流量、总配额与到期时间。",
      },
      {
        type: "heading",
        text: "架构与接入概览",
        anchor: "doc-overview",
      },
      {
        type: "paragraph",
        text: "受邀用户通过专属令牌（/sub/<token>）配合 ?fmt= 参数按客户端类型导出 Clash / Mihomo、Sing-Box、Surge、Quantumult X 与通用 Base64 URI 五种格式。当订阅令牌需要轮换时，在用户中心重新生成即可立即吊销旧链接。",
      },
    ];

    if (cards.length > 0) {
      blocks.push({ type: "cards", cards });
    }

    return blocks;
  }, [data.sections]);

  const pageMarkdown = useMemo(() => {
    const lines: string[] = [
      "# 接入规范与参考文档",
      "",
      "订阅格式说明、令牌鉴权规则、3x-ui 逐字节对齐机制与多客户端适配接口。",
      "",
    ];
    for (const sec of data.sections) {
      lines.push(`## ${sec.title} (${sec.key})`);
      for (const item of sec.items) {
        lines.push(`- \`${item.endpoint}\`: ${item.description}`);
      }
      lines.push("");
    }
    if (data.apiSpecs.length > 0) {
      lines.push("## 订阅接口参考 (/sub/<token>)");
      for (const spec of data.apiSpecs) {
        lines.push(`- **${spec.title}**: \`${spec.method} ${spec.endpoint}\``);
      }
      lines.push("");
    }
    lines.push("## 命令行验证示例", "```bash", SUBSCRIPTION_CLI_SNIPPET, "```");
    return lines.join("\n");
  }, [data.sections, data.apiSpecs]);

  const handleCopyPage = async () => {
    const ok = await copyText(pageMarkdown);
    pushToast(
      ok ? "已复制文档 Markdown 摘要" : "复制失败，请手动复制",
      ok ? "success" : "error"
    );
  };

  const handleParamClick = async (param: ApiParam) => {
    const ok = await copyText(param.name);
    if (ok) {
      pushToast(`已复制参数名 ${param.name}`, "info");
    }
  };

  return (
    <div className="space-y-8">
      <PageHeader
        title="技术文档"
        description="订阅格式说明（?fmt=clash / singbox / surge / qx / uri）、令牌鉴权规则、3x-ui 逐字节对齐机制与多客户端适配接口。"
        actions={[
          { label: "返回我的面板", variant: "secondary", icon: "arrow-left" },
        ]}
        onAction={() => window.location.assign("/dashboard")}
      />

      {/* Quick navigation rail for mobile / screen readers */}
      <nav
        aria-label="文档目录"
        className="flex flex-wrap items-center gap-1.5 rounded-2xl border border-[var(--line)] bg-[var(--surface)] mc-glass p-3 shadow-xs lg:hidden"
      >
        {tocItems.map((item) => {
          const isActive = activeAnchor === item.id;
          return (
            <a
              key={item.id}
              href={`#${item.id}`}
              onClick={() => setActiveAnchor(item.id)}
              className={`rounded-lg px-2.5 py-1 text-xs font-medium transition-colors hover:no-underline ${
                isActive
                  ? "bg-[var(--accent-wash)] font-semibold text-[var(--accent-ink)]"
                  : "text-[var(--ink-2)] hover:bg-[var(--surface-2)] hover:text-[var(--ink)]"
              }`}
            >
              {item.label}
            </a>
          );
        })}
      </nav>

      {/* Editorial Prose + Endpoint Explorer + ApiReferenceViewer inside DocsPageLayout so sticky TOC spans the entire page */}
      <DocsPageLayout
        hideLeftNav={true}
        title="接入规范与参考文档"
        copyLabel="复制本页"
        blocks={docsBlocks}
        toc={tocItems}
        activeTocId={activeAnchor}
        onTocClick={(item) => {
          setActiveAnchor(item.id);
          scrollToSection(item.id);
        }}
        onCopyPage={handleCopyPage}
      >
        <div className="select-text space-y-6">
          {data.sections.map((sec) => (
            <section
              key={sec.key}
              id={`doc-${sec.key}`}
              className="scroll-mt-20 rounded-2xl border border-[var(--line)] bg-[var(--surface)] mc-glass-card p-5 shadow-[var(--shadow)] sm:p-6"
            >
              <div className="flex items-center justify-between gap-2 border-b border-[var(--line)] pb-3">
                <h2 className="flex items-center gap-2 text-base font-semibold text-[var(--ink)]">
                  <UiIcon
                    name={SECTION_ICONS[sec.key] ?? "file-text"}
                    size={16}
                    className="text-[var(--accent)]"
                  />
                  <span>{sec.title}</span>
                </h2>
                <Tag tone="neutral" size="sm" label={sec.key} />
              </div>

              <div className="mt-4 divide-y divide-[var(--line)]">
                {sec.items.map((item, idx) => (
                  <div
                    key={`${sec.key}-${idx}`}
                    className="endpoint space-y-1.5 py-3.5 first:pt-0 last:pb-0"
                  >
                    <div>
                      <code className="font-mono-code inline-block max-w-full break-all rounded-md border border-[var(--line)] bg-[var(--paper)] px-2.5 py-0.5 text-xs font-semibold text-[var(--accent-ink)]">
                        {item.endpoint}
                      </code>
                    </div>
                    <p className="text-xs leading-relaxed text-[var(--ink-2)]">
                      {item.description}
                    </p>
                  </div>
                ))}
              </div>
            </section>
          ))}

          {/* Interactive ApiReferenceViewer for /sub/<token> ?fmt= formats */}
          {activeSpec && (
            <section
              id="api-reference"
              className="scroll-mt-20 space-y-4 rounded-2xl border border-[var(--line)] bg-[var(--surface)] mc-glass-card p-5 shadow-[var(--shadow)] sm:p-6"
            >
              <div className="flex flex-wrap items-center justify-between gap-3">
                <div>
                  <h2 className="flex items-center gap-2 text-base font-semibold text-[var(--ink)]">
                    <UiIcon
                      name="code"
                      size={16}
                      className="text-[var(--accent)]"
                    />
                    <span>订阅接口参考（/sub/&lt;token&gt;）</span>
                  </h2>
                  <p className="mt-0.5 text-xs text-[var(--ink-3)]">
                    通过 ?fmt= 切换目标客户端格式，查看请求参数、响应头与配置输出样例。
                  </p>
                </div>
                <Tag tone="amber" size="sm" label={`${data.apiSpecs.length} 种格式`} />
              </div>

              {specOptions.length > 1 && (
                <div className="overflow-x-auto pb-1">
                  <SegmentedControl
                    options={specOptions}
                    value={activeSpec.id}
                    onChange={(val) => setSelectedSpecId(val)}
                    size="sm"
                    ariaLabel="选择订阅格式接口规范"
                    className="min-w-max"
                  />
                </div>
              )}

              <ApiReferenceViewer
                key={activeSpec.id}
                title={activeSpec.title}
                method={activeSpec.method}
                endpoint={activeSpec.endpoint}
                paramsTitle={activeSpec.paramsTitle || "查询参数"}
                params={activeSpec.params}
                responsesTitle={activeSpec.responsesTitle || "响应示例"}
                responses={activeSpec.responses}
                languages={activeSpec.languages}
                activeLanguageId={activeSpec.languages?.[0]?.id || "cli"}
                responseTitle={activeSpec.responseTitle}
                onParamClick={handleParamClick}
              />
            </section>
          )}

          {/* Quick CLI CodeBlock snippets */}
          <section
            id="doc-snippets"
            className="scroll-mt-20 space-y-3 rounded-2xl border border-[var(--line)] bg-[var(--surface)] mc-glass-card p-5 shadow-[var(--shadow)] sm:p-6"
          >
            <div className="flex items-center gap-2">
              <UiIcon
                name="terminal"
                size={16}
                className="text-[var(--accent)]"
              />
              <h2 className="text-base font-semibold text-[var(--ink)]">
                命令行调试与格式验证
              </h2>
            </div>
            <p className="text-xs text-[var(--ink-2)]">
              使用 curl 核验订阅响应头（如{" "}
              <code className="font-mono-code rounded bg-[var(--paper)] px-1.5 py-0.5 text-[11px]">
                Subscription-Userinfo
              </code>
              ）与{" "}
              <code className="font-mono-code rounded bg-[var(--paper)] px-1.5 py-0.5 text-[11px]">
                ?fmt=
              </code>{" "}
              各格式输出内容：
            </p>
            <CodeBlock
              filename="verify-subscription.sh"
              language="bash"
              code={SUBSCRIPTION_CLI_SNIPPET}
              showCopy
            />
          </section>
        </div>
      </DocsPageLayout>
    </div>
  );
};

export const DocsPage: React.FC<DocsPageProps> = ({ data }) => (
  <AppShell role={data.role} active="docs" logoutCsrf={data.logoutCsrf}>
    <DocsContent data={data} />
  </AppShell>
);

export default DocsPage;
