// [dash-D1] `top_n` widget: the sensors with the highest (or lowest) value of a channel, as
// ranked bars (api.md § Batch data `top_n`).
import type { DashWidget, TopNPayload, WidgetResult } from '../../../api/dashboards';
import { useInfraT } from '../../../i18n/infra';
import { STATUS_DOT, statusClass } from '../../../lib/status';
import { cx } from '../../ui';
import { valueText } from '../widgetUtil';
import { ItemLink, SelectorNote } from './common';

export function TopNWidget({
  widget,
  data,
  result,
  kiosk,
}: {
  widget: DashWidget;
  data: TopNPayload;
  result: WidgetResult;
  kiosk?: boolean;
}) {
  const ti = useInfraT();
  void widget;
  if (!data.rows.length)
    return <p className="m-0 text-sm text-ink-muted">{ti('dash.w.nothing')}</p>;
  const max = Math.max(...data.rows.map((r) => Math.abs(r.value ?? 0)), 0) || 1;
  return (
    <div data-testid="top-n">
      <ol className="m-0 grid list-none gap-2 p-0">
        {data.rows.map((r, i) => (
          <li key={r.sensor_id} data-testid="top-row" className="grid gap-1">
            <div className="flex min-w-0 items-baseline gap-2 text-[13.5px]">
              <span className="num w-5 shrink-0 text-ink-subtle">{i + 1}</span>
              <ItemLink
                to={`/sensors/${r.sensor_id}`}
                kiosk={kiosk}
                className="min-w-0 flex-1 truncate"
              >
                <bdi>{r.device_name}</bdi> · <bdi>{r.sensor_name}</bdi>
              </ItemLink>
              <bdi dir="ltr" className="num shrink-0 font-semibold">
                {valueText(r.value, r.unit, null)}
              </bdi>
            </div>
            <div className="ms-7 h-1.5 overflow-hidden rounded-full bg-chip" aria-hidden="true">
              <div
                className={cx('h-full rounded-full', statusClass(r.status, STATUS_DOT))}
                style={{ width: `${(Math.abs(r.value ?? 0) / max) * 100}%` }}
              />
            </div>
          </li>
        ))}
      </ol>
      <p className="m-0 mt-2 text-[12.5px] text-ink-muted">
        {ti('dash.w.candidates', { shown: data.rows.length, count: data.candidates })}
      </p>
      <SelectorNote result={result} shown={data.rows.length} total={data.candidates} />
    </div>
  );
}
