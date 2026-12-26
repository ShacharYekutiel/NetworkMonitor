// [infra-F0] F0-F1: the server layout of the device page against the mocked contract (api.md § [infra-F0]):
// strips, Views (table / cards), Templates tab (bind preview states, apply, upgrade, unbind choices),
// the device form's infra_kind field.
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { configure, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { MemoryRouter, Route, Routes } from 'react-router';
import i18n from '../../../i18n';
import { AuthProvider } from '../../../hooks/auth';
import { ToastProvider } from '../../toast';
import { DevicePage } from '../../../pages/DevicePage';
import { DeviceFormModal } from '../../EntityForms';
import { BindingsTab } from '../bindings/BindingsTab';
import { adminUser, mockFetch } from '../../../test/v13';
import { stubViewport } from '../../../test/dash';
import { clickWhenReady } from '../../../test/race';
import type { Binding, BindingPreview } from '../../../api/infra';
import type { Device } from '../../../api/types';
import { AuthResolved, waitForAuth } from '../testAuth';

const zero = { up: 0, warning: 0, down: 0, paused: 0, unknown: 0, unreachable: 0, total: 0 };
const device = (extra: Record<string, unknown> = {}) => ({
  id: 7,
  group_id: 1,
  name: 'srv-db1',
  host: '10.0.0.7',
  description: '',
  enabled: true,
  snmp_credentials: null,
  effective_snmp_source: 'default',
  effective_snmp_group_id: null,
  sort_order: 0,
  status: 'up',
  status_counts: { ...zero, up: 1, total: 1 },
  dependency: { mode: 'inherit', device_id: null },
  effective_dependency: null,
  in_maintenance: false,
  maintenance: null,
  identity: null,
  port_inventory: 'auto',
  arp_collect: 'auto',
  ports_effective: false,
  arp_effective: false,
  effective_class: 'server',
  infra_kind: 'server',
  created_at: '2026-11-01T00:00:00Z',
  updated_at: '2026-11-01T00:00:00Z',
  ...extra,
});

const binding = (extra: Partial<Binding> = {}): Binding => ({
  id: 31,
  device_id: 7,
  template_id: 'mssql',
  template_name: { en: 'SQL Server', he: 'SQL Server' },
  template_version: 3,
  template_source: 'builtin',
  instance_key: '',
  params: {},
  state: 'active',
  feature_on: true,
  detected_version: '16.0',
  detected_facts: { product: 'SQL Server' },
  detected_at: '2026-11-30T10:00:00Z',
  version_status: 'supported',
  queries: [
    {
      id: 'dbs',
      kind: 'db_query',
      variant: 1,
      supported: true,
      verified: true,
      last_status: 'ok',
      last_message: null,
    },
    {
      id: 'jobs',
      kind: 'db_query',
      variant: 1,
      supported: true,
      verified: true,
      last_status: 'denied',
      last_message: 'no right',
    },
  ],
  upgrade_available: 4,
  sensor_count: 5,
  set_count: 1,
  view_ids: ['databases'],
  created_at: '2026-11-30T10:00:00Z',
  updated_at: '2026-11-30T10:00:00Z',
  ...extra,
});

const preview = (extra: Partial<BindingPreview> = {}): BindingPreview => ({
  template_id: 'mssql',
  template_version: 3,
  params: { port: 1433 },
  detected_version: '16.0',
  version_status: 'best_effort',
  infra_kind_change: null,
  queries: [
    {
      id: 'dbs',
      kind: 'db_query',
      variant: 1,
      status: 'ok',
      message: null,
      right_to_grant: null,
      rows: 4,
    },
    {
      id: 'jobs',
      kind: 'db_query',
      variant: 1,
      status: 'denied',
      message: null,
      right_to_grant: 'VIEW SERVER STATE',
      rows: 0,
    },
  ],
  sensors: [{ key: 'cpu', name: 'CPU', channels: ['cpu'] }],
  sets: [
    {
      set: 'databases',
      name: { en: 'Databases', he: 'מסדי נתונים' },
      query: 'dbs',
      rows: 5,
      dropped: { duplicate_key: 0, missing_key: 0, excluded: 1 },
      instances: 4,
      with_sensor: 4,
      capped: 0,
      rows_only: 0,
      max: 50,
      max_clamped_from: null,
      sample: [],
    },
  ],
  views: ['databases'],
  dashboards: [],
  collection_status_sensor: true,
  warnings: ['careful'],
  ...extra,
});

type Over = (
  m: string,
  url: string,
  body: unknown,
) => { status: number; body?: unknown } | undefined;

function routes(features: Record<string, boolean>, dev: Record<string, unknown>, over?: Over) {
  return (m: string, url: string, body: unknown) => {
    const o = over?.(m, url, body);
    if (o) return o;
    if (url.startsWith('/api/setup/status'))
      return { status: 200, body: { setup_required: false } };
    if (url.startsWith('/api/auth/me')) return { status: 200, body: { user: adminUser } };
    if (url.startsWith('/api/settings/public'))
      return { status: 200, body: { default_language: 'en', features } };
    if (url === '/api/devices/7') return { status: 200, body: dev };
    // [1.11 stage B] the device kind, the templates by kind and the device's template links
    if (url === '/api/devices/7/kind')
      return {
        status: 200,
        body: {
          device_id: 7,
          kind: 'server',
          source: 'infra',
          detected: null,
          infra_kind: 'server',
          device_class: 'server',
          kinds: [],
        },
      };
    if (url.startsWith('/api/devices/7/templates'))
      return {
        status: 200,
        body: {
          device_id: 7,
          kind: 'server',
          kind_source: 'infra',
          items: [
            {
              id: 'mssql',
              schema: 2,
              name: { en: 'SQL Server', he: 'SQL Server' },
              fits: true,
              recommended: true,
              why: ['kind'],
              links: [],
              link: 'bind',
            },
            {
              id: 'linux',
              schema: 1,
              name: 'Linux',
              fits: true,
              recommended: false,
              why: ['generic'],
              links: [],
              link: 'apply',
            },
          ],
        },
      };
    if (url === '/api/devices/7/template-links' && m === 'GET')
      return {
        status: 200,
        body: {
          device_id: 7,
          items: [
            {
              link_id: 31,
              schema: 2,
              template_id: 'mssql',
              template_name: { en: 'SQL Server', he: 'SQL Server' },
              template_available: true,
              template_version: 3,
              latest_version: 4,
              instance_key: null,
              state: 'active',
              feature: 'infra_applications',
              parent_link_id: null,
              sensors: [],
              counts: { sensors: 0, linked: 0, overridden: 0, not_linked: 0 },
            },
          ],
          standalone_sensors: 0,
          hidden_links: 0,
        },
      };
    if (url.startsWith('/api/devices/7/bindings') && m === 'GET')
      return { status: 200, body: { items: [binding()] } };
    if (url.startsWith('/api/devices/7/infra/collection'))
      return {
        status: 200,
        body: {
          items: [
            {
              device_id: 7,
              source: 'db_query',
              state: 'failed',
              last_success_at: null,
              last_attempt_at: null,
              error_step: 'login',
              error_class: 'auth',
              error: 'login failed',
              backoff_until: null,
              credential: 'sql-ro',
            },
          ],
        },
      };
    if (url.startsWith('/api/bindings/31/views/databases'))
      return {
        status: 200,
        body: {
          binding_id: 31,
          template: 'mssql',
          view: 'databases',
          title: { en: 'Databases', he: 'מסדי נתונים' },
          columns: [
            { field: 'name', title: { en: 'Name', he: 'שם' }, address: false },
            { field: 'size', title: { en: 'Size', he: 'גודל' }, address: false },
          ],
          rows: [
            {
              instance_id: 1,
              device_id: 7,
              cells: { name: 'master', size: 12 },
              status: 'up',
              since: null,
            },
            {
              instance_id: 2,
              device_id: 7,
              cells: { name: 'sales', size: 99 },
              status: 'down',
              since: null,
            },
          ],
          total: 2,
          capped: false,
          next_cursor: null,
          prev_cursor: null,
        },
      };
    if (url === '/api/device-templates/mssql')
      return {
        status: 200,
        body: {
          id: 'mssql',
          name: { en: 'SQL Server', he: 'SQL Server' },
          params: [
            {
              key: 'port',
              type: 'integer',
              label: { en: 'Port', he: 'פורט' },
              default: 1433,
              min: 1,
              max: 65535,
            },
            {
              key: 'ssl',
              type: 'boolean',
              label: { en: 'Use TLS', he: 'שימוש ב-TLS' },
              default: false,
            },
          ],
          queries: [
            {
              id: 'dbs',
              name: { en: 'Databases', he: 'מסדי נתונים' },
              kind: 'db_query',
              source: 'db',
              variants: null,
            },
            { id: 'jobs', kind: 'db_query', source: 'db', variants: null },
          ],
          views: [],
          instance_sets: [],
          sensors: [],
        },
      };
    if (url.startsWith('/api/device-templates'))
      return {
        status: 200,
        body: {
          items: [
            { id: 'linux', name: 'Linux', schema: 1 },
            { id: 'mssql', name: { en: 'SQL Server', he: 'SQL Server' }, schema: 2 },
          ],
        },
      };
    if (url.startsWith('/api/sensors?'))
      return { status: 200, body: { items: [], total: 0, page: 1, page_size: 1000 } };
    if (url.startsWith('/api/events?'))
      return { status: 200, body: { items: [], total: 0, page: 1, page_size: 20 } };
    if (url.startsWith('/api/sensor-types')) return { status: 200, body: { items: [] } };
    if (url.startsWith('/api/tree'))
      return { status: 200, body: { groups: [{ id: 1, name: 'G', children: [], devices: [] }] } };
    return undefined;
  };
}

async function wrap(node: React.ReactNode, path = '/devices/7') {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  const r = render(
    <QueryClientProvider client={qc}>
      <ToastProvider>
        <MemoryRouter initialEntries={[path]}>
          <AuthProvider>
            <Routes>
              <Route path="/devices/:id" element={node} />
            </Routes>
            <AuthResolved />
          </AuthProvider>
        </MemoryRouter>
      </ToastProvider>
    </QueryClientProvider>,
  );
  // admin controls appear once the session is known (see ../testAuth.tsx)
  await waitForAuth();
  return r;
}

const ON = { infra_applications: true };

// Each test renders the whole device page (layout, tabs, bindings with their dialogs). Under a
// loaded CI run that first render alone can take longer than Testing Library's default 1 s for
// `findBy*` / `waitFor`, so the queries here wait up to 5 s (still well inside the test timeout).
configure({ asyncUtilTimeout: 5000 });

beforeEach(async () => {
  stubViewport(1280);
  await i18n.changeLanguage('en');
});
afterEach(async () => {
  vi.unstubAllGlobals();
  await i18n.changeLanguage('en');
});

describe('[infra-F0] F0-F1 server layout', () => {
  it('OFF: a server device shows no infra strips or tabs', async () => {
    mockFetch(routes({}, device()));
    await wrap(<DevicePage />);
    await screen.findByTestId('device-title');
    await new Promise((r) => setTimeout(r, 20));
    expect(screen.queryByTestId('server-strips')).toBeNull();
    expect(screen.queryByRole('tab', { name: 'Views' })).toBeNull();
  });

  it("ON without infra_kind: today's page", async () => {
    mockFetch(routes(ON, device({ infra_kind: null })));
    await wrap(<DevicePage />);
    await screen.findByTestId('device-title');
    await new Promise((r) => setTimeout(r, 20));
    expect(screen.queryByTestId('server-strips')).toBeNull();
  });

  it('ON: header, collection and health strips, tabs with Views and Templates', async () => {
    mockFetch(routes(ON, device()));
    await wrap(<DevicePage />);
    const header = await screen.findByTestId('server-header');
    expect(header.textContent).toContain('Server');
    await waitFor(() =>
      expect(screen.getByTestId('collection').getAttribute('data-state')).toBe('failed'),
    );
    await waitFor(() =>
      expect(screen.getByTestId('version-badge').getAttribute('data-status')).toBe('supported'),
    );
    const tabs = within(screen.getByTestId('server-tabs'))
      .getAllByRole('tab')
      .map((x) => x.textContent);
    expect(tabs).toEqual(['Sensors', 'Views', 'Templates']);
    expect(screen.getByTestId('server-health')).toBeTruthy();
  });

  it('Views tab: a table on desktop, cards on a phone; numbers LTR', async () => {
    mockFetch(routes(ON, device()));
    const v = await wrap(<DevicePage />, '/devices/7?tab=views');
    await waitFor(() => expect(screen.getAllByTestId('view-row')).toHaveLength(2));
    expect(screen.getByText('12').closest('bdi')?.getAttribute('dir')).toBe('ltr');
    v.unmount();
    stubViewport(390);
    mockFetch(routes(ON, device()));
    await wrap(<DevicePage />, '/devices/7?tab=views');
    await waitFor(() => expect(screen.getAllByTestId('view-card')).toHaveLength(2));
    // [1.11 stage B] one tab bar for every device, also on a phone (no separate select)
    expect(screen.getByTestId('server-tabs')).toBeTruthy();
    expect(screen.queryByTestId('server-tab-select')).toBeNull();
  });

  it('bind dialog: only schema-2 templates, dry-run preview states, kind question, apply', async () => {
    const calls = mockFetch(
      routes(ON, device({ infra_kind: 'vm' }), (m, url, body) => {
        if (m === 'POST' && url === '/api/devices/7/bindings') {
          const b = body as { dry_run: boolean };
          return b.dry_run
            ? { status: 200, body: preview({ infra_kind_change: { from: 'vm', to: 'server' } }) }
            : {
                status: 409,
                body: { error: { code: 'binding_exists', message: 'x', details: null } },
              };
        }
        return undefined;
      }),
    );
    await wrap(<BindingsTab deviceId={7} />);
    fireEvent.click(await screen.findByTestId('bind-open'));
    const dlg = await screen.findByTestId('bind-dialog');
    const sel = within(dlg).getByTestId('bind-template') as HTMLSelectElement;
    await waitFor(() => expect(sel.options.length).toBe(2));
    expect([...sel.options].map((o) => o.value)).toEqual(['', 'mssql']);
    fireEvent.change(sel, { target: { value: 'mssql' } });
    // the typed form: the default pre-filled, the switch
    const port = (await within(dlg).findByLabelText(/^Port/)) as HTMLInputElement;
    expect(port.value).toBe('1433');
    fireEvent.click(within(dlg).getByRole('checkbox', { name: 'Use TLS' }));
    await waitFor(() =>
      expect((within(dlg).getByTestId('bind-preview-run') as HTMLButtonElement).disabled).toBe(
        false,
      ),
    );
    fireEvent.click(within(dlg).getByTestId('bind-preview-run'));
    await within(dlg).findByTestId('bind-preview');
    const qs = within(dlg).getAllByTestId('preview-query');
    expect(qs.map((q) => q.getAttribute('data-status'))).toEqual(['ok', 'denied']);
    expect(qs[1].textContent).toContain('VIEW SERVER STATE');
    // names instead of ids (the id stays as secondary text); the reason for every difference
    expect(qs[0].textContent).toContain('Databases');
    expect(qs[0].textContent).toContain('dbs');
    expect(within(dlg).getByTestId('preview-set-head').textContent).toBe(
      'Databases: 5 rows → 4 items: 1 excluded by the template’s rules — each gets a sensor',
    );
    expect(within(dlg).getByTestId('bind-kind').textContent).toContain('The kind decides');
    expect(within(dlg).getByTestId('version-badge').getAttribute('data-status')).toBe(
      'best_effort',
    );
    expect(within(dlg).getByText('careful')).toBeTruthy();
    const dry = calls.find((c) => c.method === 'POST' && (c.body as { dry_run: boolean }).dry_run);
    expect(dry?.body).toEqual({
      template_id: 'mssql',
      params: { port: 1433, ssl: true },
      dry_run: true,
    });
    // the kind question: keep the current kind
    fireEvent.click(within(dlg).getAllByRole('radio')[1]);
    fireEvent.click(within(dlg).getByTestId('bind-apply'));
    await within(dlg).findByText(/already bound/i);
    const apply = calls.find(
      (c) => c.method === 'POST' && !(c.body as { dry_run: boolean }).dry_run,
    );
    // "keep" omits infra_kind (omitted = unchanged)
    expect(apply?.body).toEqual({
      template_id: 'mssql',
      params: { port: 1433, ssl: true },
      dry_run: false,
    });
  });

  it('bind: the kind question answered "change" sends the new kind', async () => {
    const calls = mockFetch(
      routes(ON, device({ infra_kind: 'vm' }), (m, url, body) => {
        if (m === 'POST' && url === '/api/devices/7/bindings')
          return (body as { dry_run: boolean }).dry_run
            ? { status: 200, body: preview({ infra_kind_change: { from: 'vm', to: 'server' } }) }
            : { status: 201, body: binding() };
        return undefined;
      }),
    );
    await wrap(<BindingsTab deviceId={7} />);
    fireEvent.click(await screen.findByTestId('bind-open'));
    const dlg = await screen.findByTestId('bind-dialog');
    const sel = within(dlg).getByTestId('bind-template') as HTMLSelectElement;
    await waitFor(() => expect(sel.options.length).toBe(2));
    fireEvent.change(sel, { target: { value: 'mssql' } });
    await waitFor(() =>
      expect((within(dlg).getByTestId('bind-preview-run') as HTMLButtonElement).disabled).toBe(
        false,
      ),
    );
    fireEvent.click(within(dlg).getByTestId('bind-preview-run'));
    await within(dlg).findByTestId('bind-preview');
    fireEvent.click(within(dlg).getByTestId('bind-apply'));
    await waitFor(() =>
      expect(
        calls.some((c) => c.method === 'POST' && !(c.body as { dry_run: boolean }).dry_run),
      ).toBe(true),
    );
    expect(
      calls.find((c) => c.method === 'POST' && !(c.body as { dry_run: boolean }).dry_run)?.body,
    ).toMatchObject({
      infra_kind: 'server',
    });
  });

  it('bind: a duplicate refused at the dry run (409 binding_exists, as the backend does) says so', async () => {
    mockFetch(
      routes(ON, device(), (m, url) =>
        m === 'POST' && url === '/api/devices/7/bindings'
          ? {
              status: 409,
              body: {
                error: {
                  code: 'binding_exists',
                  message: 'x',
                  details: [{ field: 'template_id' }],
                },
              },
            }
          : undefined,
      ),
    );
    await wrap(<BindingsTab deviceId={7} />);
    fireEvent.click(await screen.findByTestId('bind-open'));
    const dlg = await screen.findByTestId('bind-dialog');
    const sel = within(dlg).getByTestId('bind-template') as HTMLSelectElement;
    await waitFor(() => expect(sel.options.length).toBe(2));
    fireEvent.change(sel, { target: { value: 'mssql' } });
    await waitFor(() =>
      expect((within(dlg).getByTestId('bind-preview-run') as HTMLButtonElement).disabled).toBe(
        false,
      ),
    );
    fireEvent.click(within(dlg).getByTestId('bind-preview-run'));
    await within(dlg).findByText(/already bound/i);
  });

  it('upgrade preview: diff, user-edited threshold, apply with version and digest', async () => {
    const calls = mockFetch(
      routes(ON, device(), (m, url) => {
        if (m === 'GET' && url === '/api/bindings/31/upgrade')
          return {
            status: 200,
            body: {
              binding_id: 31,
              from_version: 3,
              to_version: 4,
              digest: 'abc',
              only_adds: false,
              queries_changed: [{ id: 'waits', change: 'added' }],
              sensors_added: ['Waits'],
              sensors_unfed: [],
              thresholds_changed: [
                {
                  sensor: 'CPU',
                  channel: 'cpu',
                  from: { warn: 80 },
                  to: { warn: 90 },
                  user_edited: true,
                },
              ],
              sets_added: [],
              sets_changed: [],
              views_changed: [],
              dashboards_changed: [],
            },
          };
        if (m === 'POST' && url === '/api/bindings/31/upgrade')
          return { status: 200, body: binding({ upgrade_available: null }) };
        return undefined;
      }),
    );
    await wrap(<BindingsTab deviceId={7} />);
    fireEvent.click(await screen.findByTestId('upgrade-open'));
    const dlg = await screen.findByTestId('upgrade-dialog');
    await within(dlg).findByTestId('upgrade-preview');
    expect(within(dlg).getByText('waits')).toBeTruthy();
    expect(within(dlg).getByTestId('threshold-change').textContent).toContain('you changed it');
    fireEvent.click(within(dlg).getByRole('checkbox'));
    fireEvent.click(within(dlg).getByTestId('upgrade-apply'));
    await waitFor(() =>
      expect(calls.some((c) => c.method === 'POST' && c.url === '/api/bindings/31/upgrade')).toBe(
        true,
      ),
    );
    expect(
      calls.find((c) => c.url === '/api/bindings/31/upgrade' && c.method === 'POST')?.body,
    ).toEqual({
      to_version: 4,
      digest: 'abc',
      take_new_defaults: true,
    });
  });

  it('IT-X8 upgrade: a new required param asks for a value; dropped values said plainly; 422 on the field', async () => {
    const calls = mockFetch(
      routes(ON, device(), (m, url) => {
        if (m === 'GET' && url === '/api/bindings/31/upgrade')
          return {
            status: 200,
            body: {
              binding_id: 31,
              from_version: 3,
              to_version: 4,
              digest: 'abc',
              only_adds: false,
              queries_changed: [],
              sensors_added: [],
              sensors_unfed: [],
              thresholds_changed: [],
              sets_added: [],
              sets_changed: [],
              views_changed: [],
              dashboards_changed: [],
              params_added: [
                {
                  key: 'instance',
                  label: { en: 'Instance name', he: 'שם המופע' },
                  help: null,
                  type: 'string',
                  required: true,
                  default: null,
                  min: null,
                  max: null,
                  unit: null,
                  values: null,
                  needs_value: true,
                },
              ],
              params_removed: [{ key: 'legacy_port', value: 1434 }],
              params_changed: [],
            },
          };
        if (m === 'POST' && url === '/api/bindings/31/upgrade')
          return {
            status: 422,
            body: {
              error: {
                code: 'validation_error',
                message: 'bad',
                details: [{ loc: ['body', 'params', 'instance'], msg: 'no such instance' }],
              },
            },
          };
        return undefined;
      }),
    );
    await wrap(<BindingsTab deviceId={7} />);
    fireEvent.click(await screen.findByTestId('upgrade-open'));
    const dlg = await screen.findByTestId('upgrade-dialog');
    const inst = (await within(dlg).findByLabelText(/^Instance name/)) as HTMLInputElement;
    expect((within(dlg).getByTestId('upgrade-apply') as HTMLButtonElement).disabled).toBe(true);
    expect(within(dlg).getByTestId('upgrade-params-removed').textContent).toContain(
      'legacy_port = 1434',
    );
    fireEvent.change(inst, { target: { value: 'SQL01' } });
    fireEvent.click(within(dlg).getByTestId('upgrade-apply'));
    expect(await within(dlg).findByText('no such instance')).toBeTruthy();
    expect(
      calls.find((c) => c.method === 'POST' && c.url === '/api/bindings/31/upgrade')?.body,
    ).toEqual({
      to_version: 4,
      digest: 'abc',
      take_new_defaults: false,
      params: { instance: 'SQL01' },
    });
  });

  // stale-closure regression (see src/test/race.ts): Apply right after the preview arrives sends the
  // new parameters' defaults (they used to be filled in by an effect one render later)
  const upgradePreview = {
    binding_id: 31,
    from_version: 3,
    to_version: 4,
    digest: 'abc',
    only_adds: false,
    queries_changed: [],
    sensors_added: [],
    sensors_unfed: [],
    thresholds_changed: [],
    sets_added: [],
    sets_changed: [],
    views_changed: [],
    dashboards_changed: [],
    params_added: [
      {
        key: 'port',
        label: { en: 'Port', he: 'פורט' },
        help: null,
        type: 'integer',
        required: false,
        default: 1433,
        min: 1,
        max: 65535,
        unit: null,
        values: null,
        needs_value: false,
      },
    ],
    params_removed: [],
    params_changed: [],
  };
  it.each([
    [
      'upgrade-apply',
      '/api/bindings/31/upgrade',
      { to_version: 4, digest: 'abc', take_new_defaults: false, params: { port: 1433 } },
    ],
  ])(
    '%s right after the upgrade preview arrives sends that preview',
    async (button, path, body) => {
      const calls = mockFetch(
        routes(ON, device(), (m, url) => {
          if (m === 'GET' && url === '/api/bindings/31/upgrade')
            return { status: 200, body: upgradePreview };
          if (m === 'POST' && url === path)
            return { status: 200, body: binding({ upgrade_available: null }) };
          return undefined;
        }),
      );
      await wrap(<BindingsTab deviceId={7} />);
      const open = await screen.findByTestId('upgrade-open');
      const btn = () => screen.getByTestId(button) as HTMLButtonElement;
      const clicked = clickWhenReady(() => !!screen.queryByTestId(button) && !btn().disabled, btn);
      fireEvent.click(open);
      await clicked;
      await waitFor(() =>
        expect(calls.some((c) => c.method === 'POST' && c.url === path)).toBe(true),
      );
      expect(calls.find((c) => c.method === 'POST' && c.url === path)?.body).toEqual(body);
    },
  );

  it('upgrade: 404 means no newer version any more', async () => {
    mockFetch(
      routes(ON, device(), (m, url) =>
        m === 'GET' && url === '/api/bindings/31/upgrade'
          ? { status: 404, body: { error: { code: 'not_found', message: 'nf', details: null } } }
          : undefined,
      ),
    );
    await wrap(<BindingsTab deviceId={7} />);
    fireEvent.click(await screen.findByTestId('upgrade-open'));
    expect(
      await within(await screen.findByTestId('upgrade-dialog')).findByText(/no newer version/i),
    ).toBeTruthy();
  });

  it('a paused binding says what its sensors show; a query not collected yet reads so', async () => {
    mockFetch(
      routes(ON, device(), (m, url) =>
        m === 'GET' && url.startsWith('/api/devices/7/bindings')
          ? {
              status: 200,
              body: {
                items: [
                  binding({
                    state: 'paused',
                    queries: [
                      {
                        id: 'dbs',
                        kind: 'db_query',
                        variant: null,
                        supported: true,
                        verified: false,
                        last_status: null,
                        last_message: null,
                      },
                    ],
                  }),
                ],
              },
            }
          : undefined,
      ),
    );
    await wrap(<BindingsTab deviceId={7} />);
    expect((await screen.findByTestId('binding-paused-note')).textContent).toContain(
      'Template binding paused',
    );
    expect(screen.getByTestId('binding-query').textContent).toBe('dbs: Not collected yet');
  });

  it.each(['keep', 'pause', 'delete'] as const)('unbind with sensors=%s', async (choice) => {
    const calls = mockFetch(
      routes(ON, device(), (m, url) =>
        m === 'DELETE' && url.startsWith('/api/bindings/31') ? { status: 204 } : undefined,
      ),
    );
    await wrap(<BindingsTab deviceId={7} />);
    fireEvent.click(await screen.findByTestId('unbind-open'));
    const dlg = await screen.findByTestId('unbind-dialog');
    fireEvent.click(dlg.querySelector(`[data-choice="${choice}"]`) as HTMLElement);
    fireEvent.click(within(dlg).getByTestId('unbind-confirm'));
    await waitFor(() => expect(calls.some((c) => c.method === 'DELETE')).toBe(true));
    expect(calls.find((c) => c.method === 'DELETE')?.url).toBe(
      `/api/bindings/31?sensors=${choice}`,
    );
  });

  const withPref = (pref: string) => (_m: string, url: string) =>
    url.startsWith('/api/auth/me') && _m === 'GET'
      ? { status: 200, body: { user: { ...adminUser, preferences: { 'infra.server.tab': pref } } } }
      : undefined;

  it('[1.11 stage B] Templates tab: the service link with its 1.10 controls; linking goes through the Templates dialog to template-links', async () => {
    const calls = mockFetch(
      routes(ON, device(), (m, url) =>
        m === 'POST' && url === '/api/devices/7/template-links'
          ? { status: 200, body: { schema: 2, link_id: null, dry_run: true, result: preview() } }
          : undefined,
      ),
    );
    await wrap(<DevicePage />, '/devices/7?tab=bindings');
    const tab = await screen.findByTestId('templates-tab');
    // one tab bar: the 1.10 `bindings` id opens the Templates tab
    expect(
      within(screen.getByTestId('server-tabs')).getByRole('tab', { selected: true }).textContent,
    ).toBe('Templates');
    const card = await within(tab).findByTestId('template-link');
    expect(card.textContent).toContain('SQL Server');
    expect(card.textContent).toContain('Service template');
    expect(card.textContent).toContain('Version 4 available');
    // the binding's 1.10 controls inside the link card (version, health, update, parameters)
    const row = await within(card).findByTestId('binding-row');
    expect(within(row).getByTestId('upgrade-open')).toBeTruthy();
    expect(within(row).getByTestId('params-edit-open')).toBeTruthy();
    // the unlink is the card's own (with a preview), not the 1.10 unbind
    expect(within(row).queryByTestId('unbind-open')).toBeNull();
    expect(within(card).getByTestId('unlink-open')).toBeTruthy();
    // no second entry point
    expect(screen.queryByTestId('bind-open')).toBeNull();
    fireEvent.click(within(tab).getByTestId('tpl-link-open'));
    const sel = (await screen.findByTestId('tpl-choice')) as HTMLSelectElement;
    await waitFor(() => expect([...sel.options].map((o) => o.value)).toContain('mssql'));
    fireEvent.change(sel, { target: { value: 'mssql' } });
    expect((await screen.findByTestId('tpl-service')).textContent).toContain('next step');
    fireEvent.click(screen.getByTestId('tpl-continue'));
    const dlg = await screen.findByTestId('bind-dialog');
    await waitFor(() =>
      expect((within(dlg).getByTestId('bind-template') as HTMLSelectElement).value).toBe('mssql'),
    );
    await within(dlg).findByLabelText(/^Port/);
    await waitFor(() =>
      expect((within(dlg).getByTestId('bind-preview-run') as HTMLButtonElement).disabled).toBe(
        false,
      ),
    );
    fireEvent.click(within(dlg).getByTestId('bind-preview-run'));
    await within(dlg).findByTestId('bind-preview');
    const dry = calls.find((c) => c.method === 'POST' && c.url === '/api/devices/7/template-links');
    expect(dry?.body).toEqual({
      template_id: 'mssql',
      bind: { params: { port: 1433, ssl: false }, dry_run: true },
    });
    expect(calls.some((c) => c.method === 'POST' && c.url === '/api/devices/7/bindings')).toBe(
      false,
    );
  });

  it('[1.11 stage B] a parameter error at ["body","bind",…] shows on the field', async () => {
    mockFetch(
      routes(ON, device(), (m, url) =>
        m === 'POST' && url === '/api/devices/7/template-links'
          ? {
              status: 422,
              body: {
                error: {
                  code: 'validation_error',
                  message: 'bad',
                  details: [{ loc: ['body', 'bind', 'params', 'port'], msg: 'port out of range' }],
                },
              },
            }
          : undefined,
      ),
    );
    await wrap(<DevicePage />, '/devices/7?tab=templates');
    fireEvent.click(await screen.findByTestId('tpl-link-open'));
    const sel = (await screen.findByTestId('tpl-choice')) as HTMLSelectElement;
    await waitFor(() => expect([...sel.options].map((o) => o.value)).toContain('mssql'));
    fireEvent.change(sel, { target: { value: 'mssql' } });
    fireEvent.click(await screen.findByTestId('tpl-continue'));
    const dlg = await screen.findByTestId('bind-dialog');
    await within(dlg).findByLabelText(/^Port/);
    await waitFor(() =>
      expect((within(dlg).getByTestId('bind-preview-run') as HTMLButtonElement).disabled).toBe(
        false,
      ),
    );
    fireEvent.click(within(dlg).getByTestId('bind-preview-run'));
    expect(await within(dlg).findByText('port out of range')).toBeTruthy();
  });

  it('tab preference: the remembered tab opens without ?tab=', async () => {
    // [1.11 stage B] the remembered 1.10 Templates tab id (`bindings`) opens the Templates tab
    mockFetch(routes(ON, device(), withPref('bindings')));
    await wrap(<DevicePage />);
    await screen.findByTestId('templates-tab');
    expect(
      within(screen.getByTestId('server-tabs')).getByRole('tab', { selected: true }).textContent,
    ).toBe('Templates');
  });

  it('tab preference: ?tab= wins; choosing a tab writes the preference', async () => {
    const calls = mockFetch(
      routes(ON, device(), (m, url, body) =>
        m === 'PATCH' && url.startsWith('/api/auth/me')
          ? {
              status: 200,
              body: {
                user: { ...adminUser, preferences: (body as { preferences: object }).preferences },
              },
            }
          : withPref('bindings')(m, url),
      ),
    );
    await wrap(<DevicePage />, '/devices/7?tab=views');
    await screen.findByTestId('views-tab');
    fireEvent.click(
      within(screen.getByTestId('server-tabs')).getByRole('tab', { name: 'Sensors' }),
    );
    await waitFor(() =>
      expect(calls.some((c) => c.method === 'PATCH' && c.url.startsWith('/api/auth/me'))).toBe(
        true,
      ),
    );
    expect(calls.find((c) => c.method === 'PATCH')?.body).toEqual({
      preferences: { 'infra.server.tab': 'sensors' },
    });
  });

  it('tab preference: an unknown remembered id opens the first tab', async () => {
    mockFetch(routes(ON, device(), withPref('nope')));
    await wrap(<DevicePage />);
    await screen.findByTestId('server-tabs');
    await waitFor(() =>
      expect(
        within(screen.getByTestId('server-tabs')).getByRole('tab', { selected: true }).textContent,
      ).toBe('Sensors'),
    );
  });

  it('Hebrew: tab labels translated', async () => {
    await i18n.changeLanguage('he');
    mockFetch(
      routes(ON, device(), (_m, url) =>
        url.startsWith('/api/auth/me')
          ? { status: 200, body: { user: { ...adminUser, language: 'he' } } }
          : undefined,
      ),
    );
    await wrap(<DevicePage />);
    await screen.findByTestId('server-tabs');
    const tabs = within(screen.getByTestId('server-tabs'))
      .getAllByRole('tab')
      .map((x) => x.textContent);
    expect(tabs.slice(1)).toEqual(['תצוגות', 'תבניות']);
  });
});

describe('[infra-F0] device form infra_kind', () => {
  const dev = device({ infra_kind: null }) as unknown as Device;
  it('OFF: no field, body unchanged', async () => {
    const calls = mockFetch(
      routes({}, dev as never, (m) => (m === 'PATCH' ? { status: 200, body: dev } : undefined)),
    );
    await wrap(<DeviceFormModal open onClose={() => undefined} device={dev} />);
    const dlg = await screen.findByRole('dialog');
    await new Promise((r) => setTimeout(r, 20));
    expect(screen.queryByTestId('device-infra-kind')).toBeNull();
    fireEvent.submit(dlg.querySelector('form') as HTMLFormElement);
    await waitFor(() => expect(calls.some((c) => c.method === 'PATCH')).toBe(true));
    expect(calls.find((c) => c.method === 'PATCH')?.body).not.toHaveProperty('infra_kind');
  });
  it('ON: the kind is sent when changed', async () => {
    const calls = mockFetch(
      routes(ON, dev as never, (m) => (m === 'PATCH' ? { status: 200, body: dev } : undefined)),
    );
    await wrap(<DeviceFormModal open onClose={() => undefined} device={dev} />);
    const sel = await screen.findByTestId('device-infra-kind');
    fireEvent.change(sel, { target: { value: 'server' } });
    fireEvent.submit(sel.closest('form') as HTMLFormElement);
    await waitFor(() => expect(calls.some((c) => c.method === 'PATCH')).toBe(true));
    expect(
      (calls.find((c) => c.method === 'PATCH')?.body as { infra_kind: string }).infra_kind,
    ).toBe('server');
  });
});
