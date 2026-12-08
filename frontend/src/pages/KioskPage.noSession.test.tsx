// [dash-D1] D1-F11 (RC blocker, §11 D1): the NOC wall screen (/noc) runs without a session — no
// AuthProvider, no ThemeProvider, no app WS. A rotation step may be any dashboard, e.g. a
// "Duplicate the Overview" clone holding every built-in home block. Every built-in block and every
// widget type must render there without throwing ("useAuth outside AuthProvider") and without the
// error boundary. The widget types and blocks are enumerated from the registries, so a new one is
// covered automatically (and the fixtures below must name a payload for it: a type error if not).
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { render, screen, waitFor, within } from '@testing-library/react';
import i18n from '../i18n';
import {
  BUILTIN_BLOCKS,
  WIDGET_TYPES,
  type BuiltinBlock,
  type DashWidget,
  type KioskViewD1,
  type WidgetResult,
  type WidgetType,
} from '../api/dashboards';
import type { OverviewMap } from '../api/premium';
import {
  mkData,
  mkDefinition,
  mkWidget,
  ok,
  state,
  gaugePayload,
  valuePayload,
} from '../test/dashFixtures';
import { mkSensor, mockFetch } from '../test/v13';
import { HOME_BLOCKS } from '../components/home/blocks';
import { RENDERERS } from '../components/dash/widgets';
import { App } from '../App';
import { KioskAuthProvider } from '../hooks/auth';
import { KioskThemeProvider } from '../hooks/theme';
import { HomeDataOverride } from '../components/home/blocks/shared';
import { scopedDashboard } from '../components/dash/widgets/Builtin';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { MemoryRouter } from 'react-router';

vi.mock('../lib/echarts', () => ({
  initChart: () => ({ setOption: vi.fn(), resize: vi.fn(), dispose: vi.fn() }),
  flatTooltip: () => ({}),
}));

const counts = { up: 3, warning: 1, down: 1, paused: 0, unknown: 0, unreachable: 1, total: 6 };
const T = '2026-11-30T09:55:00Z';

const MAP: OverviewMap = {
  scope: { group_id: null, name: '' },
  configured: true,
  nodes: [
    {
      id: 'internet',
      kind: 'internet',
      role: 'internet',
      name: 'Internet',
      subtitle: '',
      status: 'unknown',
      problem: null,
      counts: { devices: 0, sensors: 0, down: 0, warning: 0, unreachable: 0 },
      ref: null,
      parent_id: null,
    },
    {
      id: 'd7',
      kind: 'device',
      role: 'core',
      name: 'core-sw1',
      subtitle: '10.0.0.1',
      status: 'down',
      problem: 'Ping down',
      counts: { devices: 1, sensors: 4, down: 1, warning: 0, unreachable: 0 },
      ref: { type: 'device', id: 7 },
      parent_id: 'internet',
    },
    {
      id: 'g1',
      kind: 'group',
      role: 'group',
      name: 'HQ',
      subtitle: '',
      status: 'warning',
      problem: null,
      counts: { devices: 10, sensors: 45, down: 0, warning: 1, unreachable: 1 },
      ref: { type: 'group', id: 1 },
      parent_id: 'd7',
    },
  ],
  links: [
    { from: 'internet', to: 'd7', status: 'up' },
    { from: 'd7', to: 'g1', status: 'down' },
  ],
};

/** Every built-in block's kiosk payload (api.md § Built-in block payloads), non-empty. */
const BLOCK_PAYLOADS: Record<BuiltinBlock, Record<string, unknown> | null> = {
  home_header: {
    sensor_counts: counts,
    device_counts: counts,
    problem_sensors: [mkSensor(7, 'Ping', { status: 'down' })],
    problem_count: 1,
  },
  home_map: { overview_map: MAP },
  quick_actions: null,
  status_counts: { sensor_counts: counts, device_counts: counts, group_count: 2 },
  maintenance_banner: { maintenance: { active_window_ids: [3], device_count: 2 } },
  ai_incidents: null,
  problems: {
    problem_sensors: [
      mkSensor(7, 'Ping', { status: 'down', last_status_change_at: T }),
      mkSensor(8, 'Disk', { status: 'warning', status_message: 'Disk 91%' }),
    ],
    problem_count: 2,
    severity_counts: null,
    severity_counts_unacknowledged: null,
  },
  acknowledged: {
    acknowledged_sensors: [mkSensor(9, 'HTTP', { status: 'down', last_status_change_at: T })],
    acknowledged_count: 1,
  },
  unreachable: {
    unreachable_devices: [
      {
        id: 4,
        name: 'ap-1',
        host: '10.0.0.9',
        parent_device_id: 7,
        parent_device_name: 'core-sw1',
      },
    ],
  },
  screens_nav: null,
  recent_events: {
    recent_events: [
      {
        id: 1,
        time: T,
        kind: 'status_change',
        sensor_id: 7,
        device_id: 7,
        group_id: 1,
        sensor_name: 'Ping',
        device_name: 'core-sw1',
        old_status: 'up',
        new_status: 'down',
        message: 'Timeout',
        in_maintenance: false,
      },
    ],
  },
  group_tiles: { group_tiles: [{ id: 2, name: 'North', status: 'down', counts }] },
  topology_map: {
    map: {
      nodes: [
        { id: 1, name: 'core', status: 'up', x: 0.2, y: 0.5, kind: 'switch' },
        { id: 2, name: 'edge', status: 'down', x: 0.8, y: 0.5, kind: 'router' },
      ],
      links: [{ a: 1, b: 2, status: 'down' }],
    },
  },
};

const row = (id: number, name: string, status: 'down' | 'up', acknowledged = false) => ({
  id,
  name,
  status,
  device_id: 7,
  device_name: 'core-sw1',
  group_name: 'HQ',
  acknowledged,
});

/** Every other widget type: its options / binding and a non-empty `ok` payload. */
const TYPE_FIXTURES: Record<
  Exclude<WidgetType, 'builtin'>,
  { extra?: Partial<DashWidget>; data: WidgetResult['data'] }
> = {
  value: { data: valuePayload() },
  gauge: { data: gaugePayload() },
  text: {
    extra: { options: { markdown: 'See [wiki](https://x.io) **now**' } },
    data: null,
  },
  status_grid: {
    extra: { options: { show_counts: true } },
    data: {
      of: 'devices',
      items: [
        { ...row(7, 'core-sw1', 'down'), counts, device_id: null, device_name: null },
        { ...row(8, 'edge-fw', 'up', true), counts: null, device_id: null, device_name: null },
      ],
      groups: null,
      total: 2,
      shown: 2,
    },
  },
  status_list: {
    data: {
      of: 'sensors',
      rows: [
        { ...row(11, 'Ping', 'down'), message: 'Timeout', since: T },
        { ...row(12, 'HTTP', 'up', true), message: '', since: null },
      ],
      total: 2,
      problems: 1,
    },
  },
  table: {
    data: {
      columns: [
        'name',
        'device',
        'group',
        'type',
        'status',
        'value',
        'since',
        'message',
        'address',
      ],
      rows: [
        {
          ...row(11, 'Ping', 'down'),
          type: 'ping',
          value: { channel: 'rtt', value: 12.5, unit: 'ms' },
          since: T,
          message: 'Timeout',
          address: '10.0.0.1',
        },
      ],
      total: 1,
      page_size: 25,
      next_cursor: null,
      prev_cursor: null,
    },
  },
  chart: {
    data: {
      range: '24h',
      from: '2026-11-29T10:00:00Z',
      to: '2026-11-30T10:00:00Z',
      series: [
        {
          sensor_id: 812,
          sensor_name: 'Latency',
          device_name: 'core-sw1',
          channel: 'latency_ms',
          unit: 'ms',
          points: [
            ['2026-11-30T09:00:00Z', 10],
            ['2026-11-30T09:30:00Z', 20],
          ],
          downsampled: false,
        },
      ],
    },
  },
  top_n: {
    data: {
      rows: [
        {
          sensor_id: 812,
          sensor_name: 'Latency',
          device_id: 7,
          device_name: 'core-sw1',
          value: 42,
          unit: 'ms',
          status: 'warning',
        },
      ],
      candidates: 1,
    },
  },
};

/** Non-`ok` states every widget can be in (the frame's message, its controls hidden). */
const STATES: WidgetResult[] = [
  state('error', 'internal'),
  state('unavailable', 'feature_off'),
  state('not_found', 'sensor_not_found'),
];

function wallDashboard(): NonNullable<KioskViewD1['dashboard']> {
  const widgets: DashWidget[] = [];
  const results: Record<string, WidgetResult> = {};
  let y = 0;
  for (const b of BUILTIN_BLOCKS) {
    widgets.push(
      mkWidget(`b-${b}`, 'builtin', 0, y, 12, 4, {
        bind: { builtin: { block: b, scope: null } },
      }),
    );
    results[`b-${b}`] = ok(BLOCK_PAYLOADS[b]);
    y += 4;
  }
  for (const t of WIDGET_TYPES) {
    if (t === 'builtin') continue;
    const f = TYPE_FIXTURES[t];
    widgets.push(mkWidget(`w-${t}`, t, 0, y, 6, 4, f.extra));
    results[`w-${t}`] = ok(f.data);
    STATES.forEach((s, i) => {
      widgets.push(mkWidget(`s-${t}-${i}`, t, 6, y + i, 6, 1, f.extra));
      results[`s-${t}-${i}`] = s;
    });
    y += 4;
  }
  STATES.forEach((s, i) => {
    widgets.push(
      mkWidget(`s-builtin-${i}`, 'builtin', 0, y + i, 12, 1, {
        bind: { builtin: { block: 'problems', scope: null } },
      }),
    );
    results[`s-builtin-${i}`] = s;
  });
  return {
    id: 21,
    name: 'Overview (copy)',
    revision: 1,
    definition: mkDefinition(widgets),
    data: mkData(results),
  };
}

const TOKEN = `nmk_${'k'.repeat(43)}`;
const FIXED = {
  screen: { name: 'NOC', language: 'en', widgets: ['summary'], refresh_s: 30 },
  generated_at: '2026-11-30T10:00:00Z',
  timezone: 'UTC',
  summary: null,
  down_devices: null,
  problems: null,
  recent_alerts: null,
  group_tiles: null,
  map: null,
};

beforeEach(async () => {
  await i18n.changeLanguage('en');
  vi.stubGlobal(
    'WebSocket',
    class {
      send() {}
      close() {}
      addEventListener() {}
    },
  );
});
afterEach(() => {
  vi.unstubAllGlobals();
  window.history.pushState(null, '', '/');
});

describe('[dash-D1] kiosk without a session renders every block and widget type', () => {
  it('the registries are fully covered by the fixtures', () => {
    // a block of today's page or a widget renderer that is not in the contract lists would be
    // missed by the enumeration below
    for (const b of Object.keys(HOME_BLOCKS)) expect(BUILTIN_BLOCKS).toContain(b);
    for (const t of Object.keys(RENDERERS)) expect(WIDGET_TYPES).toContain(t);
  });

  it('/noc with a rotation step holding every block and widget type: no throw, no error panel', async () => {
    window.history.pushState(null, '', `/noc#${TOKEN}`);
    const errors: unknown[] = [];
    const spy = vi.spyOn(console, 'error').mockImplementation((...a: unknown[]) => {
      errors.push(a);
    });
    const calls = mockFetch((_m, url) =>
      url.startsWith('/api/kiosk/view')
        ? {
            status: 200,
            body: {
              ...FIXED,
              rotation: { count: 1, step: 0, dwell_s: 30, next_step: 0 },
              dashboard: wallDashboard(),
            },
          }
        : undefined,
    );
    try {
      render(<App />);
      const k = await screen.findByTestId('kiosk-dashboard');
      expect(k).toHaveTextContent('Overview (copy)');
      // every widget is on the wall
      for (const b of BUILTIN_BLOCKS)
        expect(k.querySelector(`[data-widget-id="b-${b}"]`), b).not.toBeNull();
      for (const t of WIDGET_TYPES)
        if (t !== 'builtin') expect(k.querySelector(`[data-widget-id="w-${t}"]`), t).not.toBeNull();
      // the blocks show their payload
      expect(within(k).getByTestId('kiosk-headline')).toHaveTextContent('1');
      expect(k.textContent).toContain('Disk 91%');
      expect(k.textContent).toContain('ap-1');
      expect(k.textContent).toContain('North');
      expect(k.textContent).toContain('Timeout');
      // the map's tiles (read-only)
      await waitFor(() => expect(k.querySelector('[data-node="d7"]')).not.toBeNull());
      // no error panel, no "useAuth outside AuthProvider"
      expect(document.body.textContent).not.toMatch(/useAuth|AuthProvider|ThemeProvider/);
      expect(document.body.textContent).not.toMatch(/Something went wrong/i);
      expect(screen.queryByRole('alert', { name: /error/i })).toBeNull();
      expect(errors.map(String).join('\n')).not.toMatch(/outside \w+Provider/);
      // no controls on a wall: no acknowledge / explain / retry / edit buttons, no context menu
      expect(within(k).queryAllByRole('button')).toHaveLength(0);
      expect(k.querySelector('[aria-haspopup="menu"]')).toBeNull();
      // no links (to the app's pages: the wall has no session), nothing focusable (column
      // resizers), no form controls
      expect(k.querySelectorAll('a, [tabindex], input, select, textarea')).toHaveLength(0);
      // the maintenance note and the recent events are the wall's own
      expect(within(k).getByTestId('kiosk-maintenance')).toHaveTextContent('2');
      expect(within(k).getAllByTestId('kiosk-event')[0]).toHaveTextContent('core-sw1 · Ping');
      // the kiosk sends only kiosk requests (its own token, never a session call)
      // (GET /api/settings/public is the public feature list, asked before any login too)
      for (const c of calls) expect(c.url, c.url).toMatch(/^\/api\/(kiosk\/|settings\/public$)/);
    } finally {
      spy.mockRestore();
    }
  });

  // The root fix: whatever a wall renders, the app's own block components (which read the
  // session's auth and theme) find the kiosk's read-only context instead of throwing.
  it.each(Object.keys(HOME_BLOCKS) as BuiltinBlock[])(
    'the app’s %s block renders under the kiosk’s read-only context',
    async (b) => {
      mockFetch(() => ({ status: 401, body: { error: { code: 'unauthorized' } } }));
      const Block = HOME_BLOCKS[b]!;
      const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
      const { container } = render(
        <QueryClientProvider client={qc}>
          <KioskAuthProvider>
            <KioskThemeProvider>
              <MemoryRouter>
                <HomeDataOverride.Provider value={scopedDashboard(BLOCK_PAYLOADS[b] ?? {})}>
                  <Block />
                </HomeDataOverride.Provider>
              </MemoryRouter>
            </KioskThemeProvider>
          </KioskAuthProvider>
        </QueryClientProvider>,
      );
      await waitFor(() => expect(qc.isFetching()).toBe(0));
      expect(container.textContent).not.toMatch(/outside \w+Provider/);
      // not an admin: no admin-only actions (acknowledge, explain, map set-up)
      expect(screen.queryByRole('button', { name: /acknowledge|explain|set up/i })).toBeNull();
    },
  );
});
