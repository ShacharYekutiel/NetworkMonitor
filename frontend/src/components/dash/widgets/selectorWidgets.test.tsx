// [dash-D1] D1-F5: status_grid, status_list, table (cards on a phone), chart, top_n — incl.
// truncated, empty and not_found.
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, within } from '@testing-library/react';
import i18n from '../../../i18n';
import { mockFetch } from '../../../test/v13';
import { DashWrap, dashRoutes } from '../../../test/dash';
import { mkWidget, ok, state } from '../../../test/dashFixtures';
import type {
  ChartPayload,
  StatusGridPayload,
  StatusListPayload,
  TablePayload,
  TopNPayload,
  WidgetResult,
} from '../../../api/dashboards';
import { LIGHT_TOKENS } from '../../../lib/chartTokens';
import type { WidgetCtx } from '../WidgetFrame';
import { DashWidgetView } from '.';
import { chartOption } from './Chart';

const fakeChart = { setOption: vi.fn(), resize: vi.fn(), dispose: vi.fn() };
vi.mock('../../../lib/echarts', () => ({
  initChart: () => fakeChart,
  flatTooltip: () => ({}),
}));

const counts = { up: 3, warning: 1, down: 1, paused: 0, unknown: 0, unreachable: 0, total: 5 };
const ctx = (o: Partial<WidgetCtx> = {}): WidgetCtx => ({ canEdit: true, variables: [], ...o });
const sel = (r: WidgetResult, o: Partial<WidgetResult> = {}): WidgetResult => ({ ...r, ...o });

beforeEach(async () => {
  await i18n.changeLanguage('en');
  mockFetch(dashRoutes({ dashboards: true }));
  fakeChart.setOption.mockClear();
});
afterEach(() => vi.unstubAllGlobals());

const show = (n: React.ReactNode) => render(<DashWrap>{n}</DashWrap>);

describe('[dash-D1] status_grid', () => {
  const grid: StatusGridPayload = {
    of: 'devices',
    items: [
      {
        id: 7,
        name: 'core-sw1',
        status: 'down',
        counts,
        device_id: null,
        device_name: null,
        group_name: 'HQ',
        acknowledged: false,
      },
      {
        id: 8,
        name: 'edge-fw',
        status: 'up',
        counts: null,
        device_id: null,
        device_name: null,
        group_name: 'HQ',
        acknowledged: true,
      },
    ],
    groups: null,
    total: 7312,
    shown: 2,
  };
  it('tiles in status colours, links, counts, the truncation note', async () => {
    show(
      <DashWidgetView
        widget={mkWidget('g', 'status_grid', 0, 0, 6, 3, { options: { show_counts: true } })}
        result={sel(ok(grid), { truncated: true })}
        ctx={ctx()}
      />,
    );
    const tiles = await screen.findAllByTestId('grid-tile');
    expect(tiles.map((t) => t.getAttribute('data-status'))).toEqual(['down', 'up']);
    expect(within(tiles[0]).getByRole('link').getAttribute('href')).toBe('/devices/7');
    expect(tiles[0].textContent).toContain('2/5');
    expect(tiles[1].textContent).toContain('Acknowledged');
    expect(screen.getByTestId('widget-truncated').textContent).toBe('Showing 2 of 7312');
  });

  it('grouped; empty; a kiosk has no links and names what the scope left out', async () => {
    const grouped = { ...grid, groups: [{ key: 'g1', name: 'HQ', item_ids: [8, 7] }] };
    show(
      <DashWidgetView
        widget={mkWidget('g', 'status_grid', 0, 0, 6, 3)}
        result={sel(ok(grouped), { outside_scope: 3 })}
        ctx={ctx({ kiosk: true })}
      />,
    );
    const section = await screen.findByRole('region', { name: 'HQ' });
    expect(
      within(section)
        .getAllByTestId('grid-tile')
        .map((t) => t.getAttribute('data-status')),
    ).toEqual(['up', 'down']);
    expect(screen.queryAllByRole('link')).toHaveLength(0);
    expect(screen.getByTestId('widget-truncated').textContent).toContain('3 more are outside');
    show(
      <DashWidgetView
        widget={mkWidget('e', 'status_grid', 0, 0, 6, 3)}
        result={ok({ ...grid, items: [] })}
        ctx={ctx()}
      />,
    );
    expect(screen.getByText('Nothing to show')).toBeInTheDocument();
  });
});

describe('[dash-D1] status_list', () => {
  const list: StatusListPayload = {
    of: 'sensors',
    rows: [
      {
        id: 812,
        name: 'Latency',
        status: 'down',
        message: 'Timeout',
        since: null,
        acknowledged: false,
        device_id: 7,
        device_name: 'core-sw1',
        group_name: 'HQ',
      },
    ],
    total: 1,
  };
  it('an acknowledged row carries the mark (IT-X5)', async () => {
    show(
      <DashWidgetView
        widget={mkWidget('l', 'status_list', 0, 0, 6, 4)}
        result={ok({ ...list, rows: [{ ...list.rows[0], acknowledged: true }] })}
        ctx={ctx()}
      />,
    );
    expect((await screen.findByTestId('list-ack')).textContent).toContain('Acknowledged');
  });

  it('rows with device and sensor links and the message; empty = no problems', async () => {
    show(
      <DashWidgetView
        widget={mkWidget('l', 'status_list', 0, 0, 6, 4)}
        result={ok(list)}
        ctx={ctx()}
      />,
    );
    const row = await screen.findByTestId('list-row');
    expect(
      within(row)
        .getAllByRole('link')
        .map((a) => a.getAttribute('href')),
    ).toEqual(['/devices/7', '/sensors/812']);
    expect(row.textContent).toContain('Timeout');
    expect(row.textContent).toContain('Down');
    show(
      <DashWidgetView
        widget={mkWidget('m', 'status_list', 0, 0, 6, 4)}
        result={ok({ ...list, rows: [] })}
        ctx={ctx()}
      />,
    );
    expect(screen.getByText('No problems')).toBeInTheDocument();
  });

  it('problems only: the title counts the problems; none = a clear "no problems" state (2026-12-03)', async () => {
    const { unmount } = show(
      <DashWidgetView
        widget={mkWidget('p', 'status_list', 0, 0, 6, 4, {
          title: 'Core switches',
          options: { show: 'problems' },
        })}
        result={ok({ ...list, problems: 3, total: 3 })}
        ctx={ctx()}
      />,
    );
    const h = await screen.findByRole('heading');
    expect(h.textContent).toContain('Core switches (3)');
    expect(h.textContent).toContain('3 problems'); // for screen readers (the "(3)" is hidden)
    expect(screen.getByTestId('status-list-count').dataset.count).toBe('3');
    unmount();
    // no title of its own: "Problems (0)", and the state instead of an empty box
    show(
      <DashWidgetView
        widget={mkWidget('q', 'status_list', 0, 0, 6, 4, { options: { show: 'problems' } })}
        result={ok({ ...list, rows: [], total: 0, problems: 0 })}
        ctx={ctx()}
      />,
    );
    expect(await screen.findByTestId('status-list-no-problems')).toHaveTextContent('No problems');
    expect(screen.getByRole('heading').textContent).toContain('Problems (0)');
  });

  it('"all" (and a stored list without the option) keeps every row; the count shows with a title', async () => {
    show(
      <DashWidgetView
        widget={mkWidget('a', 'status_list', 0, 0, 6, 4, { title: 'Everything' })}
        result={ok({ ...list, problems: 1 })}
        ctx={ctx()}
      />,
    );
    expect(await screen.findByTestId('list-row')).toBeInTheDocument();
    expect(screen.getByTestId('status-list-count').textContent).toBe('(1)');
    expect(screen.queryByTestId('status-list-no-problems')).toBeNull();
  });

  it('Hebrew: the count and the no-problems state', async () => {
    mockFetch(dashRoutes({ dashboards: true, lang: 'he' }));
    await i18n.changeLanguage('he');
    show(
      <DashWidgetView
        widget={mkWidget('q', 'status_list', 0, 0, 6, 4, { options: { show: 'problems' } })}
        result={ok({ ...list, rows: [], total: 0, problems: 0 })}
        ctx={ctx()}
      />,
    );
    expect(await screen.findByTestId('status-list-no-problems')).toHaveTextContent('אין תקלות');
    expect(screen.getByRole('heading').textContent).toContain('תקלות (0)');
    await i18n.changeLanguage('en');
  });

  it('not_found renders the state, not the list', async () => {
    show(
      <DashWidgetView
        widget={mkWidget('l', 'status_list', 0, 0, 6, 4)}
        result={state('not_found')}
        ctx={ctx()}
      />,
    );
    expect(await screen.findByTestId('widget-not-found')).toBeInTheDocument();
    expect(screen.queryByTestId('status-list')).toBeNull();
  });
});

describe('[dash-D1] table', () => {
  const table: TablePayload = {
    columns: ['name', 'device', 'status', 'value', 'address'],
    rows: [
      {
        id: 812,
        name: 'Latency',
        device_id: 7,
        device_name: 'core-sw1',
        group_name: 'HQ',
        type: 'ping',
        status: 'warning',
        value: { channel: 'latency_ms', value: 42, unit: 'ms' },
        since: null,
        message: '',
        address: '10.0.0.1',
      },
    ],
    total: 60,
    page_size: 25,
    next_cursor: 'c2',
    prev_cursor: null,
  };
  it('the chosen columns, LTR addresses and values, sorting and paging ask for this widget', async () => {
    const onPage = vi.fn();
    show(
      <DashWidgetView
        widget={mkWidget('t', 'table', 0, 0, 12, 6, {
          options: { sort: { col: 'status', dir: 'desc' } },
        })}
        result={ok(table)}
        ctx={ctx({ onPage, page: () => undefined })}
      />,
    );
    const tbl = await screen.findByTestId('table-widget');
    expect(
      within(tbl)
        .getAllByRole('columnheader')
        .map((h) => h.textContent),
    ).toEqual(['Name', 'Device', 'Status ↓', 'Value', 'Address']);
    expect(within(tbl).getByText('10.0.0.1').getAttribute('dir')).toBe('ltr');
    expect(within(tbl).getByText('42 ms').getAttribute('dir')).toBe('ltr');
    fireEvent.click(screen.getByRole('button', { name: 'Sort by Name' }));
    expect(onPage).toHaveBeenLastCalledWith('t', {
      cursor: null,
      sort: { col: 'name', dir: 'asc' },
    });
    expect(screen.getByRole('button', { name: 'Previous' })).toBeDisabled();
    fireEvent.click(screen.getByRole('button', { name: 'Next' }));
    expect(onPage).toHaveBeenLastCalledWith('t', { cursor: 'c2' });
  });

  it('cards on a phone: name, status and the first two other columns', async () => {
    show(
      <DashWidgetView
        widget={mkWidget('t', 'table', 0, 0, 12, 6)}
        result={ok(table)}
        ctx={ctx({ phone: true })}
      />,
    );
    const card = await screen.findByTestId('table-card');
    expect(card.textContent).toContain('Latency');
    expect(card.textContent).toContain('Device');
    expect(card.textContent).toContain('Value');
    expect(card.textContent).not.toContain('Address');
    expect(screen.queryByRole('table')).toBeNull();
  });
});

describe('[dash-D1] top_n', () => {
  const top: TopNPayload = {
    rows: [
      {
        sensor_id: 1,
        sensor_name: 'CPU',
        device_id: 7,
        device_name: 'srv1',
        value: 90,
        unit: '%',
        status: 'down',
      },
      {
        sensor_id: 2,
        sensor_name: 'CPU',
        device_id: 8,
        device_name: 'srv2',
        value: 45,
        unit: '%',
        status: 'up',
      },
    ],
    candidates: 40,
  };
  it('ranked rows with values and bars; candidates', async () => {
    show(
      <DashWidgetView widget={mkWidget('n', 'top_n', 0, 0, 4, 4)} result={ok(top)} ctx={ctx()} />,
    );
    const rows = await screen.findAllByTestId('top-row');
    expect(rows[0].textContent).toContain('90%');
    expect((rows[1].querySelector('[aria-hidden] > div') as HTMLElement).style.width).toBe('50%');
    expect(screen.getByText('Top 2 of 40')).toBeInTheDocument();
  });
});

describe('[dash-D1] chart', () => {
  const chart: ChartPayload = {
    range: '24h',
    from: '2026-11-29T10:00:00Z',
    to: '2026-11-30T10:00:00Z',
    series: [
      {
        sensor_id: 1,
        sensor_name: 'Traffic',
        device_name: 'sw<1>',
        channel: 'in_bps',
        unit: 'bit/s',
        points: [
          ['2026-11-30T09:00:00Z', 1000],
          ['2026-11-30T09:05:00Z', null],
        ],
        downsampled: true,
      },
      {
        sensor_id: 2,
        sensor_name: 'Traffic',
        device_name: 'sw2',
        channel: 'in_bps',
        unit: 'bit/s',
        points: [['2026-11-30T09:00:00Z', 5]],
        downsampled: false,
      },
    ],
  };
  it('one line per series on a time axis over the range; legend below on a phone; stacked', () => {
    const o = chartOption(chart, LIGHT_TOKENS, { stacked: true, phone: true, locale: 'en-GB' });
    expect(o.xAxis.type).toBe('time');
    expect(o.xAxis.min).toBe(Date.parse(chart.from));
    expect(o.legend).toMatchObject({ bottom: 0 });
    expect(o.series.map((s) => s.name)).toEqual([
      'sw<1> · Traffic (in_bps)',
      'sw2 · Traffic (in_bps)',
    ]);
    expect(o.series[0].stack).toBe('all');
    expect(o.series[0].data[1]).toEqual([Date.parse('2026-11-30T09:05:00Z'), null]);
    const desk = chartOption(chart, LIGHT_TOKENS, {
      stacked: false,
      phone: false,
      locale: 'en-GB',
    });
    expect(desk.legend).toMatchObject({ top: 0 });
    expect(desk.series[0].stack).toBeUndefined();
    const html = desk.tooltip.formatter([
      { axisValue: Date.parse('2026-11-30T09:00:00Z'), seriesIndex: 0, value: [0, 1000] },
    ]);
    expect(html).toContain('sw&lt;1&gt;');
    expect(html).toContain('dir="ltr"');
  });

  it('renders the canvas LTR in Hebrew, the downsampling note; empty data', async () => {
    await i18n.changeLanguage('he');
    show(
      <DashWidgetView widget={mkWidget('c', 'chart', 0, 0, 6, 4)} result={ok(chart)} ctx={ctx()} />,
    );
    const el = await screen.findByTestId('chart-widget');
    expect(el.querySelector('[role="img"]')!.getAttribute('dir')).toBe('ltr');
    expect(fakeChart.setOption).toHaveBeenCalled();
    show(
      <DashWidgetView
        widget={mkWidget('d', 'chart', 0, 0, 6, 4)}
        result={ok({ ...chart, series: [{ ...chart.series[1], points: [] }] })}
        ctx={ctx()}
      />,
    );
    expect(screen.getAllByTestId('dash-widget')[1].textContent).not.toContain('canvas');
  });
});

describe('[infra-F0] F0-06 table over a template view', () => {
  it('renders the ViewPage (view columns, LTR numbers, the row-cap mark)', async () => {
    const page = {
      binding_id: 1,
      template: 'qa_appliance',
      view: 'volumes',
      title: { en: 'Volumes', he: 'כרכים' },
      columns: [
        { field: 'label', title: { en: 'Volume', he: 'כרך' }, address: false },
        { field: 'channel.used_pct', title: { en: 'Used', he: 'בשימוש' }, address: false },
        { field: 'device', title: { en: 'Appliance', he: 'מכשיר' }, address: true },
      ],
      rows: [
        {
          instance_id: 6,
          device_id: 1,
          cells: { label: 'archive', 'channel.used_pct': 4.8, device: 'qa-app' },
          status: 'up',
          since: null,
        },
        {
          instance_id: 7,
          device_id: 1,
          cells: { label: 'scratch', 'channel.used_pct': null, device: null },
          status: null,
          since: null,
        },
      ],
      total: 2,
      capped: true,
      next_cursor: null,
      prev_cursor: null,
    };
    show(
      <DashWidgetView
        widget={mkWidget('t', 'table', 0, 0, 12, 4, {
          bind: { view: { template: 'qa_appliance', view: 'volumes', scope: { var: 'app' } } },
        })}
        result={ok(page as never)}
        ctx={ctx()}
      />,
    );
    const rows = await screen.findAllByTestId('view-row');
    expect(rows).toHaveLength(2);
    expect(within(rows[0]).getByText('4.8').closest('bdi')?.getAttribute('dir')).toBe('ltr');
    expect(screen.getByTestId('view-capped')).toBeTruthy();
    expect(screen.getByText('Volume')).toBeTruthy();
  });
});
