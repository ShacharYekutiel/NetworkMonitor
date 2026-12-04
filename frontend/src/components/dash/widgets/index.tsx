// [dash-D1] One widget, by type: the frame (or the bare block) and the type's renderer.
import type { ReactNode } from 'react';
import type {
  ChartPayload,
  DashWidget,
  GaugePayload,
  StatusGridPayload,
  StatusListPayload,
  TablePayload,
  TopNPayload,
  ValuePayload,
  WidgetResult,
  WidgetType,
} from '../../../api/dashboards';
import { WidgetFrame, WidgetState, type WidgetCtx } from '../WidgetFrame';
import { AUTO_HEIGHT } from '../widgetUtil';
import { BuiltinWidget } from './Builtin';
import { GaugeWidget } from './Gauge';
import { TextWidget } from './Text';
import { ValueWidget } from './Value';
import { StatusGridWidget } from './StatusGrid';
import { StatusListWidget } from './StatusList';
import { TableWidget } from './Table';
import { ChartWidget } from './Chart';
import { TopNWidget } from './TopN';
import {
  AggregateValue,
  emptyReasonOf,
  ForEachCapNote,
  isAggregatePayload,
  NoItems,
} from './ForEach';

type Renderer = (w: DashWidget, r: WidgetResult, ctx: WidgetCtx) => ReactNode;

/** Renderers of the `ok` state per type (`builtin` renders bare, below). */
export const RENDERERS: Record<Exclude<WidgetType, 'builtin'>, Renderer> = {
  // [infra-S3] S3-F7: a value with `aggregate` over the copies of a for_each sensor
  value: (w, r, ctx) =>
    isAggregatePayload(r.data) ? (
      <AggregateValue widget={w} data={r.data} />
    ) : (
      <ValueWidget widget={w} data={r.data as ValuePayload} kiosk={ctx.kiosk} />
    ),
  gauge: (w, r, ctx) => <GaugeWidget widget={w} data={r.data as GaugePayload} kiosk={ctx.kiosk} />,
  text: (w, _r, ctx) => <TextWidget widget={w} kiosk={ctx.kiosk} />,
  status_grid: (w, r, ctx) => (
    <StatusGridWidget widget={w} data={r.data as StatusGridPayload} result={r} kiosk={ctx.kiosk} />
  ),
  status_list: (w, r, ctx) => (
    <StatusListWidget widget={w} data={r.data as StatusListPayload} result={r} kiosk={ctx.kiosk} />
  ),
  table: (w, r, ctx) => (
    <TableWidget
      widget={w}
      data={r.data as TablePayload}
      result={r}
      kiosk={ctx.kiosk}
      phone={ctx.phone}
      page={ctx.page?.(w.id)}
      onPage={ctx.onPage ? (p) => ctx.onPage?.(w.id, p) : undefined}
    />
  ),
  chart: (w, r, ctx) => <ChartWidget widget={w} data={r.data as ChartPayload} phone={ctx.phone} />,
  top_n: (w, r, ctx) => (
    <TopNWidget widget={w} data={r.data as TopNPayload} result={r} kiosk={ctx.kiosk} />
  ),
};

export function DashWidgetView({
  widget,
  result,
  ctx,
  onEmpty,
}: {
  widget: DashWidget;
  result: WidgetResult | undefined;
  ctx: WidgetCtx;
  onEmpty?: (id: string, empty: boolean) => void;
}) {
  if (widget.type === 'builtin') {
    if (result?.state === 'ok')
      return <BuiltinWidget widget={widget} result={result} onEmpty={onEmpty} kiosk={ctx.kiosk} />;
    return (
      <div
        data-testid="dash-widget"
        data-widget-id={widget.id}
        data-widget-type="builtin"
        data-state={result?.state ?? 'pending'}
        className="h-full"
      >
        <WidgetState widget={widget} result={result} ctx={ctx} />
      </div>
    );
  }
  const render = RENDERERS[widget.type];
  return (
    <WidgetFrame widget={widget} result={result} ctx={ctx} fill={!AUTO_HEIGHT.has(widget.type)}>
      {/* [infra-S3] S3-F7: zero copies of a for_each sensor → "No items configured" */}
      {result?.state === 'ok' && emptyReasonOf(result) === 'no_items' ? (
        <NoItems />
      ) : result?.state === 'ok' && render ? (
        <>
          {render(widget, result, ctx)}
          <ForEachCapNote widget={widget} result={result} />
        </>
      ) : null}
    </WidgetFrame>
  );
}
