// [dash-D1] D1-F8: new widgets with the defaults of data-model § Options per type, placed under the
// existing ones, and the client-side checks of a widget's settings (reason codes as the server's,
// plus a few of the form's own). Pure.
import type {
  BuiltinBlock,
  DashSelector,
  DashVariable,
  DashWidget,
  WidgetType,
} from '../../../api/dashboards';
import { bottom, COLS } from '../../../lib/dashGrid';

export const DEFAULT_OPTIONS: Record<WidgetType, Record<string, unknown>> = {
  value: { sparkline: true, decimals: null },
  gauge: { min: null, max: null },
  status_grid: { group_by: 'none', show_counts: true },
  // owner decision 2026-12-03: a new list shows problems only (stored ones keep theirs: absent = all)
  status_list: { limit: 50, include_acknowledged: true, sort: 'problems_first', show: 'problems' },
  table: {
    columns: ['name', 'device', 'status', 'value', 'since'],
    page_size: 25,
    sort: { col: 'status', dir: 'desc' },
  },
  chart: { range: '24h', top: null, order: 'desc', stacked: false },
  top_n: { n: 10, order: 'desc' },
  text: { markdown: '' },
  builtin: {},
};

/** Size of a new widget (w, h) per type. */
export const DEFAULT_SIZE: Record<WidgetType, [number, number]> = {
  value: [3, 3],
  gauge: [3, 3],
  status_grid: [6, 4],
  status_list: [6, 5],
  table: [12, 6],
  chart: [6, 5],
  top_n: [4, 5],
  text: [4, 3],
  builtin: [12, 4],
};

export const TABLE_COLUMNS = [
  'name',
  'device',
  'group',
  'type',
  'status',
  'value',
  'since',
  'message',
  'address',
] as const;

export function emptySelector(of: DashSelector['of'] = 'sensors'): DashSelector {
  return {
    of,
    scope: null,
    sensor_types: [],
    name_regex: null,
    status: [],
    channel: null,
    template: null,
  };
}

/** A widget id (`^[a-z0-9][a-z0-9_-]{0,31}$`) not used in the dashboard. */
export function newWidgetId(
  existing: readonly { id: string }[],
  rnd: () => number = Math.random,
): string {
  const used = new Set(existing.map((w) => w.id));
  for (;;) {
    const id = `w${Math.floor(rnd() * 36 ** 5)
      .toString(36)
      .padStart(5, '0')}`;
    if (!used.has(id)) return id;
  }
}

/** A new widget of `type` at the bottom of the grid (start edge), full defaults. */
export function newWidget(
  type: WidgetType,
  existing: readonly DashWidget[],
  block: BuiltinBlock = 'problems',
  rnd?: () => number,
): DashWidget {
  const [w, h] = DEFAULT_SIZE[type];
  const bind: DashWidget['bind'] =
    type === 'text'
      ? null
      : type === 'builtin'
        ? { builtin: { block, scope: null } }
        : type === 'value' || type === 'gauge'
          ? { sensor: { sensor_id: 0, channel: null } }
          : type === 'chart'
            ? { series: [] }
            : { selector: emptySelector() };
  return {
    id: newWidgetId(existing, rnd),
    type,
    x: 0,
    y: bottom(existing),
    w: Math.min(w, COLS),
    h,
    title: null,
    bind,
    options: JSON.parse(JSON.stringify(DEFAULT_OPTIONS[type])) as Record<string, unknown>,
  };
}

/** Builtin blocks that accept a `group_id` scope (data-model § Built-in blocks). */
export const SCOPED_BLOCKS: ReadonlySet<BuiltinBlock> = new Set([
  'status_counts',
  'problems',
  'acknowledged',
  'unreachable',
  'recent_events',
  'group_tiles',
  'topology_map',
]);

/** RE2 is the server's; this is the browser's best effort (the server's `regex_invalid` wins). */
export function regexValid(s: string): boolean {
  try {
    new RegExp(s, 'i');
    return s.length <= 200;
  } catch {
    return false;
  }
}

const utf8 = (s: string) => new TextEncoder().encode(s).length;

/** The reason codes of a widget's settings before Apply (empty = fine). */
export function checkWidget(w: DashWidget, vars: readonly DashVariable[]): string[] {
  const out: string[] = [];
  const b = w.bind;
  const o = w.options;
  const scopeVar = (sc: unknown) =>
    sc &&
    typeof sc === 'object' &&
    'var' in sc &&
    !vars.some((v) => v.key === (sc as { var: string }).var);
  if (w.type === 'value' || w.type === 'gauge') {
    if (!b || !('sensor' in b) || b.sensor.sensor_id < 1) out.push('sensor_required');
    if (
      w.type === 'gauge' &&
      typeof o.min === 'number' &&
      typeof o.max === 'number' &&
      o.min >= o.max
    )
      out.push('min_max');
  } else if (w.type === 'text') {
    if (utf8(String(o.markdown ?? '')) > 4096) out.push('text_too_long');
  } else if (w.type === 'builtin') {
    if (!b || !('builtin' in b)) out.push('binding_missing');
  } else if (w.type === 'chart' && b && 'series' in b) {
    const keys = b.series.map((x) => `${x.sensor_id}/${x.channel}`);
    if (
      !b.series.length ||
      b.series.length > 8 ||
      new Set(keys).size !== keys.length ||
      b.series.some((x) => x.sensor_id < 1)
    )
      out.push('series_count');
    if (b.series.some((x) => !x.channel)) out.push('channel_required');
  } else {
    if (!b || !('selector' in b)) out.push('binding_missing');
    else {
      const s = b.selector;
      if (s.name_regex && !regexValid(s.name_regex)) out.push('regex_invalid');
      if ((w.type === 'top_n' || w.type === 'chart') && !s.channel) out.push('channel_required');
      if (w.type === 'chart' && !(typeof o.top === 'number' && o.top >= 1))
        out.push('top_required');
      if (scopeVar(s.scope)) out.push('unknown_variable');
    }
    if (w.type === 'table') {
      const cols = (o.columns as string[] | undefined) ?? [];
      if (cols.length < 1 || cols.length > 9) out.push('columns_required');
    }
  }
  return out;
}

export const VAR_KEY_RE = /^[a-z][a-z0-9_]{0,15}$/;
