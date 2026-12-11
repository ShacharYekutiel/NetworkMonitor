// [1.10.0] ש7: a sensor the poller has not checked within `sensor_stuck_intervals` of its
// intervals carries `stuck: true` / `stuck_since` (api.md § [1.10.0] Poll robustness). Wherever
// its status is shown, a clock glyph and the word "Stuck" say so (never colour alone), with a
// plain-language explanation; the status badge itself is unchanged. Not an alert. Nothing for a
// sensor without the key (not stuck, paused, pending, older server).
import { useTranslation } from 'react-i18next';
import { formatDateTime } from '../lib/format';
import { AlertIcon, ClockIcon } from './icons';
import { cx } from './ui';

/** Whether the server marks the sensor stuck. */
export function isStuck(sensor: { stuck?: unknown }): boolean {
  return sensor.stuck === true;
}

export function StuckMarker({
  sensor,
  compact,
  className,
}: {
  sensor: { stuck?: unknown; stuck_since?: unknown };
  /** Without the pill ground (table cells); glyph and word are always shown. */
  compact?: boolean;
  className?: string;
}) {
  const { t } = useTranslation();
  if (!isStuck(sensor)) return null;
  const since = typeof sensor.stuck_since === 'string' ? sensor.stuck_since : null;
  const word = t('sensors.stuck');
  const explain = since
    ? t('sensors.stuckExplainSince', { time: formatDateTime(since) })
    : t('sensors.stuckExplain');
  const title = `${word}: ${explain}`;
  return (
    <span
      data-testid="sensor-stuck"
      title={title}
      className={cx(
        'inline-flex shrink-0 items-center gap-1 whitespace-nowrap text-xs font-semibold text-status-warning',
        !compact && 'h-[22px] rounded-full bg-status-warning-soft pe-2 ps-1.5',
        className,
      )}
    >
      <ClockIcon size={compact ? 13 : 12} strokeWidth={2.5} />
      <span className="text-ink">{word}</span>
      <span className="sr-only">{explain}</span>
    </span>
  );
}

/**
 * [1.10.0] ש7: the sensor page's "Last result not saved" (`Sensor.last_write_failed_at`, detail
 * only): a check ran but the database was busy, so its result was lost. Glyph plus words.
 */
export function WriteFailedMarker({
  sensor,
  className,
}: {
  sensor: { last_write_failed_at?: unknown };
  className?: string;
}) {
  const { t } = useTranslation();
  const at = sensor.last_write_failed_at;
  if (typeof at !== 'string') return null;
  const word = t('sensors.writeFailed');
  const explain = t('sensors.writeFailedExplain', { time: formatDateTime(at) });
  return (
    <span
      data-testid="sensor-write-failed"
      title={`${word}: ${explain}`}
      className={cx(
        'inline-flex h-[22px] shrink-0 items-center gap-1 whitespace-nowrap rounded-full bg-status-warning-soft pe-2 ps-1.5 text-xs font-semibold text-status-warning',
        className,
      )}
    >
      <AlertIcon size={12} strokeWidth={2.5} />
      <span className="text-ink">{word}</span>
      <span className="sr-only">{explain}</span>
    </span>
  );
}
