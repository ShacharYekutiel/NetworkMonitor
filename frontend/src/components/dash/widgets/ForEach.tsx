// [infra-S3] S3-F7: widgets over all copies of a `for_each` template sensor (api.md § [infra-S3]
// "D1 binding template_sensor over all copies", 8f643fd): the zero-copies text (`empty_reason:
// "no_items"`), the truncation line naming what limits the list (the setting
// `dashboards_max_selector_items` for lists, the widget's own `top` for a chart), and the `value`
// aggregate (`options.aggregate` sum / max / min / count_not_up: the value, the worst copy's status,
// how many copies and how many without a value). List items are the ordinary rows of each type (plus
// an optional `item_id`); the copy table's columns are name / status / value / since (09008ad).
import { useTranslation } from 'react-i18next';
import type { DashWidget, AggregateValuePayload, WidgetResult } from '../../../api/dashboards';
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

/** `data.empty_reason` (09008ad): zero copies of a for_each sensor. */
export function emptyReasonOf(r: WidgetResult | undefined): string | null {
  if (!r || r.state !== 'ok') return null;
  return (r.data as { empty_reason?: string | null } | null)?.empty_reason ?? null;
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

/** The rows of a payload whatever the type (grid items, list / table rows, chart series). */
function rowsOf(d: unknown): { item_id?: string | null }[] {
  const o = (d ?? {}) as { items?: unknown[]; rows?: unknown[]; series?: unknown[] };
  return (o.items ?? o.rows ?? o.series ?? []) as { item_id?: string | null }[];
}

/** The payload's rows are copies of a for_each sensor (they carry `item_id`). */
export function isCopiesPayload(d: unknown): boolean {
  return rowsOf(d).some((r) => typeof r?.item_id === 'string');
}

/**
 * Under a truncated widget over copies (S3-14): "Showing 20 of 57 copies" (or "Showing the first N
 * copies" when the payload has no total) and what limits it — the setting
 * `dashboards_max_selector_items` for lists, the chart's Top (else `dashboards_max_chart_series`).
 */
export function ForEachCapNote({ widget, result }: { widget: DashWidget; result: WidgetResult }) {
  const ti = useInfraT();
  if (!result.truncated || !(isTemplateSensorBind(widget) || isCopiesPayload(result.data)))
    return null;
  const d = (result.data ?? {}) as { total?: number; series?: unknown[] };
  const shown = rowsOf(result.data).length;
  const total = typeof d.total === 'number' ? d.total : null;
  const top = Number(widget.options.top ?? 0) || 0;
  const limit =
    widget.type === 'chart'
      ? top
        ? ti('dash.w.capTop', { top: formatNumber(top, 0) })
        : ti('dash.w.capChartSetting')
      : ti('dash.w.capSetting');
  return (
    <p data-testid="widget-foreach-cap" className="m-0 mt-1 text-[12.5px] text-ink-muted">
      <span data-testid="widget-foreach-count">
        {total !== null
          ? ti('dash.w.copiesShown', {
              shown: formatNumber(shown, 0),
              total: formatNumber(total, 0),
            })
          : ti('dash.w.copiesFirst', { count: shown, n: formatNumber(shown, 0) })}
      </span>{' '}
      {limit}
    </p>
  );
}

export function AggregateValue({
  widget,
  data,
}: {
  widget: DashWidget;
  data: AggregateValuePayload;
}) {
  const { t } = useTranslation();
  const ti = useInfraT();
  const a = data.aggregate;
  const agg = a.op || String(widget.options.aggregate ?? '');
  const decimals = (widget.options.decimals as number | null | undefined) ?? null;
  const raw = data.channel.value;
  const v = typeof raw === 'number' ? raw : raw === null ? null : Number(raw);
  const status = data.channel.status;
  const none = v === null || Number.isNaN(v);
  const text =
    agg === 'count_not_up'
      ? formatNumber(v ?? 0, 0)
      : valueText(v, data.channel.unit ?? '', decimals);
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
          none ? 'text-ink-subtle' : statusClass(status, STATUS_TEXT),
        )}
      >
        {none ? ti('dash.w.noValue') : text}
      </bdi>
      <div className="flex min-w-0 flex-wrap items-center gap-x-2 gap-y-0.5 text-[13px] text-ink-muted">
        <span className={cx('inline-flex items-center gap-1', statusClass(status, STATUS_TEXT))}>
          <StatusGlyph status={status} />
          {t(`status.${status}`)}
        </span>
        <span data-testid="value-aggregate-copies">
          {ti(`dash.w.agg.${agg}`, { defaultValue: agg })} ·{' '}
          {ti('dash.w.copies', { count: a.copies, n: formatNumber(a.copies, 0) })}
          {a.items_without_value > 0 && (
            <> · {ti('dash.w.withoutValue', { n: formatNumber(a.items_without_value, 0) })}</>
          )}
        </span>
      </div>
    </div>
  );
}
