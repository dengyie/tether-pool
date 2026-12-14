import React, { createContext, useCallback, useContext, useMemo, useRef, useState } from "react";
import { ToastStack, type ToastItem } from "../components/awesome-ui/ToastStack";

export type ToastType = NonNullable<ToastItem["type"]>;

export interface ToastContextValue {
  pushToast: (message: string, type?: ToastType) => void;
  dismissToast: (id: string | number) => void;
}

const ToastContext = createContext<ToastContextValue | null>(null);

/**
 * Provides global toast notification state backed by awesome-ui ToastStack (#21).
 */
export const ToastProvider: React.FC<{ children: React.ReactNode }> = ({ children }) => {
  const [toasts, setToasts] = useState<ToastItem[]>([]);
  const seqRef = useRef(1);

  const dismissToast = useCallback((id: string | number) => {
    setToasts((prev) => prev.filter((item) => item.id !== id));
  }, []);

  const pushToast = useCallback((message: string, type: ToastType = "info") => {
    const id = `mc-toast-${seqRef.current++}`;
    setToasts((prev) => [...prev.slice(-4), { id, message, type }]);
  }, []);

  const value = useMemo(
    () => ({ pushToast, dismissToast }),
    [pushToast, dismissToast]
  );

  return (
    <ToastContext.Provider value={value}>
      {children}
      <ToastStack toasts={toasts} onDismiss={dismissToast} duration={3600} />
    </ToastContext.Provider>
  );
};

const NOOP_TOAST: ToastContextValue = {
  pushToast: () => undefined,
  dismissToast: () => undefined,
};

/**
 * Accesses the global toast dispatcher. Falls back to a stable no-op if used outside ToastProvider.
 */
export function useToast(): ToastContextValue {
  const ctx = useContext(ToastContext);
  return ctx ?? NOOP_TOAST;
}
