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

  it('a list shows the copies by name; truncated names the setting', () => {
    const r: WidgetResult = { ...ok(LIST), truncated: true };
    show(<DashWidgetView widget={fe('status_list', { show: 'all' })} result={r} ctx={ctx()} />);
    expect(screen.getByText('CPU queue')).toBeInTheDocument();
    expect(screen.getByText('Pages/s')).toBeInTheDocument();
    expect(screen.getByTestId('widget-foreach-cap')).toHaveTextContent(
      'dashboards_max_selector_items',
    );
  });

  it('a truncated chart names its Top', () => {
    const r: WidgetResult = {
      ...ok({ range: '24h', from: '', to: '', series: [] } as never),
      truncated: true,
    };
    show(<DashWidgetView widget={fe('chart', { top: 5 })} result={r} ctx={ctx()} />);
    expect(screen.getByTestId('widget-foreach-cap')).toHaveTextContent(
      'The chart shows the first 5 copies',
    );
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
