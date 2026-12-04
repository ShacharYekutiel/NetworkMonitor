// [dash-D1] The frame of one widget: its title and, unless the result is `ok`, the state of
// architecture § IT.2.3 "Empty and error states" (each with a test id). Built-in blocks render
// bare (no frame), as on today's home page.
import { useCallback, useLayoutEffect, useRef, useState, type ReactNode } from 'react';
import { Link } from 'react-router';
import { useTranslation } from 'react-i18next';
import type {
  DashVariable,
  DashWidget,
  StatusListPayload,
  TablePageRequest,
  WidgetResult,
} from '../../api/dashboards';
import { useIsAdminOrFalse } from './safeHooks';
import { useInfraT } from '../../i18n/infra';
import { Button, cx } from '../ui';
import { l10n, widgetTitle } from './widgetUtil';

export type WidgetCtx = {
  canEdit: boolean;
  variables: DashVariable[];
  onEdit?: (id: string) => void;
  onRemove?: (id: string) => void;
  onRetry?: (id: string) => void;
  /** kiosk: plain text, no controls */
  kiosk?: boolean;
  /** inside the editor's frame, which shows the name itself (no second title) */
  editing?: boolean;
  /** one column (< 640 px): tables become cards, chart legends go below */
  phone?: boolean;
  /** the current page / sort of a table widget, and asking for another one */
  page?: (id: string) => TablePageRequest | undefined;
  onPage?: (id: string, page: TablePageRequest) => void;
};

function StateBox({
  testId,
  tone = 'neutral',
  children,
  actions,
}: {
  testId: string;
  tone?: 'neutral' | 'warn' | 'down';
  children: ReactNode;
  actions?: ReactNode;
}) {
  return (
    <div
      data-testid={testId}
      role={tone === 'down' ? 'alert' : undefined}
      className={cx(
        'grid h-full content-center justify-items-center gap-2 rounded-lg px-3 py-3 text-center text-[13.5px]',
        tone === 'down'
          ? 'bg-status-down-soft text-ink'
          : tone === 'warn'
            ? 'bg-status-warning-soft text-ink'
            : 'bg-chip text-ink-muted',
      )}
    >
      <span>{children}</span>
      {actions && <span className="flex flex-wrap justify-center gap-2">{actions}</span>}
    </div>
  );
}

/** What a widget shows when its result is not `ok` (null when it is). */
export function WidgetState({
  widget,
  result,
  ctx,
}: {
  widget: DashWidget;
  result: WidgetResult | undefined;
  ctx: WidgetCtx;
}) {
  const ti = useInfraT();
  const { t, i18n } = useTranslation();
  const isAdmin = useIsAdminOrFalse();
  const edit = ctx.canEdit && !ctx.kiosk && ctx.onEdit && (
    <Button size="sm" onClick={() => ctx.onEdit?.(widget.id)}>
      {ti('dash.w.edit')}
    </Button>
  );
  if (!result || result.state === 'pending')
    return (
      <div
        data-testid="widget-pending"
        role="status"
        aria-label={ti('dash.w.pending')}
        className="h-full min-h-[48px] animate-pulse rounded-lg bg-chip motion-reduce:animate-none"
      />
    );
  // [infra-S3] IT.8.5a: the template is not set up on this server — never an error, never data of
  // another device (also read when a server sends it as an `unavailable` reason)
  if (result.state === 'not_bound' || (result.reason as string | null) === 'not_bound')
    return <StateBox testId="widget-not-bound">{ti('dash.w.notBound')}</StateBox>;
  switch (result.state) {
    case 'ok':
      return null;
    case 'not_found':
      return ctx.canEdit && !ctx.kiosk ? (
        <StateBox
          testId="widget-not-found"
          tone="warn"
          actions={
            <>
              {edit}
              {ctx.onRemove && (
                <Button size="sm" variant="ghost" onClick={() => ctx.onRemove?.(widget.id)}>
                  {ti('dash.w.remove')}
                </Button>
              )}
            </>
          }
        >
          {ti('dash.w.notFound')}
        </StateBox>
      ) : (
        <StateBox testId="widget-not-found">{ti('dash.w.notFoundViewer')}</StateBox>
      );
    case 'misconfigured': {
      const reason = result.reason ?? 'other';
      const known = [
        'variable_unset',
        'channel_not_found',
        'channel_not_numeric',
        'gauge_needs_max',
        'selector_empty_channel',
      ].includes(reason);
      const varLabel = () => {
        const v = ctx.variables.find((x) => x.key === result.reason_detail) ?? ctx.variables[0];
        return v ? l10n(v.label, i18n.language) : '';
      };
      return (
        <StateBox testId="widget-misconfigured" tone="warn" actions={edit}>
          {ti(`dash.w.misconfigured.${known ? reason : 'other'}`, { label: varLabel() })}
        </StateBox>
      );
    }
    case 'unavailable':
      return (
        <StateBox
          testId="widget-unavailable"
          actions={
            result.reason === 'feature_off' && isAdmin && !ctx.kiosk ? (
              <Link to="/settings?tab=features" className="font-medium text-accent-ink">
                {ti('dash.w.featureOn')}
              </Link>
            ) : undefined
          }
        >
          {result.reason === 'needs_infra'
            ? ti('dash.w.needsInfra')
            : ti('dash.w.featureOff', {
                name: t(`features.name.${result.reason_detail ?? ''}`, {
                  defaultValue: result.reason_detail ?? '',
                }),
              })}
        </StateBox>
      );
    case 'error':
      return result.reason === 'too_large' ? (
        <StateBox testId="widget-too-large" tone="warn" actions={edit}>
          {ti('dash.w.tooLarge')}
        </StateBox>
      ) : (
        <StateBox
          testId="widget-error"
          tone="down"
          actions={
            ctx.onRetry && !ctx.kiosk ? (
              <Button size="sm" onClick={() => ctx.onRetry?.(widget.id)}>
                {t('common.retry')}
              </Button>
            ) : undefined
          }
        >
          {ti('dash.w.failed')}
        </StateBox>
      );
  }
}

/** The number of problems of a `status_list` (its title's count), null for other widgets. */
export function problemCount(widget: DashWidget, result: WidgetResult | undefined): number | null {
  if (widget.type !== 'status_list' || result?.state !== 'ok' || !result.data) return null;
  const n = (result.data as StatusListPayload).problems;
  return typeof n === 'number' ? n : null;
}

/** A framed widget (every type except `builtin`). */
/** Rows / tiles of the widgets, for counting what a fixed box does not show. */
const ITEM_SELECTOR =
  '[data-testid="grid-tile"],[data-testid="top-row"],[data-testid="list-row"],[data-testid="table-row"],[data-testid="table-card"]';

/**
 * Content taller than a fixed box: `over` and how many items are not (fully) visible below the
 * visible area. Measured on layout, on resize and on scroll (a session box scrolls; a kiosk box
 * cannot, so it only says what is hidden).
 */
export function useOverflow(deps: unknown): {
  ref: (el: HTMLDivElement | null) => void;
  over: boolean;
  hidden: number;
} {
  const el = useRef<HTMLDivElement | null>(null);
  const [state, setState] = useState({ over: false, hidden: 0 });
  const measure = useCallback(() => {
    const box = el.current;
    if (!box) return;
    const over = box.scrollHeight > box.clientHeight + 1;
    let hidden = 0;
    if (over) {
      const bottom = box.getBoundingClientRect().bottom;
      box.querySelectorAll(ITEM_SELECTOR).forEach((x) => {
        if (x.getBoundingClientRect().bottom > bottom + 1) hidden += 1;
      });
    }
    setState((p) => (p.over === over && p.hidden === hidden ? p : { over, hidden }));
  }, []);
  useLayoutEffect(() => {
    const box = el.current;
    if (!box) return;
    measure();
    box.addEventListener('scroll', measure, { passive: true });
    let ro: ResizeObserver | null = null;
    if (typeof ResizeObserver !== 'undefined') {
      ro = new ResizeObserver(measure);
      ro.observe(box);
      if (box.firstElementChild) ro.observe(box.firstElementChild);
    }
    return () => {
      box.removeEventListener('scroll', measure);
      ro?.disconnect();
    };
  }, [measure, deps]);
  const ref = useCallback((x: HTMLDivElement | null) => {
    el.current = x;
  }, []);
  return { ref, ...state };
}

export function WidgetFrame({
  widget,
  result,
  ctx,
  children,
  fill,
}: {
  widget: DashWidget;
  result: WidgetResult | undefined;
  ctx: WidgetCtx;
  children: ReactNode;
  /** fixed-size types fill their box exactly and scroll inside */
  fill: boolean;
}) {
  const { i18n } = useTranslation();
  const ti = useInfraT();
  const title = ctx.editing ? '' : widgetTitle(widget, result, i18n.language);
  // [dash-D1] 2026-12-03: a status list's title carries its number of problems ("Core (3)"); a
  // problems-only list without a title of its own is called "Problems"
  const problems = problemCount(widget, result);
  const shownTitle =
    title || (problems !== null && widget.options.show === 'problems' && !ctx.editing)
      ? title || ti('dash.w.problemsTitle')
      : '';
  const overflow = useOverflow(result);
  const state =
    result?.state === 'ok' ? null : <WidgetState widget={widget} result={result} ctx={ctx} />;
  return (
    <section
      data-testid="dash-widget"
      data-widget-id={widget.id}
      data-widget-type={widget.type}
      data-state={result?.state ?? 'pending'}
      aria-label={shownTitle || undefined}
      className={cx(
        'flex min-w-0 flex-col overflow-hidden rounded-xl bg-surface shadow-card',
        fill && 'h-full',
      )}
    >
      {shownTitle && (
        <h2
          dir="auto"
          className="m-0 truncate px-4 pb-1 pt-3 text-[15px] font-semibold leading-snug text-ink"
        >
          {shownTitle}
          {problems !== null && (
            <>
              {' '}
              <span
                aria-hidden="true"
                data-testid="status-list-count"
                data-count={problems}
                className={cx('num', problems > 0 ? 'text-status-down' : 'text-ink-muted')}
              >
                <bdi>({problems})</bdi>
              </span>
              <span className="sr-only">
                {', '}
                {ti('dash.w.problemsCount', { count: problems })}
              </span>
            </>
          )}
        </h2>
      )}
      <div
        ref={fill ? overflow.ref : undefined}
        className={cx(
          'min-h-0 flex-1 px-4 pb-3',
          !shownTitle && 'pt-3',
          // a kiosk cannot scroll: it says what is hidden instead
          fill && (ctx.kiosk ? 'overflow-hidden' : 'overflow-auto [scrollbar-gutter:stable]'),
        )}
      >
        {state ?? children}
      </div>
      {/* [dash-D1] a fixed box never hides content silently: "+N more" (scroll) / "not all shown" */}
      {fill && !state && overflow.over && (
        <p
          data-testid="widget-more"
          className="m-0 border-t border-line px-4 py-1 text-[12.5px] font-medium text-ink-muted"
        >
          {overflow.hidden > 0
            ? ti(ctx.kiosk ? 'dash.w.moreHidden' : 'dash.w.moreScroll', { count: overflow.hidden })
            : ti('dash.w.taller')}
        </p>
      )}
    </section>
  );
}
