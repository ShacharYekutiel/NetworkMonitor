import i18n from '../i18n';
import { mapEnumValue } from './sensorConfig';

function locale(): string {
  return i18n.language === 'he' ? 'he-IL' : 'en-GB';
}

export function formatNumber(v: number, maxFrac = 2): string {
  return new Intl.NumberFormat(locale(), { maximumFractionDigits: maxFrac }).format(v);
}

const SI = ['', 'k', 'M', 'G', 'T', 'P'];
const BIN = ['B', 'KiB', 'MiB', 'GiB', 'TiB', 'PiB'];

/** Formats a channel value with its unit (bit/s and B are scaled). */
export function formatValue(v: number | null | undefined, unit: string): string {
  if (v === null || v === undefined || Number.isNaN(v)) return '—';
  switch (unit) {
    case 'bit/s': {
      let i = 0;
      let x = v;
      while (Math.abs(x) >= 1000 && i < SI.length - 1) {
        x /= 1000;
        i++;
      }
      return `${formatNumber(x, x < 10 ? 2 : 1)} ${SI[i]}bit/s`;
    }
    case 'B': {
      let i = 0;
      let x = v;
      while (Math.abs(x) >= 1024 && i < BIN.length - 1) {
        x /= 1024;
        i++;
      }
      return `${formatNumber(x, x < 10 ? 2 : 1)} ${BIN[i]}`;
    }
    case 's':
      return v >= 3600 ? formatDuration(v) : `${formatNumber(v, 1)} s`;
    case 'code':
      return String(Math.round(v));
    case '%':
      return `${formatNumber(v, 1)}%`;
    case '#':
      // [2b-2] snmp_walk_count row counts
      return formatNumber(v, 0);
    case 'd':
      return `${formatNumber(v, 1)} ${i18n.t('units.days')}`;
    default:
      // snmp_custom units are free text ("", "clients", "°C"); no trailing space when empty.
      return unit ? `${formatNumber(v)} ${unit}` : formatNumber(v);
  }
}

/**
 * Text of a sensor channel value. `snmp_custom` in string mode stores 1 for a match, so it
 * shows a word instead of the number.
 */
export function sensorValueText(
  s: { type: string; config: Record<string, unknown> },
  key: string,
  value: number | null | undefined,
  unit: string,
): string {
  if (s.type === 'snmp_custom' && s.config.value_type === 'string' && key === 'value') {
    return value === null || value === undefined ? '—' : i18n.t('sensors.textOk');
  }
  // [2b-1] enum: the mapped text with the raw integer, e.g. "bad (2)".
  if (s.type === 'snmp_custom' && s.config.value_type === 'enum' && key === 'value') {
    const m = mapEnumValue(s.config, value, i18n.language);
    if (!m) return '—';
    if (m.unknown && m.text) return m.text; // [1.3.1] the table's text has the code already
    return `${m.text || i18n.t('valueMap.unexpected')} (${Math.round(value as number)})`;
  }
  return formatValue(value, unit);
}

/**
 * Human duration with the two most significant units, e.g. "3d 4h" / "3 ימים 4 שע׳".
 * Units are i18n plurals (`units.durD|durH|durM`), so Hebrew reads naturally in RTL.
 */
export function formatDuration(totalSeconds: number): string {
  const s = Math.max(0, Math.floor(totalSeconds));
  const d = Math.floor(s / 86400);
  const h = Math.floor((s % 86400) / 3600);
  const m = Math.floor((s % 3600) / 60);
  const parts: string[] = [];
  if (d) {
    parts.push(i18n.t('units.durD', { count: d }));
    if (h) parts.push(i18n.t('units.durH', { count: h }));
  } else if (h) {
    parts.push(i18n.t('units.durH', { count: h }));
    if (m) parts.push(i18n.t('units.durM', { count: m }));
  } else {
    parts.push(i18n.t('units.durM', { count: m }));
  }
  return parts.join(' ');
}

/**
 * A duration for a time column (timelines): always a number and a short unit, so a column reads
 * evenly ("0 min", "1 min", "30 min", "1 h 30 min"; Hebrew "0 דק׳", "1 דק׳").
 */
export function formatDurationCol(totalSeconds: number): string {
  const s = Math.max(0, Math.floor(totalSeconds));
  const d = Math.floor(s / 86400);
  const h = Math.floor((s % 86400) / 3600);
  const m = Math.floor((s % 3600) / 60);
  const parts: string[] = [];
  if (d) {
    parts.push(i18n.t('units.colD', { count: d }));
    if (h) parts.push(i18n.t('units.colH', { count: h }));
  } else if (h) {
    parts.push(i18n.t('units.colH', { count: h }));
    if (m) parts.push(i18n.t('units.colM', { count: m }));
  } else {
    parts.push(i18n.t('units.colM', { count: m }));
  }
  return parts.join(' ');
}

export function formatDateTime(iso: string | null | undefined): string {
  if (!iso) return '—';
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return '—';
  return new Intl.DateTimeFormat(locale(), { dateStyle: 'short', timeStyle: 'medium' }).format(d);
}

/** "10:40" within the last/next 24 hours, else "11 Nov, 10:40" (browser time, as formatDateTime). */
export function formatShortTime(iso: string | null | undefined, now: number = Date.now()): string {
  if (!iso) return '—';
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return '—';
  const soon = Math.abs(d.getTime() - now) < 86_400_000;
  return new Intl.DateTimeFormat(
    locale(),
    soon
      ? { hour: '2-digit', minute: '2-digit', hourCycle: 'h23' }
      : { day: 'numeric', month: 'short', hour: '2-digit', minute: '2-digit', hourCycle: 'h23' },
  ).format(d);
}

/** "8 Nov" (browser time); with `endExclusive` the instant just before (a period's last day). */
export function formatShortDate(iso: string | null | undefined, endExclusive = false): string {
  if (!iso) return '—';
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return '—';
  return new Intl.DateTimeFormat(locale(), { day: 'numeric', month: 'short' }).format(
    endExclusive ? d.getTime() - 1000 : d,
  );
}

/** A log line's time (prototype logs rows): "10:44:12" within a day, else "17 Nov 10:44:12". */
export function formatLogTime(iso: string | null | undefined, now: number = Date.now()): string {
  if (!iso) return '—';
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return '—';
  const soon = Math.abs(d.getTime() - now) < 86_400_000;
  const time = { hour: '2-digit', minute: '2-digit', second: '2-digit', hourCycle: 'h23' } as const;
  return new Intl.DateTimeFormat(
    locale(),
    soon ? time : { day: 'numeric', month: 'short', ...time },
  ).format(d);
}

export function formatRelative(iso: string | null | undefined, now: number = Date.now()): string {
  if (!iso) return '—';
  const t = new Date(iso).getTime();
  if (Number.isNaN(t)) return '—';
  const diff = Math.round((t - now) / 1000);
  const rtf = new Intl.RelativeTimeFormat(locale(), { numeric: 'auto' });
  const abs = Math.abs(diff);
  // CLDR's Hebrew one/two patterns carry a literal count ("לפני דקה (1)", "לפני שעתיים (2)"): drop it.
  const fmt = (v: number, u: Intl.RelativeTimeFormatUnit) =>
    rtf.format(v, u).replace(/\s*\(\d+\)/, '');
  if (abs < 60) return fmt(diff, 'second');
  if (abs < 3600) return fmt(Math.round(diff / 60), 'minute');
  if (abs < 86400) return fmt(Math.round(diff / 3600), 'hour');
  return fmt(Math.round(diff / 86400), 'day');
}

/** Used % of an hrStorage row; null (shown as "—") when size or used is unknown or size is 0. */
export function storageUsedPct(r: {
  size_bytes: number | null;
  used_bytes: number | null;
}): number | null {
  if (r.size_bytes === null || r.used_bytes === null || r.size_bytes <= 0) return null;
  return (r.used_bytes / r.size_bytes) * 100;
}
