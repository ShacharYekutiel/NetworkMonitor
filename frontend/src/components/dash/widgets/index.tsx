// [dash-D1] One widget, by type: the frame (or the bare block) and the type's renderer.
import type { ReactNode } from 'react';
import type {
  DashWidget,
  GaugePayload,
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

type Renderer = (w: DashWidget, r: WidgetResult, ctx: WidgetCtx) => ReactNode;

/** Renderers of the `ok` state; the other types arrive with D1-F5. */
export const RENDERERS: Partial<Record<WidgetType, Renderer>> = {
  value: (w, r, ctx) => <ValueWidget widget={w} data={r.data as ValuePayload} kiosk={ctx.kiosk} />,
  gauge: (w, r, ctx) => <GaugeWidget widget={w} data={r.data as GaugePayload} kiosk={ctx.kiosk} />,
  text: (w, _r, ctx) => <TextWidget widget={w} kiosk={ctx.kiosk} />,
};

export function registerRenderer(type: WidgetType, r: Renderer): void {
  RENDERERS[type] = r;
}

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
      return <BuiltinWidget widget={widget} result={result} onEmpty={onEmpty} />;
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
      {result?.state === 'ok' && render ? render(widget, result, ctx) : null}
    </WidgetFrame>
  );
}
