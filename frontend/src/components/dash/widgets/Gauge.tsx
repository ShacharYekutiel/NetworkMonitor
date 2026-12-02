// [dash-D1] `gauge` widget: a half-circle from `min` to `max` with the warning / down bands and
// the value in its status colour (api.md § Batch data `gauge`). Drawn left to right in both
// languages, like the chart axes.
import { Link } from 'react-router';
import type { DashWidget, GaugePayload } from '../../../api/dashboards';
import { useInfraT } from '../../../i18n/infra';
import { formatNumber } from '../../../lib/format';
import { STATUS_TEXT, statusClass } from '../../../lib/status';
import { cx } from '../../ui';
import { arcPath, valueText } from '../widgetUtil';
import { SensorStatusLine } from './Value';

export function GaugeWidget({
  widget,
  data,
  kiosk,
}: {
  widget: DashWidget;
  data: GaugePayload;
  kiosk?: boolean;
}) {
  const ti = useInfraT();
  const { min, max } = data;
  const span = max - min || 1;
  const v = typeof data.channel.value === 'number' ? data.channel.value : null;
  const frac = v === null ? 0 : (v - min) / span;
  const tone = statusClass(data.channel.status, STATUS_TEXT);
  const text = valueText(data.channel.value, data.channel.unit, null);
  const label = `${data.sensor.name}: ${v === null ? ti('dash.w.noValue') : text}`;
  const svg = (
    <svg
      viewBox="0 0 100 58"
      role="img"
      aria-label={label}
      data-testid="gauge"
      className="mx-auto h-full max-h-[160px] w-full"
    >
      <path
        d={arcPath(0, 1)}
        fill="none"
        stroke="currentColor"
        strokeWidth={8}
        className="text-chip"
      />
      {data.bands.map((b, i) => (
        <path
          key={i}
          data-testid="gauge-band"
          data-status={b.status}
          d={arcPath((b.from - min) / span, (b.to - min) / span, 46)}
          fill="none"
          stroke="currentColor"
          strokeWidth={2.5}
          className={statusClass(b.status, STATUS_TEXT)}
        />
      ))}
      {/* butt caps: a round cap adds half the stroke at each end, which drew a blob at small
          fractions; the arc is clamped to [min, max] (the text shows the real value) */}
      {v !== null && frac > 0 && (
        <path
          data-testid="gauge-value-arc"
          d={arcPath(0, Math.min(1, frac))}
          fill="none"
          stroke="currentColor"
          strokeWidth={8}
          className={tone}
        />
      )}
      <text x="4" y="57" fontSize="6" className="fill-current text-ink-muted">
        {formatNumber(min)}
      </text>
      <text x="96" y="57" fontSize="6" textAnchor="end" className="fill-current text-ink-muted">
        {formatNumber(max)}
      </text>
    </svg>
  );
  void widget;
  return (
    <div className="flex h-full min-h-0 flex-col items-stretch gap-1">
      <div className="relative min-h-0 flex-1" dir="ltr">
        {svg}
        <bdi
          dir="ltr"
          data-testid="value-text"
          className={cx(
            'num pointer-events-none absolute inset-x-0 bottom-1 block text-center text-[clamp(18px,2.2vw,28px)] font-semibold',
            tone,
          )}
        >
          {kiosk ? (
            v === null ? (
              ti('dash.w.noValue')
            ) : (
              text
            )
          ) : (
            <Link
              to={`/sensors/${data.sensor.id}`}
              className="pointer-events-auto text-inherit no-underline hover:underline"
            >
              {v === null ? ti('dash.w.noValue') : text}
            </Link>
          )}
        </bdi>
      </div>
      <SensorStatusLine p={data} kiosk={kiosk} />
    </div>
  );
}
