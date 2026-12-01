// [1.8.0] Send log: the filters (kept in the page URL, so links from the sensor / device pages open
// the log already filtered), their API query, the plain-words texts of codes and the view
// preference (hidden columns and sort, kept in the account).
import type { TFunction } from 'i18next';
import type { NotificationLogQuery, NotificationLogRow, SendOutcome } from '../api/notificationLog';
import { SEND_OUTCOMES } from '../api/notificationLog';

export const LOG_PAGE_SIZE = 50;

// ------------------------------------------------------------------ page tabs

/** [1.8.0] Tabs of the notifications page (`?tab=`; the last choice is `notifications.tab`). */
export const NOTIFICATION_TABS = ['channels', 'rules', 'grouping', 'log'] as const;
export type NotificationTab = (typeof NOTIFICATION_TABS)[number];
export const isNotificationTab = (v: unknown): v is NotificationTab =>
  typeof v === 'string' && (NOTIFICATION_TABS as readonly string[]).includes(v);

/** The tab shown: the URL's, else the log when the URL carries log filters, else the stored one. */
export function notificationTab(p: URLSearchParams, stored: NotificationTab): NotificationTab {
  const v = p.get('tab');
  if (isNotificationTab(v)) return v;
  if ([...p.keys()].some((k) => k.startsWith('log_'))) return 'log';
  return stored;
}
export const LOG_ANCHOR = 'send-log';

export const LOG_RANGES = ['1h', '24h', '7d', 'custom'] as const;
export type LogRange = (typeof LOG_RANGES)[number];
const RANGE_MS: Record<Exclude<LogRange, 'custom'>, number> = {
  '1h': 3_600_000,
  '24h': 86_400_000,
  '7d': 7 * 86_400_000,
};

export type LogFilters = {
  outcomes: SendOutcome[]; // empty = all
  channelId?: number;
  ruleId?: number;
  deviceId?: number;
  sensorId?: number;
  q: string;
  range: LogRange;
  /** custom range: `datetime-local` values (browser time) */
  from: string;
  to: string;
  page: number;
};

/** URL search keys of the log's filters (prefixed: the page has other state). */
export const LOG_PARAM = {
  outcome: 'log_outcome',
  channel: 'log_channel',
  rule: 'log_rule',
  device: 'log_device',
  sensor: 'log_sensor',
  q: 'log_q',
  range: 'log_range',
  from: 'log_from',
  to: 'log_to',
  page: 'log_page',
} as const;

const posInt = (v: string | null): number | undefined =>
  v && /^\d{1,12}$/.test(v) && Number(v) > 0 ? Number(v) : undefined;

export function parseLogFilters(p: URLSearchParams): LogFilters {
  const outcomes = (p.get(LOG_PARAM.outcome) ?? '')
    .split(',')
    .filter((x): x is SendOutcome => (SEND_OUTCOMES as string[]).includes(x));
  const range = p.get(LOG_PARAM.range);
  return {
    outcomes: SEND_OUTCOMES.filter((o) => outcomes.includes(o)),
    channelId: posInt(p.get(LOG_PARAM.channel)),
    ruleId: posInt(p.get(LOG_PARAM.rule)),
    deviceId: posInt(p.get(LOG_PARAM.device)),
    sensorId: posInt(p.get(LOG_PARAM.sensor)),
    q: p.get(LOG_PARAM.q) ?? '',
    range: (LOG_RANGES as readonly string[]).includes(range ?? '') ? (range as LogRange) : '24h',
    from: p.get(LOG_PARAM.from) ?? '',
    to: p.get(LOG_PARAM.to) ?? '',
    page: posInt(p.get(LOG_PARAM.page)) ?? 1,
  };
}

/** The search params with the log's filters replaced (other keys kept; defaults left out). */
export function writeLogFilters(base: URLSearchParams, f: LogFilters): URLSearchParams {
  const p = new URLSearchParams(base);
  for (const k of Object.values(LOG_PARAM)) p.delete(k);
  if (f.outcomes.length && f.outcomes.length < SEND_OUTCOMES.length)
    p.set(LOG_PARAM.outcome, f.outcomes.join(','));
  if (f.channelId) p.set(LOG_PARAM.channel, String(f.channelId));
  if (f.ruleId) p.set(LOG_PARAM.rule, String(f.ruleId));
  if (f.deviceId) p.set(LOG_PARAM.device, String(f.deviceId));
  if (f.sensorId) p.set(LOG_PARAM.sensor, String(f.sensorId));
  if (f.q.trim()) p.set(LOG_PARAM.q, f.q);
  if (f.range !== '24h') p.set(LOG_PARAM.range, f.range);
  if (f.range === 'custom' && f.from) p.set(LOG_PARAM.from, f.from);
  if (f.range === 'custom' && f.to) p.set(LOG_PARAM.to, f.to);
  if (f.page > 1) p.set(LOG_PARAM.page, String(f.page));
  return p;
}

/** Link to the log filtered to one channel / rule / device / sensor (scrolls to it). */
export function logLink(
  by: { channel?: number; rule?: number; device?: number; sensor?: number },
  outcome?: SendOutcome,
): string {
  const p = new URLSearchParams();
  if (by.channel) p.set(LOG_PARAM.channel, String(by.channel));
  if (by.rule) p.set(LOG_PARAM.rule, String(by.rule));
  if (by.device) p.set(LOG_PARAM.device, String(by.device));
  if (by.sensor) p.set(LOG_PARAM.sensor, String(by.sensor));
  if (outcome) p.set(LOG_PARAM.outcome, outcome);
  p.set(LOG_PARAM.range, '7d');
  return `/notifications?tab=log&${p.toString()}`;
}

/** A `datetime-local` value (browser time) as an ISO instant; '' when not a date. */
export function localToIso(v: string): string {
  if (!v) return '';
  const d = new Date(v);
  return Number.isNaN(d.getTime()) ? '' : d.toISOString();
}

/**
 * The window of the filters: presets end "now" (open end, so new rows still match); `now` is
 * rounded to the minute so the query key stays stable between renders.
 */
export function logWindow(f: LogFilters, now: number = Date.now()): { from?: string; to?: string } {
  if (f.range === 'custom') {
    const from = localToIso(f.from);
    const to = localToIso(f.to);
    return { from: from || undefined, to: to || undefined };
  }
  const minute = Math.floor(now / 60_000) * 60_000;
  return { from: new Date(minute - RANGE_MS[f.range]).toISOString() };
}

/** Hours of the summary window (presets; custom: from its start up to now, at least 1). */
export function summaryHours(f: LogFilters, now: number = Date.now()): number {
  if (f.range !== 'custom') return RANGE_MS[f.range] / 3_600_000;
  const from = Date.parse(localToIso(f.from));
  if (Number.isNaN(from)) return 720;
  return Math.min(720, Math.max(1, Math.ceil((now - from) / 3_600_000)));
}

export function logQuery(f: LogFilters, now: number = Date.now()): NotificationLogQuery {
  const q: NotificationLogQuery = { page: f.page, page_size: LOG_PAGE_SIZE, ...logWindow(f, now) };
  if (f.outcomes.length && f.outcomes.length < SEND_OUTCOMES.length)
    q.outcome = f.outcomes.join(',');
  if (f.channelId) q.channel_id = f.channelId;
  if (f.ruleId) q.rule_id = f.ruleId;
  if (f.deviceId) q.device_id = f.deviceId;
  if (f.sensorId) q.sensor_id = f.sensorId;
  if (f.q.trim()) q.q = f.q.trim();
  return q;
}

/** True when any filter narrows the log (so "no rows" means "none for the filter"). */
export function isFiltered(f: LogFilters): boolean {
  return !!(
    (f.outcomes.length && f.outcomes.length < SEND_OUTCOMES.length) ||
    f.channelId ||
    f.ruleId ||
    f.deviceId ||
    f.sensorId ||
    f.q.trim() ||
    f.range !== '24h'
  );
}

export const NO_FILTERS: LogFilters = {
  outcomes: [],
  q: '',
  range: '24h',
  from: '',
  to: '',
  page: 1,
};

// ------------------------------------------------------------------ texts

/** A code in plain words; an unknown code is shown as is (never a raw i18n key, never empty). */
function codeText(t: TFunction, prefix: string, code: string | null | undefined): string {
  if (!code) return '';
  return t(`${prefix}.${code}`, { defaultValue: code });
}

export const reasonText = (t: TFunction, code: string | null | undefined) =>
  codeText(t, 'sendLog.reason', code);
export const errorClassText = (t: TFunction, code: string | null | undefined) =>
  codeText(t, 'sendLog.errorClass', code);
export const stageName = (t: TFunction, stage: string | null | undefined) =>
  codeText(t, 'sendLog.stage', stage);

/** "What": the stage, plus the status change for a problem ("Problem: Up → Down"). */
export function whatText(t: TFunction, r: NotificationLogRow): string {
  const stage = stageName(t, r.stage) || '—';
  if (r.old_status && r.new_status && r.stage !== 'test')
    return t('sendLog.whatChange', {
      stage,
      from: t(`status.${r.old_status}`, { defaultValue: r.old_status }),
      to: t(`status.${r.new_status}`, { defaultValue: r.new_status }),
    });
  if (r.new_status && r.stage !== 'test')
    return t('sendLog.whatTo', {
      stage,
      to: t(`status.${r.new_status}`, { defaultValue: r.new_status }),
    });
  return stage;
}

/** "0.4 s" / "120 ms". */
export function durationText(t: TFunction, ms: number | null | undefined): string {
  if (ms == null) return '';
  return ms >= 1000
    ? t('sendLog.seconds', { n: (Math.round(ms / 100) / 10).toLocaleString() })
    : t('sendLog.ms', { n: Math.round(ms) });
}

/** The details cell in one line: sent → result + duration; failed → kind + error; skipped → why. */
export function detailsText(t: TFunction, r: NotificationLogRow): string {
  if (r.outcome === 'sent') {
    const parts = [r.transport_status || t('sendLog.delivered'), durationText(t, r.duration_ms)];
    return parts.filter(Boolean).join(' · ');
  }
  if (r.outcome === 'failed') {
    const parts = [errorClassText(t, r.error_class) || t('sendLog.failedUnknown'), r.error ?? ''];
    return parts.filter(Boolean).join(': ');
  }
  return reasonText(t, r.reason) || t('sendLog.noReason');
}

/** `detail` as display text (keys and values as the server sent them). */
export function detailText(d: NotificationLogRow['detail']): string {
  if (d == null || typeof d !== 'object' || !Object.keys(d).length) return '';
  try {
    return JSON.stringify(d, null, 2);
  } catch {
    return '';
  }
}

// ------------------------------------------------------------------ view preference

export const LOG_COLUMNS = [
  'time',
  'outcome',
  'channel',
  'rule',
  'target',
  'what',
  'details',
] as const;
export type LogColumn = (typeof LOG_COLUMNS)[number];
export type LogSort = { col: LogColumn; dir: 'asc' | 'desc' };
export type LogView = { hidden: LogColumn[]; sort: LogSort };
export const DEFAULT_LOG_VIEW: LogView = { hidden: [], sort: { col: 'time', dir: 'desc' } };

/** The stored preference (`notification_log.view`), anything malformed read as the default. */
export function normalizeLogView(raw: unknown): LogView | undefined {
  if (!raw || typeof raw !== 'object' || Array.isArray(raw)) return undefined;
  const v = raw as { hidden?: unknown; sort?: unknown };
  const isCol = (x: unknown): x is LogColumn =>
    typeof x === 'string' && (LOG_COLUMNS as readonly string[]).includes(x);
  const hidden = Array.isArray(v.hidden) ? v.hidden.filter(isCol) : [];
  const s = v.sort as { col?: unknown; dir?: unknown } | undefined;
  const sort: LogSort =
    s && isCol(s.col) && (s.dir === 'asc' || s.dir === 'desc')
      ? { col: s.col, dir: s.dir }
      : DEFAULT_LOG_VIEW.sort;
  // time and outcome always show: without them a row means nothing
  return { hidden: hidden.filter((c) => c !== 'time' && c !== 'outcome'), sort };
}

export function storedLogView(v: LogView): LogView | null {
  return !v.hidden.length && v.sort.col === 'time' && v.sort.dir === 'desc' ? null : v;
}

const OUTCOME_ORDER: Record<SendOutcome, number> = { failed: 0, skipped: 1, sent: 2 };

/** Sort key of a row for a column (text compares in the UI language). */
function sortValue(t: TFunction, r: NotificationLogRow, col: LogColumn): string | number {
  switch (col) {
    case 'time':
      return Date.parse(r.time) || 0;
    case 'outcome':
      return OUTCOME_ORDER[r.outcome] ?? 9;
    case 'channel':
      return r.channel?.name ?? '';
    case 'rule':
      return r.rule?.name ?? '';
    case 'target':
      return `${r.device?.name ?? ''} ${r.sensor?.name ?? ''}`;
    case 'what':
      return whatText(t, r);
    case 'details':
      return detailsText(t, r);
  }
}

/** The rows sorted (stable; ties keep the server order: newest first). */
export function sortRows(
  t: TFunction,
  rows: NotificationLogRow[],
  sort: LogSort,
  lang: string,
): NotificationLogRow[] {
  const coll = new Intl.Collator(lang, { numeric: true, sensitivity: 'base' });
  const sign = sort.dir === 'asc' ? 1 : -1;
  return rows
    .map((r, i) => ({ r, i, v: sortValue(t, r, sort.col) }))
    .sort((a, b) => {
      const c =
        typeof a.v === 'number' && typeof b.v === 'number'
          ? a.v - b.v
          : coll.compare(String(a.v), String(b.v));
      return c ? c * sign : a.i - b.i;
    })
    .map((x) => x.r);
}
