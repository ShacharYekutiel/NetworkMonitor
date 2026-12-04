// [infra-S3] S3-F7: widgets over all copies of a `for_each` template sensor (api.md § [infra-S3]
// "D1 binding template_sensor over all copies", 8f643fd): the zero-copies text (`empty_reason:
// "no_items"`), the truncation line naming what limits the list (the setting
// `dashboards_max_selector_items` for lists, the widget's own `top` for a chart), and the `value`
// aggregate (`options.aggregate` sum / max / min / count_not_up: the value, the worst copy's status,
// how many copies and how many without a value). List items are the ordinary items of each type.
import { useTranslation } from 'react-i18next';
import type { DashWidget, WidgetResult } from '../../../api/dashboards';
import type { Status } from '../../../api/types';
import { useInfraT } from '../../../i18n/infra';
import { formatNumber } from '../../../lib/format';
import { STATUS_TEXT, statusClass } from '../../../lib/status';
import { StatusGlyph } from '../../Status';
import { cx } from '../../ui';
import { valueText } from '../widgetUtil';

export const AGGREGATES = ['sum', 'max', 'min', 'count_not_up'] as const;
export type Aggregate = (typeof AGGREGATES)[number];
export const ORDERS = ['item', 'status'] as const;
export const FOR_EACH_TYPES = ['status_grid', 'status_list', 'table', 'chart', 'value'] as const;

/** The widget is bound to a template sensor (a for_each one shows its copies). */
export function isTemplateSensorBind(w: DashWidget): boolean {
  return !!w.bind && 'template_sensor' in w.bind;
}

/** `empty_reason` on the result (or, from an older answer shape, on its data). */
export function emptyReasonOf(r: WidgetResult | undefined): string | null {
  if (!r || r.state !== 'ok') return null;
  const top = (r as { empty_reason?: string | null }).empty_reason;
  const inData = (r.data as { empty_reason?: string | null } | null)?.empty_reason;
  return top ?? inData ?? null;
}

export function NoItems() {
  const ti = useInfraT();
  return (
    <div
      data-testid="widget-no-items"
      className="flex h-full min-h-[48px] items-center justify-center p-3 text-center text-[13.5px] text-ink-muted"
    >
      {ti('dash.w.noItems')}
    </div>
  );
}

/** Under a truncated for_each widget: what limits it and what to change. */
export function ForEachCapNote({ widget, result }: { widget: DashWidget; result: WidgetResult }) {
  const ti = useInfraT();
  if (!result.truncated || !isTemplateSensorBind(widget)) return null;
  return (
    <p data-testid="widget-foreach-cap" className="m-0 mt-1 text-[12.5px] text-ink-muted">
      {widget.type === 'chart'
        ? ti('dash.w.capTop', { top: formatNumber(Number(widget.options.top ?? 0) || 0, 0) })
        : ti('dash.w.capSetting')}
    </p>
  );
}

export type AggregatePayload = {
  value: number | null;
  unit: string | null;
  status: Status;
  copies: number;
  items_without_value: number;
};

export function isAggregatePayload(d: unknown): d is AggregatePayload {
  return !!d && typeof d === 'object' && 'copies' in d && 'items_without_value' in d;
}

export function AggregateValue({ widget, data }: { widget: DashWidget; data: AggregatePayload }) {
  const { t } = useTranslation();
  const ti = useInfraT();
  const agg = String(widget.options.aggregate ?? '');
  const decimals = (widget.options.decimals as number | null | undefined) ?? null;
  const none = data.value === null;
  const text =
    agg === 'count_not_up'
      ? formatNumber(data.value ?? 0, 0)
      : valueText(data.value, data.unit ?? '', decimals);
  return (
    <div
      className="flex h-full min-h-0 flex-col justify-between gap-1"
      data-testid="value-aggregate"
      data-aggregate={agg}
    >
      <bdi
        dir="ltr"
        data-testid="value-text"
        className={cx(
          'num block truncate text-[clamp(26px,3vw,40px)] font-semibold leading-tight tracking-[-0.02em]',
          none ? 'text-ink-subtle' : statusClass(data.status, STATUS_TEXT),
        )}
      >
        {none ? ti('dash.w.noValue') : text}
      </bdi>
      <div className="flex min-w-0 flex-wrap items-center gap-x-2 gap-y-0.5 text-[13px] text-ink-muted">
        <span
          className={cx('inline-flex items-center gap-1', statusClass(data.status, STATUS_TEXT))}
        >
          <StatusGlyph status={data.status} />
          {t(`status.${data.status}`)}
        </span>
        <span data-testid="value-aggregate-copies">
          {ti(`dash.w.agg.${agg}`, { defaultValue: agg })} ·{' '}
          {ti('dash.w.copies', { count: data.copies, n: formatNumber(data.copies, 0) })}
          {data.items_without_value > 0 && (
            <> · {ti('dash.w.withoutValue', { n: formatNumber(data.items_without_value, 0) })}</>
          )}
        </span>
      </div>
    </div>
  );
}
