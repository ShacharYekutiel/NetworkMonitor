// [1.11 stage B] "Sensor per service, one binding" against the mocked contract (api.md § [1.11 stage B]):
// the device kind (shown, automatic / manual, changed by an admin, back to automatic), the one
// Templates dialog by kind (recommended first with the why, "Show all" = ?all=true), the device's
// Templates tab (links, sensors, "from template" badge, viewer read-only), Unlink with a preview and
// its token (409 preview_changed re-reads the preview and says so), and "Add sensor" by kind (fitting
// types first, an existing event sensor not offered again, instance candidates monitored through the
// instance endpoint). In English and Hebrew; the tab at 390 px.
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { configure, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { MemoryRouter, Route, Routes } from 'react-router';
import i18n from '../../i18n';
import { AuthProvider } from '../../hooks/auth';
import { ToastProvider } from '../toast';
import { DevicePage } from '../../pages/DevicePage';
import { AddSensorModal } from '../SensorForms';
import { ApplyTemplateModal } from '../Templates';
import { adminUser, mkSensor, mockFetch, type Call } from '../../test/v13';
import { stubViewport } from '../../test/dash';
import { AuthResolved, waitForAuth } from '../infra/testAuth';
import type { Device } from '../../api/types';
import type { TemplateLinks, UnlinkPreview } from '../../api/links';
import { mkOp, opsRoutes } from '../../test/opsFixtures';

configure({ asyncUtilTimeout: 5000 });

const zero = { up: 0, warning: 0, down: 0, paused: 0, unknown: 0, unreachable: 0, total: 0 };
const device = (extra: Record<string, unknown> = {}) => ({
  id: 7,
  group_id: 1,
  name: 'core-sw',
  host: '10.0.0.7',
  description: '',
  enabled: true,
  snmp_credentials: null,
  effective_snmp_source: 'device',
  effective_snmp_group_id: null,
  sort_order: 0,
  status: 'up',
  status_counts: { ...zero, up: 2, total: 2 },
  dependency: { mode: 'inherit', device_id: null },
  effective_dependency: null,
  in_maintenance: false,
  maintenance: null,
  identity: null,
  port_inventory: 'auto',
  arp_collect: 'auto',
  ports_effective: false,
  arp_effective: false,
  effective_class: 'switch',
  created_at: '2026-11-01T00:00:00Z',
  updated_at: '2026-11-01T00:00:00Z',
  ...extra,
});

const kind = (extra: Record<string, unknown> = {}) => ({
  device_id: 7,
  kind: 'switch',
  source: 'discovery',
  detected: 'switch',
  infra_kind: null,
  device_class: 'switch',
  kinds: [
    'router',
    'switch',
    'access_point',
    'firewall',
    'printer',
    'nas',
    'server',
    'workstation',
    'hypervisor',
    'vm',
    'storage',
    'bmc',
    'service',
    'unknown',
  ],
  ...extra,
});

const links = (extra: Partial<TemplateLinks> = {}): TemplateLinks => ({
  device_id: 7,
  items: [
    {
      link_id: 41,
      schema: 1,
      template_id: 'cisco_ios',
      template_name: { en: 'Cisco IOS switch', he: 'מתג Cisco IOS' },
      template_available: true,
      template_version: 2,
      latest_version: 2,
      instance_key: null,
      state: 'active',
      feature: null,
      parent_link_id: null,
      sensors: [
        {
          id: 1,
          name: 'CPU',
          type: 'snmp_cpu',
          enabled: true,
          status: 'up',
          item_key: 'snmp_cpu',
          from_template: 'linked',
          overridden: [],
          thresholds_overridden: [],
        },
        {
          id: 2,
          name: 'Memory (core)',
          type: 'snmp_memory',
          enabled: true,
          status: 'warning',
          item_key: 'snmp_memory',
          from_template: 'overridden',
          overridden: ['name', 'interval_s'],
          thresholds_overridden: ['used_pct'],
        },
      ],
      counts: { sensors: 2, linked: 1, overridden: 1, not_linked: 0 },
    },
  ],
  standalone_sensors: 3,
  hidden_links: 0,
  ...extra,
});

const unlinkPreview = (choice: string, token = 'a'.repeat(64)): UnlinkPreview => ({
  link_id: 41,
  schema: 1,
  template_id: 'cisco_ios',
  template_name: { en: 'Cisco IOS switch', he: 'מתג Cisco IOS' },
  device_id: 7,
  device_name: 'core-sw',
  choice: choice as UnlinkPreview['choice'],
  sensors: [
    {
      id: 1,
      name: 'CPU',
      type: 'snmp_cpu',
      enabled: true,
      action:
        choice === 'remove' ? 'delete' : choice === 'pause' ? 'standalone_paused' : 'standalone',
    },
    {
      id: 2,
      name: 'Memory (core)',
      type: 'snmp_memory',
      enabled: true,
      action:
        choice === 'remove' ? 'delete' : choice === 'pause' ? 'standalone_paused' : 'standalone',
    },
  ],
  status_sensors: [],
  counts: {
    standalone: choice === 'keep' ? 2 : 0,
    standalone_paused: choice === 'pause' ? 2 : 0,
    delete: choice === 'remove' ? 2 : 0,
  },
  history: choice === 'remove' ? 'kept_until_retention' : 'kept',
  keep_in_sync_turned_off: choice !== 'keep',
  devices_kept: false,
  token,
});

const tplItems = (all: boolean) => [
  {
    id: 'cisco_ios',
    schema: 1,
    name: { en: 'Cisco IOS switch', he: 'מתג Cisco IOS' },
    fits: true,
    recommended: true,
    why: ['best_match', 'vendor'],
    links: [{ link_id: 41, instance_key: null, state: 'active' }],
    link: 'apply',
  },
  {
    id: 'generic_switch',
    schema: 1,
    name: { en: 'Generic switch', he: 'מתג כללי' },
    fits: true,
    recommended: false,
    why: ['kind'],
    links: [],
    link: 'apply',
  },
  ...(all
    ? [
        {
          id: 'hp_printer',
          schema: 1,
          name: { en: 'HP printer', he: 'מדפסת HP' },
          fits: false,
          recommended: false,
          why: [],
          links: [],
          link: 'apply',
        },
      ]
    : []),
];

const schema1 = (id: string, en: string) => ({
  id,
  name: { en, he: en },
  description: { en: `${en} template`, he: en },
  requires_snmp: true,
  priority: 1,
  match: [],
  entries: [],
});

type Over = (
  m: string,
  url: string,
  body: unknown,
) => { status: number; body?: unknown } | undefined;

function routes(lang: 'en' | 'he', opts: { role?: string; over?: Over; dev?: object } = {}) {
  return (m: string, url: string, body: unknown) => {
    const o = opts.over?.(m, url, body);
    if (o) return o;
    if (url.startsWith('/api/setup/status'))
      return { status: 200, body: { setup_required: false } };
    if (url.startsWith('/api/auth/me'))
      return {
        status: 200,
        body: { user: { ...adminUser, role: opts.role ?? 'admin', language: lang } },
      };
    if (url.startsWith('/api/settings/public'))
      return { status: 200, body: { default_language: lang, features: {} } };
    if (url === '/api/devices/7') return { status: 200, body: opts.dev ?? device() };
    if (url === '/api/devices/7/kind' && m === 'GET') return { status: 200, body: kind() };
    if (url === '/api/devices/7/template-links' && m === 'GET')
      return { status: 200, body: links() };
    if (url.startsWith('/api/devices/7/templates'))
      return {
        status: 200,
        body: {
          device_id: 7,
          kind: 'switch',
          kind_source: 'discovery',
          items: tplItems(url.includes('all=true')),
        },
      };
    if (url.startsWith('/api/template-links/41/unlink?'))
      return {
        status: 200,
        body: unlinkPreview(new URL(url, 'http://x').searchParams.get('choice') ?? 'keep'),
      };
    if (url.startsWith('/api/device-templates'))
      return {
        status: 200,
        body: {
          items: [
            schema1('cisco_ios', 'Cisco IOS switch'),
            schema1('generic_switch', 'Generic switch'),
            schema1('hp_printer', 'HP printer'),
          ],
        },
      };
    if (url.startsWith('/api/sensors?'))
      return {
        status: 200,
        body: {
          items: [mkSensor(1, 'CPU', { device_id: 7, type: 'snmp_cpu' })],
          total: 1,
          page: 1,
          page_size: 1000,
        },
      };
    if (url.startsWith('/api/events?'))
      return { status: 200, body: { items: [], total: 0, page: 1, page_size: 20 } };
    if (url.startsWith('/api/sensor-types')) return { status: 200, body: { items: [] } };
    if (url.startsWith('/api/tree')) return { status: 200, body: { groups: [] } };
    return undefined;
  };
}

async function renderPage(path: string) {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(
    <QueryClientProvider client={qc}>
      <ToastProvider>
        <MemoryRouter initialEntries={[path]}>
          <AuthProvider>
            <Routes>
              <Route path="/devices/:id" element={<DevicePage />} />
            </Routes>
            <AuthResolved />
          </AuthProvider>
        </MemoryRouter>
      </ToastProvider>
    </QueryClientProvider>,
  );
  await waitForAuth();
}

function renderNode(node: React.ReactNode) {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(
    <QueryClientProvider client={qc}>
      <ToastProvider>
        <MemoryRouter>
          <AuthProvider>
            {node}
            <AuthResolved />
          </AuthProvider>
        </MemoryRouter>
      </ToastProvider>
    </QueryClientProvider>,
  );
}

const T = {
  en: {
    tab: 'Templates',
    kind: 'Switch',
    auto: 'automatic',
    manual: 'chosen manually',
    from: 'From template',
    changed: 'Changed',
    fields: 'Changed here: name, interval',
    thr: 'Own thresholds: used_pct',
    standalone: '3 sensors on this device are not from a template.',
    unlink: 'Unlink',
    changedNote: 'changed since the preview',
    why: 'Why: best match for this device, same vendor',
    groupRec: 'Recommended for this device',
  },
  he: {
    tab: 'תבניות',
    kind: 'מתג',
    auto: 'אוטומטי',
    manual: 'נבחר ידנית',
    from: 'מהתבנית',
    changed: 'שונה',
    fields: 'שונה כאן: שם, מרווח',
    thr: 'ספים משלו: used_pct',
    standalone: '3 חיישנים בהתקן לא מגיעים מתבנית.',
    unlink: 'ניתוק',
    changedNote: 'השתנו מאז התצוגה המקדימה',
    why: 'למה: ההתאמה הטובה ביותר להתקן, אותו יצרן',
    groupRec: 'מומלצות להתקן הזה',
  },
} as const;

beforeEach(async () => {
  stubViewport(1280);
  await i18n.changeLanguage('en');
});
afterEach(async () => {
  vi.unstubAllGlobals();
  await i18n.changeLanguage('en');
});

describe.each(['en', 'he'] as const)('[1.11 stage B] %s', (lang) => {
  const tr = T[lang];

  it('a device with template links shows the Templates tab: kind, links, sensors, from-template badges', async () => {
    await i18n.changeLanguage(lang);
    mockFetch(routes(lang));
    await renderPage('/devices/7?tab=templates');
    const tab = await screen.findByTestId('templates-tab');
    const bar = screen.getByRole('tablist');
    expect(within(bar).getByRole('tab', { name: tr.tab, selected: true })).toBeTruthy();
    // one tab id each (no duplicate)
    const names = within(bar)
      .getAllByRole('tab')
      .map((x) => x.textContent);
    expect(new Set(names).size).toBe(names.length);
    // the kind, and that it is automatic
    expect((await within(tab).findByTestId('device-kind-name')).textContent).toBe(tr.kind);
    expect(within(tab).getByTestId('device-kind-source').textContent).toContain(tr.auto);
    const card = await within(tab).findByTestId('template-link');
    const rows = within(card).getAllByTestId('template-link-sensor');
    expect(rows).toHaveLength(2);
    const badges = within(card).getAllByTestId('from-template');
    expect(badges.map((b) => b.getAttribute('data-state'))).toEqual(['linked', 'overridden']);
    expect(badges[0].textContent).toBe(tr.from);
    expect(badges[1].textContent).toBe(tr.changed);
    expect(within(rows[1]).getByTestId('from-template-fields').textContent).toBe(tr.fields);
    expect(within(rows[1]).getByTestId('from-template-thresholds').textContent).toBe(tr.thr);
    expect(within(tab).getByTestId('templates-standalone').textContent).toBe(tr.standalone);
    // no internal ids on screen (link id, template id, item keys)
    expect(tab.textContent).not.toContain('cisco_ios');
    expect(tab.textContent).not.toContain('41');
    expect(within(card).getByTestId('unlink-open').textContent).toBe(tr.unlink);
  });

  it('unlink: preview per choice, apply with the token; 409 preview_changed reloads the preview and says so', async () => {
    await i18n.changeLanguage(lang);
    let attempt = 0;
    let previews = 0;
    const calls: Call[] = mockFetch(
      routes(lang, {
        over: (m, url, body) => {
          if (m === 'GET' && url.startsWith('/api/template-links/41/unlink?')) {
            previews++;
            const choice = new URL(url, 'http://x').searchParams.get('choice') ?? 'keep';
            return { status: 200, body: unlinkPreview(choice, String(previews).repeat(64)) };
          }
          if (m === 'POST' && url === '/api/template-links/41/unlink') {
            attempt++;
            if (attempt === 1)
              return {
                status: 409,
                body: { error: { code: 'preview_changed', message: 'x', details: null } },
              };
            const b = body as { choice: string };
            return {
              status: 200,
              body: { link_id: 41, choice: b.choice, counts: unlinkPreview(b.choice).counts },
            };
          }
          return undefined;
        },
      }),
    );
    await renderPage('/devices/7?tab=templates');
    fireEvent.click(await screen.findByTestId('unlink-open'));
    const dlg = await screen.findByTestId('unlink-dialog');
    // keep: every sensor kept, standalone
    await waitFor(() =>
      expect(within(dlg).getByTestId('unlink-preview').getAttribute('data-choice')).toBe('keep'),
    );
    expect(
      within(dlg)
        .getAllByTestId('unlink-sensor')
        .map((x) => x.getAttribute('data-action')),
    ).toEqual(['standalone', 'standalone']);
    // remove: every sensor deleted, the history until the retention
    fireEvent.click(within(dlg).getByRole('radio', { name: /Delete|למחוק/ }));
    await waitFor(() =>
      expect(within(dlg).getByTestId('unlink-preview').getAttribute('data-choice')).toBe('remove'),
    );
    expect(
      within(dlg)
        .getAllByTestId('unlink-sensor')
        .map((x) => x.getAttribute('data-action')),
    ).toEqual(['delete', 'delete']);
    expect(within(dlg).getByTestId('unlink-sync-off')).toBeTruthy();
    const confirm = within(dlg).getByTestId('unlink-confirm') as HTMLButtonElement;
    await waitFor(() => expect(confirm.disabled).toBe(false));
    const tokenSent = (n: number) =>
      calls.filter((c) => c.method === 'POST' && c.url === '/api/template-links/41/unlink')[n]
        ?.body as { choice: string; token: string } | undefined;
    const before = previews;
    fireEvent.click(confirm);
    // 409: said, the preview read again, nothing applied
    expect((await within(dlg).findByTestId('unlink-changed')).textContent).toContain(
      tr.changedNote,
    );
    expect(tokenSent(0)).toEqual({ choice: 'remove', token: String(before).repeat(64) });
    await waitFor(() => expect(previews).toBe(before + 1));
    await waitFor(() => expect(confirm.disabled).toBe(false));
    fireEvent.click(confirm);
    await waitFor(() => expect(screen.queryByTestId('unlink-dialog')).toBeNull());
    // the second apply carries the new preview's token
    expect(tokenSent(1)).toEqual({ choice: 'remove', token: String(before + 1).repeat(64) });
  });

  it('device kind: an admin changes it (manual, what identification found) and hands it back to automatic', async () => {
    await i18n.changeLanguage(lang);
    let current = kind();
    const calls = mockFetch(
      routes(lang, {
        over: (m, url, body) => {
          if (url !== '/api/devices/7/kind') return undefined;
          if (m === 'GET') return { status: 200, body: current };
          const k = (body as { kind: string | null }).kind;
          current = k
            ? kind({ kind: k, source: 'manual' })
            : kind({ kind: 'switch', source: 'discovery' });
          return { status: 200, body: current };
        },
      }),
    );
    await renderPage('/devices/7?tab=templates');
    const tab = await screen.findByTestId('templates-tab');
    fireEvent.click(await within(tab).findByTestId('device-kind-change'));
    const sel = within(tab).getByTestId('device-kind-select') as HTMLSelectElement;
    // the 14 kinds, translated
    expect(sel.options).toHaveLength(14);
    expect([...sel.options].map((o) => o.textContent)).not.toContain('access_point');
    fireEvent.change(sel, { target: { value: 'firewall' } });
    fireEvent.click(within(tab).getByTestId('device-kind-save'));
    await waitFor(() =>
      expect(within(tab).getByTestId('device-kind-source').textContent).toContain(tr.manual),
    );
    expect(within(tab).getByTestId('device-kind-detected').textContent).toContain(tr.kind);
    expect(calls.find((c) => c.method === 'PUT')?.body).toEqual({ kind: 'firewall' });
    // back to automatic = PUT null
    fireEvent.click(within(tab).getByTestId('device-kind-change'));
    fireEvent.click(within(tab).getByTestId('device-kind-auto'));
    await waitFor(() =>
      expect(within(tab).getByTestId('device-kind-source').textContent).toContain(tr.auto),
    );
    expect(calls.filter((c) => c.method === 'PUT').map((c) => c.body)).toEqual([
      { kind: 'firewall' },
      { kind: null },
    ]);
  });

  it('Templates dialog: by kind, recommended first with the why; "Show all" asks ?all=true', async () => {
    await i18n.changeLanguage(lang);
    const calls = mockFetch(routes(lang));
    renderNode(
      <ApplyTemplateModal open onClose={() => undefined} device={device() as unknown as Device} />,
    );
    const sel = (await screen.findByTestId('tpl-choice')) as HTMLSelectElement;
    // the template select is the dialog's first combobox (the kind is text until changed)
    expect(screen.getAllByRole('combobox')[0]).toBe(sel);
    await waitFor(() =>
      expect([...sel.options].map((o) => o.value)).toEqual(['', 'cisco_ios', 'generic_switch']),
    );
    expect(sel.querySelectorAll('optgroup')[0].getAttribute('label')).toBe(tr.groupRec);
    expect(screen.getByTestId('device-kind-name').textContent).toBe(tr.kind);
    fireEvent.change(sel, { target: { value: 'cisco_ios' } });
    expect((await screen.findByTestId('tpl-why')).textContent).toBe(tr.why);
    expect(screen.getByTestId('tpl-already-linked')).toBeTruthy();
    fireEvent.click(screen.getByTestId('tpl-show-all'));
    await waitFor(() => expect([...sel.options].map((o) => o.value)).toContain('hp_printer'));
    expect(calls.some((c) => c.url === '/api/devices/7/templates?all=true')).toBe(true);
  });
});

describe('[1.11 stage B] Templates dialog, device template', () => {
  it('a device template from the list by kind is applied as in 1.10 (one template.apply operation)', async () => {
    const op = mkOp(5, 'template.apply', { counters: { created: 2 } });
    const ops = opsRoutes(op);
    const calls = mockFetch(
      routes('en', {
        over: (m, url) =>
          url.startsWith('/api/devices/7/apply-template/')
            ? { status: 200, body: { items: [], inventory: 'ok' } }
            : ops(m, url),
      }),
    );
    renderNode(
      <ApplyTemplateModal open onClose={() => undefined} device={device() as unknown as Device} />,
    );
    const sel = (await screen.findByTestId('tpl-choice')) as HTMLSelectElement;
    await waitFor(() => expect([...sel.options].map((o) => o.value)).toContain('generic_switch'));
    fireEvent.change(sel, { target: { value: 'generic_switch' } });
    expect(await screen.findByText('Generic switch template')).toBeTruthy();
    fireEvent.click(screen.getByRole('button', { name: 'Apply' }));
    await waitFor(() =>
      expect(
        calls.find((c) => c.method === 'POST' && c.url === '/api/operations')?.body,
      ).toMatchObject({
        kind: 'template.apply',
        params: { device_id: 7, template_id: 'generic_switch' },
      }),
    );
    expect(calls.some((c) => c.url.includes('/template-links'))).toBe(false);
  });
});

describe('[1.11 stage B] Templates tab, more', () => {
  it('a viewer sees the links but no Link / Unlink / kind change', async () => {
    mockFetch(routes('en', { role: 'viewer' }));
    await renderPage('/devices/7?tab=templates');
    const tab = await screen.findByTestId('templates-tab');
    await within(tab).findByTestId('template-link');
    await within(tab).findByTestId('device-kind-name');
    expect(within(tab).queryByTestId('tpl-link-open')).toBeNull();
    expect(within(tab).queryByTestId('unlink-open')).toBeNull();
    expect(within(tab).queryByTestId('device-kind-change')).toBeNull();
    // and no "Add sensor" / "Apply template" in the header
    expect(screen.queryByRole('button', { name: 'Add sensor' })).toBeNull();
  });

  it('a device without links has no Templates tab', async () => {
    mockFetch(
      routes('en', {
        over: (m, url) =>
          m === 'GET' && url === '/api/devices/7/template-links'
            ? { status: 200, body: links({ items: [] }) }
            : undefined,
      }),
    );
    await renderPage('/devices/7?tab=templates');
    await screen.findByTestId('device-title');
    await new Promise((r) => setTimeout(r, 30));
    expect(screen.queryByTestId('templates-tab')).toBeNull();
    expect(screen.queryByRole('tab', { name: 'Templates' })).toBeNull();
  });

  it('Hebrew at 390 px: the tab bar, the link card and the unlink dialog render in Hebrew (RTL)', async () => {
    stubViewport(390);
    await i18n.changeLanguage('he');
    mockFetch(routes('he'));
    await renderPage('/devices/7?tab=templates');
    const tab = await screen.findByTestId('templates-tab');
    expect(document.documentElement.getAttribute('dir')).toBe('rtl');
    // the one tab bar (no separate select on a phone)
    expect(within(screen.getByRole('tablist')).getByRole('tab', { name: 'תבניות' })).toBeTruthy();
    expect(screen.queryByTestId('server-tab-select')).toBeNull();
    const card = await within(tab).findByTestId('template-link');
    expect(card.textContent).toContain('מתג Cisco IOS');
    fireEvent.click(within(card).getByTestId('unlink-open'));
    const dlg = await screen.findByTestId('unlink-dialog');
    expect(within(dlg).getByRole('heading', { name: 'ניתוק מתג Cisco IOS' })).toBeTruthy();
    await within(dlg).findByTestId('unlink-preview');
    expect(within(dlg).getByTestId('unlink-history').textContent).toBe('היסטוריית המדידות נשמרת.');
  });
});

describe('[1.11 stage B] Add sensor by kind', () => {
  const catalog = {
    device_id: 7,
    kind: 'printer',
    types: [
      {
        type: 'ping',
        requires_snmp: false,
        passive: false,
        fits: true,
        discovery: null,
        exists: false,
      },
      {
        type: 'trap',
        requires_snmp: false,
        passive: true,
        fits: true,
        discovery: null,
        exists: true,
      },
      {
        type: 'http',
        requires_snmp: false,
        passive: false,
        fits: true,
        discovery: null,
        exists: false,
      },
      {
        type: 'snmp_interface',
        requires_snmp: true,
        passive: false,
        fits: false,
        discovery: 'snmp_interfaces',
        exists: false,
      },
    ],
    instance_sets: [] as unknown[],
  };
  const sensorTypes = {
    items: ['ping', 'http', 'snmp_interface', 'trap'].map((type) => ({
      type,
      requires_snmp: type.startsWith('snmp'),
      passive: type === 'trap',
      config_fields:
        type === 'http' ? [{ name: 'url', type: 'string', required: true, default: null }] : [],
    })),
  };
  function addRoutes(lang: 'en' | 'he', cat: object, over?: Over) {
    return routes(lang, {
      over: (m, url, body) => {
        const o = over?.(m, url, body);
        if (o) return o;
        if (url.startsWith('/api/devices/7/sensor-catalog?')) return { status: 200, body: cat };
        if (url.startsWith('/api/sensor-types')) return { status: 200, body: sensorTypes };
        if (url.startsWith('/api/settings/public'))
          return {
            status: 200,
            body: { default_language: lang, features: { event_alerts: true } },
          };
        return undefined;
      },
    });
  }

  it.each(['en', 'he'] as const)(
    '%s: the types that fit the kind first; an existing event sensor is not offered again',
    async (lang) => {
      await i18n.changeLanguage(lang);
      const calls = mockFetch(addRoutes(lang, catalog));
      renderNode(
        <AddSensorModal open onClose={() => undefined} device={device() as unknown as Device} />,
      );
      const sel = (await screen.findByTestId('add-sensor-type')) as HTMLSelectElement;
      await waitFor(() => expect(sel.querySelectorAll('optgroup')).toHaveLength(2));
      const [fits, other] = [...sel.querySelectorAll('optgroup')];
      expect(fits.getAttribute('label')).toBe(
        lang === 'he' ? 'מתאימים להתקן הזה (מדפסת)' : 'Fits this device (Printer)',
      );
      expect([...fits.querySelectorAll('option')].map((o) => o.value)).toEqual([
        'ping',
        'http',
        'trap',
      ]);
      expect([...other.querySelectorAll('option')].map((o) => o.value)).toEqual(['snmp_interface']);
      const trap = sel.querySelector('option[value="trap"]') as HTMLOptionElement;
      expect(trap.disabled).toBe(true);
      expect(trap.textContent).toContain(
        lang === 'he' ? 'כבר קיים בהתקן' : 'already on this device',
      );
      expect(sel.value).toBe('ping');
      expect(calls.some((c) => c.url === '/api/devices/7/sensor-catalog?all=true')).toBe(true);
    },
  );

  it("kind unknown (every type fits): the list is today's flat list", async () => {
    mockFetch(
      addRoutes('en', {
        ...catalog,
        kind: 'unknown',
        types: catalog.types.map((x) => ({ ...x, fits: true, exists: false })),
      }),
    );
    renderNode(
      <AddSensorModal open onClose={() => undefined} device={device() as unknown as Device} />,
    );
    const sel = (await screen.findByTestId('add-sensor-type')) as HTMLSelectElement;
    await waitFor(() => expect(sel.options.length).toBe(4));
    expect(sel.querySelectorAll('optgroup')).toHaveLength(0);
  });

  it('instance candidates of a service link: listed, monitored through the instance endpoint', async () => {
    const calls = mockFetch(
      addRoutes(
        'en',
        {
          ...catalog,
          instance_sets: [
            {
              set_id: 5,
              link_id: 31,
              template_id: 'mssql',
              set_key: 'databases',
              name: { en: 'Databases', he: 'מסדי נתונים' },
              auto_add: 'off',
              last_sync_at: null,
            },
          ],
        },
        (m, url) => {
          if (url.startsWith('/api/devices/7/sensor-catalog/candidates?'))
            return {
              status: 200,
              body: {
                device_id: 7,
                source: 'instance_set',
                type: null,
                set_id: 5,
                link_id: 31,
                items: [
                  {
                    key: 'master',
                    label: 'master',
                    details: { present: true, monitor: 'auto', missing_since: null },
                    existing_sensor_id: 90,
                    create: { via: 'instance', set_id: 5, instance_id: 1 },
                  },
                  {
                    key: 'sales',
                    label: 'sales',
                    details: { present: false, monitor: 'auto', missing_since: null },
                    existing_sensor_id: null,
                    create: { via: 'instance', set_id: 5, instance_id: 2 },
                  },
                ],
              },
            };
          if (m === 'POST' && url === '/api/infra/sets/5/instances/2/monitor')
            return { status: 200, body: {} };
          return undefined;
        },
      ),
    );
    renderNode(
      <AddSensorModal open onClose={() => undefined} device={device() as unknown as Device} />,
    );
    const sec = await screen.findByTestId('add-instances');
    expect(sec.textContent).toContain('Databases');
    const rows = await within(sec).findAllByTestId('add-instance');
    expect(rows).toHaveLength(2);
    expect(within(rows[0]).getByRole('link', { name: 'Monitored' }).getAttribute('href')).toBe(
      '/sensors/90',
    );
    expect(rows[1].textContent).toContain('not found at the last check');
    fireEvent.click(within(rows[1]).getByTestId('add-instance-monitor'));
    await waitFor(() =>
      expect(
        calls.find((c) => c.method === 'POST' && c.url === '/api/infra/sets/5/instances/2/monitor')
          ?.body,
      ).toEqual({ monitor: 'on' }),
    );
    expect(
      calls.some(
        (c) => c.url === '/api/devices/7/sensor-catalog/candidates?source=instance_set&set_id=5',
      ),
    ).toBe(true);
  });

  it("without the catalog (older server): today's list, no instance section", async () => {
    mockFetch(
      addRoutes('en', catalog, (_m, url) =>
        url.startsWith('/api/devices/7/sensor-catalog?')
          ? { status: 404, body: { error: { code: 'not_found', message: 'nf', details: null } } }
          : undefined,
      ),
    );
    renderNode(
      <AddSensorModal open onClose={() => undefined} device={device() as unknown as Device} />,
    );
    const sel = (await screen.findByTestId('add-sensor-type')) as HTMLSelectElement;
    await waitFor(() => expect(sel.options.length).toBeGreaterThan(0));
    expect(sel.querySelectorAll('optgroup')).toHaveLength(0);
    expect(screen.queryByTestId('add-instances')).toBeNull();
  });
});
