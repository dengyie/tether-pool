// 已查 awesome-ui v3.19.0 registry 无真实 QR 编码组件，使用 SegmentedControl #265 + Modal #71 封装服务端 ISO/IEC 18004 SVG
import React, { useMemo, useState } from "react";
import { SegmentedControl, type SegmentOption } from "./awesome-ui/SegmentedControl";
import { Modal } from "./awesome-ui/Modal";
import { UiIcon } from "./awesome-ui/UiIcon";
import { copyText } from "../lib/clipboard";
import { useToast } from "../lib/toast";
import type { QrTarget } from "../types/bootstrap";

export interface QrImportCardProps {
  targets: QrTarget[];
  defaultKey?: string;
  className?: string;
}

export const QrImportCard: React.FC<QrImportCardProps> = ({
  targets,
  defaultKey,
  className = "",
}) => {
  const { pushToast } = useToast();
  const initialKey = useMemo(() => {
    if (defaultKey && targets.some((t) => t.key === defaultKey)) return defaultKey;
    return targets[0]?.key ?? "";
  }, [defaultKey, targets]);

  const [activeKey, setActiveKey] = useState<string>(initialKey);
  const [zoomOpen, setZoomOpen] = useState(false);

  if (!targets || targets.length === 0) return null;

  const activeTarget = targets.find((t) => t.key === activeKey) ?? targets[0];

  const segmentOptions: SegmentOption[] = targets.map((t) => ({
    value: t.key,
    label: t.label,
    buttonProps: { "data-qr-tab": t.key },
  }));

  const handleCopy = async () => {
    const ok = await copyText(activeTarget.payload);
    if (ok) {
      pushToast(`已复制 ${activeTarget.label} 导入内容`, "success");
    } else {
      pushToast("复制失败，请手动复制订阅链接", "error");
    }
  };

  return (
    <div data-qr-box className={`mt-4 ${className}`}>
      <div className="rounded-xl border border-[var(--line)] bg-[var(--surface-2)]/55 p-4">
        <div className="select-text space-y-4">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div className="inline-flex items-center gap-2 text-xs font-semibold text-[var(--ink-2)]">
              <UiIcon name="qr-code" size={15} className="text-[var(--accent)]" />
              <span>扫码导入客户端</span>
            </div>
            <button
              type="button"
              onClick={() => setZoomOpen(true)}
              className="inline-flex items-center gap-1 rounded-lg border border-[var(--line)] bg-[var(--surface)] px-2.5 py-1 text-xs font-medium text-[var(--ink-2)] transition-colors hover:border-[var(--line-2)] hover:text-[var(--ink)]"
            >
              <UiIcon name="eye" size={13} />
              <span>放大二维码</span>
            </button>
          </div>

          <div className="overflow-x-auto pb-1">
            <SegmentedControl
              options={segmentOptions}
              value={activeTarget.key}
              onChange={(val) => setActiveKey(val)}
              variant="underline"
              size="sm"
              ariaLabel="选择二维码导入格式"
              className="min-w-max"
            />
          </div>

          <div
            data-qr-panel={activeTarget.key}
            className="flex flex-col items-start gap-4 sm:flex-row sm:items-center"
          >
            <button
              type="button"
              onClick={() => setZoomOpen(true)}
              aria-label={`放大查看 ${activeTarget.label} 二维码`}
              className="shrink-0 rounded-xl border border-[var(--line)] bg-white p-2.5 shadow-xs transition-transform hover:scale-[1.02]"
            >
              {/* Trusted SVG generated locally by Python ui.qr.qr_svg */}
              <div
                className="h-36 w-36 [&>svg]:h-full [&>svg]:w-full"
                dangerouslySetInnerHTML={{ __html: activeTarget.svg }}
              />
            </button>

            <div className="min-w-0 flex-1 space-y-2.5">
              <div>
                <p className="text-sm font-semibold text-[var(--ink)]">{activeTarget.label}</p>
                <p className="mt-0.5 text-xs leading-relaxed text-[var(--ink-2)]">
                  {activeTarget.desc}
                </p>
              </div>
              <div className="flex flex-wrap items-center gap-2">
                <button
                  type="button"
                  data-qr-copy
                  onClick={handleCopy}
                  className="inline-flex items-center gap-1.5 rounded-lg border border-[var(--line-2)] bg-[var(--surface)] px-3 py-1.5 text-xs font-semibold text-[var(--ink)] transition-colors hover:bg-[var(--surface-2)]"
                >
                  <UiIcon name="copy" size={13} />
                  <span>复制当前导入内容</span>
                </button>
              </div>
            </div>
          </div>
        </div>
      </div>

      <Modal
        open={zoomOpen}
        onClose={() => setZoomOpen(false)}
        title={`${activeTarget.label} · 扫码导入`}
        description={activeTarget.desc}
        footer={
          <>
            <button
              type="button"
              onClick={handleCopy}
              className="inline-flex items-center gap-1.5 rounded-xl border border-[var(--line-2)] bg-[var(--surface)] px-3 py-1.5 text-xs font-semibold text-[var(--ink)] hover:bg-[var(--surface-2)]"
            >
              <UiIcon name="copy" size={13} />
              <span>复制导入内容</span>
            </button>
            <button
              type="button"
              onClick={() => setZoomOpen(false)}
              className="rounded-xl bg-[var(--accent)] px-3.5 py-1.5 text-xs font-semibold text-[var(--accent-fg)] hover:bg-[var(--accent-hover)]"
            >
              关闭
            </button>
          </>
        }
      >
        <div className="flex flex-col items-center py-2">
          <div className="rounded-2xl border border-[var(--line)] bg-white p-4 shadow-xs">
            {/* Trusted SVG generated locally by Python ui.qr.qr_svg */}
            <div
              className="h-60 w-60 [&>svg]:h-full [&>svg]:w-full"
              dangerouslySetInnerHTML={{ __html: activeTarget.svg }}
            />
          </div>
        </div>
      </Modal>
    </div>
  );
};

export default QrImportCard;
