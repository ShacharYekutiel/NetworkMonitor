// [teams-T] T-F1: Settings › Users › Teams — the tab only while `teams` is ON; forms; members; the
// directory test; delete with the dashboards choice.
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import i18n from '../../i18n';
import type { Team } from '../../api/teams';
import { adminUser } from '../../test/v13';
import { DashWrap, dashRoutes, mockFetchHeaders, type HCall } from '../../test/dash';
import { UsersPage } from '../../pages/UsersPage';
import { teamFormErrors, teamPatch } from './TeamForm';

const team = (p: Partial<Team>): Team => ({
  id: 1,
  name: 'Servers',
  description: '',
  source: 'local',
  directory_ref: null,
  directory_sid: null,
  directory_missing: false,
  last_directory_check_at: null,
  member_count: 1,
  dashboard_count: 0,
  created_at: '',
  updated_at: '',
  ...p,
});
const TEAMS = [
  team({}),
  team({
    id: 2,
    name: 'Network',
    source: 'ldap',
    directory_ref: 'CN=Net,OU=G,DC=ex,DC=net',
    directory_missing: true,
    dashboard_count: 3,
  }),
];

function setup(o: {
  on: boolean;
  lang?: 'en' | 'he';
  more?: (m: string, u: string, b: unknown) => { status: number; body?: unknown } | undefined;
}): HCall[] {
  return mockFetchHeaders(
    dashRoutes({ teams: o.on, lang: o.lang }, (m, url, body) => {
      const r = o.more?.(m, url, body);
      if (r) return r;
      if (url.startsWith('/api/users?'))
        return {
          status: 200,
          body: { items: [adminUser, { ...adminUser, id: 3, username: 'dana', role: 'viewer' }] },
        };
      if (m === 'GET' && url === '/api/teams') return { status: 200, body: { items: TEAMS } };
      if (url === '/api/teams/1/members')
        return {
          status: 200,
          body: {
            items: [
              {
                user_id: 1,
                username: 'admin',
                display_name: null,
                source: 'local',
                is_active: true,
                origin: 'manual',
                synced_at: null,
              },
            ],
          },
        };
      if (url === '/api/teams/2/members')
        return {
          status: 200,
          body: {
            items: [
              {
                user_id: 3,
                username: 'dana',
                display_name: 'Dana',
                source: 'ldap',
                is_active: true,
                origin: 'directory',
                synced_at: '2026-11-30T08:00:00Z',
              },
            ],
          },
        };
      if (url.startsWith('/api/tokens'))
        return { status: 200, body: { items: [], total: 0, page: 1, page_size: 50 } };
      return undefined;
    }),
  );
}
const page = (path = '/users?tab=teams') =>
  render(
    <DashWrap path={path} pattern="/users">
      <UsersPage />
    </DashWrap>,
  );

beforeEach(async () => {
  await i18n.changeLanguage('en');
});
afterEach(() => vi.unstubAllGlobals());

describe('[teams-T] Teams tab', () => {
  it('OFF: no tab, the users page as today (even with ?tab=teams)', async () => {
    const calls = setup({ on: false });
    page();
    expect(await screen.findAllByTestId('user-row')).toHaveLength(2);
    expect(screen.queryByRole('tablist')).toBeNull();
    expect(screen.queryByTestId('teams-tab')).toBeNull();
    expect(calls.some((c) => c.url.startsWith('/api/teams'))).toBe(false);
  });

  it('ON: the tab lists the teams with source, counts and the directory_missing badge', async () => {
    setup({ on: true });
    page();
    const rows = await screen.findAllByTestId('team-row');
    expect(rows[0]).toHaveTextContent('Servers');
    expect(rows[1]).toHaveTextContent('Active Directory / LDAP group');
    expect(rows[1]).toHaveTextContent('Dashboards: 3');
    expect(rows[1]).toHaveTextContent('Directory group not found');
    expect(screen.getByRole('tab', { name: 'User teams' }).getAttribute('aria-selected')).toBe(
      'true',
    );
    fireEvent.click(screen.getByRole('tab', { name: 'Users' }));
    expect(await screen.findAllByTestId('user-row')).toHaveLength(2);
  });

  it('form checks: a name; a directory group for ldap / oidc', () => {
    expect(teamFormErrors({ name: ' ', source: 'local', directory_ref: '' })).toEqual([
      'nameRequired',
    ]);
    expect(teamFormErrors({ name: 'A', source: 'ldap', directory_ref: '' })).toEqual([
      'refRequired',
    ]);
    expect(teamFormErrors({ name: 'A', source: 'oidc', directory_ref: 'grp' })).toEqual([]);
  });

  it('new LDAP team: POST body; a taken name shows its message', async () => {
    let n = 0;
    const calls = setup({
      on: true,
      more: (m, url) =>
        m === 'POST' && url === '/api/teams'
          ? ++n === 1
            ? {
                status: 409,
                body: { error: { code: 'conflict', message: 'x', details: [{ field: 'name' }] } },
              }
            : { status: 201, body: team({ id: 5, name: 'Infra', source: 'ldap' }) }
          : undefined,
    });
    page();
    fireEvent.click(await screen.findByTestId('team-add'));
    const form = await screen.findByTestId('team-form');
    fireEvent.change(within(form).getByTestId('team-name'), { target: { value: 'Infra' } });
    fireEvent.change(within(form).getByTestId('team-source'), { target: { value: 'ldap' } });
    fireEvent.click(screen.getByTestId('team-save'));
    expect(within(form).getByText('Enter the directory group.')).toBeInTheDocument();
    fireEvent.change(within(form).getByTestId('team-ref'), {
      target: { value: 'CN=Infra,DC=ex,DC=net' },
    });
    expect(within(form).getByTestId('team-ref').getAttribute('dir')).toBe('ltr');
    fireEvent.click(screen.getByTestId('team-save'));
    expect(
      await within(form).findByText('A team with this name already exists.'),
    ).toBeInTheDocument();
    fireEvent.click(screen.getByTestId('team-save'));
    await waitFor(() => expect(screen.queryByTestId('team-form')).toBeNull());
    expect(calls.filter((c) => c.method === 'POST')[1].body).toEqual({
      name: 'Infra',
      description: '',
      directory_ref: 'CN=Infra,DC=ex,DC=net',
      source: 'ldap',
    });
  });

  it('local members: chosen and saved as the complete list', async () => {
    const calls = setup({
      on: true,
      more: (m, url, b) =>
        m === 'PUT' && url === '/api/teams/1/members'
          ? { status: 200, body: { items: [], echo: b } }
          : undefined,
    });
    page();
    fireEvent.click(within((await screen.findAllByTestId('team-row'))[0]).getByText('Servers'));
    const sheet = await screen.findByTestId('team-members');
    const dana = await within(sheet).findByRole('checkbox', { name: 'dana' });
    expect(within(sheet).getByRole('checkbox', { name: 'admin' })).toBeChecked();
    fireEvent.click(dana);
    fireEvent.click(screen.getByTestId('members-save'));
    await waitFor(() => expect(calls.some((c) => c.method === 'PUT')).toBe(true));
    expect(calls.find((c) => c.method === 'PUT')!.body).toEqual({ user_ids: [1, 3] });
  });

  it('directory members are read-only with their origin; the directory test', async () => {
    setup({
      on: true,
      more: (m, url) =>
        m === 'POST' && url === '/api/teams/2/directory-test'
          ? {
              status: 200,
              body: {
                member: true,
                user_found: true,
                group_found: true,
                detail: 'nested via CN=Ops',
              },
            }
          : undefined,
    });
    page();
    fireEvent.click(within((await screen.findAllByTestId('team-row'))[1]).getByText('Network'));
    const sheet = await screen.findByTestId('team-members');
    expect(await within(sheet).findByTestId('member-row')).toHaveTextContent('From the directory');
    expect(within(sheet).queryByRole('checkbox')).toBeNull();
    fireEvent.click(within(sheet).getByRole('button', { name: /close/i }));
    fireEvent.click(within(screen.getAllByTestId('team-row')[1]).getByTestId('team-edit'));
    const form = await screen.findByTestId('team-form');
    expect(within(form).getByText(/Directory group not found/)).toBeInTheDocument();
    fireEvent.change(within(form).getByTestId('team-test-user'), { target: { value: 'dana' } });
    fireEvent.click(within(form).getByTestId('team-test-run'));
    expect(await within(form).findByTestId('team-test-result')).toHaveTextContent(
      'dana is a member.',
    );
  });

  it('delete a team that owns dashboards: the choice, then DELETE ?dashboards=personal', async () => {
    const calls = setup({
      on: true,
      more: (m, url) => {
        if (m === 'DELETE' && url === '/api/teams/2')
          return {
            status: 409,
            body: { error: { code: 'team_has_dashboards', message: 'x', details: [{ count: 3 }] } },
          };
        if (m === 'DELETE' && url === '/api/teams/2?dashboards=personal') return { status: 204 };
        return undefined;
      },
    });
    page();
    fireEvent.click(
      within((await screen.findAllByTestId('team-row'))[1]).getByTestId('team-remove'),
    );
    fireEvent.click(
      within(await screen.findByRole('dialog')).getByRole('button', { name: 'Delete' }),
    );
    const dlg = await screen.findByTestId('team-delete-dashboards');
    expect(dlg).toHaveTextContent('The team owns 3 dashboards.');
    fireEvent.click(within(dlg).getByTestId('team-delete-confirm'));
    await waitFor(() =>
      expect(calls.some((c) => c.url === '/api/teams/2?dashboards=personal')).toBe(true),
    );
  });

  it('in Hebrew', async () => {
    await i18n.changeLanguage('he');
    setup({ on: true, lang: 'he' });
    page();
    expect(await screen.findByRole('tab', { name: 'צוותי משתמשים' })).toBeInTheDocument();
    expect((await screen.findAllByTestId('team-row'))[1]).toHaveTextContent('לוחות: 3');
  });
});

describe('[teams-T] PATCH body (T-B2 comparison)', () => {
  const body = (
    p: Partial<{ name: string; description: string; directory_ref: string | null }>,
  ) => ({
    name: 'Network',
    description: '',
    directory_ref: 'CN=Net,OU=G,DC=ex,DC=net',
    ...p,
  });
  it('only the changed fields; an unchanged directory_ref is not a re-save', () => {
    const t = { ...TEAMS[1], directory_missing: false };
    expect(teamPatch(t, body({ name: 'Net2' }))).toEqual({ name: 'Net2' });
    expect(teamPatch(t, body({ directory_ref: 'CN=X' }))).toEqual({ directory_ref: 'CN=X' });
    expect(teamPatch(TEAMS[0], { name: 'Servers', description: 'd', directory_ref: null })).toEqual(
      {
        description: 'd',
      },
    );
  });
  it('a suspended directory team: saving re-sends the reference (the re-save)', () => {
    expect(teamPatch(TEAMS[1], body({}))).toEqual({ directory_ref: 'CN=Net,OU=G,DC=ex,DC=net' });
  });
});
