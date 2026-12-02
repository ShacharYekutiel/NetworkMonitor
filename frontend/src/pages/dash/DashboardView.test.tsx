// [dash-D1] D1-F4: the view page against the mocked contract (api.md § [dash-D1]): definition,
// batch data, pending re-request, variables in the account, widget removal with If-Match, phone
// layout, the home route with the feature ON / OFF.
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import i18n from '../../i18n';
import { mkSensor } from '../../test/v13';
import { DashWrap, dashRoutes, mockFetchHeaders, stubViewport, type HCall } from '../../test/dash';
import {
  mkDashboard,
  mkData,
  mkDefinition,
  mkWidget,
  ok,
  overviewDashboard,
  state,
  valuePayload,
} from '../../test/dashFixtures';
import type { Dashboard, DashboardDataRequest } from '../../api/dashboards';
import { scopedDashboard } from '../../components/dash/widgets/Builtin';
import { DashboardViewPage, withoutWidget } from './DashboardView';
import { HomeRoute } from './DashRoutes';

const DEF = mkDefinition(
  [
    mkWidget('w1', 'value', 0, 0, 3, 2),
    mkWidget('w2', 'value', 3, 0, 3, 2),
    mkWidget('t1', 'text', 6, 0, 6, 2, { options: { markdown: 'Hello' } }),
    mkWidget('w3', 'gauge', 0, 2, 4, 3),
  ],
  {
    variables: [
      { key: 'dev', type: 'device', label: { en: 'Device', he: 'התקן' }, default: 7, filter: {} },
    ],
  },
);

type Opts = {
  dash?: Dashboard;
  data?: (body: DashboardDataRequest) => ReturnType<typeof mkData>;
  prefs?: Record<string, unknown>;
  dashboards?: boolean;
  lang?: 'en' | 'he';
  more?: (m: string, u: string, b: unknown) => { status: number; body?: unknown } | undefined;
};

function setup(o: Opts = {}): HCall[] {
  const dash = o.dash ?? mkDashboard(5, DEF);
  return mockFetchHeaders(
    dashRoutes(
      { dashboards: o.dashboards ?? true, prefs: o.prefs, lang: o.lang },
      (m, url, body) => {
        const more = o.more?.(m, url, body);
        if (more) return more;
        if (m === 'GET' && url === `/api/dashboards/${dash.id}`) return { status: 200, body: dash };
        if (m === 'POST' && url === `/api/dashboards/${dash.id}/data`)
          return {
            status: 200,
            body: (o.data ?? (() => mkData({ w1: ok(valuePayload()), w2: ok(valuePayload()) })))(
              body as DashboardDataRequest,
            ),
          };
        if (url.startsWith('/api/tree'))
          return {
            status: 200,
            body: {
              groups: [
                {
                  id: 1,
                  name: 'HQ',
                  parent_id: null,
                  status: 'up',
                  children: [],
                  devices: [
                    { id: 7, name: 'core-sw1', sensors: [] },
                    { id: 8, name: 'edge-fw', sensors: [] },
                  ],
                },
              ],
            },
          };
        return undefined;
      },
    ),
  );
}

const dataCalls = (calls: HCall[]) =>
  calls.filter((c) => c.method === 'POST' && c.url.endsWith('/data'));

beforeEach(async () => {
  await i18n.changeLanguage('en');
});
afterEach(() => vi.unstubAllGlobals());

function view(path = '/dashboards/5') {
  return render(
    <DashWrap path={path} pattern="/dashboards/:id">
      <DashboardViewPage />
    </DashWrap>,
  );
}

describe('[dash-D1] DashboardView', () => {
  it('renders the header and every widget at its logical grid position', async () => {
    const calls = setup();
    view();
    expect(await screen.findByRole('heading', { name: 'Dash 5' })).toBeInTheDocument();
    expect(screen.getByText('Personal')).toBeInTheDocument();
    expect(screen.getByTestId('dash-edit').getAttribute('href')).toBe('/dashboards/5/edit');
    const grid = await screen.findByTestId('dash-grid');
    expect(grid.getAttribute('data-layout')).toBe('desktop');
    const cell = grid.querySelector('[data-cell="w2"]') as HTMLElement;
    expect(cell.style.gridColumn).toBe('4 / span 3');
    expect(cell.style.gridRow).toBe('1 / span 2');
    await waitFor(() => expect(screen.getAllByTestId('value-text')).toHaveLength(2));
    // one batch call with the definition's revision and the variable's default
    expect(dataCalls(calls)).toHaveLength(1);
    expect(dataCalls(calls)[0].body).toEqual({ revision: 3, variables: { dev: 7 } });
    // a widget the server did not answer is pending
    expect(
      within(grid.querySelector('[data-cell="w3"]')!).getByTestId('widget-pending'),
    ).toBeTruthy();
  });

  it('asks again for the pending widgets after retry_after_ms and merges them', async () => {
    const calls = setup({
      data: (b) =>
        b.widgets
          ? mkData({ w2: ok(valuePayload({ value: 99 })) })
          : mkData(
              { w1: ok(valuePayload()), w2: state('pending', 'budget') },
              { pending: ['w2'], retry_after_ms: 20 },
            ),
    });
    view();
    await waitFor(() => expect(screen.getAllByTestId('value-text')).toHaveLength(2));
    expect(dataCalls(calls)[1].body).toEqual({
      revision: 3,
      variables: { dev: 7 },
      widgets: ['w2'],
    });
    expect(screen.getAllByTestId('value-text')[1].textContent).toBe('99 ms');
  });

  it('variables: the account choice is sent; a new choice goes to dashvars.<id>', async () => {
    const calls = setup({ prefs: { 'dashvars.5': { dev: 8 } } });
    view();
    await waitFor(() => expect(dataCalls(calls)).toHaveLength(1));
    expect(dataCalls(calls)[0].body).toEqual({ revision: 3, variables: { dev: 8 } });
    const sel = (await screen.findByTestId('dash-var-dev')) as HTMLSelectElement;
    await waitFor(() => expect(sel.options.length).toBeGreaterThan(2));
    fireEvent.change(sel, { target: { value: '7' } });
    await waitFor(() =>
      expect(
        calls.some(
          (c) =>
            c.method === 'PATCH' &&
            JSON.stringify(c.body) ===
              JSON.stringify({ preferences: { 'dashvars.5': { dev: 7 } } }),
        ),
      ).toBe(true),
    );
    await waitFor(() =>
      expect(dataCalls(calls).some((c) => JSON.stringify(c.body).includes('"dev":7'))).toBe(true),
    );
  });

  it('a dashboard that no longer exists: the message and a link to the list', async () => {
    setup({ dash: mkDashboard(6, DEF) });
    view('/dashboards/5');
    expect(await screen.findByTestId('dash-gone')).toHaveTextContent(
      'This dashboard no longer exists',
    );
    expect(screen.getByRole('link', { name: 'Back to the dashboards' }).getAttribute('href')).toBe(
      '/dashboards',
    );
  });

  it('not found — remove: PUT with If-Match of the revision, without the widget', async () => {
    let saved: unknown = null;
    const calls = setup({
      data: () => mkData({ w1: state('not_found'), w2: ok(valuePayload()) }),
      more: (m, url, body) => {
        if (m === 'PUT' && url === '/api/dashboards/5') {
          saved = body;
          return {
            status: 200,
            body: mkDashboard(5, (body as { definition: never }).definition, { revision: 4 }),
          };
        }
        return undefined;
      },
    });
    view();
    const box = await screen.findByTestId('widget-not-found');
    fireEvent.click(within(box).getByRole('button', { name: 'Remove' }));
    const dialog = await screen.findByRole('dialog');
    fireEvent.click(within(dialog).getByRole('button', { name: 'Remove' }));
    await waitFor(() => expect(saved).not.toBeNull());
    const put = calls.find((c) => c.method === 'PUT')!;
    expect(put.headers['If-Match']).toBe('"3"');
    expect(put.body).toEqual({ name: 'Dash 5', definition: withoutWidget(DEF, 'w1') });
    expect(
      (put.body as { definition: { widgets: { id: string }[] } }).definition.widgets.map(
        (w) => w.id,
      ),
    ).toEqual(['w2', 't1', 'w3']);
  });

  it('remove after someone else saved: the conflict message', async () => {
    setup({
      data: () => mkData({ w1: state('not_found') }),
      more: (m) =>
        m === 'PUT'
          ? {
              status: 409,
              body: {
                error: {
                  code: 'dashboard_changed',
                  message: 'changed',
                  details: [{ current_revision: 9, updated_by_name: 'dana', updated_at: '' }],
                },
              },
            }
          : undefined,
    });
    view();
    fireEvent.click(
      within(await screen.findByTestId('widget-not-found')).getByRole('button', { name: 'Remove' }),
    );
    fireEvent.click(
      within(await screen.findByRole('dialog')).getByRole('button', { name: 'Remove' }),
    );
    expect(
      await screen.findByText('Someone else changed this dashboard. Reload it and try again.'),
    ).toBeInTheDocument();
  });

  it('viewers: no Edit; not found without buttons', async () => {
    setup({
      dash: mkDashboard(5, DEF, {
        rights: { can_edit: false, can_delete: false, can_share: false, can_set_team_edit: false },
        owner: { kind: 'team', team_id: 2, team_name: 'Servers' },
        shared_all: true,
      }),
      data: () => mkData({ w1: state('not_found') }),
    });
    view();
    expect(await screen.findByText('Team: Servers')).toBeInTheDocument();
    expect(screen.getByText('Shared with everyone')).toBeInTheDocument();
    expect(screen.queryByTestId('dash-edit')).toBeNull();
    expect(
      within(await screen.findByTestId('widget-not-found')).queryAllByRole('button'),
    ).toHaveLength(0);
  });

  it('phone: one column in the mobile order, value widgets two per row, filters in a sheet', async () => {
    stubViewport(390);
    setup({
      dash: mkDashboard(5, { ...DEF, mobile: { order: ['t1', 'w1'], heights: { t1: 3 } } }),
    });
    view();
    const grid = await screen.findByTestId('dash-grid');
    expect(grid.getAttribute('data-layout')).toBe('phone');
    const rows = [...grid.children].map((r) =>
      [...r.querySelectorAll('[data-widget-id]')].map((x) => x.getAttribute('data-widget-id')),
    );
    expect(rows).toEqual([['t1'], ['w1', 'w2'], ['w3']]);
    expect(screen.queryByTestId('dash-var-dev')).toBeNull();
    fireEvent.click(screen.getByTestId('dash-vars-open'));
    expect(await screen.findByTestId('dash-var-dev')).toBeInTheDocument();
  });

  it('Hebrew: the page in Hebrew, titles dir=auto, positions stay logical', async () => {
    await i18n.changeLanguage('he');
    setup({
      lang: 'he',
      dash: mkDashboard(5, {
        ...DEF,
        widgets: DEF.widgets.map((w) =>
          w.id === 'w1' ? { ...w, title: { en: 'Core', he: 'ליבה' } } : w,
        ),
      }),
    });
    view();
    expect(await screen.findByRole('heading', { name: 'ליבה' })).toBeInTheDocument();
    expect(screen.getByRole('heading', { name: 'ליבה' }).getAttribute('dir')).toBe('auto');
    expect(screen.getByText('אישי')).toBeInTheDocument();
    const cell = (await screen.findByTestId('dash-grid')).querySelector(
      '[data-cell="w1"]',
    ) as HTMLElement;
    expect(cell.style.gridColumn).toBe('1 / span 3');
  });
});

describe('[dash-D1] home route', () => {
  const homeDash = () =>
    scopedDashboard({
      problem_sensors: [mkSensor(7, 'Ping', { status: 'down' })],
      sensor_counts: {
        up: 1,
        warning: 0,
        down: 1,
        paused: 0,
        unknown: 0,
        unreachable: 0,
        total: 2,
      },
    });
  const overviewData = () =>
    mkData(
      Object.fromEntries(
        overviewDashboard().definition.widgets.map((w) => [
          w.id,
          ok({ client_source: 'dashboard' }),
        ]),
      ),
      { dashboard_id: 1, revision: 1 },
    );
  function home(o: Opts & { home?: unknown } = {}) {
    const ov = overviewDashboard(1);
    return mockFetchHeaders(
      dashRoutes(
        {
          dashboards: o.dashboards ?? true,
          prefs: o.home === undefined ? {} : { 'dashboard.home': o.home },
        },
        (m, url, body) => {
          const more = o.more?.(m, url, body);
          if (more) return more;
          if (url.startsWith('/api/dashboards?kind=builtin'))
            return {
              status: 200,
              body: {
                items: [{ ...ov, definition: undefined, widget_count: 11, on_kiosk: false }],
              },
            };
          if (m === 'GET' && url === '/api/dashboards/1') return { status: 200, body: ov };
          if (m === 'POST' && url === '/api/dashboards/1/data')
            return { status: 200, body: overviewData() };
          if (url === '/api/dashboard') return { status: 200, body: homeDash() };
          if (url.startsWith('/api/overview/map')) return { status: 404, body: null };
          if (url.startsWith('/api/tree')) return { status: 200, body: { groups: [] } };
          return undefined;
        },
      ),
    );
  }
  const renderHome = () =>
    render(
      <DashWrap path="/" pattern="/">
        <HomeRoute />
      </DashWrap>,
    );

  it('feature OFF: today’s page, and no dashboards call', async () => {
    const calls = home({ dashboards: false });
    renderHome();
    expect(await screen.findByTestId('problem-row')).toHaveTextContent('Ping');
    await new Promise((r) => setTimeout(r, 30));
    expect(screen.queryByTestId('dash-grid')).toBeNull();
    expect(calls.some((c) => c.url.startsWith('/api/dashboards'))).toBe(false);
  });

  it('feature ON, home = the Overview: exactly today’s page, no builder call (D1-F4b)', async () => {
    const off = home({ dashboards: false });
    const a = renderHome();
    await screen.findByTestId('problem-row');
    await new Promise((r) => setTimeout(r, 30));
    const offHtml = a.container.innerHTML;
    a.unmount();
    vi.unstubAllGlobals();
    const calls = home();
    const b = renderHome();
    await screen.findByTestId('problem-row');
    await new Promise((r) => setTimeout(r, 30));
    expect(b.container.innerHTML).toBe(offHtml);
    expect(screen.queryByTestId('dash-grid')).toBeNull();
    expect(calls.some((c) => c.url.startsWith('/api/dashboards'))).toBe(false);
    expect(off.some((c) => c.url.startsWith('/api/dashboards'))).toBe(false);
  });

  it('a home dashboard that no longer exists: the Overview, and the key is removed', async () => {
    const calls = home({ home: 9 });
    renderHome();
    await waitFor(() => expect(calls.some((c) => c.url === '/api/dashboards/9')).toBe(true));
    await waitFor(() =>
      expect(
        calls.some(
          (c) =>
            c.method === 'PATCH' &&
            JSON.stringify(c.body) === JSON.stringify({ preferences: { 'dashboard.home': null } }),
        ),
      ).toBe(true),
    );
    expect(await screen.findByTestId('problem-row')).toBeInTheDocument();
    expect(screen.queryByTestId('dash-grid')).toBeNull();
  });

  it('/dashboards/<Overview>: the title bar above today’s composition, no grid, no data call', async () => {
    const calls = home();
    render(
      <DashWrap path="/dashboards/1" pattern="/dashboards/:id">
        <DashboardViewPage />
      </DashWrap>,
    );
    expect(await screen.findByRole('heading', { name: 'Overview' })).toBeInTheDocument();
    expect(screen.getByTestId('dash-duplicate')).toHaveTextContent('Duplicate to edit');
    expect(await screen.findByTestId('problem-row')).toHaveTextContent('Ping');
    expect(screen.queryByTestId('dash-grid')).toBeNull();
    expect(screen.getByTestId('dash-view').getAttribute('data-overview')).toBe('true');
    expect(calls.some((c) => c.url.endsWith('/data'))).toBe(false);
  });

  it('a duplicated Overview is a normal grid dashboard', async () => {
    const dup = {
      ...overviewDashboard(7),
      owner: { kind: 'personal' as const, user_id: 1 },
      name: 'Copy',
    };
    home({
      more: (m, url) =>
        m === 'GET' && url === '/api/dashboards/7'
          ? { status: 200, body: dup }
          : m === 'POST' && url === '/api/dashboards/7/data'
            ? { status: 200, body: overviewData() }
            : undefined,
    });
    render(
      <DashWrap path="/dashboards/7" pattern="/dashboards/:id">
        <DashboardViewPage />
      </DashWrap>,
    );
    const grid = await screen.findByTestId('dash-grid');
    expect(await within(grid).findByTestId('problem-row')).toHaveTextContent('Ping');
    await waitFor(() =>
      expect(
        (grid.querySelector('[data-cell="maintenance_banner"]') as HTMLElement).className,
      ).toContain('hidden'),
    );
    // collapsed rows taken out: the screens list moved up (map 8 rows, banner and incidents gone)
    expect((grid.querySelector('[data-cell="screens_nav"]') as HTMLElement).style.gridRow).toBe(
      '8 / span 12',
    );
  });

  it('without the builder’s API (an error), today’s page', async () => {
    home({
      more: (_m, url) =>
        url.startsWith('/api/dashboards?kind=builtin')
          ? {
              status: 409,
              body: { error: { code: 'feature_disabled', message: 'off', details: null } },
            }
          : undefined,
    });
    renderHome();
    expect(await screen.findByTestId('problem-row')).toHaveTextContent('Ping');
    expect(screen.queryByTestId('dash-grid')).toBeNull();
  });
});
