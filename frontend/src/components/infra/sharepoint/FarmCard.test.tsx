// [infra-S7] S7-F2: the SharePoint farm card, contract-mocked (api.md § [infra-S7] `SharePointFarm`,
// `GET /api/infra/sharepoint/{binding_id}`, members preview / confirm / remove): version and support,
// the SE build month and the 12-month note, mixed builds (both shown only), members with notices,
// web applications (status word + glyph, ms, health score, TLS, members failing), certificates by the
// settings, linked SQL instances ("binding missing"), content databases ("N hidden", never names),
// the problem counts, the member-check cap; every limit names its setting; admin actions, viewers
// none; feature OFF → no request; he / en, phone.
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import i18n from '../../../i18n';
import type { SharePointFarm } from '../../../api/infraSharePoint';
import { adminUser, mockFetch, type Call } from '../../../test/v13';
import { DashWrap, stubViewport } from '../../../test/dash';
import { certStatus, FarmCards, monthText } from './FarmCard';
import { AuthResolved, waitForAuth } from '../testAuth';

const FARM_ID = '6f1c2a10-1111-4222-8333-944455556666';
const farm = (extra: Partial<SharePointFarm> = {}): SharePointFarm => ({
  binding_id: 77,
  device_id: 9,
  device_name: 'sp-farm',
  farm_id: FARM_ID,
  version: { build: '16.0.17928.20238', product: 'se', version_status: 'supported', support: null },
  build_released: '2024-09',
  build_older_than_12_months: true,
  builds: [
    { build: '16.0.17928.20238', servers: 1 },
    { build: '16.0.20326.20278', servers: 2 },
  ],
  mixed_builds: true,
  members: [
    {
      device_id: 21,
      name: 'SP-APP1',
      server_role: 'Application',
      version: '16.0.17928.20238',
      removed: false,
      collection: null,
    },
    {
      device_id: 22,
      name: 'SP-WFE1',
      server_role: 'WebFrontEnd',
      version: '16.0.20326.20278',
      removed: false,
      collection: {
        device_id: 22,
        source: 'winrm',
        state: 'failed',
        last_success_at: null,
        last_attempt_at: null,
        error_step: 'connect',
        error_class: null,
        error: 'refused',
        backoff_until: null,
        credential: null,
      },
    },
    {
      device_id: 23,
      name: 'SP-OLD',
      server_role: null,
      version: null,
      removed: true,
      collection: null,
    },
  ],
  member_notices: [
    { server: 'SP-WFE3', device_id: 24, change: 'new', at: '2026-12-01T10:00:00Z' },
    { server: 'SP-OLD', device_id: 23, change: 'removed', at: '2026-12-02T10:00:00Z' },
  ],
  web_apps: [
    {
      id: 'intranet',
      host: 'intranet.example.test',
      path: '/',
      status: 'down',
      ms: null,
      health_score: null,
      sp_version: null,
      tls_ok: false,
      members_failing: ['SP-WFE1'],
      cert_days_left: 5,
    },
    {
      id: 'hr',
      host: 'hr.example.test',
      path: '/sites/hr',
      status: 'up',
      ms: 340,
      health_score: 8,
      sp_version: '16.0.0.20326',
      tls_ok: true,
      members_failing: [],
      cert_days_left: 20,
    },
    {
      id: 'my',
      host: 'my.example.test',
      path: '/',
      status: 'up',
      ms: 120,
      health_score: 0,
      sp_version: null,
      tls_ok: true,
      members_failing: [],
      cert_days_left: 100,
    },
  ],
  sql_instances: [
    { binding_id: 61, label: 'SQL1 / SQL Server (MSSQLSERVER)', missing: false },
    { binding_id: 62, label: null, missing: true },
  ],
  content_dbs: {
    count: 12,
    hidden: 3,
    over_warning: 2,
    over_down: 0,
    largest: { name: 'WSS_Content_Intranet', size_mb: 256000 },
  },
  problems: {
    services_stopped: 1,
    app_pools_not_running: 0,
    web_apps_down: 1,
    member_checks_failing: 1,
    certs_expiring: 2,
    certs_invalid: 1,
  },
  member_checks_capped: null,
  stale: false,
  collection: null,
  ...extra,
});

const PREVIEW = '/api/infra/sharepoint/77/members/preview';
const MEMBERS = '/api/infra/sharepoint/77/members';
function routes({
  role = 'admin',
  lang = 'en',
  on = true,
  f = farm(),
  settings = {},
}: {
  role?: string;
  lang?: 'en' | 'he';
  on?: boolean;
  f?: SharePointFarm;
  settings?: object;
} = {}) {
  return mockFetch((m: string, url: string) => {
    if (url.startsWith('/api/setup/status'))
      return { status: 200, body: { setup_required: false } };
    if (url.startsWith('/api/auth/me'))
      return { status: 200, body: { user: { ...adminUser, role, language: lang } } };
    if (url.startsWith('/api/settings/public'))
      return {
        status: 200,
        body: { default_language: lang, features: { infra_applications: on } },
      };
    if (url === '/api/settings') return { status: 200, body: settings };
    if (url === '/api/devices/9')
      return { status: 200, body: { id: 9, group_id: 6, name: 'sp-farm' } };
    if (url === '/api/devices/9/bindings')
      return {
        status: 200,
        body: {
          items: [{ id: 77, device_id: 9, template_id: 'sharepoint_farm', state: 'active' }],
        },
      };
    if (url === '/api/infra/sharepoint/77') return { status: 200, body: f };
    if (url.startsWith(PREVIEW)) {
      const names = new URL(url, 'http://x').searchParams.getAll('add_by_name');
      // stored rows of the same farm identity (none when it is not readable), then the typed names
      const stored = f.farm_id
        ? [
            {
              device_id: 24,
              name: 'SP-WFE3',
              farm_id: FARM_ID,
              version: '16.0.20326.20278',
              server_role: 'WebFrontEnd',
              action: 'link',
              source: 'farm_id',
              candidates: [],
            },
          ]
        : [];
      const typed = names.map((n) =>
        n === 'sp-dup.example.test'
          ? {
              device_id: null,
              name: n,
              farm_id: null,
              version: null,
              server_role: null,
              action: 'skip',
              source: 'by_name',
              candidates: [
                { device_id: 31, name: 'sp-dup-a' },
                { device_id: 32, name: 'sp-dup-b' },
              ],
            }
          : {
              device_id: null,
              name: n,
              farm_id: null,
              version: null,
              server_role: null,
              // no device: proposed skip (owner decision; create only when chosen)
              action: 'skip',
              source: 'by_name',
              candidates: [],
            },
      );
      return { status: 200, body: { items: [...stored, ...typed] } };
    }
    if (m === 'POST' && url === MEMBERS)
      return { status: 200, body: { linked: 1, created: 0, bound: 2, skipped: 0 } };
    if (m === 'DELETE' && url === `${MEMBERS}/21`) return { status: 204 };
    if (url.startsWith('/api/tree')) return { status: 200, body: { groups: [], ungrouped: [] } };
    return undefined;
  });
}
const mount = async () => {
  const r = render(
    <DashWrap>
      <FarmCards deviceId={9} />
      <AuthResolved />
    </DashWrap>,
  );
  // admin controls appear once the session is known (see ../testAuth.tsx)
  await waitForAuth();
  return r;
};

beforeEach(async () => {
  stubViewport(1280);
  await i18n.changeLanguage('en');
});
afterEach(async () => {
  vi.unstubAllGlobals();
  await i18n.changeLanguage('en');
});

describe('[infra-S7] S7-F2 pure', () => {
  it('certificate status by the settings; the build month in the reader language', () => {
    expect(certStatus(5, 60, 14)).toBe('down');
    expect(certStatus(20, 60, 14)).toBe('warning');
    expect(certStatus(100, 60, 14)).toBe('up');
    expect(certStatus(0, 60, 0)).toBe('down');
    expect(monthText('2026-11', 'en')).toBe('November 2026');
    expect(monthText('2026-11', 'he')).toContain('2026');
    expect(monthText('soon', 'en')).toBe('soon');
  });
});

describe('[infra-S7] S7-F2 farm card', () => {
  it('version, build month and notes, problems, members, web apps, certificates, SQL, content databases', async () => {
    routes({
      settings: { infra_sharepoint_cert_warning_days: 30, infra_sharepoint_cert_down_days: 7 },
    });
    await mount();
    const card = await screen.findByTestId('sp-card');
    expect(card).toHaveAttribute('data-binding', '77');
    expect(screen.getByText('SharePoint farm: sp-farm')).toBeInTheDocument();
    expect(within(card).getByTestId('sp-version')).toHaveTextContent(
      'SharePoint Server Subscription Edition16.0.17928.20238',
    );
    expect(within(card).getByTestId('sp-build-month')).toHaveTextContent(
      'This build was released in September 2024.',
    );
    expect(within(card).getByTestId('sp-build-old')).toHaveTextContent('it changes no status');
    expect(within(card).getByTestId('sp-mixed')).toHaveTextContent(
      'The servers run different builds',
    );
    // problem counts: word + glyph, the zero ones muted
    const probs = within(card).getAllByTestId('sp-problem');
    expect(probs.map((p) => [p.getAttribute('data-problem'), p.textContent])).toEqual([
      ['web_apps_down', '1 web application down'],
      ['member_checks_failing', '1 check failing on a server'],
      ['certs_expiring', '2 certificates expiring'],
      ['certs_invalid', '1 certificate failing (wrong name, untrusted or expired)'],
      ['services_stopped', '1 service stopped'],
      ['app_pools_not_running', '0 application pools not running'],
    ]);
    // members
    const ms = within(card).getAllByTestId('sp-member');
    expect(ms).toHaveLength(3);
    expect(within(ms[1]).getByTestId('sp-member-failed')).toHaveTextContent('collection failing');
    expect(ms[2]).toHaveAttribute('data-removed', 'true');
    expect(ms[2]).toHaveTextContent('no longer in this farm');
    const notices = within(within(card).getByTestId('sp-notices')).getAllByRole('listitem');
    expect(notices[0]).toHaveTextContent('SP-WFE3 reports this farm but is not a member');
    expect(notices[1]).toHaveAttribute('data-change', 'removed');
    // web applications
    const apps = within(card).getAllByTestId('sp-webapp');
    expect(apps[0]).toHaveAttribute('data-status', 'down');
    expect(apps[0]).toHaveTextContent('Down');
    expect(within(apps[0]).getByTestId('sp-webapp-tls')).toHaveTextContent('TLS failed');
    expect(within(apps[0]).getByTestId('sp-webapp-failing')).toHaveTextContent(
      'Failing on: SP-WFE1',
    );
    expect(apps[1]).toHaveTextContent('hr.example.test/sites/hr');
    expect(within(apps[1]).getByTestId('sp-webapp-ms')).toHaveTextContent('340 ms');
    expect(within(apps[1]).getByTestId('sp-webapp-health')).toHaveTextContent(
      'health score 8 / 10',
    );
    expect(within(apps[1]).getByTestId('sp-webapp-health')).toHaveClass('text-status-warning');
    const lim = within(card).getByTestId('sp-webapps-limits');
    expect(lim).toHaveTextContent('Slow: yellow above 2,000 ms, red above 10,000 ms');
    expect(lim).toHaveTextContent('SharePoint web application slow (yellow)');
    expect(lim).toHaveTextContent('SharePoint health score (red)');
    // certificates, soonest first, coloured by the settings (30 / 7 days)
    await waitFor(() =>
      expect(within(card).getByTestId('sp-certs-limits')).toHaveTextContent(
        'Yellow within 30 days, red within 7 days',
      ),
    );
    expect(
      within(card)
        .getAllByTestId('sp-cert')
        .map((c) => c.getAttribute('data-status')),
    ).toEqual(['down', 'warning', 'up']);
    // SQL instances: the missing binding said
    const sql = within(card).getAllByTestId('sp-sql-row');
    expect(sql[0]).toHaveTextContent('SQL1 / SQL Server (MSSQLSERVER)');
    expect(sql[1]).toHaveAttribute('data-missing', 'true');
    expect(sql[1]).toHaveTextContent('no longer exists');
    // content databases: count, hidden (a count, never names), largest, over the setting, no red
    expect(within(card).getByTestId('sp-cdb-count')).toHaveTextContent(
      '12 content databases · 3 more hidden: on servers you cannot see',
    );
    expect(within(card).getByTestId('sp-cdb-largest')).toHaveTextContent(
      'Largest: WSS_Content_Intranet (250 GB)',
    );
    expect(within(card).getByTestId('sp-cdb-over')).toHaveTextContent(
      '2 larger than 200 GB, set by SharePoint content database size (yellow)',
    );
    expect(within(card).getByTestId('sp-cdb-nored')).toHaveTextContent('No red size limit');
    expect(within(card).queryByTestId('sp-cdb-over-down')).toBeNull();
  });

  it('health score crossed by ">" (defaults 6 / 9): 6 plain, 7 and 9 yellow, 10 red', async () => {
    const app = (id: string, h: number) => ({
      ...farm().web_apps[2],
      id,
      host: `${id}.example.test`,
      health_score: h,
    });
    routes({
      role: 'viewer',
      f: farm({ web_apps: [app('a', 6), app('b', 7), app('c', 9), app('d', 10)] }),
    });
    await mount();
    await waitForAuth('viewer');
    const card = await screen.findByTestId('sp-card');
    const tones = within(card)
      .getAllByTestId('sp-webapp-health')
      .map((h) =>
        h.className.includes('status-down')
          ? 'down'
          : h.className.includes('status-warning')
            ? 'warning'
            : '',
      );
    expect(tones).toEqual(['', 'warning', 'warning', 'down']);
    expect(within(card).getByTestId('sp-webapps-limits')).toHaveTextContent(
      'Health score: yellow above 6, red above 9',
    );
  });

  it('admin: confirm servers from the stored rows; remove a membership only', async () => {
    const calls: Call[] = routes();
    await mount();
    fireEvent.click(await screen.findByTestId('sp-members-open'));
    const dlg = await screen.findByTestId('sp-members-dialog');
    await within(dlg).findByTestId('sp-servers');
    fireEvent.click(within(dlg).getByTestId('sp-members-do'));
    await waitFor(() =>
      expect(calls.some((c) => c.method === 'POST' && c.url === MEMBERS)).toBe(true),
    );
    expect(calls.find((c) => c.url === MEMBERS)!.body).toEqual({
      items: [
        {
          server: 'SP-WFE3',
          action: 'link',
          device_id: 24,
          bind: ['windows_server', 'sharepoint_server'],
        },
      ],
    });
    // the preview is the stored rows: no remote call parameters
    expect(calls.find((c) => c.url.startsWith(PREVIEW))!.url).toBe(PREVIEW);
    expect(await screen.findByText('Linked 1, created 0, skipped 0.')).toBeInTheDocument();

    fireEvent.click(screen.getByRole('button', { name: 'Remove SP-APP1 from the farm' }));
    const rm = await screen.findByTestId('sp-remove-dialog');
    expect(rm).toHaveTextContent('The device, its bindings and its history stay as they are.');
    fireEvent.click(within(rm).getByTestId('sp-remove-do'));
    await waitFor(() =>
      expect(calls.some((c) => c.method === 'DELETE' && c.url === `${MEMBERS}/21`)).toBe(true),
    );
  });

  it('viewer: the state, no actions; limits from the defaults', async () => {
    const calls = routes({ role: 'viewer' });
    await mount();
    await waitForAuth('viewer'); // absent controls below mean "viewer", not "loading"
    const card = await screen.findByTestId('sp-card');
    expect(within(card).queryByTestId('sp-members-open')).toBeNull();
    expect(within(card).queryByTestId('sp-member-remove')).toBeNull();
    expect(within(card).queryAllByRole('button')).toHaveLength(0);
    expect(within(card).getByTestId('sp-certs-limits')).toHaveTextContent(
      'Yellow within 60 days, red within 14 days',
    );
    // settings are named, not linked, for viewers
    expect(within(card).queryAllByRole('link', { name: /SharePoint health score/ })).toHaveLength(
      0,
    );
    expect(calls.some((c) => c.url === '/api/settings')).toBe(false);
  });

  it('member checks capped: said with the setting; farm identity not readable: manual only', async () => {
    routes({
      f: farm({
        member_checks_capped: { checked: 400, skipped: 50 },
        farm_id: null,
        mixed_builds: false,
        build_older_than_12_months: false,
      }),
    });
    await mount();
    const card = await screen.findByTestId('sp-card');
    const cap = within(card).getByTestId('sp-capped');
    expect(cap).toHaveTextContent(
      'Only 400 member checks ran in the last pass; 50 were not checked.',
    );
    expect(within(cap).getByTestId('sp-capped-setting')).toHaveAttribute(
      'href',
      '/settings?tab=features#infra-limit-infra_each_member_requests_max',
    );
    expect(within(card).getByTestId('sp-manual')).toBeInTheDocument();
    expect(within(card).queryByTestId('sp-mixed')).toBeNull();
    expect(within(card).queryByTestId('sp-build-old')).toBeNull();
  });

  it('feature OFF: no request, no card', async () => {
    const calls = routes({ on: false });
    await mount();
    await waitFor(() =>
      expect(calls.some((c) => c.url.startsWith('/api/settings/public'))).toBe(true),
    );
    await new Promise((r) => setTimeout(r, 30));
    expect(screen.queryByTestId('sp-card')).toBeNull();
    expect(
      calls.filter((c) => c.url.startsWith('/api/devices/9') || c.url.startsWith('/api/infra/')),
    ).toEqual([]);
  });

  it('farm identity not readable: servers added by name in the confirm (preview and POST carry the names)', async () => {
    const calls: Call[] = routes({ f: farm({ farm_id: null }) });
    await mount();
    const card = await screen.findByTestId('sp-card');
    expect(within(card).getByTestId('sp-manual')).toHaveTextContent(
      'Add them by name in “Confirm servers…”.',
    );
    fireEvent.click(within(card).getByTestId('sp-members-open'));
    const dlg = await screen.findByTestId('sp-members-dialog');
    expect(within(dlg).getByTestId('sp-members-manual')).toHaveTextContent(
      'add them by name below',
    );
    expect(await within(dlg).findByTestId('sp-members-none')).toBeInTheDocument();
    expect(within(dlg).getByTestId('sp-members-do')).toBeDisabled();
    expect(within(dlg).getByTestId('sp-name-limit')).toHaveTextContent(
      '0 of at most 50 per request',
    );
    // DNS names only: the IP is refused, the name is added
    fireEvent.change(within(dlg).getByTestId('sp-name-input'), {
      target: { value: 'SP-NEW.example.test 10.0.0.7' },
    });
    fireEvent.click(within(dlg).getByTestId('sp-name-add'));
    expect(within(dlg).getByTestId('sp-name-bad')).toHaveTextContent('10.0.0.7');
    const row = await within(dlg).findByTestId('sp-server');
    expect(row).toHaveAttribute('data-server', 'sp-new.example.test');
    // the typed name matches no device: offered as skip with its line; the admin chooses create
    expect(row).toHaveAttribute('data-action', 'skip');
    expect(within(row).getByTestId('sp-skipped')).toHaveTextContent(
      'not added unless you choose “Create a device”',
    );
    fireEvent.change(within(row).getByTestId('sp-action'), { target: { value: 'create' } });
    expect(row).toHaveAttribute('data-action', 'create');
    expect(within(dlg).getByTestId('sp-counts')).toHaveTextContent('Link 0 · create 1 · skip 0');
    expect(within(row).getByTestId('sp-source')).toHaveAttribute('data-source', 'by_name');
    expect(calls.some((c) => c.url === `${PREVIEW}?add_by_name=sp-new.example.test`)).toBe(true);
    // a created server needs the farm device's group (its own request): confirm waits for it
    await waitFor(() => expect(within(dlg).getByTestId('sp-members-do')).not.toBeDisabled());
    fireEvent.click(within(dlg).getByTestId('sp-members-do'));
    await waitFor(() =>
      expect(calls.some((c) => c.method === 'POST' && c.url === MEMBERS)).toBe(true),
    );
    expect(calls.find((c) => c.method === 'POST' && c.url === MEMBERS)!.body).toEqual({
      items: [
        {
          server: 'sp-new.example.test',
          action: 'create',
          group_id: 6,
          bind: ['windows_server', 'sharepoint_server'],
        },
      ],
      add_by_name: ['sp-new.example.test'],
    });
  });

  it("a created server waits for the farm device's group (never sent without it)", async () => {
    const calls: Call[] = routes({ f: farm({ farm_id: null }) });
    // the farm device (its group) answers only when the test says so
    let release!: () => void;
    const held = new Promise<void>((r) => (release = r));
    const inner = globalThis.fetch;
    vi.stubGlobal('fetch', async (input: RequestInfo | URL, init?: RequestInit) => {
      if (String(input) === '/api/devices/9') await held;
      return inner(input, init);
    });
    await mount();
    fireEvent.click(await screen.findByTestId('sp-members-open'));
    const dlg = await screen.findByTestId('sp-members-dialog');
    fireEvent.change(within(dlg).getByTestId('sp-name-input'), {
      target: { value: 'SP-NEW.example.test' },
    });
    fireEvent.click(within(dlg).getByTestId('sp-name-add'));
    const row = await within(dlg).findByTestId('sp-server');
    expect(row).toHaveAttribute('data-action', 'skip');
    fireEvent.change(within(row).getByTestId('sp-action'), { target: { value: 'create' } });
    expect(row).toHaveAttribute('data-action', 'create');
    await act(async () => {
      await new Promise((r) => setTimeout(r, 30));
    });
    // the row is there, the group is not: confirm waits
    expect(within(dlg).getByTestId('sp-members-do')).toBeDisabled();
    release();
    await waitFor(() => expect(within(dlg).getByTestId('sp-members-do')).not.toBeDisabled());
    fireEvent.click(within(dlg).getByTestId('sp-members-do'));
    await waitFor(() =>
      expect(calls.some((c) => c.method === 'POST' && c.url === MEMBERS)).toBe(true),
    );
    expect(calls.find((c) => c.method === 'POST' && c.url === MEMBERS)!.body).toMatchObject({
      items: [{ server: 'sp-new.example.test', action: 'create', group_id: 6 }],
    });
  });

  it('a typed name with several matches is offered as skip with candidates; one can be linked', async () => {
    const calls: Call[] = routes();
    await mount();
    fireEvent.click(await screen.findByTestId('sp-members-open'));
    const dlg = await screen.findByTestId('sp-members-dialog');
    await within(dlg).findByTestId('sp-servers');
    fireEvent.change(within(dlg).getByTestId('sp-name-input'), {
      target: { value: 'sp-dup.example.test' },
    });
    fireEvent.click(within(dlg).getByTestId('sp-name-add'));
    await waitFor(() => expect(within(dlg).getAllByTestId('sp-server')).toHaveLength(2));
    const dup = within(dlg).getAllByTestId('sp-server')[1];
    expect(dup).toHaveAttribute('data-action', 'skip');
    expect(within(dup).getByTestId('sp-ambiguous')).toBeInTheDocument();
    fireEvent.change(within(dup).getByTestId('sp-action'), { target: { value: 'link' } });
    expect(within(dlg).getByTestId('sp-members-do')).toBeDisabled();
    fireEvent.change(within(dup).getByTestId('sp-candidate'), { target: { value: '32' } });
    fireEvent.click(within(dlg).getByTestId('sp-members-do'));
    await waitFor(() =>
      expect(calls.some((c) => c.method === 'POST' && c.url === MEMBERS)).toBe(true),
    );
    const body = calls.find((c) => c.method === 'POST' && c.url === MEMBERS)!.body as {
      items: unknown[];
      add_by_name: string[];
    };
    expect(body.items[1]).toEqual({
      server: 'sp-dup.example.test',
      action: 'link',
      device_id: 32,
      bind: ['windows_server', 'sharepoint_server'],
    });
    expect(body.add_by_name).toEqual(['sp-dup.example.test']);
  });

  it('viewer, farm identity not readable: the note, no "add by name" hint or action', async () => {
    routes({ role: 'viewer', f: farm({ farm_id: null }) });
    await mount();
    await waitForAuth('viewer'); // absent controls below mean "viewer", not "loading"
    const card = await screen.findByTestId('sp-card');
    expect(within(card).getByTestId('sp-manual')).toHaveTextContent('servers are added by hand');
    expect(within(card).getByTestId('sp-manual')).not.toHaveTextContent('Confirm servers');
    expect(within(card).queryByTestId('sp-members-open')).toBeNull();
  });

  it('Hebrew: the unreadable-identity confirm with names', async () => {
    stubViewport(390);
    routes({ lang: 'he', f: farm({ farm_id: null }) });
    await mount();
    await waitFor(() => expect(i18n.language).toBe('he'));
    const card = await screen.findByTestId('sp-card');
    expect(within(card).getByTestId('sp-manual')).toHaveTextContent('הוסיפו אותם לפי שם');
    fireEvent.click(within(card).getByTestId('sp-members-open'));
    const dlg = await screen.findByTestId('sp-members-dialog');
    expect(within(dlg).getByTestId('sp-members-manual')).toHaveTextContent(
      'הוסיפו אותם לפי שם למטה',
    );
    expect(within(dlg).getByTestId('sp-add-by-name')).toHaveTextContent('הוספת שרתים לפי שם');
    fireEvent.change(within(dlg).getByTestId('sp-name-input'), {
      target: { value: 'sp-new.example.test' },
    });
    fireEvent.click(within(dlg).getByTestId('sp-name-add'));
    const row = await within(dlg).findByTestId('sp-server');
    expect(within(row).getByTestId('sp-source')).toHaveTextContent('נוסף לפי שם');
    expect(row.querySelector('bdi')).toHaveAttribute('dir', 'ltr');
  });

  it('Hebrew at phone width: texts in Hebrew, names and builds LTR', async () => {
    stubViewport(390);
    routes({ lang: 'he' });
    await mount();
    await waitFor(() => expect(i18n.language).toBe('he'));
    const card = await screen.findByTestId('sp-card');
    expect(screen.getByText('חוות SharePoint: sp-farm')).toBeInTheDocument();
    expect(within(card).getByTestId('sp-build-month')).toHaveTextContent('2024');
    expect(within(card).getByTestId('sp-cdb-count')).toHaveTextContent('12 מסדי תוכן');
    const invalid = within(card)
      .getAllByTestId('sp-problem')
      .find((x) => x.getAttribute('data-problem') === 'certs_invalid')!;
    expect(invalid).toHaveTextContent('תעודה 1 פסולה (שם שגוי, לא מהימנה או שפג תוקפה)');
    expect(invalid).toHaveClass('text-status-down');
    expect(within(card).getAllByTestId('sp-member')[0].querySelector('bdi')).toHaveAttribute(
      'dir',
      'ltr',
    );
    expect(within(card).getByTestId('sp-version').querySelector('bdi')).toHaveAttribute(
      'dir',
      'ltr',
    );
  });

  // 47f919a: certs_invalid (wrong name, untrusted chain or expired) is always shown — muted at 0, red above
  it.each([
    ['en', 0, '0 certificates failing (wrong name, untrusted or expired)'],
    ['en', 3, '3 certificates failing (wrong name, untrusted or expired)'],
    ['he', 0, '0 תעודות פסולות (שם שגוי, לא מהימנות או שפג תוקפן)'],
    ['he', 3, '3 תעודות פסולות (שם שגוי, לא מהימנות או שפג תוקפן)'],
  ] as const)('certs_invalid %s = %i: shown with its word and glyph', async (lang, n, text) => {
    const f = farm();
    routes({ lang, f: { ...f, problems: { ...f.problems, certs_invalid: n } } });
    await mount();
    await waitFor(() => expect(i18n.language).toBe(lang));
    const card = await screen.findByTestId('sp-card');
    const row = within(card)
      .getAllByTestId('sp-problem')
      .find((x) => x.getAttribute('data-problem') === 'certs_invalid');
    expect(row).toBeDefined();
    expect(row).toHaveAttribute('data-n', String(n));
    expect(row).toHaveTextContent(text);
    expect(row!.querySelector('svg')).not.toBeNull();
    if (n > 0) expect(row).toHaveClass('text-status-down');
    else expect(row).toHaveClass('text-ink-muted');
  });
});
