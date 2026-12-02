// [dash-D1] Small pure helpers of the widgets: titles, localised labels, value text.
import type { DashWidget, L10n, ValuePayload, WidgetResult } from '../../api/dashboards';
import { formatNumber, formatValue } from '../../lib/format';

/** A free-text label: as written, or the l10n object in the UI language (Hebrew falls back). */
export function l10n(v: string | L10n | null | undefined, lang: string): string {
  if (!v) return '';
  if (typeof v === 'string') return v;
  return (lang === 'he' ? v.he || v.en : v.en || v.he) ?? '';
}

/** The widget's title: the written one, else the automatic one (sensor name), else ''. */
export function widgetTitle(w: DashWidget, r: WidgetResult | undefined, lang: string): string {
  const own = l10n(w.title, lang);
  if (own) return own;
  if (r?.state === 'ok' && (w.type === 'value' || w.type === 'gauge') && r.data)
    return (r.data as ValuePayload).sensor?.name ?? '';
  return '';
}

/** Value text with the widget's `decimals` option (null = the unit's default formatting). */
export function valueText(
  value: number | string | null | undefined,
  unit: string,
  decimals: number | null | undefined,
): string {
  if (typeof value === 'string') return value;
  if (value === null || value === undefined || Number.isNaN(value)) return '—';
  if (decimals === null || decimals === undefined) return formatValue(value, unit);
  const n = formatNumber(Number(value.toFixed(decimals)), decimals);
  return unit === '%' ? `${n}%` : unit ? `${n} ${unit}` : n;
}

/** Widget types whose height follows their content in view mode (architecture § IT.2.6). */
export const AUTO_HEIGHT = new Set(['status_list', 'table', 'builtin', 'text']);

/** A sparkline path in a 100 × 30 box (gaps where a point is null). */
export function sparkPath(points: [string, number | null][]): string {
  const vals = points.map((p) => p[1]).filter((v): v is number => v !== null);
  if (vals.length < 2) return '';
  const lo = Math.min(...vals);
  const hi = Math.max(...vals);
  const span = hi - lo || 1;
  const n = points.length - 1;
  let d = '';
  let pen = false;
  points.forEach(([, v], i) => {
    if (v === null) {
      pen = false;
      return;
    }
    const x = (i / n) * 100;
    const y = 28 - ((v - lo) / span) * 26;
    d += `${pen ? 'L' : 'M'}${x.toFixed(2)} ${y.toFixed(2)} `;
    pen = true;
  });
  return d.trim();
}

/** Point on the gauge arc for fraction f (0 = left end, 1 = right end), centre (50, 50), r. */
export function arcPoint(f: number, r = 40): [number, number] {
  const a = Math.PI * Math.min(1, Math.max(0, f));
  return [50 - r * Math.cos(a), 50 - r * Math.sin(a)];
}

export function arcPath(from: number, to: number, r = 40): string {
  const [x1, y1] = arcPoint(from, r);
  const [x2, y2] = arcPoint(to, r);
  return `M${x1.toFixed(2)} ${y1.toFixed(2)} A${r} ${r} 0 0 1 ${x2.toFixed(2)} ${y2.toFixed(2)}`;
}
