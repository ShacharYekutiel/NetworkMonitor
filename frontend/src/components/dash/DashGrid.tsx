// [dash-D1] The dashboard grid in view mode (architecture § IT.2.6): 12 columns from 640 px, rows
// of 48 px (auto-height types grow with their content), logical placement (mirrors in Hebrew),
// blocks that render nothing collapse; one column on a phone in the mobile order, with adjacent
// value / gauge widgets two per row.
import { useCallback, useMemo, useState } from 'react';
import type { DashboardData, DashboardDefinition } from '../../api/dashboards';
import {
  collapsedRows,
  gridArea,
  mobileHeight,
  mobileRows,
  normalize,
  withoutRows,
  GAP_PX,
  ROW_PX,
} from '../../lib/dashGrid';
import { cx } from '../ui';
import type { WidgetCtx } from './WidgetFrame';
import { DashWidgetView } from './widgets';
import { AUTO_HEIGHT } from './widgetUtil';

/** Pixel height of `h` rows (rows plus the gaps between them). */
export const rowsPx = (h: number) => h * ROW_PX + (h - 1) * GAP_PX;

export function DashGrid({
  definition,
  data,
  ctx,
  phone,
}: {
  definition: DashboardDefinition;
  data: DashboardData | undefined;
  ctx: WidgetCtx;
  phone: boolean;
}) {
  const [hidden, setHidden] = useState<ReadonlySet<string>>(() => new Set());
  const onEmpty = useCallback((id: string, empty: boolean) => {
    setHidden((prev) => {
      if (prev.has(id) === empty) return prev;
      const next = new Set(prev);
      if (empty) next.add(id);
      else next.delete(id);
      return next;
    });
  }, []);
  const byId = useMemo(() => new Map(definition.widgets.map((w) => [w.id, w])), [definition]);

  // desktop: the visible widgets with collapsed rows taken out
  const placed = useMemo(() => {
    const layout = normalize(definition.widgets);
    const rows = collapsedRows(layout, hidden);
    return new Map(
      withoutRows(
        layout.filter((w) => !hidden.has(w.id)),
        rows,
      ).map((b) => [b.id, b]),
    );
  }, [definition, hidden]);

  if (phone)
    return (
      <div data-testid="dash-grid" data-layout="phone" className="grid grid-cols-1 gap-4">
        {mobileRows(definition).map((row) => (
          <div
            key={row.join('+')}
            className={cx('grid gap-4', row.length === 2 ? 'grid-cols-2' : 'grid-cols-1')}
          >
            {row.map((id) => {
              const w = byId.get(id)!;
              const auto = AUTO_HEIGHT.has(w.type);
              const px = rowsPx(mobileHeight(definition, id));
              return (
                <div
                  key={id}
                  className={cx('min-w-0', hidden.has(id) && 'hidden')}
                  style={
                    auto ? { minHeight: w.type === 'builtin' ? undefined : px } : { height: px }
                  }
                >
                  <DashWidgetView
                    widget={w}
                    result={data?.widgets[id]}
                    ctx={ctx}
                    onEmpty={onEmpty}
                  />
                </div>
              );
            })}
          </div>
        ))}
      </div>
    );

  return (
    <div
      data-testid="dash-grid"
      data-layout="desktop"
      className="grid grid-cols-12 gap-4 [grid-auto-rows:minmax(48px,auto)]"
    >
      {normalize(definition.widgets).map((w) => {
        const box = placed.get(w.id);
        const auto = AUTO_HEIGHT.has(w.type);
        return (
          <div
            key={w.id}
            data-cell={w.id}
            className={cx(
              'min-w-0',
              !box && 'hidden',
              !auto && 'h-full min-h-0',
              auto && 'self-start',
            )}
            style={
              box ? { ...gridArea(box), ...(auto ? {} : { maxHeight: rowsPx(box.h) }) } : undefined
            }
          >
            <DashWidgetView widget={w} result={data?.widgets[w.id]} ctx={ctx} onEmpty={onEmpty} />
          </div>
        );
      })}
    </div>
  );
}
