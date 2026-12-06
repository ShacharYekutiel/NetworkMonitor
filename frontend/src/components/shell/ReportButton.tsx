// [1.8.1] The floating "report" button (every screen of the app shell, every role): a small menu
// with "Report a bug" / "Request a feature", each a pre-filled public GitHub issue form opened in a
// new tab (lib/reportIssue.ts), and "Hide this button" (account preference `report.button`; the
// switch on the account page brings it back).
//
// Placement: bottom corner, inline end (mirrors in RTL). The toasts are a pill at the bottom
// centre (z 60) and cover the button where they meet it (a phone); the progress cards (bottom end,
// z 60), the sticky bottom bars (assistant composer, device selection bar, scan results bar) and
// the toasts are marked `data-fab-avoid`: while one sits over the corner, the button rises above
// it. The menu sheet (z 51), its overlay (z 50) and drawers (z 55) cover it (z 40). Not printed.
import { useCallback, useEffect, useId, useLayoutEffect, useRef, useState } from 'react';
import { useLocation } from 'react-router';
import { useQuery } from '@tanstack/react-query';
import { useTranslation } from 'react-i18next';
import { endpoints } from '../../api/endpoints';
import { useAccountPref } from '../../hooks/prefs';
import { useTheme } from '../../hooks/theme';
import { asBool } from '../../lib/prefs';
import { buildIssueUrl, reportButtonAllowed, type ReportKind } from '../../lib/reportIssue';
import { BugIcon, BulbIcon, EyeOffIcon, FeedbackIcon } from '../icons';
import { useToast } from '../toast';
import { cx } from '../ui';

/** `report.button`: the floating report button is shown (default true). */
export function useReportButtonPref() {
  return useAccountPref<boolean>('report.button', true, { normalize: asBool });
}

/** The button's place: logical `end` (mirrors in RTL), smaller and closer to the edge on a phone. */
export const FAB_PLACE =
  'fixed end-4 bottom-[calc(16px+env(safe-area-inset-bottom))] sm:end-5 sm:bottom-[calc(20px+env(safe-area-inset-bottom))]';
const FAB_GAP = 10;

/**
 * [net-next] The bottom safe area of every page (Layout's page column): the button's resting corner
 * (bottom offset + size, as FAB_PLACE) plus 12px, and the device's safe-area inset. Scrolled to its
 * end, no page has a primary action (a form's Save at the inline end) under the button, at any width,
 * LTR or RTL (the padding spans the whole row). Keep the numbers in step with FAB_PLACE and the
 * button size (h-10 / sm:h-11).
 */
export const FAB_CLEARANCE =
  'pb-[calc(68px+env(safe-area-inset-bottom))] sm:pb-[calc(76px+env(safe-area-inset-bottom))]';

/**
 * How far the button must rise so it does not cover a `[data-fab-avoid]` element (a sticky bottom
 * bar, a progress card, a toast) that reaches into its corner. Re-measured on DOM changes, scroll
 * and resize (one measurement per frame at most).
 */
function useAvoidLift(ref: React.RefObject<HTMLElement | null>, active: boolean): number {
  const [lift, setLift] = useState(0);
  const measure = useCallback(() => {
    // `ref` is the resting box: it never moves (the lift is applied to its content)
    const own = ref.current?.getBoundingClientRect();
    if (!own || own.width === 0) return;
    let need = 0;
    for (const o of document.querySelectorAll<HTMLElement>('[data-fab-avoid]')) {
      const r = o.getBoundingClientRect();
      if (r.width === 0 || r.height === 0) continue;
      const overlapsX = r.left < own.right + FAB_GAP && r.right > own.left - FAB_GAP;
      const overlapsY = r.top < own.bottom + FAB_GAP && r.bottom > own.top - FAB_GAP;
      if (overlapsX && overlapsY) need = Math.max(need, own.bottom - r.top + FAB_GAP);
    }
    need = Math.max(0, Math.round(need));
    setLift((prev) => (prev === need ? prev : need));
  }, [ref]);
  useLayoutEffect(() => {
    if (!active) return;
    let frame = 0;
    const schedule = () => {
      if (frame) return;
      frame = requestAnimationFrame(() => {
        frame = 0;
        measure();
      });
    };
    const ro = typeof ResizeObserver === 'undefined' ? null : new ResizeObserver(schedule);
    const watch = () => {
      ro?.disconnect();
      document.querySelectorAll('[data-fab-avoid]').forEach((o) => ro?.observe(o));
    };
    const mo = new MutationObserver(() => {
      watch();
      schedule();
    });
    mo.observe(document.body, { childList: true, subtree: true });
    watch();
    measure();
    document.addEventListener('scroll', schedule, true);
    window.addEventListener('resize', schedule);
    return () => {
      cancelAnimationFrame(frame);
      mo.disconnect();
      ro?.disconnect();
      document.removeEventListener('scroll', schedule, true);
      window.removeEventListener('resize', schedule);
    };
  }, [active, measure]);
  return lift;
}

export function ReportButton() {
  const { t, i18n } = useTranslation();
  const { pathname } = useLocation();
  const { dark } = useTheme();
  const toast = useToast();
  const [shown, setShown] = useReportButtonPref();
  const [open, setOpen] = useState(false);
  const wrapRef = useRef<HTMLDivElement>(null);
  const buttonRef = useRef<HTMLButtonElement>(null);
  const menuRef = useRef<HTMLDivElement>(null);
  const menuId = useId();
  const allowed = reportButtonAllowed(pathname) && shown;
  const lift = useAvoidLift(wrapRef, allowed);
  // the server's version, read only once someone opens the menu
  const health = useQuery({
    queryKey: ['health'],
    queryFn: endpoints.health,
    enabled: open,
    staleTime: 5 * 60_000,
  });

  const close = useCallback((focusButton: boolean) => {
    setOpen(false);
    if (focusButton) buttonRef.current?.focus();
  }, []);

  // a page change closes the menu
  useEffect(() => setOpen(false), [pathname]);

  useEffect(() => {
    if (!open) return;
    const onDown = (e: MouseEvent) => {
      if (wrapRef.current && !wrapRef.current.contains(e.target as Node)) setOpen(false);
    };
    document.addEventListener('mousedown', onDown);
    return () => document.removeEventListener('mousedown', onDown);
  }, [open]);

  const items = () => [
    ...(menuRef.current?.querySelectorAll<HTMLElement>('[role="menuitem"]') ?? []),
  ];
  // keyboard: the first entry takes the focus when the menu opens from the keyboard
  const openFromKey = useRef(false);
  useEffect(() => {
    if (open && openFromKey.current) items()[0]?.focus();
    openFromKey.current = false;
  }, [open]);

  if (!allowed) return null;

  const ctx = {
    version: health.data?.version ?? null,
    pathname,
    userAgent: navigator.userAgent,
    language: i18n.language,
    theme: dark ? ('dark' as const) : ('light' as const),
  };

  const onMenuKey = (e: React.KeyboardEvent) => {
    const list = items();
    const i = list.indexOf(document.activeElement as HTMLElement);
    if (e.key === 'Escape') {
      e.preventDefault();
      close(true);
    } else if (e.key === 'ArrowDown' || e.key === 'ArrowUp') {
      e.preventDefault();
      const d = e.key === 'ArrowDown' ? 1 : -1;
      list[(i + d + list.length) % list.length]?.focus();
    } else if (e.key === 'Home' || e.key === 'End') {
      e.preventDefault();
      (e.key === 'Home' ? list[0] : list[list.length - 1])?.focus();
    } else if (e.key === 'Tab') {
      setOpen(false);
    }
  };

  const hide = () => {
    close(false);
    setShown(false);
    toast.push('info', t('report.hidden'));
  };

  const item =
    'flex w-full items-center gap-3 rounded-[12px] px-3 py-2.5 text-start text-sm text-ink no-underline hover:bg-surface-hover focus-visible:bg-surface-hover focus-visible:outline focus-visible:outline-2 focus-visible:-outline-offset-2 focus-visible:outline-[var(--focus)]';
  const tile =
    'inline-flex h-8 w-8 shrink-0 items-center justify-center rounded-[10px] bg-chip text-ink';

  const link = (kind: ReportKind, Icon: typeof BugIcon) => (
    <a
      role="menuitem"
      href={buildIssueUrl(kind, ctx)}
      target="_blank"
      rel="noopener noreferrer"
      onClick={() => setOpen(false)}
      className={item}
      data-testid={`report-${kind}`}
    >
      <span className={tile}>
        <Icon size={17} />
      </span>
      <span className="grid min-w-0">
        <b className="font-medium">{t(`report.${kind}`)}</b>
        <span className="text-[12.5px] text-ink-muted">{t('report.opensGithub')}</span>
      </span>
    </a>
  );

  return (
    <div ref={wrapRef} data-testid="report-fab" className={cx(FAB_PLACE, 'z-40 print:hidden')}>
      <div
        className="relative flex motion-safe:transition-transform motion-safe:duration-300 motion-safe:ease-premium"
        style={lift ? { transform: `translateY(-${lift}px)` } : undefined}
        data-lift={lift}
      >
        {open && (
          <div
            ref={menuRef}
            id={menuId}
            role="menu"
            aria-label={t('report.menu')}
            onKeyDown={onMenuKey}
            data-testid="report-menu"
            className="absolute bottom-full end-0 mb-2.5 w-[min(300px,calc(100vw-32px))] rounded-[20px] bg-surface-raised p-1.5 shadow-[0_18px_60px_rgba(0,0,0,0.22),0_0_0_1px_var(--border)] motion-safe:animate-[nm-pop-in_.3s_cubic-bezier(.32,.72,0,1)]"
          >
            {link('bug', BugIcon)}
            {link('feature', BulbIcon)}
            <p
              className="mx-3 mb-1.5 mt-1 text-[12.5px] leading-snug text-ink-muted"
              data-testid="report-privacy"
            >
              {t('report.privacy')}
            </p>
            <hr className="mx-1 my-1 border-0 border-t border-line" />
            <button
              type="button"
              role="menuitem"
              onClick={hide}
              className={cx(item, 'py-2 text-ink-muted')}
              data-testid="report-hide"
            >
              <EyeOffIcon size={16} className="mx-2 shrink-0" />
              <span className="grid min-w-0">
                <span>{t('report.hide')}</span>
                <span className="text-[12px] text-ink-subtle">{t('report.hideHint')}</span>
              </span>
            </button>
          </div>
        )}
        <button
          ref={buttonRef}
          type="button"
          aria-label={t('report.button')}
          title={t('report.button')}
          aria-haspopup="menu"
          aria-expanded={open}
          aria-controls={open ? menuId : undefined}
          onClick={() => setOpen((o) => !o)}
          onKeyDown={(e) => {
            if (e.key === 'Escape' && open) {
              e.preventDefault();
              close(true);
            } else if ((e.key === 'ArrowUp' || e.key === 'ArrowDown') && !open) {
              e.preventDefault();
              openFromKey.current = true;
              setOpen(true);
            } else if (e.key === 'Enter' || e.key === ' ') {
              openFromKey.current = !open;
            }
          }}
          data-testid="report-button"
          className={cx(
            'inline-flex h-10 w-10 items-center justify-center rounded-full border border-line bg-surface-raised text-ink-muted shadow-[0_8px_24px_rgba(0,0,0,0.16)] hover:text-ink focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-[var(--focus)] sm:h-11 sm:w-11',
            'motion-safe:transition-colors',
            open && 'text-ink',
          )}
        >
          <FeedbackIcon size={19} strokeWidth={1.8} />
        </button>
      </div>
    </div>
  );
}
