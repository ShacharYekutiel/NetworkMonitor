// [3] Pieces of the Flows page shared by the device and the [1.10.0] cloud scope: the big
// numbers, the traffic bars and the top lists.
import { Link } from 'react-router';
import { useTranslation } from 'react-i18next';
import type { FlowSeries, FlowTop, FlowTopItem } from '../../api/types3';
import { ShareBar } from '../kit';
import { Card, cx, Empty, ErrorBox, Loading } from '../ui';
import { formatShortTime } from '../../lib/format';
import { formatBits, formatBytes, formatCount, formatShare } from '../../lib/flows';
import type { PickTerm } from '../../lib/flowFilter';
import { FilterValue } from './FilterValue';

/** A big number with its unit small after it (prototype .big). */
export function BigStat({ label, text }: { label: string; text: string }) {
  const m = /^([-+]?[\d.,]+)\s*(.*)$/.exec(text);
  return (
    <div className="grid gap-1">
      <span className="text-[13px] text-ink-muted">{label}</span>
      <bdi dir="ltr" className="num text-[44px] font-semibold leading-none tracking-[-0.03em]">
        {m ? m[1] : text}
        {m?.[2] && (
          <small className="ms-1 text-[18px] font-medium tracking-normal text-ink-muted">
            {m[2]}
          </small>
        )}
      </bdi>
    </div>
  );
}

/**
 * Traffic over the range as flat bars (prototype "תעבורה": .bars, time left → right): the inbound
 * rate per bucket summed over every series, with five time labels under it.
 */
export function TrafficBars({
  series,
  boundary,
}: {
  series: FlowSeries;
  /** [1.10.0 search] the record retention boundary (records basis): drawn on the time axis */
  boundary?: { at: string; label: string } | null;
}) {
  const { t } = useTranslation();
  const sums = new Map<string, number>();
  for (const x of series.series)
    if (x.direction === 'in') for (const [tm, v] of x.points) sums.set(tm, (sums.get(tm) ?? 0) + v);
  const pts = [...sums.entries()].sort(([a], [b]) => (a < b ? -1 : 1));
  const max = Math.max(1, ...pts.map(([, v]) => v));
  const since = Date.parse(series.since);
  const until = Date.parse(series.until);
  const ticks = [0, 1, 2, 3, 4].map((i) => since + ((until - since) * i) / 4);
  const b = boundary ? Date.parse(boundary.at) : NaN;
  const bPct = b > since && b < until ? ((b - since) / (until - since)) * 100 : null;
  return (
    <div className="mt-5" data-testid="flows-bars">
      <div
        // `relative` only with a boundary: the device scope's bars stay exactly as before
        className={cx('flex h-[120px] items-end gap-[3px]', bPct !== null && 'relative')}
        dir="ltr"
        role="img"
        aria-label={t('flows.overTime')}
      >
        {bPct !== null && boundary && (
          <span
            className="pointer-events-none absolute inset-y-0 z-10 border-s-2 border-dashed border-status-warning"
            style={{ left: `${bPct}%` }}
            data-testid="flows-boundary"
            title={boundary.label}
          >
            <span className="absolute -top-1 start-1 whitespace-nowrap rounded bg-status-warning-soft px-1 text-[11px] text-status-warning">
              {boundary.label}
            </span>
          </span>
        )}
        {pts.map(([tm, v]) => (
          <i
            key={tm}
            title={`${formatShortTime(tm)} — ${formatBits(v)}`}
            className="min-h-[3px] flex-1 rounded-b-[2px] rounded-t-[4px] bg-[color-mix(in_srgb,var(--ink)_22%,transparent)]"
            style={{ height: `${(v / max) * 100}%` }}
          />
        ))}
      </div>
      <div dir="ltr" className="num mt-2.5 flex justify-between text-xs text-ink-subtle">
        {ticks.map((x, i) => (
          <span key={i}>
            {i === 4 ? t('flows.now') : formatShortTime(new Date(x).toISOString())}
          </span>
        ))}
      </div>
    </div>
  );
}

/**
 * A top list (prototype "מי מדבר הכי הרבה" / "אפליקציות" / "שיחות"): the name and its volume, a
 * share bar under the name. A table, so each value is a cell.
 */
export function TopTable<I extends FlowTopItem = FlowTopItem>({
  top,
  kind,
  labelOf,
  extra,
  pickOf,
}: {
  top: Omit<FlowTop, 'items'> & { items: I[] };
  kind: 'talkers' | 'apps' | 'conversations';
  /** [1.10.0] the row's name (cloud: "name (id)", Internet, …); default `label` */
  labelOf?: (x: I) => string;
  /** [1.10.0] a second line under the name (cloud: ENIs of a conversation) */
  extra?: (x: I) => React.ReactNode;
  /** [1.10.0 search] the filter terms a click on the row's name adds (cloud scope) */
  pickOf?: (x: I) => readonly PickTerm[] | null;
}) {
  const { t } = useTranslation();
  const max = Math.max(1, ...top.items.map((x) => x.bytes));
  const cell = 'border-b border-line py-2.5 align-top';
  return (
    <table className="w-full text-[14.5px] [&_tbody>tr:last-child>td]:border-b-0">
      <thead className="sr-only">
        <tr>
          <th>{t(`flows.col.${kind}`)}</th>
          <th>{t('flows.bytes')}</th>
        </tr>
      </thead>
      <tbody>
        {top.items.map((x) => (
          <tr key={x.key} title={`${formatCount(x.packets)} ${t('flows.packets')}`}>
            <td className={cx(cell, 'pe-3')}>
              <div className="grid gap-1.5">
                <span className="flex min-w-0 items-baseline gap-2">
                  <bdi dir="ltr" className="num min-w-0 truncate">
                    {pickOf ? (
                      <FilterValue terms={pickOf(x)}>{labelOf ? labelOf(x) : x.label}</FilterValue>
                    ) : labelOf ? (
                      labelOf(x)
                    ) : (
                      x.label
                    )}
                  </bdi>
                  {x.device_id ? (
                    <Link
                      to={`/devices/${x.device_id}`}
                      className="shrink-0 text-xs text-ink-muted hover:text-ink hover:underline"
                    >
                      {t('flows.device')}
                    </Link>
                  ) : null}
                </span>
                {extra?.(x)}
                <ShareBar pct={(x.bytes / max) * 100} />
              </div>
            </td>
            <td className={cx(cell, 'w-0 whitespace-nowrap text-end')}>
              <b className="num block font-medium">
                <bdi dir="ltr">{formatBytes(x.bytes)}</bdi>
              </b>
              <span className="num text-xs text-ink-subtle">{formatShare(x.share)}</span>
            </td>
          </tr>
        ))}
        {top.other_bytes > 0 && (
          <tr className="text-ink-muted">
            <td className={cell}>{t('flows.other')}</td>
            <td className={cx(cell, 'whitespace-nowrap text-end')}>
              <span className="num block">
                <bdi dir="ltr">{formatBytes(top.other_bytes)}</bdi>
              </span>
              <span className="num text-xs text-ink-subtle">
                {top.total_bytes ? formatShare(top.other_bytes / top.total_bytes) : ''}
              </span>
            </td>
          </tr>
        )}
      </tbody>
    </table>
  );
}

export function TopCard<I extends FlowTopItem = FlowTopItem>({
  title,
  q,
  kind,
  actions,
  children,
  testId,
  labelOf,
  extra,
  pickOf,
}: {
  title: string;
  q: { isLoading: boolean; error: unknown; data?: Omit<FlowTop, 'items'> & { items: I[] } };
  kind: 'talkers' | 'apps' | 'conversations';
  actions?: React.ReactNode;
  children?: React.ReactNode;
  testId: string;
  labelOf?: (x: I) => string;
  extra?: (x: I) => React.ReactNode;
  pickOf?: (x: I) => readonly PickTerm[] | null;
}) {
  const { t } = useTranslation();
  return (
    <Card title={title} actions={actions} bodyClassName="px-[22px] pb-3 pt-0">
      <div data-testid={testId}>
        {children}
        {q.isLoading && <Loading />}
        <ErrorBox error={q.error} />
        {q.data && !q.data.items.length && <Empty>{t('flows.noData')}</Empty>}
        {q.data && q.data.items.length > 0 && (
          <TopTable top={q.data} kind={kind} labelOf={labelOf} extra={extra} pickOf={pickOf} />
        )}
      </div>
    </Card>
  );
}
