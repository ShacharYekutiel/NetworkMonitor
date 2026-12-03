// [dash-D1] D1-F8: new widgets and the client-side checks of a widget's settings.
import { describe, expect, it } from 'vitest';
import { WIDGET_TYPES, type DashWidget } from '../../../api/dashboards';
import { mkWidget } from '../../../test/dashFixtures';
import {
  checkWidget,
  DEFAULT_OPTIONS,
  emptySelector,
  newWidget,
  newWidgetId,
  regexValid,
} from './defaults';

const existing = [mkWidget('a', 'value', 0, 0, 3, 2), mkWidget('b', 'text', 3, 0, 6, 4)];

describe('[dash-D1] new widgets', () => {
  it.each(WIDGET_TYPES)('%s: defaults filled, placed under the others at the start edge', (t) => {
    const w = newWidget(t, existing, 'problems', () => 0.5);
    expect(w.id).toMatch(/^[a-z0-9][a-z0-9_-]{0,31}$/);
    expect(w).toMatchObject({ type: t, x: 0, y: 4, title: null });
    expect(w.options).toEqual(DEFAULT_OPTIONS[t]);
    expect(w.options).not.toBe(DEFAULT_OPTIONS[t]); // a copy
    expect(w.x + w.w).toBeLessThanOrEqual(12);
  });

  it('a new status list shows problems only (owner decision 2026-12-03)', () => {
    expect(newWidget('status_list', []).options.show).toBe('problems');
  });

  it('binds: none for text, the block for builtin, an unset sensor, an empty selector', () => {
    expect(newWidget('text', []).bind).toBeNull();
    expect(newWidget('builtin', [], 'recent_events').bind).toEqual({
      builtin: { block: 'recent_events', scope: null },
    });
    expect(newWidget('value', []).bind).toEqual({ sensor: { sensor_id: 0, channel: null } });
    expect(newWidget('chart', []).bind).toEqual({ series: [] });
    expect(newWidget('table', []).bind).toEqual({ selector: emptySelector() });
  });

  it('ids are unique in the dashboard', () => {
    let n = 0;
    const seq = [0.1, 0.1, 0.2];
    const id = newWidgetId([{ id: newWidgetId([], () => 0.1) }], () => seq[n++]);
    expect(id).toBe(newWidgetId([], () => 0.2));
  });
});

describe('[dash-D1] widget checks', () => {
  const sensor = (id: number): DashWidget['bind'] => ({ sensor: { sensor_id: id, channel: null } });
  it('value / gauge need a sensor; a gauge min below max', () => {
    expect(checkWidget({ ...mkWidget('v', 'value', 0, 0, 3, 2), bind: sensor(0) }, [])).toEqual([
      'sensor_required',
    ]);
    expect(checkWidget({ ...mkWidget('v', 'value', 0, 0, 3, 2), bind: sensor(5) }, [])).toEqual([]);
    const g = {
      ...mkWidget('g', 'gauge', 0, 0, 3, 2),
      bind: sensor(5),
      options: { min: 10, max: 10 },
    };
    expect(checkWidget(g, [])).toEqual(['min_max']);
    expect(checkWidget({ ...g, options: { min: null, max: 10 } }, [])).toEqual([]);
  });

  it('text: at most 4096 bytes (UTF-8)', () => {
    const t = mkWidget('t', 'text', 0, 0, 3, 2);
    expect(checkWidget({ ...t, options: { markdown: 'א'.repeat(2048) } }, [])).toEqual([]);
    expect(checkWidget({ ...t, options: { markdown: 'א'.repeat(2049) } }, [])).toEqual([
      'text_too_long',
    ]);
  });

  it('selectors: regex, channel for top_n / chart, top for a chart, the picker exists, table columns', () => {
    const sel = (p: object) => ({ selector: { ...emptySelector(), ...p } });
    const top = { ...mkWidget('n', 'top_n', 0, 0, 3, 2), bind: sel({ name_regex: '(' }) };
    expect(checkWidget(top, [])).toEqual(['regex_invalid', 'channel_required']);
    const chart = {
      ...mkWidget('c', 'chart', 0, 0, 3, 2),
      bind: sel({ channel: 'in_bps' }),
      options: { top: null },
    };
    expect(checkWidget(chart, [])).toEqual(['top_required']);
    expect(checkWidget({ ...chart, options: { top: 3 } }, [])).toEqual([]);
    const grid = {
      ...mkWidget('s', 'status_grid', 0, 0, 3, 2),
      bind: sel({ scope: { var: 'dev' } }),
    };
    expect(checkWidget(grid, [])).toEqual(['unknown_variable']);
    expect(
      checkWidget(grid, [{ key: 'dev', type: 'device', label: 'D', default: null, filter: {} }]),
    ).toEqual([]);
    const table = {
      ...mkWidget('t', 'table', 0, 0, 3, 2),
      bind: sel({}),
      options: { columns: [] },
    };
    expect(checkWidget(table, [])).toEqual(['columns_required']);
    expect(checkWidget({ ...mkWidget('l', 'status_list', 0, 0, 3, 2), bind: null }, [])).toEqual([
      'binding_missing',
    ]);
  });

  it('chart series: 1–8, each once, each with a channel', () => {
    const c = (series: { sensor_id: number; channel: string }[]) => ({
      ...mkWidget('c', 'chart', 0, 0, 3, 2),
      bind: { series },
    });
    expect(checkWidget(c([]), [])).toEqual(['series_count']);
    expect(
      checkWidget(
        c([
          { sensor_id: 1, channel: 'a' },
          { sensor_id: 1, channel: 'a' },
        ]),
        [],
      ),
    ).toEqual(['series_count']);
    expect(checkWidget(c([{ sensor_id: 1, channel: '' }]), [])).toEqual(['channel_required']);
    expect(
      checkWidget(
        c([
          { sensor_id: 1, channel: 'a' },
          { sensor_id: 1, channel: 'b' },
        ]),
        [],
      ),
    ).toEqual([]);
    expect(checkWidget({ ...mkWidget('b', 'builtin', 0, 0, 3, 2), bind: null }, [])).toEqual([
      'binding_missing',
    ]);
  });

  it('regex: the browser’s check, at most 200 characters', () => {
    expect(regexValid('^core-(a|b)$')).toBe(true);
    expect(regexValid('[')).toBe(false);
    expect(regexValid('a'.repeat(201))).toBe(false);
  });
});
