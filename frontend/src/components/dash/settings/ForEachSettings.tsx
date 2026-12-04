// [infra-S3] S3-F7: the widget editor's options for a widget bound to a `for_each` template sensor
// (data-model § [infra-S3] "Widgets over for_each copies"; api.md 8f643fd): `aggregate` (sum / max /
// min / count_not_up, required on a `value`), `copy_order` (item / status; `order` stays the chart's desc / asc) on the list types and the
// chart, the chart's `top`. Replaces the type's own pickers (the binding stays the template's).
import { useQuery } from '@tanstack/react-query';
import { useTranslation } from 'react-i18next';
import type { DashWidget } from '../../../api/dashboards';
import { infraApi } from '../../../api/infra';
import { useInfraT } from '../../../i18n/infra';
import { Field, Select } from '../../ui';
import { AGGREGATES, ORDERS } from '../widgets/ForEach';
import { l10n } from '../widgetUtil';

type TemplateSensor = { template: string; sensor: string; channel: string | null };

/** Whether the widget's template sensor is a `for_each` one (from the template's definition). */
export function useForEachSensor(ts: TemplateSensor | null): {
  forEach: boolean;
  name: string | null;
} {
  const { i18n } = useTranslation();
  const q = useQuery({
    queryKey: ['infra', 'template', ts?.template ?? ''],
    queryFn: () => infraApi.template(ts!.template),
    enabled: !!ts,
    staleTime: 5 * 60_000,
  });
  const s = q.data?.sensors?.find((x) => x.id === ts?.sensor);
  return {
    forEach: !!s?.for_each,
    name: s ? (typeof s.name === 'string' ? s.name : l10n(s.name, i18n.language)) || s.id : null,
  };
}

/** A value bound to a for_each sensor needs an aggregate (the server answers 422 otherwise). */
export function forEachCodes(w: DashWidget, forEach: boolean): string[] {
  if (!forEach) return [];
  if (w.type === 'value' && !w.options.aggregate) return ['foreach_aggregate_required'];
  if (w.type === 'gauge') return ['foreach_needs_list'];
  return [];
}

export function ForEachSettings({
  w,
  name,
  setOpt,
}: {
  w: DashWidget;
  name: string | null;
  setOpt: (k: string, v: unknown) => void;
}) {
  const ti = useInfraT();
  const opt = (k: string) => w.options[k];
  return (
    <div className="grid gap-3" data-testid="set-foreach">
      <p className="m-0 text-[13px] text-ink-muted">
        {ti('dash.set.foreach', { name: name ?? '' })}
      </p>
      <div className="grid gap-3 sm:grid-cols-2">
        {w.type === 'value' && (
          <Field label={ti('dash.set.aggregate')} required>
            <Select
              data-testid="set-aggregate"
              value={String(opt('aggregate') ?? '')}
              onChange={(e) => setOpt('aggregate', e.target.value || null)}
            >
              <option value="">—</option>
              {AGGREGATES.map((a) => (
                <option key={a} value={a}>
                  {ti(`dash.w.agg.${a}`)}
                </option>
              ))}
            </Select>
          </Field>
        )}
        {w.type !== 'value' && w.type !== 'gauge' && (
          <Field label={ti('dash.set.copyOrder')}>
            <Select
              data-testid="set-copy-order"
              value={String(opt('copy_order') ?? 'item')}
              onChange={(e) => setOpt('copy_order', e.target.value)}
            >
              {ORDERS.map((o) => (
                <option key={o} value={o}>
                  {ti(`dash.set.copyOrders.${o}`)}
                </option>
              ))}
            </Select>
          </Field>
        )}
        {w.type === 'chart' && (
          <Field label={ti('dash.set.top')}>
            <Select
              data-testid="set-top"
              value={String(opt('top') ?? '')}
              onChange={(e) => setOpt('top', e.target.value ? Number(e.target.value) : null)}
            >
              <option value="">—</option>
              {[1, 2, 3, 4, 5, 6, 7, 8].map((n) => (
                <option key={n} value={n}>
                  {n}
                </option>
              ))}
            </Select>
          </Field>
        )}
      </div>
    </div>
  );
}
