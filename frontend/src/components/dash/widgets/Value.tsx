// [dash-D1] `value` widget: one channel's value in its status colour, the sensor's status, and
// the last hour as a sparkline (api.md § Batch data `value`).
import { Link } from 'react-router';
import { useTranslation } from 'react-i18next';
import type { DashWidget, ValuePayload } from '../../../api/dashboards';
import { useInfraT } from '../../../i18n/infra';
import { STATUS_DOT, STATUS_TEXT, statusClass } from '../../../lib/status';
import { cx } from '../../ui';
import { sparkPath, valueText } from '../widgetUtil';

export function Sparkline({
  points,
  className,
}: {
  points: [string, number | null][];
  className?: string;
}) {
  const ti = useInfraT();
  const d = sparkPath(points);
  if (!d) return null;
  return (
    <svg
      viewBox="0 0 100 30"
      preserveAspectRatio="none"
      role="img"
      aria-label={ti('dash.w.lastHour')}
      data-testid="value-sparkline"
      className={cx('h-8 w-full', className)}
    >
      <path
        d={d}
        fill="none"
        stroke="currentColor"
        strokeWidth={1.6}
        vectorEffect="non-scaling-stroke"
        strokeLinejoin="round"
      />
    </svg>
  );
}

/** The status line under a value: dot, status word, acknowledged / maintenance. */
export function SensorStatusLine({
  p,
  kiosk,
}: {
  p: Pick<ValuePayload, 'sensor'>;
  kiosk?: boolean;
}) {
  const { t } = useTranslation();
  const ti = useInfraT();
  return (
    <div className="flex min-w-0 flex-wrap items-center gap-x-2 gap-y-0.5 text-[13px] text-ink-muted">
      <span
        aria-hidden="true"
        className={cx('h-2 w-2 shrink-0 rounded-full', statusClass(p.sensor.status, STATUS_DOT))}
      />
      <span>{t(`status.${p.sensor.status}`)}</span>
      {p.sensor.acknowledged && <span>· {ti('dash.w.acknowledged')}</span>}
      {p.sensor.in_maintenance && <span>· {ti('dash.w.inMaintenance')}</span>}
      {kiosk ? (
        <span className="truncate">· {p.sensor.device_name}</span>
      ) : (
        <Link
          to={`/devices/${p.sensor.device_id}`}
          className="truncate text-ink-muted no-underline hover:underline"
        >
          · <bdi>{p.sensor.device_name}</bdi>
        </Link>
      )}
    </div>
  );
}

export function ValueWidget({
  widget,
  data,
  kiosk,
}: {
  widget: DashWidget;
  data: ValuePayload;
  kiosk?: boolean;
}) {
  const ti = useInfraT();
  const decimals = (widget.options.decimals as number | null | undefined) ?? null;
  const showSpark = widget.options.sparkline !== false;
  const v = data.channel.value;
  const text = valueText(v, data.channel.unit, decimals);
  const big = (
    <bdi
      dir="ltr"
      data-testid="value-text"
      className={cx(
        'num block truncate text-[clamp(26px,3vw,40px)] font-semibold leading-tight tracking-[-0.02em]',
        statusClass(data.channel.status, STATUS_TEXT),
      )}
    >
      {v === null || v === undefined ? ti('dash.w.noValue') : text}
    </bdi>
  );
  return (
    <div className="flex h-full min-h-0 flex-col justify-between gap-1">
      {kiosk ? (
        big
      ) : (
        <Link to={`/sensors/${data.sensor.id}`} className="no-underline hover:underline">
          {big}
        </Link>
      )}
      <SensorStatusLine p={data} kiosk={kiosk} />
      {showSpark && data.sparkline && (
        <Sparkline
          points={data.sparkline}
          className={statusClass(data.channel.status, STATUS_TEXT)}
        />
      )}
    </div>
  );
}
