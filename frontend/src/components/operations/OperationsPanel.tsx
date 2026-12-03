// [ops] The "My operations" panel (architecture § 18.8): from `sm` up a 400 px popover under the
// top-bar button; below `sm` a full-width sheet under the top bar sliding from the inline end, with
// a close button and the focus trapped. Running operations first, then the finished ones (20 per
// page, "Show more"), "Clear finished" and "Show all".
import {
  forwardRef,
  useEffect,
  useMemo,
  useRef,
  useState,
  type KeyboardEvent,
  type ReactNode,
} from 'react';
import { createPortal } from 'react-dom';
import { Link } from 'react-router';
import { useTranslation } from 'react-i18next';
import type { Operation } from '../../api/operations';
import { useLiveState } from '../../hooks/live';
import {
  useActiveOperations,
  useDismissOperations,
  useFinishedOperations,
  useMarkSeen,
} from '../../hooks/operations';
import { operationErrorMessage } from '../../lib/operations';
import { XIcon } from '../icons';
import { Button, Spinner } from '../ui';
import { OperationCard } from './OperationCard';

export type PanelMode = 'popover' | 'sheet';

const FOCUSABLE =
  'a[href], button:not([disabled]), input:not([disabled]), select:not([disabled]), textarea:not([disabled]), [tabindex]:not([tabindex="-1"])';

/** The newest `finished_at` among the shown operations (the seen / clear boundary). */
export function newestFinished(items: Operation[]): string | null {
  let best: string | null = null;
  let bestT = -Infinity;
  for (const op of items) {
    const t = op.finished_at ? Date.parse(op.finished_at) : NaN;
    if (!Number.isNaN(t) && t > bestT) {
      bestT = t;
      best = op.finished_at;
    }
  }
  return best;
}

function Skeleton() {
  return (
    <div className="grid gap-2" aria-hidden="true" data-testid="op-skeleton">
      {[0, 1].map((i) => (
        <div key={i} className="grid gap-2 rounded-lg bg-surface px-4 py-3 shadow-card">
          <span className="h-3.5 w-3/5 rounded-full bg-chip motion-safe:animate-pulse" />
          <span className="h-1.5 w-full rounded-full bg-chip motion-safe:animate-pulse" />
          <span className="h-3 w-2/5 rounded-full bg-chip motion-safe:animate-pulse" />
        </div>
      ))}
    </div>
  );
}

function LoadError({ error, onRetry }: { error: unknown; onRetry: () => void }) {
  const { t } = useTranslation();
  return (
    <div
      role="alert"
      className="flex flex-wrap items-center gap-2 rounded-lg bg-status-down-soft px-4 py-3 text-[14px] text-ink"
    >
      <span className="min-w-0 flex-1">
        {t('operations.loadFailed')} {operationErrorMessage(t, error)}
      </span>
      <Button size="sm" onClick={onRetry} data-testid="op-retry">
        {t('common.retry')}
      </Button>
    </div>
  );
}

function Section({
  title,
  count,
  children,
}: {
  title: string;
  count?: number;
  children: ReactNode;
}) {
  return (
    <section className="grid gap-2">
      <h3 className="m-0 flex items-center gap-2 px-1 text-[13px] font-semibold text-ink-muted">
        {title}
        {count !== undefined && count > 0 && (
          <span className="num font-medium" dir="ltr">
            {count}
          </span>
        )}
      </h3>
      {children}
    </section>
  );
}

/** The panel body (lists, states, footer). */
function PanelBody({ onNavigate }: { onNavigate: () => void }) {
  const { t } = useTranslation();
  const live = useLiveState();
  const [pages, setPages] = useState(1);
  const active = useActiveOperations(true);
  const finished = useFinishedOperations(pages, true);
  const markSeen = useMarkSeen();
  const dismiss = useDismissOperations();

  // the finished operations that were new when the panel opened keep their mark while it is open
  const fresh = useRef<Set<number> | null>(null);
  if (fresh.current === null && !finished.isPending)
    fresh.current = new Set(finished.items.filter((x) => !x.seen).map((x) => x.id));

  // opening the panel (and "Show more") marks what it shows as seen
  const newest = newestFinished(finished.items);
  const anyUnseen = finished.items.some((x) => !x.seen);
  const sent = useRef<string | null>(null);
  useEffect(() => {
    if (!newest || !anyUnseen || finished.isFetchingMore) return;
    const key = `${newest}|${pages}`;
    if (sent.current === key) return;
    sent.current = key;
    markSeen.mutate({ finished_before: newest });
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [newest, anyUnseen, pages, finished.isFetchingMore]);

  const running = active.data?.items ?? [];
  const loading = active.isPending || finished.isPending;
  const empty =
    !loading && !active.isError && !finished.isError && !running.length && !finished.items.length;

  return (
    <div className="grid gap-4">
      {live !== 'open' && (
        <p
          className="m-0 flex items-center gap-2 rounded-lg bg-status-warning-soft px-3 py-2 text-[13px] text-ink"
          data-testid="op-offline"
        >
          <Spinner className="h-3.5 w-3.5" />
          {t('operations.livePaused')}
        </p>
      )}
      {loading && <Skeleton />}
      {empty && (
        <p className="m-0 px-1 py-6 text-center text-[14px] text-ink-muted" data-testid="op-empty">
          {t('operations.empty')}
        </p>
      )}
      {active.isError && <LoadError error={active.error} onRetry={() => void active.refetch()} />}
      {!active.isPending && running.length > 0 && (
        <Section title={t('operations.running')} count={active.data?.total}>
          {running.map((op) => (
            <OperationCard key={op.id} op={op} onNavigate={onNavigate} />
          ))}
        </Section>
      )}
      {finished.isError && <LoadError error={finished.error} onRetry={finished.refetch} />}
      {!finished.isPending && finished.items.length > 0 && (
        <Section title={t('operations.finished')}>
          {finished.items.map((op) => (
            <OperationCard
              key={op.id}
              op={op}
              fresh={!!fresh.current?.has(op.id)}
              onNavigate={onNavigate}
            />
          ))}
          {(finished.hasMore || finished.isFetchingMore) && (
            <Button
              size="sm"
              variant="ghost"
              className="justify-self-center"
              busy={finished.isFetchingMore}
              onClick={() => setPages((p) => p + 1)}
              data-testid="op-more"
            >
              {t('operations.showMore')}
            </Button>
          )}
        </Section>
      )}
      {(finished.items.length > 0 || !loading) && (
        <div className="flex flex-wrap items-center justify-between gap-2 border-t border-line pt-3">
          {finished.items.length > 0 ? (
            <Button
              size="sm"
              variant="ghost"
              busy={dismiss.isPending}
              onClick={() => newest && dismiss.mutate({ finished_before: newest })}
              data-testid="op-clear"
            >
              {t('operations.clearFinished')}
            </Button>
          ) : (
            <span />
          )}
          <Link
            to="/operations"
            onClick={onNavigate}
            className="rounded-full px-2 py-1 text-[13.5px] font-medium text-accent-ink hover:underline"
            data-testid="op-show-all"
          >
            {t('operations.showAll')}
          </Link>
        </div>
      )}
      {dismiss.isError && (
        <p role="alert" className="m-0 text-[13px] text-status-down">
          {operationErrorMessage(t, dismiss.error)}
        </p>
      )}
    </div>
  );
}

/**
 * The panel. `onClose` closes it (the button returns the focus); `onNavigate` is called when a
 * link in it is followed.
 */
export const OperationsPanel = forwardRef<
  HTMLDivElement,
  { id: string; mode: PanelMode; onClose: () => void }
>(function OperationsPanel({ id, mode, onClose }, ref) {
  const { t } = useTranslation();
  const inner = useRef<HTMLDivElement | null>(null);
  const setRef = (el: HTMLDivElement | null) => {
    inner.current = el;
    if (typeof ref === 'function') ref(el);
    else if (ref) ref.current = el;
  };

  // focus moves into the panel when it opens
  useEffect(() => {
    inner.current?.focus({ preventScroll: true });
  }, []);

  // the sheet traps the focus (Tab / Shift+Tab cycle inside it)
  const onKeyDown = useMemo(
    () =>
      mode === 'sheet'
        ? (e: KeyboardEvent<HTMLDivElement>) => {
            if (e.key !== 'Tab' || !inner.current) return;
            const items = Array.from(inner.current.querySelectorAll<HTMLElement>(FOCUSABLE)).filter(
              (el) => el.offsetParent !== null || el === document.activeElement,
            );
            if (!items.length) {
              e.preventDefault();
              return;
            }
            const first = items[0];
            const last = items[items.length - 1];
            const cur = document.activeElement;
            if (e.shiftKey && (cur === first || cur === inner.current)) {
              e.preventDefault();
              last.focus();
            } else if (!e.shiftKey && cur === last) {
              e.preventDefault();
              first.focus();
            }
          }
        : undefined,
    [mode],
  );

  const header = (
    <div className="flex items-center gap-2 px-1">
      <h2 className="m-0 me-auto text-[17px] font-semibold tracking-[-0.01em]">
        {t('operations.title')}
      </h2>
      {mode === 'sheet' && (
        <button
          type="button"
          onClick={onClose}
          aria-label={t('operations.close')}
          className="inline-flex h-9 w-9 items-center justify-center rounded-full text-ink-muted hover:bg-chip hover:text-ink"
          data-testid="op-close"
        >
          <XIcon size={18} strokeWidth={1.8} />
        </button>
      )}
    </div>
  );

  if (mode === 'popover')
    return (
      <div
        ref={setRef}
        id={id}
        role="dialog"
        aria-label={t('operations.title')}
        tabIndex={-1}
        className="absolute end-0 top-[calc(100%+10px)] z-40 grid max-h-[calc(100dvh-var(--header-height)-24px)] w-[400px] max-w-[calc(100vw-32px)] gap-3 overflow-y-auto overscroll-contain rounded-[20px] bg-surface-sunken p-3 text-ink shadow-[0_18px_60px_rgba(0,0,0,0.22),0_0_0_1px_var(--border)] focus:outline-none motion-safe:animate-[nm-pop-in_.3s_cubic-bezier(.32,.72,0,1)]"
        data-testid="op-panel"
        data-mode="popover"
      >
        {header}
        <PanelBody onNavigate={onClose} />
      </div>
    );

  // the sheet is portalled: the top bar's backdrop filter would be its containing block
  return createPortal(
    <div
      ref={setRef}
      id={id}
      role="dialog"
      aria-modal="false"
      aria-label={t('operations.title')}
      tabIndex={-1}
      onKeyDown={onKeyDown}
      className="fixed inset-x-0 bottom-0 top-header z-[52] grid content-start gap-3 overflow-y-auto overscroll-contain bg-surface-sunken px-4 pb-6 pt-3 text-ink shadow-[0_0_60px_rgba(0,0,0,0.25)] focus:outline-none motion-safe:animate-[nm-sheet-in_.4s_cubic-bezier(.32,.72,0,1)] print:hidden"
      data-testid="op-panel"
      data-mode="sheet"
    >
      {header}
      <PanelBody onNavigate={onClose} />
    </div>,
    document.body,
  );
});
