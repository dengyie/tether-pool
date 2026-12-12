import React from "react";

export const PageLoadErrorCard: React.FC<{ message?: string }> = ({ message }) => (
  <div className="flex min-h-screen items-center justify-center bg-[var(--paper)] p-6 text-[var(--ink)]">
    <div className="w-full max-w-md rounded-2xl border border-[var(--line)] bg-[var(--paper-raised)] p-6 shadow-sm">
      <h1 className="text-lg font-semibold text-[var(--ink)]">
        页面加载失败
      </h1>
      <p className="mt-2 text-xs leading-relaxed text-[var(--ink-2)]">
        {message || "页面模块加载失败，请检查网络后重试"}
      </p>
      <div className="mt-4 flex gap-2">
        <button
          type="button"
          onClick={() => window.location.reload()}
          className="rounded-lg bg-[var(--ink)] px-3.5 py-1.5 text-xs font-semibold text-[var(--paper)]"
        >
          刷新重试
        </button>
        <a
          href="/"
          className="rounded-lg border border-[var(--line-2)] px-3.5 py-1.5 text-xs font-semibold text-[var(--ink)]"
        >
          返回首页
        </a>
      </div>
    </div>
  </div>
);

interface ErrorBoundaryState {
  hasError: boolean;
  message: string;
}

export class AppErrorBoundary extends React.Component<
  { children: React.ReactNode },
  ErrorBoundaryState
> {
  constructor(props: { children: React.ReactNode }) {
    super(props);
    this.state = { hasError: false, message: "" };
  }

  static getDerivedStateFromError(error: Error): ErrorBoundaryState {
    return {
      hasError: true,
      message: error?.message || "页面渲染出现异常",
    };
  }

  render() {
    if (this.state.hasError) {
      return <PageLoadErrorCard message={this.state.message} />;
    }
    return this.props.children;
  }
}

export default AppErrorBoundary;
