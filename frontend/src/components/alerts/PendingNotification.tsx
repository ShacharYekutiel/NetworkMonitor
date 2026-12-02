// [grouping] Pending-notification visibility (release 1.8.0, alert-grouping.md "UI texts"): the
// "Notification held (reason) — will be sent in X s" line next to a sensor in a problem, with a
// live countdown from the estimated send time, and the sensor page's list of held rule rows.
import { useEffect, useState } from 'react';
import { Link } from 'react-router';
import { useTranslation } from 'react-i18next';
import type { PendingNotification, RulePendingNotification, Status } from '../../api/types';
import { formatLogTime } from '../../lib/format';
import { pendingDetail, pendingTail, pendingTailText, pendingText } from '../../lib/grouping';
import { ClockIcon } from '../icons';
import { DataTable, labelOf, ColumnsMenu, useDataTable, type DataColumn } from '../kitTable';
import { Card, cx } from '../ui';

/** A clock that ticks every second while mounted (only rows with a held notification mount it). */
export function useNow(ms = 1000): number {
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    const id = window.setInterval(() => setNow(Date.now()), ms);
    return () => window.clearInterval(id);
  }, [ms]);
  return now;
}

/** Shown only for a sensor in a problem (the API clears it otherwise; a stale cache may not). */
export function showsPending(
  s: { status: Status; pending_notification?: PendingNotification | null } | null | undefined,
): s is { status: Status; pending_notification: PendingNotification } {
  return !!s?.pending_notification && (s.status === 'down' || s.status === 'warning');
}

/**
 * The line itself. `compact` keeps it on one line (tables); otherwise it wraps. The whole text is
 * built from the fields, so it follows a language switch at once.
 */
export function PendingLine({
  pending,
  compact,
  className,
}: {
  pending: PendingNotification;
  compact?: boolean;
  className?: string;
}) {
  const { t } = useTranslation();
  const now = useNow();
  const text = pendingText(t, pending, now);
  const detail = pendingDetail(t, pending);
  return (
    <span
      data-testid="pending-notification"
      data-reason={pending.reason}
      data-next={pending.next}
      title={detail ? `${text}\n${detail}` : text}
      className={cx(
        'inline-flex min-w-0 max-w-full items-center gap-1.5 text-[13px] font-medium text-status-warning',
        compact ? 'whitespace-nowrap' : 'items-start',
        className,
      )}
    >
      <ClockIcon size={13} className={cx('shrink-0', !compact && 'mt-[3px]')} />
      <span className={cx('min-w-0', compact ? 'truncate' : 'break-words')} dir="auto">
        {text}
      </span>
    </span>
  );
}

/** A clock icon only (tree rows); the line is its tooltip. */
export function PendingIcon({ pending }: { pending: PendingNotification }) {
  const { t } = useTranslation();
  const now = useNow();
  const text = pendingText(t, pending, now);
  return (
    <span
      className="inline-flex shrink-0 text-status-warning"
      title={text}
      role="img"
      aria-label={text}
      data-testid="pending-icon"
    >
      <ClockIcon size={12} />
    </span>
  );
}

/** "Will be sent" of one held rule row: a ticking countdown, or why there is none. */
function ExpectedCell({ p }: { p: PendingNotification }) {
  const { t } = useTranslation();
  const now = useNow();
  const tail = pendingTail(p, now);
  return (
    <span className="text-status-warning" data-testid="pending-row-expected">
      {pendingTailText(t, tail) || t('pending.list.unknown')}
    </span>
  );
}

/** Sensor page: every held rule row (`GET /api/sensors/{id}` `pending_notifications`). */
export function PendingNotificationsCard({ items }: { items: RulePendingNotification[] }) {
  const { t } = useTranslation();
  const cols: DataColumn<RulePendingNotification>[] = [
    {
      id: 'rule',
      label: t('pending.list.rule'),
      minWidth: 140,
      title: (p) => p.rule_name,
      cell: (p) => <bdi dir="auto">{p.rule_name}</bdi>,
    },
    {
      id: 'reason',
      label: t('pending.list.reason'),
      minWidth: 180,
      wrap: true,
      cell: (p) => (
        <span>
          {t(`pending.reason.${p.reason}`)}
          {p.maintenance_window && (
            <span className="text-ink-muted">
              {' · '}
              <bdi dir="auto">{p.maintenance_window.name}</bdi>
            </span>
          )}
          {p.incident_id && (
            <>
              {' · '}
              <Link
                to={`/device-incidents/${p.incident_id}`}
                className="text-accent-ink hover:underline"
              >
                {t('di.number', { id: p.incident_id })}
              </Link>
            </>
          )}
        </span>
      ),
    },
    {
      id: 'since',
      label: t('pending.list.since'),
      width: 110,
      cell: (p) => <span className="num">{formatLogTime(p.since)}</span>,
    },
    {
      id: 'until',
      label: t('pending.list.until'),
      width: 110,
      cell: (p) => (
        <span className="num">
          {p.until ? (p.until_exact ? '' : '≥ ') + formatLogTime(p.until) : '—'}
        </span>
      ),
    },
    {
      id: 'next',
      label: t('pending.list.next'),
      minWidth: 150,
      wrap: true,
      cell: (p) => t(`pending.list.nextValue.${p.next}`),
    },
    {
      id: 'expected',
      label: t('pending.list.expected'),
      minWidth: 170,
      wrap: true,
      cell: (p) => <ExpectedCell p={p} />,
    },
  ];
  const layout = useDataTable('pending-notifications', cols);
  return (
    <Card
      title={t('pending.list.title')}
      bodyClassName="p-0"
      actions={<ColumnsMenu layout={layout} labelOf={(id) => labelOf(cols, id)} />}
    >
      <div data-testid="pending-notifications">
        <p className="m-0 px-[22px] pb-3 text-[13.5px] text-ink-muted">{t('pending.list.intro')}</p>
        <DataTable
          layout={layout}
          columns={layout.columns}
          rows={items}
          rowKey={(p) => `${p.rule_id}`}
          testId="pending-rows"
          cardsWhenNarrow
        />
      </div>
    </Card>
  );
}
