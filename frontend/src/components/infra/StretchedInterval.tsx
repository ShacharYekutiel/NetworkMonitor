// [infra-F0] b4e65eb: a binding sensor whose interval the collector stretched while the monitoring
// load is degraded / overloaded (`Sensor.stretched_interval_s`, api.md § [infra-F0]) says so wherever
// its interval is shown: "every 60 seconds — stretched to 120 s while the system is loaded". Never
// silent; nothing for a sensor without the key (network sensors, older server) or not stretched.
import { useInfraT } from '../../i18n/infra';
import { StatusGlyph } from '../Status';
import { cx } from '../ui';

/** The stretched interval when it is in effect, else null. */
export function stretchedOf(sensor: { interval_s: number }): number | null {
  const v = (sensor as { stretched_interval_s?: unknown }).stretched_interval_s;
  return typeof v === 'number' && v > sensor.interval_s ? v : null;
}

export function StretchedInterval({
  sensor,
  className,
}: {
  sensor: { interval_s: number };
  className?: string;
}) {
  const ti = useInfraT();
  const s = stretchedOf(sensor);
  if (s === null) return null;
  return (
    <span
      data-testid="sensor-stretched"
      className={cx('inline-flex items-center gap-1 text-status-warning', className)}
    >
      <StatusGlyph status="warning" />
      <span className="text-ink">{ti('f0.load.stretchedTo', { s })}</span>
    </span>
  );
}
