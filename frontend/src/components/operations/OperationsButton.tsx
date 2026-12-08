// [ops] The always-visible top-bar button "My operations" (architecture § 18.8): the activity icon
// (not a bell), the running counter badge, the unseen dot, the rotating ring while something runs,
// the exact accessible name, the panel (popover / phone sheet) and the polite live region that
// announces live finishes (merged, at most one announcement per 2 s).
import { useCallback, useEffect, useId, useRef, useState } from 'react';
import { useLocation } from 'react-router';
import { useTranslation } from 'react-i18next';
import { useMinWidth } from '../../hooks/media';
import { onOperationAnnounce, useOperationSummary } from '../../hooks/operations';
import { badgeText, buttonLabel, summaryBadge } from '../../lib/operations';
import { ActivityIcon } from '../icons';
import { cx } from '../ui';
import { OperationsPanel } from './OperationsPanel';

/** The `sm` breakpoint: a popover from here on, a sheet below. */
export const POPOVER_MIN_WIDTH = 640;
/** At most one live announcement per this interval; the ones in between are merged. */
export const ANNOUNCE_INTERVAL_MS = 2000;

const ROUND =
  'relative inline-flex h-9 w-9 shrink-0 items-center justify-center rounded-full text-chrome-muted transition-colors hover:bg-chrome-field hover:text-chrome-ink focus:outline-none focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-focus';

/** The merged polite announcements of live finishes. */
function useMergedAnnouncements(): string {
  const { t } = useTranslation();
  const [text, setText] = useState('');
  const queue = useRef<string[]>([]);
  const timer = useRef<ReturnType<typeof setTimeout> | null>(null);
  const last = useRef(0);
  useEffect(() => {
    const flush = () => {
      timer.current = null;
      const items = queue.current;
      queue.current = [];
      if (!items.length) return;
      last.current = Date.now();
      setText(
        items.length <= 3
          ? items.join('. ')
          : t('operations.announceMany', { count: items.length }),
      );
    };
    const off = onOperationAnnounce((s) => {
      queue.current.push(s);
      if (timer.current) return;
      const wait = Math.max(0, last.current + ANNOUNCE_INTERVAL_MS - Date.now());
      timer.current = setTimeout(flush, wait);
    });
    return () => {
      off();
      if (timer.current) clearTimeout(timer.current);
      timer.current = null;
    };
  }, [t]);
  return text;
}

export function OperationsButton() {
  const { t } = useTranslation();
  const summary = useOperationSummary();
  const { count, dot } = summaryBadge(summary.data);
  const running = (summary.data?.running ?? 0) > 0;
  const [open, setOpen] = useState(false);
  const wide = useMinWidth(POPOVER_MIN_WIDTH);
  const panelId = useId();
  const rootRef = useRef<HTMLDivElement>(null);
  const panelRef = useRef<HTMLDivElement>(null);
  const buttonRef = useRef<HTMLButtonElement>(null);
  const announcement = useMergedAnnouncements();
  const { pathname } = useLocation();

  const close = useCallback((focusButton = true) => {
    setOpen(false);
    if (focusButton) buttonRef.current?.focus({ preventScroll: true });
  }, []);

  // a page change closes it (a link in the panel was followed)
  const firstPath = useRef(pathname);
  useEffect(() => {
    if (firstPath.current === pathname) return;
    firstPath.current = pathname;
    setOpen(false);
  }, [pathname]);

  useEffect(() => {
    if (!open) return;
    const onDown = (e: MouseEvent) => {
      const el = e.target as Element | null;
      if (rootRef.current?.contains(el) || panelRef.current?.contains(el)) return;
      // a confirmation opened from the panel (portalled modal) is not "outside"
      if (el?.closest?.('[role="dialog"][aria-modal="true"]')) return;
      // (the phone sheet is itself aria-modal: it was handled by the panelRef check above)
      close(false);
    };
    const onKey = (e: KeyboardEvent) => {
      if (e.key !== 'Escape') return;
      // a dialog opened from the panel closes first (the phone sheet itself is modal: not counted)
      const panel = panelRef.current;
      const modals = Array.from(
        document.querySelectorAll<HTMLElement>('[role="dialog"][aria-modal="true"]'),
      );
      if (modals.some((m) => m !== panel)) return;
      e.stopPropagation();
      close(true);
    };
    document.addEventListener('mousedown', onDown);
    document.addEventListener('keydown', onKey);
    return () => {
      document.removeEventListener('mousedown', onDown);
      document.removeEventListener('keydown', onKey);
    };
  }, [open, close]);

  const label = buttonLabel(t, summary.data);
  return (
    <div ref={rootRef} className="relative flex items-center">
      <button
        ref={buttonRef}
        type="button"
        className={cx(ROUND, open && 'bg-chrome-field text-chrome-ink')}
        aria-label={label}
        title={t('operations.title')}
        aria-haspopup="dialog"
        aria-expanded={open}
        aria-controls={open ? panelId : undefined}
        onClick={() => (open ? close(true) : setOpen(true))}
        data-testid="ops-button"
      >
        {running && (
          <>
            {/* the 2 px arc rotating while something runs; a static full ring with reduced motion */}
            <span
              aria-hidden="true"
              className="pointer-events-none absolute -inset-[1px] rounded-full border-2 border-transparent border-t-chrome-ink animate-spin [animation-duration:1.2s] [animation-timing-function:linear] motion-reduce:hidden"
              data-testid="ops-ring"
            />
            <span
              aria-hidden="true"
              className="pointer-events-none absolute -inset-[1px] hidden rounded-full border-2 border-chrome-muted motion-reduce:block"
            />
          </>
        )}
        <ActivityIcon size={20} strokeWidth={1.7} className="rtl:-scale-x-100" />
        {count > 0 && (
          <span
            aria-hidden="true"
            className="num absolute -end-1 -top-1 inline-flex h-[18px] min-w-[18px] items-center justify-center rounded-full bg-accent px-1 text-[11px] font-semibold leading-none text-accent-on"
            data-testid="ops-badge"
          >
            {badgeText(count)}
          </span>
        )}
        {dot && (
          <span
            aria-hidden="true"
            className={cx(
              'absolute end-0.5 top-0.5 h-2 w-2 rounded-full ring-2 ring-chrome',
              dot === 'down' && 'bg-status-down',
              dot === 'warning' && 'bg-status-warning',
              dot === 'muted' && 'bg-ink-muted',
            )}
            data-testid="ops-dot"
            data-dot={dot}
          />
        )}
      </button>
      {/* always mounted: live finishes are announced here (merged, at most one per 2 s) */}
      <span className="sr-only" aria-live="polite" aria-atomic="true" data-testid="ops-live">
        {announcement}
      </span>
      {open && (
        <OperationsPanel
          ref={panelRef}
          id={panelId}
          mode={wide ? 'popover' : 'sheet'}
          onClose={() => close(true)}
        />
      )}
    </div>
  );
}
