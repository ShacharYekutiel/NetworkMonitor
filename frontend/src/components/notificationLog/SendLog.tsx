// [1.8.0] Send log (notifications page, at the bottom): every notification sent, failed or not sent
// with the reason, so an operator can tell "sent but never arrived" from "never sent". Filters live
// in the page URL (links from the channel / rule rows and the sensor / device pages), the view
// (hidden columns, sort; order and widths) in the account. New rows arrive over the WebSocket; while
// the user reads older rows they wait behind a "new entries" button instead of moving the list.
import { useEffect, useMemo, useRef, useState, type ReactNode } from 'react';
import { keepPreviousData, useQuery, useQueryClient } from '@tanstack/react-query';
import { Link, useLocation, useSearchParams } from 'react-router';
import { useTranslation } from 'react-i18next';
import {
  logEndpoints,
  qkLog,
  SEND_OUTCOMES,
  type NotificationLogCreated,
  type NotificationLogRow,
  type NotificationLogSummary,
  type SendOutcome,
} from '../../api/notificationLog';
import { endpoints, qk } from '../../api/endpoints';
import type { AlertRule, NotificationChannel } from '../../api/types';
import { isApiError } from '../../api/client';
import { useLiveMessages } from '../../hooks/live';
import { useTree } from '../../hooks/queries';
import { allDevices } from '../../lib/tree';
import { useAccountPref } from '../../hooks/prefs';
import {
  DEFAULT_LOG_VIEW,
  detailsText,
  detailText,
  durationText,
  errorClassText,
  isFiltered,
  LOG_ANCHOR,
  LOG_RANGES,
  logQuery,
  NO_FILTERS,
  normalizeLogView,
  parseLogFilters,
  reasonText,
  sortRows,
  storedLogView,
  summaryHours,
  whatText,
  writeLogFilters,
  type LogColumn,
  type LogFilters,
  type LogRange,
  type LogView,
} from '../../lib/notificationLog';
import { formatDateTime, formatLogTime } from '../../lib/format';
import { ChevronDownIcon, SendIcon, XIcon } from '../icons';
import { EmptyState, FilterChips, ToggleChip } from '../kit';
import { ColumnsMenu, DataTable, labelOf, useDataTable, type DataColumn } from '../kitTable';
import { Drawer } from '../Drawer';
import { Pagination } from '../Pagination';
import {
  Button,
  Card,
  cx,
  ErrorBox,
  Field,
  Input,
  KeyValue,
  Loading,
  Select,
  TAG,
  TAG_TONE,
} from '../ui';

const OUTCOME_TONE: Record<SendOutcome, keyof typeof TAG_TONE> = {
  sent: 'up',
  failed: 'down',
  skipped: 'warning',
};

export function OutcomeTag({ outcome }: { outcome: SendOutcome }) {
  const { t } = useTranslation();
  return (
    <span
      className={cx(TAG, TAG_TONE[OUTCOME_TONE[outcome] ?? 'neutral'])}
      data-testid="sendlog-outcome"
      data-outcome={outcome}
    >
      {t(`sendLog.outcome.${outcome}`, { defaultValue: outcome })}
    </span>
  );
}

/** A name that links while the thing still exists (a deleted one keeps its name, no link). */
function RefLink({
  to,
  testId,
  children,
}: {
  to: string | null;
  testId: string;
  children: string;
}) {
  if (!to)
    return (
      <bdi dir="auto" className="text-ink-muted" data-testid={testId}>
        {children}
      </bdi>
    );
  return (
    <Link
      to={to}
      className="text-ink hover:underline"
      onClick={(e) => e.stopPropagation()}
      data-testid={testId}
    >
      <bdi dir="auto">{children}</bdi>
    </Link>
  );
}

/** Device / sensor of a row as links ("core-sw › Ping"). */
// the rule of a row; a grouped / per-run message stands for several rules, listed in its detail
function ruleNames(r: NotificationLogRow): string | null {
  if (r.rule) return r.rule.name;
  const list = r.detail?.rules;
  if (!Array.isArray(list)) return null;
  const names = list
    .map((x) => (x && typeof x === 'object' ? (x as { name?: unknown }).name : null))
    .filter((n): n is string => typeof n === 'string' && n !== '');
  return names.length ? names.join(', ') : null;
}

function Target({ r }: { r: NotificationLogRow }) {
  if (!r.device && !r.sensor) return <span className="text-ink-subtle">—</span>;
  return (
    <span className="inline-flex min-w-0 flex-wrap items-center gap-x-1">
      {r.device && (
        <RefLink
          to={r.device.id != null ? `/devices/${r.device.id}` : null}
          testId="sendlog-device"
        >
          {r.device.name}
        </RefLink>
      )}
      {r.device && r.sensor && (
        <span aria-hidden="true" className="text-ink-subtle">
          ›
        </span>
      )}
      {r.sensor && (
        <RefLink
          to={r.sensor.id != null ? `/sensors/${r.sensor.id}` : null}
          testId="sendlog-sensor"
        >
          {r.sensor.name}
        </RefLink>
      )}
    </span>
  );
}

/** The details cell: transport result / error class + text / reason, in plain words. */
function DetailsCell({ r }: { r: NotificationLogRow }) {
  const { t } = useTranslation();
  if (r.outcome === 'failed')
    return (
      <span className="text-status-down" data-testid="sendlog-details">
        <b className="font-medium">
          {errorClassText(t, r.error_class) || t('sendLog.failedUnknown')}
        </b>
        {r.error && (
          <>
            {': '}
            <bdi dir="auto">{r.error}</bdi>
          </>
        )}
      </span>
    );
  return <span data-testid="sendlog-details">{detailsText(t, r)}</span>;
}

function SortHead({
  label,
  col,
  view,
  onSort,
}: {
  label: string;
  col: LogColumn;
  view: LogView;
  onSort: (col: LogColumn) => void;
}) {
  const { t } = useTranslation();
  const on = view.sort.col === col;
  return (
    <button
      type="button"
      onClick={() => onSort(col)}
      className="inline-flex max-w-full items-center gap-1 rounded text-start hover:text-ink"
      title={t('sendLog.sortBy', { name: label })}
      data-testid={`sendlog-sort-${col}`}
    >
      <span className="truncate">{label}</span>
      <ChevronDownIcon
        size={12}
        aria-hidden="true"
        className={cx(
          'shrink-0 transition-transform',
          on ? 'opacity-100' : 'opacity-0',
          on && view.sort.dir === 'asc' && 'rotate-180',
        )}
      />
    </button>
  );
}

function FilterPill({ children, onClear }: { children: ReactNode; onClear: () => void }) {
  const { t } = useTranslation();
  return (
    <span className="inline-flex h-8 items-center gap-1 rounded-full bg-accent-soft pe-1 ps-3 text-[13px] text-accent-ink">
      {children}
      <button
        type="button"
        onClick={onClear}
        aria-label={t('sendLog.removeFilter')}
        className="grid h-6 w-6 place-items-center rounded-full hover:bg-surface"
      >
        <XIcon size={12} />
      </button>
    </span>
  );
}

/** [backup-report] A run report row: how many devices, which ones, and why they failed. */
function RunReportDetail({ d }: { d: Record<string, unknown> }) {
  const { t } = useTranslation();
  const tree = useTree();
  const names = useMemo(
    () =>
      new Map(allDevices(tree.data?.groups ?? []).map(({ device }) => [device.id, device.name])),
    [tree.data],
  );
  const num = (v: unknown) => (typeof v === 'number' ? v : null);
  const count = num(d.device_count);
  const attempted = num(d.attempted);
  const ids = Array.isArray(d.device_ids) ? d.device_ids.filter((x) => typeof x === 'number') : [];
  const reasons =
    d.reasons && typeof d.reasons === 'object'
      ? Object.entries(d.reasons as Record<string, unknown>).filter(
          ([, n]) => typeof n === 'number',
        )
      : [];
  const shown = ids.slice(0, 30);
  const items: { k: ReactNode; v: ReactNode; testId?: string }[] = [];
  if (count != null)
    items.push({
      k: t('sendLog.run.devices'),
      v: attempted != null ? t('sendLog.run.devicesValue', { count, attempted }) : String(count),
      testId: 'sendlog-run-count',
    });
  if (num(d.run_id) != null) items.push({ k: t('sendLog.run.runId'), v: `#${d.run_id as number}` });
  return (
    <div className="space-y-3" data-testid="sendlog-run">
      {items.length > 0 && <KeyValue items={items} />}
      {shown.length > 0 && (
        <ul className="m-0 flex list-none flex-wrap gap-1.5 p-0" data-testid="sendlog-run-devices">
          {shown.map((id) => (
            <li key={id}>
              <Link
                to={`/devices/${id}`}
                className="inline-flex h-7 items-center rounded-full bg-chip px-3 text-[13px] text-ink hover:underline"
              >
                <bdi dir="auto">{names.get(id) ?? `#${id}`}</bdi>
              </Link>
            </li>
          ))}
          {ids.length > shown.length && (
            <li className="text-[13px] text-ink-muted">
              {t('sendLog.run.more', { n: ids.length - shown.length })}
            </li>
          )}
        </ul>
      )}
      {reasons.length > 0 && (
        <div>
          <div className="mb-1 text-[13px] text-ink-muted">{t('sendLog.run.reasons')}</div>
          <ul className="m-0 list-none space-y-1 p-0 text-[14px]" data-testid="sendlog-run-reasons">
            {reasons.map(([code, n]) => (
              <li key={code}>
                {t(`sendLog.run.reason.${code}`, { defaultValue: code })}{' '}
                <span className="num text-ink-muted">({n as number})</span>
              </li>
            ))}
          </ul>
        </div>
      )}
    </div>
  );
}

/** Everything about one row (the details panel). */
export function SendLogDetails({ r }: { r: NotificationLogRow }) {
  const { t } = useTranslation();
  const items: { k: ReactNode; v: ReactNode; testId?: string }[] = [
    { k: t('sendLog.col.time'), v: formatDateTime(r.time) },
    { k: t('sendLog.col.outcome'), v: <OutcomeTag outcome={r.outcome} /> },
    { k: t('sendLog.col.what'), v: whatText(t, r) },
    {
      k: t('sendLog.col.channel'),
      v: r.channel ? (
        <>
          <bdi dir="auto">{r.channel.name}</bdi>{' '}
          <span className="text-ink-muted">
            ({t(`channels.${r.channel.type}`, { defaultValue: r.channel.type })})
          </span>
        </>
      ) : (
        '—'
      ),
    },
    { k: t('sendLog.col.rule'), v: ruleNames(r) ? <bdi dir="auto">{ruleNames(r)}</bdi> : '—' },
    {
      k: t('sendLog.col.target'),
      v: <Target r={r} />,
    },
  ];
  if (r.severity)
    items.push({
      k: t('sendLog.severity'),
      v: t(`severity.level.${r.severity}`, { defaultValue: r.severity }),
    });
  if (r.outcome === 'skipped')
    items.push({
      k: t('sendLog.reasonLabel'),
      v: reasonText(t, r.reason) || t('sendLog.noReason'),
      testId: 'sendlog-detail-reason',
    });
  if (r.outcome === 'failed') {
    items.push({
      k: t('sendLog.errorClassLabel'),
      v: errorClassText(t, r.error_class) || t('sendLog.failedUnknown'),
      testId: 'sendlog-detail-errorclass',
    });
    if (r.reason) items.push({ k: t('sendLog.reasonLabel'), v: reasonText(t, r.reason) });
  }
  if (r.error)
    items.push({
      k: t('sendLog.errorLabel'),
      v: (
        <span dir="auto" className="whitespace-pre-wrap break-words text-status-down">
          {r.error}
        </span>
      ),
      testId: 'sendlog-detail-error',
    });
  if (r.transport_status)
    items.push({
      k: t('sendLog.transport'),
      v: <bdi dir="ltr">{r.transport_status}</bdi>,
      testId: 'sendlog-detail-transport',
    });
  if (r.duration_ms != null)
    items.push({ k: t('sendLog.duration'), v: durationText(t, r.duration_ms) });
  if (r.attempt != null)
    items.push({ k: t('sendLog.attempt'), v: <span className="num">{r.attempt}</span> });
  if (r.will_retry != null)
    items.push({
      k: t('sendLog.willRetry'),
      v: r.will_retry ? t('common.yes') : t('common.no'),
      testId: 'sendlog-detail-retry',
    });
  if (r.incident_id != null)
    items.push({
      k: t('sendLog.incident'),
      v: (
        <Link
          to={`/device-incidents/${r.incident_id}`}
          className="font-medium text-accent-ink hover:underline"
          data-testid="sendlog-incident-link"
        >
          {t('di.number', { id: r.incident_id })}
        </Link>
      ),
    });
  const runReport = r.stage.startsWith('backup_run_') && !!r.detail;
  const detail = runReport ? '' : detailText(r.detail);
  return (
    <div className="space-y-4" data-testid="sendlog-detail">
      <KeyValue items={items} />
      {runReport && <RunReportDetail d={r.detail!} />}
      {detail && (
        <div>
          <div className="mb-1 text-[13px] text-ink-muted">{t('sendLog.more')}</div>
          <pre
            dir="auto"
            className="m-0 max-h-72 overflow-auto whitespace-pre-wrap break-words rounded-lg bg-chip p-3 text-xs"
          >
            {detail}
          </pre>
        </div>
      )}
    </div>
  );
}

/** Counts of each outcome for the toggles: the channel's own when one channel is chosen. */
function outcomeCounts(
  s: NotificationLogSummary | undefined,
  channelId: number | undefined,
): Partial<Record<SendOutcome, number>> {
  if (!s) return {};
  if (channelId) {
    const c = s.channels?.find((x) => x.channel?.id === channelId);
    return c ? { sent: c.sent, failed: c.failed, skipped: c.skipped } : {};
  }
  return s.counts ?? {};
}

/** How many rows of a write batch may belong to the filtered view (an upper bound). */
function freshCount(d: NotificationLogCreated, f: LogFilters): number {
  if (f.channelId && d.channel_ids && !d.channel_ids.includes(f.channelId)) return 0;
  if (!f.outcomes.length) return d.count ?? 0;
  return f.outcomes.reduce((n, o) => n + (d.outcomes?.[o] ?? 0), 0);
}

/** True while the top of `el` (the log's newest rows) is on screen or below it. */
function topInView(el: HTMLElement | null): boolean {
  if (!el) return true;
  return el.getBoundingClientRect().top >= 0;
}

export function SendLogSection({
  channels,
  rules,
}: {
  channels: NotificationChannel[];
  rules: AlertRule[];
}) {
  const { t, i18n } = useTranslation();
  const qc = useQueryClient();
  const location = useLocation();
  const [params, setParams] = useSearchParams();
  const filters = parseLogFilters(params);
  const [qText, setQText] = useState(filters.q);
  const [open, setOpen] = useState<NotificationLogRow | null>(null);
  const [fresh, setFresh] = useState(0);
  const sectionRef = useRef<HTMLElement>(null);
  const listRef = useRef<HTMLDivElement>(null);

  const set = (patch: Partial<LogFilters>) => {
    const next = { ...filters, page: 1, ...patch };
    setParams(writeLogFilters(params, next), { replace: true, preventScrollReset: true });
  };
  // every filter back to its default: outcome, channel, rule, device, sensor, text, range, page
  // (not a merge with the current filters: absent keys would keep their old values)
  const clearAll = () => {
    setQText('');
    setParams(writeLogFilters(params, NO_FILTERS), { replace: true, preventScrollReset: true });
  };

  // the search box applies after a short pause
  useEffect(() => setQText(filters.q), [filters.q]);
  useEffect(() => {
    if (qText === filters.q) return;
    const h = setTimeout(() => set({ q: qText }), 350);
    return () => clearTimeout(h);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [qText]);

  // the window ends "now", so it moves along: the key changes once a minute at most
  const [now, setNow] = useState(() => Date.now());
  const paramKey = params.toString();
  const query = useMemo(
    () => logQuery(parseLogFilters(new URLSearchParams(paramKey)), now),
    [paramKey, now],
  );
  const list = useQuery({
    queryKey: qkLog.list(query),
    queryFn: () => logEndpoints.list(query),
    placeholderData: keepPreviousData,
  });
  const hours = summaryHours(filters, now);
  const summary = useQuery({
    queryKey: qkLog.summary({ hours }),
    queryFn: () => logEndpoints.summary({ hours }),
    retry: false,
  });
  const empty = !!list.data && list.data.total === 0;
  // is there anything at all (to tell "nothing yet" from "nothing for this filter")?
  const any = useQuery({
    queryKey: qkLog.list({ page_size: 1 }),
    queryFn: () => logEndpoints.list({ page: 1, page_size: 1 }),
    enabled: empty,
  });

  // [live] a new row: shown at once while the newest rows are in view, else counted
  useLiveMessages(['notification_log.created'], (m) => {
    if (m.type !== 'notification_log.created') return;
    void qc.invalidateQueries({ queryKey: ['notification-log', 'summary'] });
    void qc.invalidateQueries({ queryKey: qk.channels });
    if (filters.page === 1 && topInView(listRef.current)) refresh();
    else setFresh((n) => n + freshCount(m.data, filters));
  });
  const refresh = () => {
    setNow(Date.now());
    void qc.invalidateQueries({ queryKey: ['notification-log', 'list'] });
  };
  const showFresh = () => {
    setFresh(0);
    if (filters.page !== 1) set({});
    refresh();
    listRef.current?.scrollIntoView({ block: 'start', behavior: 'smooth' });
  };

  // a link to "#send-log" (channel / rule rows, sensor / device pages): bring the log into view
  useEffect(() => {
    if (location.hash !== `#${LOG_ANCHOR}`) return;
    const h = setTimeout(
      () => sectionRef.current?.scrollIntoView({ block: 'start', behavior: 'smooth' }),
      50,
    );
    return () => clearTimeout(h);
  }, [location.hash, location.search, location.key]);

  // view preference: hidden columns and sort (account), order and widths (table.notification-log)
  const [view, setView] = useAccountPref<LogView>('notification_log.view', DEFAULT_LOG_VIEW, {
    normalize: normalizeLogView,
    toStored: storedLogView,
  });
  const onSort = (col: LogColumn) =>
    setView((v) => ({
      ...v,
      sort:
        v.sort.col === col
          ? { col, dir: v.sort.dir === 'asc' ? 'desc' : 'asc' }
          : { col, dir: col === 'time' ? 'desc' : 'asc' },
    }));

  const ariaSort = (col: LogColumn) =>
    view.sort.col === col ? (view.sort.dir === 'asc' ? 'ascending' : 'descending') : 'none';
  const head = (col: LogColumn, label: string) => ({
    label,
    head: <SortHead label={label} col={col} view={view} onSort={onSort} />,
    sort: ariaSort(col) as 'ascending' | 'descending' | 'none',
  });
  const cols: DataColumn<NotificationLogRow>[] = [
    {
      id: 'time',
      ...head('time', t('sendLog.col.time')),
      width: 100,
      title: (r) => formatDateTime(r.time),
      cell: (r) => (
        <time dateTime={r.time} className="num" data-testid="sendlog-time">
          {formatLogTime(r.time)}
        </time>
      ),
    },
    {
      id: 'outcome',
      ...head('outcome', t('sendLog.col.outcome')),
      width: 100,
      cell: (r) => <OutcomeTag outcome={r.outcome} />,
    },
    {
      id: 'channel',
      ...head('channel', t('sendLog.col.channel')),
      width: 140,
      title: (r) => r.channel?.name,
      cell: (r) =>
        r.channel ? (
          <bdi dir="auto" data-testid="sendlog-channel">
            {r.channel.name}
          </bdi>
        ) : (
          <span className="text-ink-subtle">—</span>
        ),
    },
    {
      id: 'rule',
      ...head('rule', t('sendLog.col.rule')),
      width: 140,
      title: (r) => ruleNames(r) ?? undefined,
      cell: (r) =>
        ruleNames(r) ? (
          <bdi dir="auto" data-testid="sendlog-rule">
            {ruleNames(r)}
          </bdi>
        ) : (
          <span className="text-ink-subtle">—</span>
        ),
    },
    {
      id: 'target',
      ...head('target', t('sendLog.col.target')),
      width: 170,
      title: (r) => [r.device?.name, r.sensor?.name].filter(Boolean).join(' › ') || undefined,
      cell: (r) => <Target r={r} />,
    },
    {
      id: 'what',
      ...head('what', t('sendLog.col.what')),
      width: 160,
      title: (r) => whatText(t, r),
      cell: (r) => <span data-testid="sendlog-what">{whatText(t, r)}</span>,
    },
    {
      id: 'details',
      ...head('details', t('sendLog.col.details')),
      minWidth: 180,
      title: (r) => detailsText(t, r),
      cell: (r) => <DetailsCell r={r} />,
    },
    {
      id: 'actions',
      label: t('sendLog.col.actions'),
      pin: 'end',
      fixed: true,
      width: 96,
      cell: (r) => (
        <Button
          size="sm"
          variant="ghost"
          onClick={(e) => {
            e.stopPropagation();
            setOpen(r);
          }}
          aria-label={t('sendLog.openDetails', { time: formatDateTime(r.time) })}
          data-testid="sendlog-open"
        >
          {t('sendLog.details')}
        </Button>
      ),
    },
  ];
  const layout = useDataTable('notification-log', cols);
  const shown = layout.columns.filter((c) => !view.hidden.includes(c.id as LogColumn));
  const rows = useMemo(
    () => sortRows(t, list.data?.items ?? [], view.sort, i18n.language),
    [list.data, view.sort, t, i18n.language],
  );

  // the summary counts per outcome (all, or one channel) over "the last N hours": no counts for a
  // custom range or a filter it cannot apply (rule, device, sensor, text), so they never mislead
  const summarizable =
    filters.range !== 'custom' &&
    !filters.ruleId &&
    !filters.deviceId &&
    !filters.sensorId &&
    !filters.q.trim();
  const counts = summarizable ? outcomeCounts(summary.data, filters.channelId) : {};
  const allOutcomes = !filters.outcomes.length;
  const toggleOutcome = (o: SendOutcome, on: boolean) => {
    const cur = allOutcomes ? SEND_OUTCOMES : filters.outcomes;
    const next = on ? [...new Set([...cur, o])] : cur.filter((x) => x !== o);
    // none left reads as "all" (an empty log for no outcome helps nobody)
    set({ outcomes: next.length === SEND_OUTCOMES.length ? [] : next });
  };

  const deviceName =
    filters.deviceId &&
    (list.data?.items.find((r) => r.device?.id === filters.deviceId)?.device?.name ??
      qc.getQueryData<{ name: string }>(qk.device(filters.deviceId))?.name);
  const sensorName =
    filters.sensorId &&
    (list.data?.items.find((r) => r.sensor?.id === filters.sensorId)?.sensor?.name ??
      qc.getQueryData<{ name: string }>(qk.sensor(filters.sensorId))?.name);
  const deviceQ = useQuery({
    queryKey: qk.device(filters.deviceId ?? 0),
    queryFn: () => endpoints.device(filters.deviceId!),
    enabled: !!filters.deviceId && !deviceName,
    retry: false,
  });
  const sensorQ = useQuery({
    queryKey: qk.sensor(filters.sensorId ?? 0),
    queryFn: () => endpoints.sensor(filters.sensorId!),
    enabled: !!filters.sensorId && !sensorName,
    retry: false,
  });

  // a viewer (or an older server) that may not read the log: the section is not shown
  if (isApiError(list.error) && (list.error.status === 403 || list.error.status === 404))
    return null;

  const filtered = isFiltered(filters);
  return (
    <section
      ref={sectionRef}
      id={LOG_ANCHOR}
      aria-labelledby="nt-sendlog"
      data-testid="send-log"
      className="scroll-mt-20"
    >
      {/* the tab names the panel; the heading stays for screen-reader navigation */}
      <h2 id="nt-sendlog" className="sr-only">
        {t('sendLog.title')}
      </h2>
      <p className="mb-4 mt-0 max-w-3xl text-[13.5px] text-ink-muted" data-testid="sendlog-intro">
        {t('sendLog.intro')}
      </p>

      {/* filters */}
      <div className="mb-3 flex flex-wrap items-center gap-2" data-testid="sendlog-filters">
        <div
          role="group"
          aria-label={t('sendLog.filter.outcome')}
          className="flex flex-wrap gap-2"
          data-testid="sendlog-filter-outcome"
        >
          {SEND_OUTCOMES.map((o) => (
            <ToggleChip
              key={o}
              checked={allOutcomes || filters.outcomes.includes(o)}
              onChange={(on) => toggleOutcome(o, on)}
              label={
                <span data-testid={`sendlog-toggle-${o}`}>
                  {t(`sendLog.outcome.${o}`)}
                  {counts[o] !== undefined && (
                    <span className="num ms-1.5 opacity-80" data-testid={`sendlog-count-${o}`}>
                      {counts[o]}
                    </span>
                  )}
                </span>
              }
            />
          ))}
        </div>
        <FilterChips
          label={t('sendLog.filter.range')}
          testId="sendlog-filter-range"
          className="ms-auto"
          value={filters.range}
          onChange={(v: LogRange) => set({ range: v })}
          options={LOG_RANGES.map((r) => ({ value: r, label: t(`sendLog.range.${r}`) }))}
        />
      </div>
      <div className="mb-3 grid grid-cols-1 gap-3 sm:grid-cols-2 lg:grid-cols-4">
        <Field label={t('sendLog.col.channel')}>
          <Select
            value={filters.channelId ?? ''}
            onChange={(e) => set({ channelId: Number(e.target.value) || undefined })}
            data-testid="sendlog-filter-channel"
          >
            <option value="">{t('common.all')}</option>
            {channels.map((c) => (
              <option key={c.id} value={c.id}>
                {c.name}
              </option>
            ))}
          </Select>
        </Field>
        <Field label={t('sendLog.col.rule')}>
          <Select
            value={filters.ruleId ?? ''}
            onChange={(e) => set({ ruleId: Number(e.target.value) || undefined })}
            data-testid="sendlog-filter-rule"
          >
            <option value="">{t('common.all')}</option>
            {rules.map((r) => (
              <option key={r.id} value={r.id}>
                {r.name}
              </option>
            ))}
          </Select>
        </Field>
        <Field label={t('sendLog.filter.search')} className="lg:col-span-2">
          <Input
            type="search"
            value={qText}
            onChange={(e) => setQText(e.target.value)}
            placeholder={t('sendLog.filter.searchHint')}
            data-testid="sendlog-filter-q"
          />
        </Field>
        {filters.range === 'custom' && (
          <>
            <Field label={t('sendLog.filter.from')}>
              <Input
                type="datetime-local"
                value={filters.from}
                onChange={(e) => set({ from: e.target.value })}
                data-testid="sendlog-filter-from"
              />
            </Field>
            <Field label={t('sendLog.filter.to')}>
              <Input
                type="datetime-local"
                value={filters.to}
                onChange={(e) => set({ to: e.target.value })}
                data-testid="sendlog-filter-to"
              />
            </Field>
          </>
        )}
      </div>
      {(filters.deviceId || filters.sensorId || filtered) && (
        <div className="mb-3 flex flex-wrap items-center gap-2">
          {filters.deviceId && (
            <FilterPill onClear={() => set({ deviceId: undefined })}>
              <span data-testid="sendlog-filter-device">
                {t('sendLog.filter.device', {
                  name: `⁨${deviceName || deviceQ.data?.name || `#${filters.deviceId}`}⁩`,
                })}
              </span>
            </FilterPill>
          )}
          {filters.sensorId && (
            <FilterPill onClear={() => set({ sensorId: undefined })}>
              <span data-testid="sendlog-filter-sensor">
                {t('sendLog.filter.sensor', {
                  name: `⁨${sensorName || sensorQ.data?.name || `#${filters.sensorId}`}⁩`,
                })}
              </span>
            </FilterPill>
          )}
          {filtered && (
            <button
              type="button"
              onClick={() => {
                clearAll();
              }}
              className="ms-auto text-[13px] font-medium text-accent-ink hover:underline"
              data-testid="sendlog-clear"
            >
              {t('common.clearFilters')}
            </button>
          )}
        </div>
      )}

      <div ref={listRef} className="scroll-mt-20">
        <Card
          bodyClassName="p-0"
          title={
            <span className="text-[14px] font-medium text-ink-muted" aria-live="polite">
              {list.data ? t('sendLog.total', { count: list.data.total }) : ''}
            </span>
          }
          actions={
            <>
              {fresh > 0 && (
                <Button size="sm" variant="primary" onClick={showFresh} data-testid="sendlog-fresh">
                  {t('sendLog.fresh', { count: fresh })}
                </Button>
              )}
              <ColumnsMenu
                layout={layout}
                labelOf={(id) => labelOf(cols, id)}
                visible={(id) => !view.hidden.includes(id as LogColumn)}
                onVisible={(id, on) =>
                  setView((v) => ({
                    ...v,
                    hidden: on
                      ? v.hidden.filter((x) => x !== id)
                      : [...new Set([...v.hidden, id as LogColumn])],
                  }))
                }
                onReset={() => setView(DEFAULT_LOG_VIEW)}
                testId="sendlog-columns"
              />
            </>
          }
        >
          {list.isLoading && <Loading />}
          <ErrorBox error={list.error} className="m-3" />
          {empty &&
            (any.data && any.data.total === 0 ? (
              <EmptyState icon={SendIcon} title={t('sendLog.emptyAll')}>
                <span data-testid="sendlog-empty-all">{t('sendLog.emptyAllHint')}</span>
              </EmptyState>
            ) : any.data ? (
              <EmptyState
                icon={SendIcon}
                title={t('sendLog.emptyFilter')}
                actions={
                  filtered ? (
                    <Button
                      onClick={() => {
                        clearAll();
                      }}
                    >
                      {t('common.clearFilters')}
                    </Button>
                  ) : undefined
                }
              >
                <span data-testid="sendlog-empty-filter">
                  {t('sendLog.emptyFilterHint', { range: t(`sendLog.range.${filters.range}`) })}
                </span>
              </EmptyState>
            ) : (
              <Loading />
            ))}
          {rows.length > 0 && (
            <DataTable
              layout={layout}
              columns={shown}
              rows={rows}
              rowKey={(r) => r.id}
              testId="sendlog"
              cardsWhenNarrow
              rowProps={(r) => ({
                'data-testid': 'sendlog-row',
                'data-row-id': r.id,
                'data-outcome': r.outcome,
                className: 'cursor-pointer',
                onClick: (e: React.MouseEvent) => {
                  if ((e.target as Element).closest('a, button')) return;
                  setOpen(r);
                },
              })}
            />
          )}
          {list.data && list.data.total > list.data.page_size && (
            <Pagination
              page={list.data.page}
              pageSize={list.data.page_size}
              total={list.data.total}
              onPage={(p) => {
                set({ page: p });
                if (p === 1) setFresh(0);
              }}
            />
          )}
        </Card>
      </div>

      <Drawer
        open={!!open}
        onClose={() => setOpen(null)}
        testId="sendlog-drawer"
        title={open ? `${t(`sendLog.outcome.${open.outcome}`)} · ${whatText(t, open)}` : ''}
      >
        {open && <SendLogDetails r={open} />}
      </Drawer>
    </section>
  );
}
