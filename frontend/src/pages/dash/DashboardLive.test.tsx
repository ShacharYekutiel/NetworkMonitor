// [dash-D1] D1-F6 in the view: the declared ids on the shared socket, frames patching widgets,
// config changes refetching, the stale banner and polling while the socket is down, and the
// "all values" claims of today's page / the Overview / the Layout.
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { act, render, screen, waitFor } from '@testing-library/react';
import i18n from '../../i18n';
import { LiveSocket, type WsState } from '../../api/ws';
import type { WsMessage } from '../../api/types';
import { LiveSocketContext, WsStateContext } from '../../hooks/live';
import { DashWrap, dashRoutes, mockFetchHeaders } from '../../test/dash';
import {
  mkDashboard,
  mkData,
  mkDefinition,
  mkWidget,
  ok,
  overviewDashboard,
  valuePayload,
} from '../../test/dashFixtures';
import { DashboardViewPage } from './DashboardView';
import { HomeRoute } from './DashRoutes';

const DEF = mkDefinition([mkWidget('v', 'value', 0, 0, 3, 2)]);

function emit(s: LiveSocket, m: unknown) {
  act(() => {
    (s as unknown as { listeners: Set<(m: WsMessage) => void> }).listeners.forEach((l) =>
      l(m as WsMessage),
    );
  });
}

function setup(o: { dash?: ReturnType<typeof mkDashboard>; dashboards?: boolean } = {}) {
  let n = 0;
  const calls = mockFetchHeaders(
    dashRoutes({ dashboards: o.dashboards ?? true }, (m, url) => {
      const d = o.dash ?? mkDashboard(5, DEF);
      if (m === 'GET' && url === `/api/dashboards/${d.id}`) return { status: 200, body: d };
      if (m === 'POST' && url === `/api/dashboards/${d.id}/data`)
        return {
          status: 200,
          body: mkData(
            { v: ok(valuePayload({ value: ++n }), { sensor_ids: [812] }) },
            { subscribe: { sensor_ids: [812, 813], device_ids: [7], binding_ids: [] } },
          ),
        };
      if (url === '/api/dashboard')
        return {
          status: 200,
          body: {
            sensor_counts: {
              up: 1,
              warning: 0,
              down: 0,
              paused: 0,
              unknown: 0,
              unreachable: 0,
              total: 1,
            },
            device_counts: {
              up: 1,
              warning: 0,
              down: 0,
              paused: 0,
              unknown: 0,
              unreachable: 0,
              total: 1,
            },
            group_count: 1,
            recent_events: [],
            problem_sensors: [],
            acknowledged_sensors: [],
            acknowledged_count: 0,
            unreachable_devices: [],
            maintenance: { active_window_ids: [], device_count: 0 },
            severity_counts: null,
            severity_counts_unacknowledged: null,
          },
        };
      if (url.startsWith('/api/overview/map')) return { status: 404, body: null };
      if (url.startsWith('/api/tree')) return { status: 200, body: { groups: [] } };
      return undefined;
    }),
  );
  return calls;
}

function renderWith(
  socket: LiveSocket,
  state: WsState,
  node: React.ReactNode,
  path = '/dashboards/5',
  pattern = '/dashboards/:id',
) {
  return render(
    <LiveSocketContext.Provider value={socket}>
      <WsStateContext.Provider value={state}>
        <DashWrap path={path} pattern={pattern}>
          {node}
        </DashWrap>
      </WsStateContext.Provider>
    </LiveSocketContext.Provider>,
  );
}

beforeEach(async () => {
  await i18n.changeLanguage('en');
});
afterEach(() => {
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

describe('[dash-D1] live dashboard view', () => {
  it('declares the subscribe ids; a frame patches the value; leaving releases them', async () => {
    setup();
    const s = new LiveSocket();
    const v = renderWith(s, 'open', <DashboardViewPage />);
    await waitFor(() => expect(screen.getByTestId('value-text').textContent).toBe('1 ms'));
    await waitFor(() =>
      expect(s.valueInterest()).toEqual({ filtered: true, sensors: [812, 813], devices: [7] }),
    );
    emit(s, {
      type: 'sensor.update',
      ts: '2026-11-30T10:00:00Z',
      data: {
        id: 812,
        device_id: 7,
        status: 'down',
        status_message: 'x',
        last_check_at: null,
        status_changed: false,
        channels: [{ key: 'latency_ms', value: 250, status: 'down' }],
      },
    });
    await waitFor(() => expect(screen.getByTestId('value-text').textContent).toBe('250 ms'));
    expect(screen.getByTestId('value-text').className).toContain('text-status-down');
    v.unmount();
    expect(s.valueInterest().filtered).toBe(false);
  });

  it('IT-X5: sensor.ack on a filtered page sets and clears the mark without a refetch', async () => {
    const calls = setup();
    const s = new LiveSocket();
    renderWith(s, 'open', <DashboardViewPage />);
    await waitFor(() => expect(screen.getByTestId('value-text').textContent).toBe('1 ms'));
    await waitFor(() => expect(s.valueInterest().filtered).toBe(true));
    const fetches = calls.filter((c) => c.url.endsWith('/data')).length;
    emit(s, {
      type: 'sensor.ack',
      ts: '2026-11-30T10:00:00Z',
      data: { id: 812, device_id: 7, acknowledgement: { comment: 'on it' } },
    });
    await waitFor(() => expect(screen.getByText(/Acknowledged/)).toBeTruthy());
    emit(s, {
      type: 'sensor.ack',
      ts: '2026-11-30T10:01:00Z',
      data: { id: 812, device_id: 7, acknowledgement: null },
    });
    await waitFor(() => expect(screen.queryByText(/Acknowledged/)).toBeNull());
    expect(calls.filter((c) => c.url.endsWith('/data')).length).toBe(fetches);
  });

  it('config.changed of a sensor in the deps refetches that widget only', async () => {
    const calls = setup();
    const s = new LiveSocket();
    renderWith(s, 'open', <DashboardViewPage />);
    await waitFor(() => expect(screen.getByTestId('value-text').textContent).toBe('1 ms'));
    emit(s, {
      type: 'config.changed',
      ts: '',
      data: { entity: 'sensor', id: 812, action: 'updated' },
    });
    await waitFor(() => expect(screen.getByTestId('value-text').textContent).toBe('2 ms'));
    const last = calls.filter((c) => c.url.endsWith('/data')).at(-1)!;
    expect((last.body as { widgets: string[] }).widgets).toEqual(['v']);
  });

  it('socket down: the stale banner with the time of the data', async () => {
    setup();
    renderWith(new LiveSocket(), 'closed', <DashboardViewPage />);
    expect(await screen.findByTestId('dash-stale')).toHaveTextContent(
      'Live updates are paused — updated at',
    );
  });

  it('the Overview and today’s page claim all values (the socket stays unfiltered)', async () => {
    setup({ dash: overviewDashboard(5) });
    const s = new LiveSocket();
    const other = s.declareValues({ sensors: [1], devices: [] }); // e.g. another view's declaration
    const v = renderWith(s, 'open', <DashboardViewPage />);
    await screen.findByRole('heading', { name: 'Overview' });
    await waitFor(() => expect(s.valueInterest().filtered).toBe(false));
    v.unmount();
    expect(s.valueInterest().filtered).toBe(true);
    for (const dashboards of [false, true]) {
      vi.unstubAllGlobals();
      setup({ dashboards });
      const h = renderWith(s, 'open', <HomeRoute />, '/', '/');
      await waitFor(() => expect(s.valueInterest().filtered).toBe(false));
      h.unmount();
    }
    other();
  });
});
