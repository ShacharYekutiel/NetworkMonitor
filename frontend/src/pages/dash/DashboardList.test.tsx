// [dash-D1] D1-F10: list, order, new with the owner picker, the view menu (share, team edit,
// export, delete with the wall-screen confirmation).
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import i18n from '../../i18n';
import { DashWrap, dashRoutes, mockFetchHeaders, type HCall } from '../../test/dash';
import { mkDashboard, mkDefinition, overviewDashboard } from '../../test/dashFixtures';
import type { Dashboard, DashboardListItem } from '../../api/dashboards';
import { applyOrder, groupDashboards } from './DashboardList';
import { DashRoutes } from './DashRoutes';

const item = (d: Dashboard): DashboardListItem => {
  const { definition: _d, kiosk_screens: _k, ...rest } = d;
  void _d;
  void _k;
  return { ...rest, widget_count: 2, on_kiosk: false };
};
const OV = overviewDashboard(1);
const MINE = mkDashboard(5, mkDefinition([]), {
  name: 'Core',
  owner: { kind: 'personal', user_id: 1 },
});
const MINE2 = mkDashboard(6, mkDefinition([]), {
  name: 'Edge',
  owner: { kind: 'personal', user_id: 1 },
});
const TEAM = mkDashboard(7, mkDefinition([]), {
  name: 'Servers',
  owner: { kind: 'team', team_id: 2, team_name: 'Infra' },
  team_can_edit: false,
  rights: { can_edit: true, can_delete: true, can_share: true, can_set_team_edit: true },
});
const OTHER = mkDashboard(8, mkDefinition([]), {
  name: 'Dana’s',
  owner: { kind: 'personal', user_id: 9 },
  shared_all: true,
});

function setup(
  o: {
    items?: Dashboard[];
    prefs?: Record<string, unknown>;
    more?: (m: string, u: string, b: unknown) => { status: number; body?: unknown } | undefined;
  } = {},
): HCall[] {
  const items = o.items ?? [OV, MINE, MINE2, TEAM, OTHER];
  return mockFetchHeaders(
    dashRoutes({ dashboards: true, teams: true, prefs: o.prefs }, (m, url, body) => {
      const more = o.more?.(m, url, body);
      if (more) return more;
      if (m === 'GET' && url === '/api/dashboards')
        return { status: 200, body: { items: items.map(item) } };
      if (m === 'GET' && url === '/api/teams/mine')
        return { status: 200, body: { items: [{ id: 2, name: 'Infra' }] } };
      const one = /^\/api\/dashboards\/(\d+)$/.exec(url);
      if (m === 'GET' && one) {
        const d = items.find((x) => x.id === Number(one[1]));
        return d ? { status: 200, body: d } : undefined;
      }
      if (m === 'POST' && url.endsWith('/data'))
        return {
          status: 200,
          body: {
            dashboard_id: 0,
            revision: 1,
            definition_changed: false,
            generated_at: '',
            variables: {},
            widgets: {},
            subscribe: { sensor_ids: [], device_ids: [], binding_ids: [] },
            pending: [],
            retry_after_ms: null,
          },
        };
      return undefined;
    }),
  );
}
const at = (path: string) =>
  render(
    <DashWrap path={path} pattern="/dashboards/*">
      <DashRoutes />
    </DashWrap>,
  );

beforeEach(async () => {
  await i18n.changeLanguage('en');
});
afterEach(() => vi.unstubAllGlobals());

describe('[dash-D1] list helpers', () => {
  it('groups: the Overview, mine, each team, others’ shared', () => {
    const g = groupDashboards(
      [OV, MINE, TEAM, OTHER].map(item),
      1,
      (k, o) => `${k}${o ? JSON.stringify(o) : ''}`,
    );
    expect(g.map((x) => [x.key, x.items.map((d) => d.id)])).toEqual([
      ['builtin', [1]],
      ['mine', [5]],
      ['team-2', [7]],
      ['shared', [8]],
    ]);
    expect(g[2].title).toContain('Infra');
  });
  it('dashboard.order: listed ids first, the rest as the server sent them', () => {
    expect(applyOrder([{ id: 1 }, { id: 2 }, { id: 3 }], [3, 99, 1]).map((x) => x.id)).toEqual([
      3, 1, 2,
    ]);
    expect(applyOrder([{ id: 1 }, { id: 2 }], []).map((x) => x.id)).toEqual([1, 2]);
  });
});

describe('[dash-D1] dashboards list', () => {
  it('shows the groups; moving an item writes dashboard.order', async () => {
    const calls = setup();
    at('/dashboards');
    const mine = await screen.findByText('My dashboards');
    const section = mine.closest('section')!;
    expect(
      within(section)
        .getAllByTestId('dash-item')
        .map((x) => x.textContent),
    ).toEqual([expect.stringContaining('Core'), expect.stringContaining('Edge')]);
    expect(screen.getByText('Team: Infra')).toBeInTheDocument();
    expect(screen.getByText('Shared with everyone', { selector: 'h2' })).toBeInTheDocument();
    fireEvent.click(within(section).getByRole('button', { name: 'Move Edge up' }));
    await waitFor(() => expect(calls.some((c) => c.method === 'PATCH')).toBe(true));
    const p = calls.find((c) => c.method === 'PATCH')!;
    expect(
      (p.body as { preferences: Record<string, number[]> }).preferences['dashboard.order'].slice(
        0,
        2,
      ),
    ).toEqual([6, 5]);
  });

  it('no own dashboards yet: create one or duplicate the Overview', async () => {
    let dup: unknown = null;
    setup({
      items: [OV],
      more: (m, url, body) => {
        if (m === 'POST' && url === '/api/dashboards/1/duplicate') {
          dup = body;
          return {
            status: 201,
            body: mkDashboard(10, OV.definition, { name: 'Copy of Overview' }),
          };
        }
        if (m === 'GET' && url === '/api/dashboards/10')
          return {
            status: 200,
            body: mkDashboard(10, OV.definition, { name: 'Copy of Overview' }),
          };
        return undefined;
      },
    });
    at('/dashboards');
    expect(await screen.findByText('Create your first dashboard')).toBeInTheDocument();
    fireEvent.click(screen.getByTestId('dash-dup-overview'));
    await waitFor(() => expect(dup).toEqual({ name: 'Copy of Overview' }));
    expect(await screen.findByTestId('dash-editor')).toBeInTheDocument();
  });

  it('New: name and a team owner → POST, then the editor', async () => {
    let created: unknown = null;
    setup({
      more: (m, url, body) => {
        if (m === 'POST' && url === '/api/dashboards') {
          created = body;
          return { status: 201, body: mkDashboard(11, mkDefinition([]), { name: 'Racks' }) };
        }
        if (m === 'GET' && url === '/api/dashboards/11')
          return { status: 200, body: mkDashboard(11, mkDefinition([]), { name: 'Racks' }) };
        return undefined;
      },
    });
    at('/dashboards/new');
    fireEvent.change(await screen.findByTestId('new-name'), { target: { value: 'Racks' } });
    const owner = (await screen.findByTestId('owner-picker')) as HTMLSelectElement;
    await waitFor(() => expect(owner.options.length).toBe(2));
    fireEvent.change(owner, { target: { value: 't2' } });
    fireEvent.click(screen.getByRole('checkbox', { name: 'Team members may edit' }));
    fireEvent.click(screen.getByTestId('new-create'));
    await waitFor(() =>
      expect(created).toEqual({
        name: 'Racks',
        owner: { kind: 'team', team_id: 2 },
        team_can_edit: true,
      }),
    );
    expect(await screen.findByTestId('dash-editor')).toBeInTheDocument();
  });
});

describe('[dash-D1] view menu', () => {
  it('share and team-edit switches PATCH; export links to the file', async () => {
    const calls = setup({
      more: (m, url, body) =>
        m === 'PATCH' && url === '/api/dashboards/7'
          ? { status: 200, body: { ...TEAM, ...(body as object) } }
          : undefined,
    });
    at('/dashboards/7');
    fireEvent.click(await screen.findByRole('button', { name: 'More actions' }));
    const menu = await screen.findByTestId('dash-menu');
    fireEvent.click(within(menu).getByRole('switch', { name: 'Shared with everyone' }));
    await waitFor(() =>
      expect(calls.find((c) => c.method === 'PATCH')?.body).toEqual({ shared_all: true }),
    );
    fireEvent.click(within(menu).getByRole('switch', { name: 'Team members may edit' }));
    await waitFor(() =>
      expect(calls.filter((c) => c.method === 'PATCH')[1]?.body).toEqual({ team_can_edit: true }),
    );
    const exp = within(menu).getByTestId('dash-export');
    expect(exp.getAttribute('href')).toBe('/api/dashboards/7/export');
    expect(exp.hasAttribute('download')).toBe(true);
  });

  it('delete: on wall screens → names them and deletes with confirm_kiosk=true', async () => {
    const calls = setup({
      more: (m, url) => {
        if (m === 'DELETE' && url === '/api/dashboards/5')
          return {
            status: 409,
            body: {
              error: {
                code: 'dashboard_on_kiosk',
                message: 'x',
                details: [{ screen_id: 2, name: 'NOC left' }],
              },
            },
          };
        if (m === 'DELETE' && url === '/api/dashboards/5?confirm_kiosk=true')
          return { status: 204 };
        return undefined;
      },
    });
    at('/dashboards/5');
    fireEvent.click(await screen.findByRole('button', { name: 'More actions' }));
    fireEvent.click(within(await screen.findByTestId('dash-menu')).getByTestId('dash-delete'));
    fireEvent.click(
      within(await screen.findByRole('dialog', { name: 'Delete this dashboard?' })).getByRole(
        'button',
        { name: 'Delete' },
      ),
    );
    const k = await screen.findByRole('dialog', { name: 'This dashboard is on wall screens' });
    expect(k).toHaveTextContent('NOC left');
    fireEvent.click(within(k).getByRole('button', { name: 'Delete anyway' }));
    await waitFor(() =>
      expect(calls.some((c) => c.url === '/api/dashboards/5?confirm_kiosk=true')).toBe(true),
    );
    expect(await screen.findByTestId('dash-list')).toBeInTheDocument();
  });

  it('the switcher lists the dashboards and opens one', async () => {
    setup();
    at('/dashboards/5');
    const sw = (await screen.findByTestId('dash-switcher')) as HTMLSelectElement;
    expect([...sw.options].map((o) => o.textContent)).toEqual([
      'Overview',
      'Core',
      'Edge',
      'Servers',
      'Dana’s',
    ]);
    fireEvent.change(sw, { target: { value: '6' } });
    expect(await screen.findByRole('heading', { name: 'Edge' })).toBeInTheDocument();
  });
});
