import { createContext, useCallback, useContext, useState, type ReactNode } from 'react';
import { AlertIcon, CheckIcon, XIcon } from './icons';
import { cx } from './ui';

const TONE_ICON = { success: CheckIcon, error: XIcon, info: AlertIcon } as const;

/** [1.8.1] an optional action next to the text (the provider sits outside the router, so the
 * caller navigates in `onClick`) */
export type ToastAction = { label: string; onClick: () => void };
type Toast = { id: number; tone: 'success' | 'error' | 'info'; text: string; action?: ToastAction };
type ToastCtx = { push: (tone: Toast['tone'], text: string, action?: ToastAction) => void };
const Ctx = createContext<ToastCtx>({ push: () => undefined });

let nextId = 1;

export function ToastProvider({ children }: { children: ReactNode }) {
  const [toasts, setToasts] = useState<Toast[]>([]);
  const push = useCallback((tone: Toast['tone'], text: string, action?: ToastAction) => {
    const id = nextId++;
    setToasts((ts) => [...ts, { id, tone, text, action }]);
    // a toast with an action stays a little longer, so it can be reached
    setTimeout(() => setToasts((ts) => ts.filter((x) => x.id !== id)), action ? 8000 : 5000);
  }, []);
  return (
    <Ctx.Provider value={{ push }}>
      {children}
      {/* Premium toast (prototype .toast): an ink pill at the bottom centre, rising in. */}
      <div className="pointer-events-none fixed inset-x-0 bottom-6 z-[60] flex flex-col items-center gap-2 px-4">
        {toasts.map((t) => {
          const Icon = TONE_ICON[t.tone];
          return (
            <div
              key={t.id}
              role="status"
              data-fab-avoid
              className="pointer-events-auto flex max-w-[min(560px,100%)] items-center gap-2.5 rounded-full bg-accent px-5 py-3 text-sm font-medium text-accent-on shadow-[0_10px_30px_rgba(0,0,0,0.25)] motion-safe:animate-[nm-toast-in_.5s_cubic-bezier(.32,.72,0,1)]"
            >
              <Icon
                size={16}
                className={cx(
                  'shrink-0',
                  t.tone === 'success' && 'text-status-up',
                  t.tone === 'error' && 'text-status-down',
                  t.tone === 'info' && 'opacity-70',
                )}
              />
              <span className="min-w-0">{t.text}</span>
              {t.action && (
                <button
                  type="button"
                  className="shrink-0 rounded-full px-1 font-semibold underline underline-offset-2 hover:opacity-80 focus:outline-none focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-2"
                  onClick={() => {
                    t.action!.onClick();
                    setToasts((ts) => ts.filter((x) => x.id !== t.id));
                  }}
                  data-testid="toast-action"
                >
                  {t.action.label}
                </button>
              )}
            </div>
          );
        })}
      </div>
    </Ctx.Provider>
  );
}

export function useToast(): ToastCtx {
  return useContext(Ctx);
}
