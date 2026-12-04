// [infra-S3] S3-F3: the Logs tab of a Windows server's device page (architecture § IT.8.9): the
// device's `infra_vendor_event` rows (Windows event-log entries, data-model § [infra-S3] / [infra-S2]
// Vendor events) from the existing events endpoint, last 24 h by default. Filters: time range and
// level go into the request (`since`, `status`: down = error / critical, warning); the log (`System`
// / `Application` / others seen — the message prefix) and the source (text in the message) filter the
// rows read, since the events endpoint has no such parameters (see the S3-F3 commit). The query is
// built when a filter changes (the time window is fixed then, so the query key is stable).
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

/** The events request of the tab (kind, device, window, level). */
export function logsQuery(
  deviceId: number,
  range: LogRange,
  level: LogLevel,
  now: number,
): EventQuery {
  return {
    device_id: deviceId,
    kind: 'infra_vendor_event',
    since: new Date(now - LOG_RANGES[range] * 1000).toISOString(),
    ...(level === 'error' ? { status: 'down' } : level === 'warning' ? { status: 'warning' } : {}),
    page_size: LOGS_PAGE_SIZE,
  };
}

/** The log of a row: the first word of the message (`System …`, `Application …`). */
export function logOf(e: Pick<NmEvent, 'message'>): string {
  return e.message.split(' ', 1)[0] ?? '';
}

/** The rows kept by the log and source filters. */
export function filterLogs(rows: NmEvent[], log: string, source: string): NmEvent[] {
  const s = source.trim().toLowerCase();
  return rows.filter(
    (e) => (log === '' || logOf(e) === log) && (!s || e.message.toLowerCase().includes(s)),
  );
}

export function LogsTab({ deviceId }: { deviceId: number }) {
  const ti = useInfraT();
  const [range, setRange] = useState<LogRange>('24h');
  const [level, setLevel] = useState<LogLevel>('all');
  const [log, setLog] = useState('');
  const [source, setSource] = useState('');
  // the window is fixed when the range or level changes (a stable query key)
  const [now, setNow] = useState(() => Date.now());
  const query = useMemo(
    () => logsQuery(deviceId, range, level, now),
    [deviceId, range, level, now],
  );
  const q = useQuery({ queryKey: qk.events(query), queryFn: () => endpoints.events(query) });
  const rows = useMemo(() => q.data?.items ?? [], [q.data]);
  const logs = useMemo(
    () => [...new Set([...BASE_LOGS, ...rows.map(logOf).filter(Boolean)])],
    [rows],
  );
  const shown = filterLogs(rows, log, source);
  const total = q.data?.total ?? 0;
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
            <Select value={log} onChange={(e) => setLog(e.target.value)} data-testid="win-logs-log">
              <option value="">{ti('s3.logs.allLogs')}</option>
              {logs.map((l) => (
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
              value={source}
              onChange={(e) => setSource(e.target.value)}
              dir="auto"
              placeholder={ti('s3.logs.sourceHint')}
              data-testid="win-logs-source"
            />
          </label>
        </div>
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
        {q.data && shown.length === 0 && <Empty>{ti('s3.logs.none')}</Empty>}
        {shown.length > 0 && (
          <ul className="m-0 grid list-none divide-y divide-line p-0" data-testid="win-logs-list">
            {shown.map((e) => (
              <li
                key={e.id}
                className="grid gap-0.5 py-2 text-[13.5px] sm:grid-cols-[11rem_minmax(0,1fr)] sm:gap-3"
                data-testid="win-log-row"
                data-status={e.new_status ?? 'info'}
              >
                <span className="inline-flex items-center gap-1.5 whitespace-nowrap text-xs text-ink-muted">
                  <StatusGlyph
                    status={
                      e.new_status === 'down'
                        ? 'down'
                        : e.new_status === 'warning'
                          ? 'warning'
                          : 'unknown'
                    }
                  />
                  {ti(
                    `s3.logs.status.${e.new_status === 'down' ? 'error' : e.new_status === 'warning' ? 'warning' : 'info'}`,
                  )}
                  {' · '}
                  {formatDateTime(e.time)}
                </span>
                <bdi dir="auto" className="min-w-0 break-words">
                  {e.message}
                </bdi>
              </li>
            ))}
          </ul>
        )}
      </div>
    </Card>
  );
}
