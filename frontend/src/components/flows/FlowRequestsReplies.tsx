// [1.10.0 search] Requests vs replies (architecture § 15.2.28 / 15.2.29, the scope doc's "3343
// case"): shown above the records table when the filter narrows to one port or one conversation
// (`FilterInfo.rr.eligible`). Two lines over time (requests / replies, labelled with their direction),
// red windows where the answered share of the request packets is under the threshold, grey hatched
// windows where AWS wrote NODATA / SKIPDATA (missing data, never red), a lighter band where AWS has
// not delivered both directions yet, and the TCP SYN-without-SYN-ACK markers when the format has
// TCP flags. Every state is colour + glyph + word; the windows are also listed as buttons, and a
// click (chart or list) opens the records of that window (custom range, requests and replies).
import { useId, useMemo, type ReactNode } from 'react';
import { keepPreviousData, useQuery } from '@tanstack/react-query';
import { useTranslation } from 'react-i18next';
import { endpointsFlowLogs, qkFlowLogs } from '../../api/endpointsFlowLogs';
import type { RrPoint, RrSeries } from '../../api/types';
import { formatDateTime, formatShortTime } from '../../lib/format';
import { formatCount } from '../../lib/flows';
import { ClockIcon } from '../icons';
import { HelpTip } from '../HelpTip';
import { StatusGlyph } from '../Status';
import { Button, Card, cx, ErrorBox, Loading, TAG, TAG_TONE } from '../ui';

const PROTO: Record<number, string> = { 1: 'icmp', 6: 'tcp', 17: 'udp', 58: 'icmpv6' };

export type RrWindow = { start: string; end: string };

/** Consecutive points matching `pick` merged into windows [start, end). */
export function runsOf(
  points: RrPoint[],
  bucketS: number,
  pick: (p: RrPoint) => boolean,
): (RrWindow & { points: RrPoint[] })[] {
  const out: (RrWindow & { points: RrPoint[] })[] = [];
  const step = bucketS * 1000;
  for (const p of points) {
    if (!pick(p)) continue;
    const s = Date.parse(p.t);
    const last = out[out.length - 1];
    if (last && Date.parse(last.end) === s) {
      last.end = new Date(s + step).toISOString();
      last.points.push(p);
    } else out.push({ start: p.t, end: new Date(s + step).toISOString(), points: [p] });
  }
  return out;
}

function windowText(w: RrWindow) {
  return `${formatDateTime(w.start)} – ${formatShortTime(w.end)}`;
}

/** The SVG chart: state bands per bucket (clickable), two lines, SYN markers. */
function RrChart({
  s,
  labels,
  onOpen,
}: {
  s: RrSeries;
  labels: { req: string; rep: string };
  onOpen: (w: RrWindow) => void;
}) {
  const { t } = useTranslation();
  const hatch = useId().replace(/:/g, '');
  const pts = s.points;
  const n = Math.max(1, pts.length);
  const max = Math.max(1, ...pts.map((p) => Math.max(p.req_packets, p.rep_packets)));
  const W = 1000;
  const H = 200;
  const x = (i: number) => ((i + 0.5) / n) * W;
  const y = (v: number) => H - (v / max) * (H - 8);
  const line = (k: 'req_packets' | 'rep_packets') =>
    pts.map((p, i) => `${x(i).toFixed(1)},${y(p[k]).toFixed(1)}`).join(' ');
  const since = Date.parse(s.since);
  const until = Date.parse(s.until);
  const ticks = [0, 1, 2, 3, 4].map((i) => since + ((until - since) * i) / 4);
  const tip = (p: RrPoint) =>
    [
      formatDateTime(p.t),
      `${labels.req}: ${formatCount(p.req_packets)} · ${labels.rep}: ${formatCount(p.rep_packets)}`,
      p.ratio !== null && p.state !== 'missing' && p.state !== 'pending'
        ? t('awsFlow.rr.red', {
            req: formatCount(p.req_packets),
            rep: formatCount(p.rep_packets),
            pct: Math.floor(p.ratio * 100),
          })
        : null,
      p.state === 'missing'
        ? t('awsFlow.rr.missing', { status: (p.missing ?? 'nodata').toUpperCase() })
        : null,
      p.state === 'pending' ? t('awsFlow.rr.pending') : null,
      p.syn_unanswered ? t('awsFlow.rr.syn', { n: formatCount(p.syn_unanswered) }) : null,
    ]
      .filter(Boolean)
      .join('\n');
  return (
    <div>
      <div className="relative" dir="ltr">
        <span className="absolute start-0 top-0 text-[11px] text-ink-subtle tabular-nums">
          {formatCount(max)}
        </span>
        <svg
          viewBox={`0 0 ${W} ${H}`}
          preserveAspectRatio="none"
          className="block h-48 w-full"
          role="img"
          aria-label={t('awsFlow.rr.chartLabel', { req: labels.req, rep: labels.rep })}
          data-testid="rr-chart"
        >
          <defs>
            <pattern
              id={hatch}
              width="8"
              height="8"
              patternUnits="userSpaceOnUse"
              patternTransform="rotate(45)"
            >
              <rect width="8" height="8" className="fill-surface-sunken" />
              <line x1="0" y1="0" x2="0" y2="8" className="stroke-ink-subtle" strokeWidth="2" />
            </pattern>
          </defs>
          {pts.map((p, i) => {
            const band =
              p.state === 'red'
                ? 'fill-status-down-soft'
                : p.state === 'pending'
                  ? 'fill-surface-sunken opacity-60'
                  : p.state === 'missing'
                    ? ''
                    : 'fill-transparent';
            return (
              <rect
                key={p.t}
                x={(i / n) * W}
                y={0}
                width={W / n}
                height={H}
                className={cx(band, 'cursor-pointer hover:opacity-80')}
                fill={p.state === 'missing' ? `url(#${hatch})` : undefined}
                data-rr-state={p.state}
                data-t={p.t}
                onClick={() =>
                  onOpen({
                    start: p.t,
                    end: new Date(Date.parse(p.t) + s.bucket_s * 1000).toISOString(),
                  })
                }
              >
                <title>{tip(p)}</title>
              </rect>
            );
          })}
          <polyline
            points={line('req_packets')}
            fill="none"
            className="stroke-chart-1"
            strokeWidth={2}
            vectorEffect="non-scaling-stroke"
            data-testid="rr-line-req"
          />
          <polyline
            points={line('rep_packets')}
            fill="none"
            className="stroke-chart-2"
            strokeWidth={2}
            strokeDasharray="6 3"
            vectorEffect="non-scaling-stroke"
            data-testid="rr-line-rep"
          />
          {s.tcp_flags &&
            pts.map((p, i) =>
              p.syn_unanswered ? (
                <path
                  key={`syn-${p.t}`}
                  d={`M ${x(i) - 6} ${H - 2} L ${x(i)} ${H - 14} L ${x(i) + 6} ${H - 2} Z`}
                  className="fill-status-warning"
                  data-rr-syn={p.t}
                >
                  <title>{t('awsFlow.rr.syn', { n: formatCount(p.syn_unanswered) })}</title>
                </path>
              ) : null,
            )}
        </svg>
      </div>
      <div dir="ltr" className="num mt-1.5 flex justify-between text-xs text-ink-subtle">
        {ticks.map((v, i) => (
          <span key={i}>{formatShortTime(new Date(v).toISOString())}</span>
        ))}
      </div>
    </div>
  );
}

function Legend({ labels, tcp }: { labels: { req: string; rep: string }; tcp: boolean }) {
  const { t } = useTranslation();
  const uid = useId().replace(/:/g, '');
  const item = (sw: ReactNode, text: string, key: string, help?: string) => (
    <li key={key} className="inline-flex items-center gap-1.5" data-legend={key}>
      {sw}
      <span id={`rr-${key}-${uid}`}>{text}</span>
      {help && <HelpTip helpKey={help} fieldId={`rr-${key}-${uid}`} label={text} />}
    </li>
  );
  return (
    <ul className="flex flex-wrap gap-x-4 gap-y-1 text-xs text-ink-muted" data-testid="rr-legend">
      {item(<span className="inline-block h-0.5 w-5 bg-chart-1" />, labels.req, 'req')}
      {item(
        <span className="inline-block w-5 border-t-2 border-dashed border-chart-2" />,
        labels.rep,
        'rep',
      )}
      {item(
        <span className={cx(TAG, TAG_TONE.down, '!h-5 !px-1')}>
          <StatusGlyph status="down" size={10} />
        </span>,
        t('awsFlow.rr.legendRed'),
        'red',
        'help.flowsRr.red',
      )}
      {item(
        <span className={cx(TAG, TAG_TONE.neutral, '!h-5 !px-1')}>
          <StatusGlyph status="unknown" size={10} />
        </span>,
        t('awsFlow.rr.legendMissing'),
        'missing',
        'help.flowsRr.missing',
      )}
      {item(
        <span className={cx(TAG, TAG_TONE.neutral, '!h-5 !px-1')}>
          <ClockIcon size={10} />
        </span>,
        t('awsFlow.rr.pending'),
        'pending',
        'help.flowsRr.pending',
      )}
      {tcp &&
        item(
          <span className={cx(TAG, TAG_TONE.warning, '!h-5 !px-1')}>▲</span>,
          t('awsFlow.rr.legendSyn'),
          'syn',
          'help.flowsRr.syn',
        )}
    </ul>
  );
}

/** A short hint how to get the chart (a records filter that is not narrow enough). */
export function RrHint() {
  const { t } = useTranslation();
  return (
    <p className="text-xs text-ink-muted" data-testid="rr-hint">
      {t('awsFlow.rr.hint')}
    </p>
  );
}

export function FlowRequestsReplies({
  filter,
  since,
  until,
  orientation,
  setOrientation,
  onOpen,
  onOpenLimits,
}: {
  filter: string;
  since: string;
  until: string;
  /** the URL's `rr` (null: auto) */
  orientation: 'in' | 'out' | null;
  setOrientation: (o: 'in' | 'out') => void;
  /** open the records of a window */
  onOpen: (w: RrWindow) => void;
  onOpenLimits: () => void;
}) {
  const { t } = useTranslation();
  const uid = useId().replace(/:/g, '');
  const titleId = `rr-title-${uid}`;
  const swapId = `rr-swap-${uid}`;
  const rq = { filter, since, until, orientation: orientation ?? ('auto' as const) };
  const q = useQuery({
    queryKey: qkFlowLogs.rr(rq),
    queryFn: () => endpointsFlowLogs.rr(rq),
    placeholderData: keepPreviousData,
    retry: false,
  });
  const s = q.data;
  const dir = s?.orientation ?? orientation ?? 'in';
  const other = dir === 'in' ? 'out' : 'in';
  const labels = {
    req: t('awsFlow.rr.requests', { dir }),
    rep: t('awsFlow.rr.replies', { dir: other }),
  };
  const missing = useMemo(
    () => (s ? runsOf(s.points, s.bucket_s, (p) => p.state === 'missing') : []),
    [s],
  );
  const syn = useMemo(
    () => (s?.tcp_flags ? runsOf(s.points, s.bucket_s, (p) => !!p.syn_unanswered) : []),
    [s],
  );
  const proto = s?.service.protocol ?? null;
  const any = !!s?.points.some((p) => p.req_packets > 0 || p.rep_packets > 0);
  return (
    <div data-testid="flow-rr">
      <Card
        title={
          <span className="inline-flex items-center gap-1.5">
            <span id={titleId}>{t('awsFlow.rr.title')}</span>
            <HelpTip helpKey="help.flowsRr.title" fieldId={titleId} label={t('awsFlow.rr.title')} />
          </span>
        }
        actions={
          <>
            <Button
              id={swapId}
              size="sm"
              variant="ghost"
              onClick={() => setOrientation(other)}
              data-testid="rr-swap"
              title={t('awsFlow.rr.swapHint')}
            >
              {t('awsFlow.rr.swap', { dir: other })}
            </Button>
            <HelpTip
              helpKey="help.flowsRr.orientation"
              fieldId={swapId}
              label={t('awsFlow.rr.swapHint')}
            />
          </>
        }
      >
        <div className="space-y-3" data-testid="rr-body">
          {q.isLoading && <Loading />}
          <ErrorBox error={q.error} />
          {s && (
            <>
              <p className="text-xs text-ink-muted" data-testid="rr-side">
                {t('awsFlow.rr.side', {
                  dir: t(`awsFlow.records.dir.${dir}`),
                  port: s.service.port ?? '—',
                  proto: proto === null ? '' : ` ${PROTO[proto] ?? proto}`,
                })}{' '}
                {t(`awsFlow.rr.source.${s.orientation_source}`)}{' '}
                {t(s.window_s === 600 ? 'awsFlow.rr.windows10' : 'awsFlow.rr.windows1', {
                  pct: s.threshold_pct,
                  min: s.min_requests,
                })}{' '}
                <button
                  type="button"
                  className="text-accent-ink hover:underline"
                  onClick={onOpenLimits}
                  data-testid="rr-limits-link"
                >
                  {t('awsFlow.limitsPanel.title')}
                </button>
              </p>
              {s.clipped && (
                <p className="text-xs text-status-warning" data-testid="rr-clipped">
                  {t('awsFlow.search.recordsFrom', { time: formatDateTime(s.records_since) })}
                </p>
              )}
              <Legend labels={labels} tcp={s.tcp_flags} />
              {any ? (
                <RrChart s={s} labels={labels} onOpen={onOpen} />
              ) : (
                <p className="text-sm text-ink-muted" data-testid="rr-empty">
                  {t('awsFlow.rr.empty')}
                </p>
              )}
              <ul className="space-y-1.5 text-sm" data-testid="rr-windows">
                {s.spans.map((w) => (
                  <li key={`red-${w.start}`}>
                    <button
                      type="button"
                      className="flex w-full flex-wrap items-center gap-x-2 gap-y-0.5 rounded-md px-1 py-1 text-start hover:bg-chip"
                      onClick={() => onOpen(w)}
                      data-rr-span={w.start}
                      data-testid="rr-span"
                    >
                      <span className={cx(TAG, TAG_TONE.down)}>
                        <StatusGlyph status="down" size={11} />
                        {t('awsFlow.rr.legendRed')}
                      </span>
                      <bdi dir="ltr" className="text-xs text-ink-muted">
                        {windowText(w)}
                      </bdi>
                      <span className="font-medium">
                        {t('awsFlow.rr.red', {
                          req: formatCount(w.req_packets),
                          rep: formatCount(w.answered_packets),
                          pct: w.pct,
                        })}
                      </span>
                      <span className="text-xs text-accent-ink">{t('awsFlow.rr.open')}</span>
                    </button>
                  </li>
                ))}
                {missing.map((w) => (
                  <li key={`m-${w.start}`}>
                    <button
                      type="button"
                      className="flex w-full flex-wrap items-center gap-x-2 rounded-md px-1 py-1 text-start hover:bg-chip"
                      onClick={() => onOpen(w)}
                      data-testid="rr-missing"
                    >
                      <span className={cx(TAG, TAG_TONE.neutral)}>
                        <StatusGlyph status="unknown" size={11} />
                        {t('awsFlow.rr.legendMissing')}
                      </span>
                      <bdi dir="ltr" className="text-xs text-ink-muted">
                        {windowText(w)}
                      </bdi>
                      <span>
                        {t('awsFlow.rr.missing', {
                          status: [
                            ...new Set(w.points.map((p) => (p.missing ?? 'nodata').toUpperCase())),
                          ].join(' / '),
                        })}
                      </span>
                    </button>
                  </li>
                ))}
                {syn.map((w) => (
                  <li key={`s-${w.start}`}>
                    <button
                      type="button"
                      className="flex w-full flex-wrap items-center gap-x-2 rounded-md px-1 py-1 text-start hover:bg-chip"
                      onClick={() => onOpen(w)}
                      data-testid="rr-syn"
                    >
                      <span className={cx(TAG, TAG_TONE.warning)}>▲ SYN</span>
                      <bdi dir="ltr" className="text-xs text-ink-muted">
                        {windowText(w)}
                      </bdi>
                      <span>
                        {t('awsFlow.rr.syn', {
                          n: formatCount(w.points.reduce((a, p) => a + (p.syn_unanswered ?? 0), 0)),
                        })}
                      </span>
                    </button>
                  </li>
                ))}
                {s.pending_from && (
                  <li
                    className="flex flex-wrap items-center gap-x-2 px-1 py-1"
                    data-testid="rr-pending"
                  >
                    <span className={cx(TAG, TAG_TONE.neutral)}>
                      <ClockIcon size={11} />
                      {t('awsFlow.rr.pending')}
                    </span>
                    <span className="text-xs text-ink-muted">
                      {t('awsFlow.rr.pendingFrom', { time: formatDateTime(s.pending_from) })}
                    </span>
                  </li>
                )}
              </ul>
              {any && !s.spans.length && (
                <p className="text-sm text-status-up" data-testid="rr-all-ok">
                  <StatusGlyph status="up" size={12} className="me-1 inline" />
                  {t('awsFlow.rr.allOk', { pct: s.threshold_pct })}
                </p>
              )}
            </>
          )}
        </div>
      </Card>
    </div>
  );
}
