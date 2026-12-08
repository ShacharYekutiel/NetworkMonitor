// [infra-S3] S3-F7: widgets over all copies of a `for_each` template sensor (api.md 8f643fd): a
// list with the copies' names, zero copies ("No items configured"), the truncated line naming what
// limits it (setting for lists, Top for a chart), the value aggregate (value, worst status, copies,
// items without a value), and the editor's aggregate / order for for_each sensors; he / en, phone.
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import i18n from '../../../i18n';
import { mockFetch } from '../../../test/v13';
import { DashWrap, dashRoutes, stubViewport } from '../../../test/dash';
import { mkWidget, ok } from '../../../test/dashFixtures';
import type { DashWidget, StatusListPayload, WidgetResult } from '../../../api/dashboards';
import type { WidgetCtx } from '../WidgetFrame';
import { WidgetSettings } from '../settings/WidgetSettings';
import { DashWidgetView } from '.';

vi.mock('../../../lib/echarts', () => ({
  initChart: () => ({ setOption: vi.fn(), resize: vi.fn(), dispose: vi.fn() }),
  flatTooltip: () => ({}),
}));

const ctx = (o: Partial<WidgetCtx> = {}): WidgetCtx => ({ canEdit: true, variables: [], ...o });
const TS = {
  template_sensor: {
    template: 'windows_app_generic',
    sensor: 'counter',
    channel: null,
    scope: { device_of: 'server' },
  },
};
const fe = (type: DashWidget['type'], options: Record<string, unknown> = {}) =>
  mkWidget('w1', type, 0, 0, 6, 4, { bind: TS as unknown as DashWidget['bind'], options });
const LIST: StatusListPayload = {
  of: 'sensors',
  rows: ['CPU queue', 'Pages/s'].map((name, i) => ({
    id: 100 + i,
    name,
    status: i ? 'warning' : 'up',
    message: '',
    since: null,
    acknowledged: false,
    device_id: 7,
    device_name: 'srv1',
    group_name: null,
    item_id: i ? 'pages' : 'cpu_q',
  })),
  total: 5,
  problems: 1,
};
function setup(lang: 'en' | 'he' = 'en') {
  mockFetch(
    dashRoutes({ dashboards: true, lang }, (_m, url) =>
      url === '/api/device-templates/windows_app_generic'
        ? {
            status: 200,
            body: {
              id: 'windows_app_generic',
              name: 'Service on Windows',
              params: [],
              queries: [],
              views: [],
              instance_sets: [],
              sensors: [
                {
                  id: 'counter',
                  name: { en: 'Counter {item.name}', he: 'מונה {item.name}' },
                  query: 'counter',
                  for_each: 'counters',
                },
                { id: 'availability', name: 'Availability', query: 'svc' },
              ],
            },
          }
        : undefined,
    ),
  );
}
const show = (n: React.ReactNode) => render(<DashWrap>{n}</DashWrap>);

beforeEach(async () => {
  stubViewport(1280);
  await i18n.changeLanguage('en');
  setup();
});
afterEach(async () => {
  vi.unstubAllGlobals();
  await i18n.changeLanguage('en');
});

describe('[infra-S3] S3-F7 widgets over copies', () => {
  it('empty_reason only from data (09008ad): on the result itself it is not read', () => {
    const r = { ...ok(LIST), empty_reason: 'no_items' } as WidgetResult;
    show(<DashWidgetView widget={fe('status_list', { show: 'all' })} result={r} ctx={ctx()} />);
    expect(screen.queryByTestId('widget-no-items')).toBeNull();
  });

  it('a list shows the copies by name; "Showing 2 of 5 copies" with the setting, not the generic line', () => {
    const r: WidgetResult = { ...ok(LIST), truncated: true };
    show(<DashWidgetView widget={fe('status_list', { show: 'all' })} result={r} ctx={ctx()} />);
    expect(screen.getByText('CPU queue')).toBeInTheDocument();
    expect(screen.getByText('Pages/s')).toBeInTheDocument();
    const cap = screen.getByTestId('widget-foreach-cap');
    expect(cap).toHaveTextContent('Showing 2 of 5 copies.');
    expect(cap).toHaveTextContent('“Items per selector” (dashboards_max_selector_items)');
    expect(screen.queryByTestId('widget-truncated')).toBeNull();
  });

  it('table and grid over copies say the same (he)', async () => {
    await i18n.changeLanguage('he');
    const rows = LIST.rows.map((x) => ({
      ...x,
      type: 'win_query',
      value: { channel: 'value', value: 1, unit: '' },
      address: null,
    }));
    const t = {
      ...ok({
        columns: ['name', 'status', 'value', 'since'],
        rows,
        total: 57,
        page_size: 2,
        next_cursor: null,
        prev_cursor: null,
      } as never),
      truncated: true,
    };
    const { unmount } = show(<DashWidgetView widget={fe('table')} result={t} ctx={ctx()} />);
    expect(screen.getByTestId('widget-foreach-cap')).toHaveTextContent('מוצגים 2 מתוך 57 עותקים.');
    unmount();
    const items = LIST.rows.map((x) => ({ ...x, counts: null }));
    const g = {
      ...ok({ of: 'sensors', items, groups: null, total: 9, shown: 2 } as never),
      truncated: true,
    };
    show(<DashWidgetView widget={fe('status_grid')} result={g} ctx={ctx()} />);
    expect(screen.getByTestId('widget-foreach-cap')).toHaveTextContent('מוצגים 2 מתוך 9 עותקים.');
    expect(screen.getByTestId('widget-foreach-cap')).toHaveTextContent(
      'dashboards_max_selector_items',
    );
  });

  const series = (n: number) =>
    Array.from({ length: n }, (_, i) => ({
      sensor_id: 200 + i,
      sensor_name: `Counter ${i}`,
      device_name: 'srv1',
      channel: 'value',
      unit: '',
      points: [],
      downsampled: false,
      item_id: `c${i}`,
    }));
  it('a chart over copies: "Showing 3 of 57 copies" with its Top (en)', () => {
    const r: WidgetResult = {
      ...ok({ range: '24h', from: '', to: '', series: series(3), total: 57 } as never),
      truncated: true,
    };
    show(<DashWidgetView widget={fe('chart', { top: 3 })} result={r} ctx={ctx()} />);
    const cap = screen.getByTestId('widget-foreach-cap');
    expect(cap).toHaveTextContent('Showing 3 of 57 copies.');
    expect(cap).toHaveTextContent("The limit is the widget's “Top” (3).");
  });

  it('a chart without total: "Showing the first N copies"; without Top: the chart setting (he)', async () => {
    const r: WidgetResult = {
      ...ok({ range: '24h', from: '', to: '', series: series(4) } as never),
      truncated: true,
    };
    const { unmount } = show(<DashWidgetView widget={fe('chart')} result={r} ctx={ctx()} />);
    expect(screen.getByTestId('widget-foreach-count')).toHaveTextContent(
      'Showing the first 4 copies.',
    );
    expect(screen.getByTestId('widget-foreach-cap')).toHaveTextContent(
      'dashboards_max_chart_series',
    );
    unmount();
    await i18n.changeLanguage('he');
    show(<DashWidgetView widget={fe('chart')} result={r} ctx={ctx({ phone: true })} />);
    expect(screen.getByTestId('widget-foreach-count')).toHaveTextContent(
      'מוצגים 4 העותקים הראשונים.',
    );
  });

  it('a selector widget that is not over copies keeps the generic line', () => {
    const plain = { ...LIST, rows: LIST.rows.map(({ item_id: _x, ...r }) => r) };
    const w = mkWidget('w9', 'status_list', 0, 0, 6, 4, { options: { show: 'all' } });
    show(<DashWidgetView widget={w} result={{ ...ok(plain), truncated: true }} ctx={ctx()} />);
    expect(screen.getByTestId('widget-truncated')).toHaveTextContent('Showing 2 of 5');
    expect(screen.queryByTestId('widget-foreach-cap')).toBeNull();
  });

  it('no_items on grid, table and chart: the empty state, not the widget', () => {
    for (const [type, data] of [
      [
        'status_grid',
        { of: 'sensors', items: [], groups: null, total: 0, shown: 0, empty_reason: 'no_items' },
      ],
      [
        'table',
        {
          columns: ['name', 'status', 'value', 'since'],
          rows: [],
          total: 0,
          page_size: 50,
          next_cursor: null,
          prev_cursor: null,
          empty_reason: 'no_items',
        },
      ],
      ['chart', { range: '24h', from: '', to: '', series: [], empty_reason: 'no_items' }],
    ] as const) {
      const { unmount } = show(
        <DashWidgetView widget={fe(type)} result={ok(data as never)} ctx={ctx()} />,
      );
      expect(screen.getByTestId('widget-no-items')).toHaveTextContent('No items configured');
      unmount();
    }
  });

  it('zero copies: "No items configured" (en / he), not an error', async () => {
    const r = ok({ ...LIST, rows: [], total: 0, empty_reason: 'no_items' } as never);
    const { unmount } = show(<DashWidgetView widget={fe('status_list')} result={r} ctx={ctx()} />);
    expect(screen.getByTestId('widget-no-items')).toHaveTextContent('No items configured');
    expect(screen.queryByTestId('widget-error')).toBeNull();
    unmount();
    await i18n.changeLanguage('he');
    show(
      <DashWidgetView
        widget={fe('value', { aggregate: 'sum' })}
        result={ok({ empty_reason: 'no_items' } as never)}
        ctx={ctx({ phone: true })}
      />,
    );
    expect(screen.getByTestId('widget-no-items')).toHaveTextContent('לא הוגדרו פריטים');
  });

  it('value with aggregate: the value, the worst status, copies and items without a value', () => {
    const r = ok({
      sensor: null,
      sparkline: null,
      channel: {
        key: 'value',
        name: 'Value',
        unit: '',
        value: 3,
        status: 'warning',
        warning_min: null,
        warning_max: null,
        down_min: null,
        down_max: null,
      },
      aggregate: { op: 'count_not_up', copies: 4, items_without_value: 1 },
    } as never);
    show(
      <DashWidgetView widget={fe('value', { aggregate: 'count_not_up' })} result={r} ctx={ctx()} />,
    );
    const v = screen.getByTestId('value-aggregate');
    expect(v).toHaveAttribute('data-aggregate', 'count_not_up');
    expect(screen.getByTestId('value-text')).toHaveTextContent('3');
    expect(v).toHaveTextContent('Warning');
    expect(screen.getByTestId('value-aggregate-copies')).toHaveTextContent(
      'Not up · 4 copies · 1 without a value',
    );
  });
});

describe('[infra-S3] S3-F7 editor', () => {
  const open = (w: DashWidget) => {
    const onApply = vi.fn();
    show(<WidgetSettings widget={w} name="X" variables={[]} onApply={onApply} onClose={vi.fn()} />);
    return onApply;
  };
  it('value over a for_each sensor: the aggregate is required, then applied', async () => {
    const onApply = open(fe('value'));
    const sel = (await screen.findByTestId('set-aggregate')) as HTMLSelectElement;
    expect(screen.getByTestId('set-foreach')).toHaveTextContent(
      'Shows every copy of “Counter {item.name}”',
    );
    fireEvent.click(screen.getByTestId('settings-apply'));
    expect(screen.getByTestId('settings-errors')).toHaveTextContent(
      'Choose how to combine the copies',
    );
    expect(onApply).not.toHaveBeenCalled();
    fireEvent.change(sel, { target: { value: 'max' } });
    fireEvent.click(screen.getByTestId('settings-apply'));
    await waitFor(() => expect(onApply).toHaveBeenCalled());
    expect(onApply.mock.calls[0][0].options.aggregate).toBe('max');
    expect(onApply.mock.calls[0][0].bind).toEqual(TS);
  });
  it('a list over a for_each sensor: order item / status', async () => {
    const onApply = open(fe('status_grid'));
    const sel = (await screen.findByTestId('set-copy-order')) as HTMLSelectElement;
    expect(sel.value).toBe('item');
    fireEvent.change(sel, { target: { value: 'status' } });
    fireEvent.click(screen.getByTestId('settings-apply'));
    await waitFor(() => expect(onApply).toHaveBeenCalled());
    expect(onApply.mock.calls[0][0].options.copy_order).toBe('status');
    expect(onApply.mock.calls[0][0].options.order).toBeUndefined();
  });
  it('a chart over copies: copy_order beside the chart’s own desc / asc order (kept)', async () => {
    const onApply = open(fe('chart', { order: 'asc', top: 3 }));
    fireEvent.change(await screen.findByTestId('set-copy-order'), { target: { value: 'status' } });
    fireEvent.click(screen.getByTestId('settings-apply'));
    await waitFor(() => expect(onApply).toHaveBeenCalled());
    expect(onApply.mock.calls[0][0].options).toMatchObject({
      copy_order: 'status',
      order: 'asc',
      top: 3,
    });
  });
  it('a plain template sensor: no for_each options', async () => {
    open(
      mkWidget('w2', 'status_grid', 0, 0, 6, 4, {
        bind: { template_sensor: { ...TS.template_sensor, sensor: 'availability' } } as never,
      }),
    );
    await waitFor(() => expect(screen.getByTestId('widget-settings')).toBeInTheDocument());
    await new Promise((r) => setTimeout(r, 20));
    expect(screen.queryByTestId('set-foreach')).toBeNull();
  });
});
