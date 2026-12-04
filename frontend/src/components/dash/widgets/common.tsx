// [dash-D1] Pieces shared by the selector widgets: entity links, the truncation note, "since".
import type { ReactNode } from 'react';
import { Link } from 'react-router';
import { useTranslation } from 'react-i18next';
import type { SelectorOf, WidgetResult } from '../../../api/dashboards';
import type { Status } from '../../../api/types';
import { useInfraT } from '../../../i18n/infra';
import { elapsed } from '../../../lib/homeMap';
import { STATUS_DOT, statusClass } from '../../../lib/status';
import { cx } from '../../ui';
import { isCopiesPayload } from './ForEach';

/** Where an item of a selector links to (nowhere on a kiosk). */
export function itemHref(of: SelectorOf, id: number): string {
  return of === 'sensors'
    ? `/sensors/${id}`
    : of === 'devices'
      ? `/devices/${id}`
      : `/groups/${id}`;
}

export function ItemLink({
  to,
  kiosk,
  className,
  children,
}: {
  to: string;
  kiosk?: boolean;
  className?: string;
  children: ReactNode;
}) {
  if (kiosk) return <span className={className}>{children}</span>;
  return (
    <Link to={to} className={cx('text-ink no-underline hover:underline', className)}>
      {children}
    </Link>
  );
}

/** Status dot with the status word for screen readers (status never by colour alone). */
export function StatusDot({ status, className }: { status: Status; className?: string }) {
  const { t } = useTranslation();
  return (
    <>
      <span
        aria-hidden="true"
        title={t(`status.${status}`)}
        className={cx(
          // inline-block: in a table cell (not a flex row) an inline span has no size
          'inline-block h-2.5 w-2.5 shrink-0 rounded-full',
          statusClass(status, STATUS_DOT),
          className,
        )}
      />
      <span className="sr-only">{t(`status.${status}`)}</span>
    </>
  );
}

/** "3:05" / "4 days" since a time (as today's problems list). */
export function Since({ iso, now }: { iso: string | null; now: number }) {
  const { t } = useTranslation();
  const e = elapsed(iso, now);
  if (!e) return null;
  return (
    <span className="num shrink-0 text-[13px] text-ink-muted" dir="ltr">
      {'clock' in e ? e.clock : t('home.days', { count: e.days })}
    </span>
  );
}

/** "Showing 2 000 of 7 312" and, on a kiosk, what the screen's scope left out. */
export function SelectorNote({
  result,
  shown,
  total,
}: {
  result: WidgetResult;
  shown: number;
  total: number;
}) {
  const ti = useInfraT();
  // [infra-S3] S3-14: rows that are for_each copies say so in ForEachCapNote (with the limit)
  if (!result.outside_scope && (!result.truncated || isCopiesPayload(result.data))) return null;
  const copies = isCopiesPayload(result.data);
  return (
    <p data-testid="widget-truncated" className="m-0 mt-2 text-[12.5px] text-ink-muted">
      {result.truncated && !copies && ti('dash.w.truncated', { shown, total })}
      {result.truncated && !copies && result.outside_scope > 0 && ' · '}
      {result.outside_scope > 0 && ti('dash.w.outsideScope', { count: result.outside_scope })}
    </p>
  );
}
