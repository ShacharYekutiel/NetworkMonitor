// [dash-D1] D1-F2: each home block renders on its own from today's queries (the Overview's
// `builtin` widgets), and the blocks that have nothing to show render nothing (they collapse).
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { render, screen, waitFor } from '@testing-library/react';
import { QueryClient } from '@tanstack/react-query';
import i18n from '../../../i18n';
import { mkSensor, mockFetch } from '../../../test/v13';
import { DashWrap, dashRoutes } from '../../../test/dash';
import type { Dashboard } from '../../../api/types';
import { BUILTIN_BLOCKS } from '../../../api/dashboards';
import { HOME_BLOCKS } from '.';

const zero = { up: 0, warning: 0, down: 0, paused: 0, unknown: 0, unreachable: 0, total: 0 };
function dash(problems: boolean): Dashboard {
  return {
    sensor_counts: { ...zero, up: 3, down: problems ? 1 : 0, total: problems ? 4 : 3 },
    device_counts: { ...zero, up: 1, total: 1 },
    group_count: 1,
    recent_events: [],
    problem_sensors: problems ? [mkSensor(7, 'Ping', { status: 'down' })] : [],
    acknowledged_sensors: [],
    acknowledged_count: 0,
    unreachable_devices: [],
    maintenance: { active_window_ids: [], device_count: 0 },
    severity_counts: null,
    severity_counts_unacknowledged: null,
  };
}

function setup(problems = true) {
  return mockFetch(
    dashRoutes({}, (_m, url) => {
      if (url.startsWith('/api/dashboard')) return { status: 200, body: dash(problems) };
      if (url.startsWith('/api/overview/map')) return { status: 404, body: null };
      if (url.startsWith('/api/tree')) return { status: 200, body: { groups: [] } };
      return undefined;
    }),
  );
}

beforeEach(async () => {
  await i18n.changeLanguage('en');
});
afterEach(() => vi.unstubAllGlobals());

describe('[dash-D1] home blocks', () => {
  it('registers every block of today’s page under its contract name', () => {
    expect(Object.keys(HOME_BLOCKS).sort()).toEqual(
      BUILTIN_BLOCKS.filter((b) => b !== 'group_tiles' && b !== 'topology_map').sort(),
    );
  });

  it.each([
    ['home_header', /needs? attention/],
    ['quick_actions', /Find/],
    ['status_counts', /Down/],
    ['problems', /Ping/],
    ['screens_nav', /All screens/],
    ['recent_events', /Recent events/],
  ] as const)('%s renders alone from GET /api/dashboard', async (key, text) => {
    const calls = setup();
    const Block = HOME_BLOCKS[key]!;
    const { container } = render(
      <DashWrap>
        <Block />
      </DashWrap>,
    );
    await waitFor(() => expect(container.textContent).toMatch(text));
    // one shared request, whatever the number of blocks
    expect(calls.filter((c) => c.url === '/api/dashboard')).toHaveLength(
      key === 'screens_nav' ? 0 : 1,
    );
  });

  it.each([
    'home_map',
    'maintenance_banner',
    'acknowledged',
    'unreachable',
    'ai_incidents',
  ] as const)('%s renders nothing when it has nothing to show (collapses)', async (key) => {
    setup();
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    const Block = HOME_BLOCKS[key]!;
    const { container } = render(
      <DashWrap qc={qc}>
        <div data-testid="host">
          <Block />
        </div>
      </DashWrap>,
    );
    await screen.findByTestId('host');
    await waitFor(() => expect(qc.isFetching()).toBe(0));
    expect(screen.getByTestId('host').innerHTML).toBe('');
    expect(container.textContent).toBe('');
  });

  it('blocks of one page share one GET /api/dashboard', async () => {
    const calls = setup(false);
    const { HomeHeader, Problems, StatusCounts, RecentEvents } = await import('.');
    const { container } = render(
      <DashWrap>
        <HomeHeader />
        <StatusCounts />
        <Problems />
        <RecentEvents />
      </DashWrap>,
    );
    await waitFor(() => expect(container.textContent).toMatch(/All good/));
    expect(calls.filter((c) => c.url === '/api/dashboard')).toHaveLength(1);
  });
});
