// [infra-S3] S3-F3: the Logs tab of a Windows server's device page (architecture § IT.8.9): the
// device's `infra_vendor_event` rows (Windows event-log entries, data-model § [infra-S3] / [infra-S2]
// Vendor events) from the existing events endpoint, last 24 h by default. Every filter goes into the
// request (api.md § [infra-S3], 0cb673a): `since` (1 h / 24 h / 7 d), level → `status` (down = error
// / critical, warning), `log` and `source` (exact, case-insensitive; the server matches only rows
// with stored vendor fields, so entries written before the update are said to be unfilterable).
// Each row shows `Event.vendor {channel, source, level}` when present. The query is built when a
// filter changes (the time window is fixed then, so the query key is stable); the source is applied
// on Enter or when the field is left, not on each keystroke.
import { useMemo, useState } from 'react';
import { useQuery } from '@tanstack/react-query';
import { endpoints, qk, type EventQuery } from '../../../api/endpoints';
import type { NmEvent } from '../../../api/types';
import { useInfraT } from '../../../i18n/infra';
import { formatDateTime, formatNumber } from '../../../lib/format';
import { StatusGlyph } from '../../Status';
import { Card, Empty, ErrorBox, Input, Loading, Select } from '../../ui';

export const LOG_RANGES = { '1h': 3600, '24h': 86_400, '7d': 7 * 86_400 } as const;
export type LogRange = keyof typeof LOG_RANGES;
export type LogLevel = 'all' | 'error' | 'warning';
export const LOGS_PAGE_SIZE = 200;
/** The classic logs every Windows binding reads; others appear when rows name them. */
const BASE_LOGS = ['System', 'Application'];

/** `Event.vendor` (0cb673a): only on `infra_vendor_event` rows; null for rows written before 0037. */
export type VendorFields = {
  channel: string | null;
  source: string | null;
  name: string | null;
  subject: string | null;
  level: string | null;
};
export type VendorEvent = NmEvent & { vendor?: VendorFields | null };
export type LogsQuery = EventQuery & { log?: string[]; source?: string[] };

/** The events request of the tab: device, kind, window, level, log, source. */
export function logsQuery(
  deviceId: number,
  range: LogRange,
  level: LogLevel,
  now: number,
  log = '',
  source = '',
): LogsQuery {
  const s = source.trim();
  return {
    device_id: deviceId,
    kind: 'infra_vendor_event',
    since: new Date(now - LOG_RANGES[range] * 1000).toISOString(),
    ...(level === 'error' ? { status: 'down' } : level === 'warning' ? { status: 'warning' } : {}),
    ...(log ? { log: [log] } : {}),
    ...(s ? { source: [s] } : {}),
    page_size: LOGS_PAGE_SIZE,
  };
}

function rowLevel(e: VendorEvent): 'error' | 'warning' | 'info' {
  return e.new_status === 'down' ? 'error' : e.new_status === 'warning' ? 'warning' : 'info';
}

export function LogsTab({ deviceId }: { deviceId: number }) {
  const ti = useInfraT();
  const [range, setRange] = useState<LogRange>('24h');
  const [level, setLevel] = useState<LogLevel>('all');
  const [log, setLog] = useState('');
  const [sourceDraft, setSourceDraft] = useState('');
  const [source, setSource] = useState('');
  // the window is fixed when a filter changes (a stable query key)
  const [now, setNow] = useState(() => Date.now());
  const query = useMemo(
    () => logsQuery(deviceId, range, level, now, log, source),
    [deviceId, range, level, now, log, source],
  );
  const q = useQuery({
    queryKey: qk.events(query),
    queryFn: () => endpoints.events(query as EventQuery),
  });
  const rows = useMemo(() => (q.data?.items ?? []) as VendorEvent[], [q.data]);
  // the logs and sources seen so far (offered as choices; the filter itself is the server's)
  const [seen, setSeen] = useState<{ logs: string[]; sources: string[] }>({
    logs: BASE_LOGS,
    sources: [],
  });
  const newLogs = rows.map((e) => e.vendor?.channel).filter((x): x is string => !!x);
  const newSources = rows.map((e) => e.vendor?.source).filter((x): x is string => !!x);
  if (
    newLogs.some((x) => !seen.logs.includes(x)) ||
    newSources.some((x) => !seen.sources.includes(x))
  )
    setSeen({
      logs: [...new Set([...seen.logs, ...newLogs])],
      sources: [...new Set([...seen.sources, ...newSources])].sort(),
    });
  const total = q.data?.total ?? 0;
  const filtered = !!log || !!source;
  const applySource = () => {
    if (sourceDraft.trim() === source) return;
    setSource(sourceDraft.trim());
    setNow(Date.now());
  };
  return (
    <Card title={ti('s3.logs.title')}>
      <div className="grid gap-3" data-testid="win-logs">
        <div className="grid grid-cols-1 gap-2 sm:flex sm:flex-wrap sm:items-end">
          <label className="grid gap-1 text-[13px] text-ink-muted">
            {ti('s3.logs.range')}
            <Select
              value={range}
              onChange={(e) => {
                setRange(e.target.value as LogRange);
                setNow(Date.now());
              }}
              data-testid="win-logs-range"
            >
              {(Object.keys(LOG_RANGES) as LogRange[]).map((r) => (
                <option key={r} value={r}>
                  {ti(`s3.logs.ranges.${r}`)}
                </option>
              ))}
            </Select>
          </label>
          <label className="grid gap-1 text-[13px] text-ink-muted">
            {ti('s3.logs.level')}
            <Select
              value={level}
              onChange={(e) => {
                setLevel(e.target.value as LogLevel);
                setNow(Date.now());
              }}
              data-testid="win-logs-level"
            >
              {(['all', 'error', 'warning'] as const).map((l) => (
                <option key={l} value={l}>
                  {ti(`s3.logs.levels.${l}`)}
                </option>
              ))}
            </Select>
          </label>
          <label className="grid gap-1 text-[13px] text-ink-muted">
            {ti('s3.logs.log')}
            <Select
              value={log}
              onChange={(e) => {
                setLog(e.target.value);
                setNow(Date.now());
              }}
              data-testid="win-logs-log"
            >
              <option value="">{ti('s3.logs.allLogs')}</option>
              {seen.logs.map((l) => (
                <option key={l} value={l}>
                  {l}
                </option>
              ))}
            </Select>
          </label>
          <label className="grid min-w-0 gap-1 text-[13px] text-ink-muted sm:w-56">
            {ti('s3.logs.source')}
            <Input
              type="search"
              value={sourceDraft}
              onChange={(e) => setSourceDraft(e.target.value)}
              onKeyDown={(e) => {
                if (e.key === 'Enter') applySource();
              }}
              onBlur={applySource}
              dir="auto"
              list={`win-logs-sources-${deviceId}`}
              placeholder={ti('s3.logs.sourceHint')}
              data-testid="win-logs-source"
            />
            <datalist id={`win-logs-sources-${deviceId}`}>
              {seen.sources.map((s) => (
                <option key={s} value={s} />
              ))}
            </datalist>
          </label>
        </div>
        {filtered && (
          <p className="m-0 text-xs text-ink-muted" data-testid="win-logs-old">
            {ti('s3.logs.oldRows')}
          </p>
        )}
        {total > rows.length && (
          <p className="m-0 text-xs text-ink-muted" data-testid="win-logs-more">
            {ti('s3.logs.more', {
              shown: formatNumber(rows.length, 0),
              total: formatNumber(total, 0),
            })}
          </p>
        )}
        {q.isLoading && <Loading />}
        <ErrorBox error={q.error} />
        {q.data && rows.length === 0 && <Empty>{ti('s3.logs.none')}</Empty>}
        {rows.length > 0 && (
          <ul className="m-0 grid list-none divide-y divide-line p-0" data-testid="win-logs-list">
            {rows.map((e) => {
              const lv = rowLevel(e);
              const v = e.vendor;
              return (
                <li
                  key={e.id}
                  className="grid gap-0.5 py-2 text-[13.5px] sm:grid-cols-[11rem_minmax(0,1fr)] sm:gap-3"
                  data-testid="win-log-row"
                  data-status={lv}
                >
                  <span className="inline-flex items-center gap-1.5 whitespace-nowrap text-xs text-ink-muted">
                    <StatusGlyph
                      status={lv === 'error' ? 'down' : lv === 'warning' ? 'warning' : 'unknown'}
                    />
                    {ti(`s3.logs.status.${lv}`)}
                    {' · '}
                    {formatDateTime(e.time)}
                  </span>
                  <span className="grid min-w-0 gap-0.5">
                    {v && (v.channel || v.source) && (
                      <span className="text-xs font-medium" data-testid="win-log-vendor">
                        <bdi dir="ltr">{[v.channel, v.source].filter(Boolean).join(' · ')}</bdi>
                      </span>
                    )}
                    <bdi dir="auto" className="min-w-0 break-words">
                      {e.message}
                    </bdi>
                  </span>
                </li>
              );
            })}
          </ul>
        )}
      </div>
    </Card>
  );
}
