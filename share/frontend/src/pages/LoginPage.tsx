import React from "react";
import AuthSplitPanel from "../components/awesome-ui/AuthSplitPanel";
import { SiteAmbientBackdrop } from "../components/SiteAmbientBackdrop";
import { AlertBanner } from "../components/awesome-ui/AlertBanner";
import { FormField } from "../components/awesome-ui/FormField";
import { UiIcon } from "../components/awesome-ui/UiIcon";
import type { PageBootstrap } from "../types/bootstrap";

export interface LoginPageProps {
  data: Extract<PageBootstrap, { page: "login" }>;
}

export const LoginPage: React.FC<LoginPageProps> = ({ data }) => {
  const brandTitle = data.brandName || "mango-connect";
  const [submitting, setSubmitting] = React.useState(false);

  return (
    <div className="relative flex min-h-dvh items-center justify-center bg-transparent px-4 py-6 text-[var(--ink)] sm:p-6">
      <SiteAmbientBackdrop variant="hero" />

      <div className="relative z-10 w-full max-w-4xl overflow-hidden rounded-2xl border border-[var(--line-2)] bg-transparent shadow-[var(--shadow-lift)]">
        <AuthSplitPanel
          mediaSide="left"
          mediaBackground="glass"
          mediaTitle={brandTitle}
          mediaSubtitle="受邀制私有节点订阅 · 3x-ui 逐字节对齐 · 多格式客户端导出"
          className="!min-h-[calc(100dvh-10rem)] md:!min-h-[540px]"
        >
          <div className="space-y-5 sm:space-y-6">
            {/* Compact atmospheric banner on mobile viewports where split media panel collapses */}
            <div className="relative overflow-hidden rounded-xl border border-[var(--line-2)] bg-[var(--surface)]/65 mc-glass px-4 py-3 text-[var(--ink)] md:hidden">
              <div
                aria-hidden="true"
                className="pointer-events-none absolute inset-0 bg-gradient-to-r from-amber-500/15 via-transparent to-orange-500/10"
              />
              <div className="relative flex items-center justify-between gap-3">
                <div className="flex items-center gap-2.5">
                  <img
                    src="/brand/mango-connect-mark.png"
                    alt=""
                    width={28}
                    height={28}
                    decoding="async"
                    className="h-7 w-7 shrink-0 object-contain"
                  />
                  <div>
                    <p className="font-serif-display text-sm font-semibold tracking-tight text-[var(--ink)]">
                      {brandTitle}
                    </p>
                    <p className="text-[11px] text-[var(--accent-ink)]">
                      受邀访问 · 私有节点分发控制台
                    </p>
                  </div>
                </div>
                <UiIcon name="sparkles" size={14} className="shrink-0 text-amber-600 dark:text-amber-400" />
              </div>
            </div>

            <div className="space-y-2">
              <div className="hidden items-center gap-3 md:flex">
                <img
                  src="/brand/mango-connect-mark.png"
                  alt=""
                  width={36}
                  height={36}
                  decoding="async"
                  className="h-9 w-9 shrink-0 object-contain"
                />
                <span className="text-xs font-semibold uppercase tracking-wider text-[var(--ink-3)]">
                  {brandTitle}
                </span>
              </div>
              <h1 className="font-serif-display text-2xl font-semibold tracking-tight text-[var(--ink)] sm:text-[28px]">
                登录
              </h1>
              <p className="text-xs leading-relaxed text-[var(--ink-2)]">
                登录后管理订阅：查看用量与到期、一键导入客户端、重置密码。
              </p>
            </div>

            {data.error ? (
              <AlertBanner
                tone="danger"
                title="无法登录"
                description={data.error}
              />
            ) : null}

            <form
              method="post"
              action="/login"
              className="space-y-4"
              onSubmit={() => setSubmitting(true)}
            >
              <input type="hidden" name="csrf" value={data.csrf} />

              <FormField label="用户名" htmlFor="f-user" required>
                <input
                  id="f-user"
                  name="username"
                  type="text"
                  autoComplete="username"
                  autoCapitalize="none"
                  spellCheck={false}
                  required
                  defaultValue={data.username}
                  autoFocus={!data.username}
                  placeholder="请输入受邀用户名"
                  className="w-full rounded-xl border border-[var(--line)] bg-[var(--paper)] px-3.5 py-2.5 text-sm text-[var(--ink)] placeholder:text-[var(--ink-3)] transition-colors focus:border-[var(--accent)] focus:outline-none focus:ring-2 focus:ring-[var(--accent)]/20"
                />
              </FormField>

              <FormField label="密码" htmlFor="f-pass" required>
                <input
                  id="f-pass"
                  name="password"
                  type="password"
                  autoComplete="current-password"
                  required
                  autoFocus={Boolean(data.username)}
                  placeholder="请输入密码"
                  className="w-full rounded-xl border border-[var(--line)] bg-[var(--paper)] px-3.5 py-2.5 text-sm text-[var(--ink)] placeholder:text-[var(--ink-3)] transition-colors focus:border-[var(--accent)] focus:outline-none focus:ring-2 focus:ring-[var(--accent)]/20"
                />
              </FormField>

              <button
                type="submit"
                disabled={submitting}
                aria-busy={submitting}
                className="flex w-full items-center justify-center gap-2 rounded-xl bg-[var(--accent)] px-4 py-2.5 text-sm font-semibold text-[var(--accent-fg)] shadow-xs transition-colors hover:bg-[var(--accent-hover)] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--accent)] focus-visible:ring-offset-2"
              >
                <UiIcon name="log-in" size={16} />
                <span>{submitting ? "正在登录…" : "登录"}</span>
              </button>
            </form>

            <div className="flex items-center justify-between border-t border-[var(--line)] pt-4 text-xs text-[var(--ink-3)]">
              <span>受邀访问 · 未授权将被拒绝</span>
              <a
                href="/"
                className="inline-flex items-center gap-1 font-medium text-[var(--accent-ink)] hover:underline"
              >
                <UiIcon name="arrow-left" size={13} />
                <span>返回首页</span>
              </a>
            </div>
          </div>
        </AuthSplitPanel>
      </div>
    </div>
  );
};

export default LoginPage;
