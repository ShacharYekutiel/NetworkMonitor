// [dash-D1] D1-F2 parity: today's home page renders the same DOM before and after it was split into
// the shared blocks of components/home/blocks (architecture § IT.2.5). The snapshots were written
// from the page as it was before the split; the split must not change a single node.
// [1.8.1] merge of main into infra: regenerated from main's 1.8.1 pre-split pages/Dashboard.tsx
// (narrow problem rows, `problem_count`), then the split page checked against them unchanged.
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { render, screen, waitFor } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { MemoryRouter } from 'react-router';
import i18n from '../i18n';
import { AuthProvider } from '../hooks/auth';
import { ToastProvider } from '../components/toast';
import { DashboardPage } from './Dashboard';
import { adminUser, mkSensor, mockFetch, type Route } from '../test/v13';
import type { Dashboard } from '../api/types';
import type { OverviewMap } from '../api/premium';

const NOW = new Date('2026-11-30T10:00:00Z');
const zero = { up: 0, warning: 0, down: 0, paused: 0, unknown: 0, unreachable: 0, total: 0 };

function fullDash(): Dashboard {
  return {
    sensor_counts: { ...zero, up: 40, down: 1, warning: 1, unreachable: 2, paused: 1, total: 45 },
    device_counts: { ...zero, up: 9, unreachable: 1, total: 10 },
    group_count: 3,
    recent_events: [
      {
        id: 1,
        time: '2026-11-30T09:55:00Z',
        kind: 'status_change',
        sensor_id: 7,
        device_id: 7,
        group_id: 1,
        sensor_name: 'Ping',
        device_name: 'sw1',
        old_status: 'up',
        new_status: 'down',
        message: 'Timeout',
        in_maintenance: false,
      },
    ],
    problem_sensors: [
      mkSensor(7, 'Ping', {
        status: 'down',
        status_message: 'Timeout',
        last_status_change_at: '2026-11-30T09:55:00Z',
        severity: 'critical',
        device_incident_id: 4,
      }),
      mkSensor(8, 'CPU', {
        status: 'warning',
        last_status_change_at: '2026-11-27T10:00:00Z',
        severity: 'warning',
      }),
    ],
    acknowledged_sensors: [
      mkSensor(9, 'Disk', {
        status: 'down',
        severity: 'major',
        acknowledgement: {
          by: 'admin',
          at: '2026-11-30T08:00:00Z',
          comment: 'Replacing',
          status: 'down',
        },
      }),
    ],
    acknowledged_count: 3,
    unreachable_devices: [
      { id: 11, name: 'ap-2', host: '10.0.0.12', parent_device_id: 7, parent_device_name: 'sw1' },
    ],
    maintenance: { active_window_ids: [1, 2], device_count: 4 },
    severity_counts: { critical: 1, major: 1, minor: 0, warning: 1, info: 0, total: 3 },
    severity_counts_unacknowledged: {
      critical: 1,
      major: 0,
      minor: 0,
      warning: 1,
      info: 0,
      total: 2,
    },
  };
}

function quietDash(): Dashboard {
  return {
    sensor_counts: { ...zero, up: 5, total: 5 },
    device_counts: { ...zero, up: 2, total: 2 },
    group_count: 1,
    recent_events: [],
    problem_sensors: [],
    acknowledged_sensors: [],
    acknowledged_count: 0,
    unreachable_devices: [],
    maintenance: { active_window_ids: [], device_count: 0 },
    severity_counts: null,
    severity_counts_unacknowledged: null,
  };
}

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
      id: 'g1',
      kind: 'group',
      role: 'group',
      name: 'HQ',
      subtitle: '',
      status: 'down',
      problem: null,
      counts: { devices: 10, sensors: 45, down: 1, warning: 1, unreachable: 1 },
      ref: { type: 'group', id: 1 },
      parent_id: 'internet',
    },
  ],
  links: [{ from: 'internet', to: 'g1', status: 'up' }],
};

type Opts = {
  role: 'admin' | 'viewer';
  lang: 'en' | 'he';
  dash: Dashboard;
  map: OverviewMap | null;
  features: Record<string, boolean>;
  incidents?: boolean;
};

function routes(o: Opts): Route {
  return (_method, url) => {
    if (url.startsWith('/api/setup/status'))
      return { status: 200, body: { setup_required: false } };
    if (url.startsWith('/api/auth/me'))
      return {
        status: 200,
        body: { user: { ...adminUser, role: o.role, language: o.lang } },
      };
    if (url.startsWith('/api/settings/public'))
      return { status: 200, body: { default_language: o.lang, features: o.features } };
    if (url.startsWith('/api/dashboard')) return { status: 200, body: o.dash };
    if (url.startsWith('/api/overview/map'))
      return o.map ? { status: 200, body: o.map } : { status: 404, body: null };
    if (url.startsWith('/api/tree'))
      return {
        status: 200,
        body: {
          groups: [
            { id: 1, name: 'HQ', parent_id: null, status: 'down', children: [], devices: [] },
          ],
        },
      };
    if (url.startsWith('/api/sensors?'))
      return {
        status: 200,
        body: {
          items: [o.dash.problem_sensors[0]].filter(Boolean),
          total: 1,
          page: 1,
          page_size: 1000,
        },
      };
    if (url.startsWith('/api/incidents'))
      return {
        status: 200,
        body: o.incidents
          ? {
              items: [
                {
                  id: 3,
                  state: 'open',
                  opened_at: '2026-11-30T09:50:00Z',
                  last_change_at: '2026-11-30T09:55:00Z',
                  resolved_at: null,
                  title: 'sw1 down: 2 devices',
                  title_fields: {
                    root: 'sw1',
                    root_status: 'down',
                    count: 2,
                    unit: 'devices',
                    status: 'unreachable',
                  },
                  root_device: { id: 7, name: 'sw1' },
                  root_candidates: [],
                  ai: null,
                  member_count: 3,
                  down: 1,
                  unreachable: 2,
                  warning: 0,
                  recovered: 0,
                  severity: null,
                },
              ],
              total: 1,
              page: 1,
              page_size: 10,
            }
          : { items: [], total: 0, page: 1, page_size: 10 },
      };
    return undefined;
  };
}

/** useId values depend on the component tree, not on what is shown: folded for the comparison. */
const stable = (html: string) => html.replace(/«r[0-9a-z]+»|:r[0-9a-z]+:|_r_[0-9a-z]+_/g, '«id»');

async function renderPage(o: Opts, path = '/') {
  mockFetch(routes(o));
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  const view = render(
    <QueryClientProvider client={qc}>
      <ToastProvider>
        <MemoryRouter initialEntries={[path]}>
          <AuthProvider>
            <DashboardPage />
          </AuthProvider>
        </MemoryRouter>
      </ToastProvider>
    </QueryClientProvider>,
  );
  await screen.findByRole('heading', { level: 1 });
  // let every query of the page settle (map, tree, incidents, filters)
  await waitFor(() => expect(qc.isFetching()).toBe(0));
  await new Promise((r) => setTimeout(r, 0));
  return view;
}

beforeEach(() => {
  vi.useFakeTimers({ toFake: ['Date'], now: NOW });
  Element.prototype.scrollIntoView = vi.fn();
});
afterEach(async () => {
  vi.useRealTimers();
  vi.unstubAllGlobals();
  await i18n.changeLanguage('en');
});

const ALL_ON = {
  alert_severity: true,
  flows: true,
  reports: true,
  config_backup: true,
  new_device_alerts: true,
  traps: true,
  assistant: true,
  ai_correlation: true,
};

describe('[dash-D1] DashboardPage DOM parity (D1-F2)', () => {
  it.each(['en', 'he'] as const)('admin, every block present (%s)', async (lang) => {
    const { container } = await renderPage({
      role: 'admin',
      lang,
      dash: fullDash(),
      map: MAP,
      features: ALL_ON,
      incidents: true,
    });
    await waitFor(() => expect(document.getElementById('home-incidents')).not.toBeNull());
    await waitFor(() =>
      expect(container.querySelectorAll('[data-testid="problem-row"]').length).toBe(2),
    );
    expect(stable(container.innerHTML)).toMatchSnapshot();
  });

  it('viewer, all good, no map, every feature off', async () => {
    const { container } = await renderPage({
      role: 'viewer',
      lang: 'en',
      dash: quietDash(),
      map: null,
      features: {},
    });
    expect(stable(container.innerHTML)).toMatchSnapshot();
  });

  it('?rule= filter and ?severity= chips', async () => {
    const a = await renderPage(
      {
        role: 'admin',
        lang: 'en',
        dash: fullDash(),
        map: null,
        features: { alert_severity: true },
      },
      '/?rule=5',
    );
    await screen.findByTestId('rule-problems');
    expect(stable(a.container.innerHTML)).toMatchSnapshot();
    a.unmount();
    vi.unstubAllGlobals();
    const b = await renderPage(
      {
        role: 'admin',
        lang: 'en',
        dash: fullDash(),
        map: null,
        features: { alert_severity: true },
      },
      '/?severity=critical&site=1',
    );
    expect(stable(b.container.innerHTML)).toMatchSnapshot();
  });
});
