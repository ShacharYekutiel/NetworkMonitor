// [infra-S3] S3-F3: a Windows server's device page, contract-mocked (architecture § IT.8.9, api.md
// § [infra-S3] `WinrmHost`, 97ec680): the card's header (OS, version, product type, support, last
// boot / uptime, pending reboot), the blocked strip, the privilege card (check / accept with the
// explicit step / withdraw; viewers no actions), the Logs tab whose filters build the events query
// (24 h default, level → status) and filter the rows (log, source); OFF / no winrm binding → no card,
// no tab, no request; he / en, phone.
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { MemoryRouter, Route, Routes } from 'react-router';
import i18n from '../../../i18n';
import { AuthProvider } from '../../../hooks/auth';
import { ToastProvider } from '../../toast';
import { DevicePage } from '../../../pages/DevicePage';
import { adminUser, mockFetch, type Call } from '../../../test/v13';
import { stubViewport, viewerUser } from '../../../test/dash';
import type { WinrmHost } from '../../../api/infraServers';
import type { NmEvent } from '../../../api/types';
import { logsQuery } from './LogsTab';
import { uptimeText } from './WindowsCard';
import { AuthResolved, waitForAuth } from '../testAuth';

const DIGEST = 'd'.repeat(64);
const zero = { up: 0, warning: 0, down: 0, paused: 0, unknown: 0, unreachable: 0, total: 0 };
const device = {
  id: 7,
  group_id: 1,
  name: 'srv-win1',
  host: 'srv-win1.example.test',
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
};
const host = (extra: Partial<WinrmHost> = {}): WinrmHost => ({
  device_id: 7,
  device_name: 'srv-win1',
  os: { caption: 'Microsoft Windows Server 2022 Standard', version: '10.0.20348', product_type: 3 },
  version_status: 'supported',
  support: null,
  account_kind: 'domain',
  privileges: {
    state: 'read_only',
    method: 'check_access',
    excess: [],
    digest: null,
    checked_at: '2026-12-04T09:00:00Z',
    blocking: false,
    message_l10n: { en: 'Read rights only.', he: 'הרשאות קריאה בלבד.' },
    notes: [],
  },
  risk: { accepted: false, accepted_at: null, accepted_by: null, digest: null, current: false },
  last_boot: '2026-11-20T06:00:00Z',
  uptime_s: 14 * 86_400 + 3 * 3600 + 120,
  pending_reboot: {
    pending: true,
    reasons: ['windows_update'],
    checked_at: '2026-12-04T09:00:00Z',
  },
  stale: false,
  collection: {
    device_id: 7,
    source: 'winrm',
    state: 'ok',
    last_success_at: '2026-12-04T09:05:00Z',
    last_attempt_at: '2026-12-04T09:05:00Z',
    error_step: null,
    error_class: null,
    error: null,
    backoff_until: null,
    credential: null,
  },
  ...extra,
});
const excessHost = () =>
  host({
    privileges: {
      state: 'excess',
      method: 'check_access',
      excess: [{ privilege: 'member of Administrators', entities: [], more: 0 }],
      digest: DIGEST,
      checked_at: '2026-12-04T09:00:00Z',
      blocking: true,
      message_l10n: { en: 'The account can change this server.', he: 'החשבון יכול לשנות את השרת.' },
      notes: ['uac_filtered'],
    },
    collection: {
      ...host().collection!,
      state: 'blocked',
      error_step: 'privileges',
      error_class: 'excess_privileges',
    },
  });
const ev = (
  id: number,
  message: string,
  new_status: NmEvent['new_status'],
  vendor: { channel: string; source: string } | null = null,
): NmEvent =>
  ({
    vendor: vendor && { ...vendor, name: null, subject: 'srv-win1', level: null },
    id,
    time: '2026-12-04T08:00:00Z',
    kind: 'infra_vendor_event',
    sensor_id: 70,
    device_id: 7,
    group_id: 1,
    sensor_name: 'Event log',
    device_name: 'srv-win1',
    old_status: null,
    new_status,
    message,
    in_maintenance: false,
  }) as NmEvent;
const EVENTS = [
  ev(
    1,
    'System error Service Control Manager on srv-win1: The Spooler service terminated.',
    'down',
    { channel: 'System', source: 'Service Control Manager' },
  ),
  ev(2, 'Application warning MSSQLSERVER on srv-win1: Login failed for user.', 'warning'),
  ev(3, 'System error Disk on srv-win1: The device has a bad block.', 'down'),
];

type Over = (
  m: string,
  url: string,
  body: unknown,
) => { status: number; body?: unknown } | undefined;
function routes(
  o: {
    on?: boolean;
    viewer?: boolean;
    lang?: 'en' | 'he';
    host?: WinrmHost | null;
    logs?: boolean;
  },
  over?: Over,
) {
  return (m: string, url: string, body: unknown) => {
    const x = over?.(m, url, body);
    if (x) return x;
    if (url.startsWith('/api/setup/status'))
      return { status: 200, body: { setup_required: false } };
    if (url.startsWith('/api/auth/me'))
      return {
        status: 200,
        body: { user: { ...(o.viewer ? viewerUser : adminUser), language: o.lang ?? 'en' } },
      };
    if (url.startsWith('/api/settings/public'))
      return {
        status: 200,
        body: {
          default_language: o.lang ?? 'en',
          features: {
            infra_servers: o.on ?? true,
            ...(o.logs ? { syslog: true, traps: true } : {}),
          },
        },
      };
    if (url === '/api/devices/7') return { status: 200, body: device };
    if (url === '/api/infra/servers/7' && m === 'GET')
      return o.host === null
        ? { status: 404, body: { error: { code: 'not_found', message: 'nf', details: null } } }
        : { status: 200, body: o.host ?? host() };
    if (url.startsWith('/api/devices/7/bindings') && m === 'GET')
      return { status: 200, body: { items: [] } };
    if (url.startsWith('/api/devices/7/infra/collection'))
      return { status: 200, body: { items: [] } };
    if (url.startsWith('/api/events?') && url.includes('kind=infra_vendor_event'))
      return { status: 200, body: { items: EVENTS, total: 3, page: 1, page_size: 200 } };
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
async function wrap(path = '/devices/7') {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  const r = render(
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
  // admin controls appear once the session is known (see ../testAuth.tsx)
  await waitForAuth();
  return r;
}
const logCalls = (calls: Call[]) =>
  calls.filter((c) => c.url.startsWith('/api/events?') && c.url.includes('infra_vendor_event'));
const params = (c: Call) => new URL(c.url, 'http://x').searchParams;

beforeEach(async () => {
  stubViewport(1280);
  await i18n.changeLanguage('en');
});
afterEach(async () => {
  vi.unstubAllGlobals();
  await i18n.changeLanguage('en');
});

describe('[infra-S3] S3-F3 pure', () => {
  it('logs query: device, kind, 24 h window, level → status', () => {
    const now = Date.parse('2026-12-04T12:00:00Z');
    expect(logsQuery(7, '24h', 'all', now)).toEqual({
      device_id: 7,
      kind: 'infra_vendor_event',
      since: '2026-12-03T12:00:00.000Z',
      page_size: 200,
    });
    expect(logsQuery(7, '1h', 'error', now)).toMatchObject({
      since: '2026-12-04T11:00:00.000Z',
      status: 'down',
    });
    expect(logsQuery(7, '7d', 'warning', now)).toMatchObject({ status: 'warning' });
    expect(logsQuery(7, '24h', 'all', now, 'System', ' Disk ')).toMatchObject({
      log: ['System'],
      source: ['Disk'],
    });
  });
  it('uptime text', () => {
    const ti = ((k: string, o?: Record<string, unknown>) => `${k}:${JSON.stringify(o)}`) as never;
    expect(uptimeText(ti, 2 * 86_400 + 3600)).toBe('s3.card.upDays:{"d":2,"h":1}');
    expect(uptimeText(ti, 125 * 60)).toBe('s3.card.upHours:{"h":2,"m":5}');
  });
});

describe('[infra-S3] S3-F3 Windows server page', () => {
  it('OFF: no card, no Logs tab, no servers request', async () => {
    const calls = mockFetch(routes({ on: false }));
    await wrap();
    await screen.findByTestId('device-title');
    await act(async () => {});
    expect(screen.queryByTestId('win-card')).toBeNull();
    expect(calls.some((c) => c.url.startsWith('/api/infra/servers'))).toBe(false);
  });

  it('no winrm binding (404): no card and no Logs tab', async () => {
    mockFetch(
      routes({ host: null, on: true }, (_m, url) =>
        url.startsWith('/api/settings/public')
          ? {
              status: 200,
              body: {
                default_language: 'en',
                features: { infra_servers: true, infra_applications: true },
              },
            }
          : undefined,
      ),
    );
    await wrap();
    await screen.findByTestId('server-tabs');
    await act(async () => {});
    expect(screen.queryByTestId('win-card')).toBeNull();
    expect(
      within(screen.getByTestId('server-tabs')).queryByRole('tab', { name: 'Logs' }),
    ).toBeNull();
  });

  it('header: OS, version, product type, account kind, uptime and last boot, pending reboot with its reason', async () => {
    mockFetch(routes({}));
    await wrap();
    const card = await screen.findByTestId('win-card');
    expect(within(card).getByTestId('win-header')).toHaveTextContent(
      'Microsoft Windows Server 2022 Standard10.0.20348· server',
    );
    expect(within(card).getByTestId('win-account')).toHaveTextContent('Domain account');
    expect(within(card).getByTestId('win-last-boot')).toHaveTextContent('Up 14 d 3 h · last boot');
    expect(within(card).getByTestId('win-pending-reboot')).toHaveTextContent('Restart pending');
    expect(within(card).getByTestId('win-reboot-reasons')).toHaveTextContent('Windows Update');
    expect(within(card).queryByTestId('win-blocked')).toBeNull();
    expect(within(card).queryByTestId('win-accept')).toBeNull();
  });

  it('blocked: the strip says why; accept needs the explicit step and sends the digest shown; withdraw', async () => {
    let accepted = false;
    const calls = mockFetch(
      routes({ host: excessHost() }, (m, url) => {
        if (url === '/api/infra/servers/7/privileges/accept' && m === 'POST') {
          accepted = true;
          return {
            status: 200,
            body: {
              ...excessHost(),
              risk: {
                accepted: true,
                accepted_at: '2026-12-04T10:00:00Z',
                accepted_by: 'admin',
                digest: DIGEST,
                current: true,
              },
            },
          };
        }
        if (url === '/api/infra/servers/7/privileges/accept' && m === 'DELETE')
          return { status: 200, body: excessHost() };
        return undefined;
      }),
    );
    await wrap();
    const card = await screen.findByTestId('win-card');
    expect(within(card).getByTestId('win-blocked')).toHaveTextContent(
      'Collection blocked: the Windows account can change this server',
    );
    fireEvent.click(within(card).getByTestId('win-accept'));
    const dlg = await screen.findByTestId('win-accept-dialog');
    const go = within(dlg).getByTestId('win-accept-do') as HTMLButtonElement;
    expect(go.disabled).toBe(true);
    fireEvent.click(within(dlg).getByLabelText('I accept the risk for exactly these rights'));
    fireEvent.click(go);
    await waitFor(() => expect(accepted).toBe(true));
    expect(calls.find((c) => c.url === '/api/infra/servers/7/privileges/accept')!.body).toEqual({
      digest: DIGEST,
      confirm: 'accept_risk',
    });
    expect(await within(card).findByTestId('win-accepted')).toHaveTextContent(
      'Risk accepted by admin',
    );
    fireEvent.click(within(card).getByTestId('win-withdraw'));
    fireEvent.click(
      within(await screen.findByTestId('win-withdraw-dialog')).getByTestId('win-withdraw-do'),
    );
    await waitFor(() =>
      expect(
        calls.some(
          (c) => c.method === 'DELETE' && c.url === '/api/infra/servers/7/privileges/accept',
        ),
      ).toBe(true),
    );
  });

  it('accept answered 409 privileges_changed: the card is read again, the step reset', async () => {
    let n = 0;
    mockFetch(
      routes({ host: excessHost() }, (m, url) =>
        url === '/api/infra/servers/7/privileges/accept' && m === 'POST'
          ? {
              status: 409,
              body: { error: { code: 'privileges_changed', message: 'changed', details: null } },
            }
          : url === '/api/infra/servers/7' && m === 'GET'
            ? (n++, { status: 200, body: excessHost() })
            : undefined,
      ),
    );
    await wrap();
    const card = await screen.findByTestId('win-card');
    fireEvent.click(within(card).getByTestId('win-accept'));
    const dlg = await screen.findByTestId('win-accept-dialog');
    const box = within(dlg).getByLabelText(
      'I accept the risk for exactly these rights',
    ) as HTMLInputElement;
    fireEvent.click(box);
    fireEvent.click(within(dlg).getByTestId('win-accept-do'));
    await within(dlg).findByTestId('win-accept-changed');
    expect(box.checked).toBe(false);
    await waitFor(() => expect(n).toBeGreaterThanOrEqual(2));
  });

  it('viewer: the state, no actions', async () => {
    mockFetch(routes({ host: excessHost(), viewer: true }));
    await wrap();
    await waitForAuth('viewer'); // absent controls below mean "viewer", not "loading"
    const card = await screen.findByTestId('win-card');
    expect(within(card).getByTestId('win-privileges')).toHaveAttribute('data-state', 'excess');
    expect(within(card).queryByTestId('win-check')).toBeNull();
    expect(within(card).queryByTestId('win-accept')).toBeNull();
  });

  it('Logs tab: 24 h by default; level, log and source go into the query; the vendor line', async () => {
    const calls = mockFetch(routes({}));
    await wrap('/devices/7?tab=winlogs');
    const logs = await screen.findByTestId('win-logs');
    await waitFor(() => expect(within(logs).getAllByTestId('win-log-row')).toHaveLength(3));
    const first = params(logCalls(calls)[0]);
    expect(first.get('device_id')).toBe('7');
    expect(first.get('kind')).toBe('infra_vendor_event');
    expect(first.get('status')).toBeNull();
    expect(first.get('log')).toBeNull();
    const since = Date.parse(first.get('since')!);
    expect(Math.abs(Date.now() - 86_400_000 - since)).toBeLessThan(60_000);
    expect(within(logs).getAllByTestId('win-log-vendor')[0]).toHaveTextContent(
      'System · Service Control Manager',
    );
    expect(within(logs).queryByTestId('win-logs-old')).toBeNull();
    fireEvent.change(within(logs).getByTestId('win-logs-level'), { target: { value: 'error' } });
    await waitFor(() => expect(logCalls(calls).length).toBe(2));
    expect(params(logCalls(calls)[1]).get('status')).toBe('down');
    fireEvent.change(within(logs).getByTestId('win-logs-log'), { target: { value: 'System' } });
    await waitFor(() => expect(logCalls(calls).length).toBe(3));
    expect(params(logCalls(calls)[2]).getAll('log')).toEqual(['System']);
    // the source is applied on Enter, not per keystroke
    const src = within(logs).getByTestId('win-logs-source');
    fireEvent.change(src, { target: { value: 'Disk' } });
    expect(logCalls(calls).length).toBe(3);
    fireEvent.keyDown(src, { key: 'Enter' });
    await waitFor(() => expect(logCalls(calls).length).toBe(4));
    const last = params(logCalls(calls)[3]);
    expect(last.getAll('source')).toEqual(['Disk']);
    expect(last.getAll('log')).toEqual(['System']);
    expect(last.get('status')).toBe('down');
    expect(within(logs).getByTestId('win-logs-old')).toHaveTextContent(
      'match only entries written since this version',
    );
    expect(
      within(screen.getByTestId('server-tabs')).getByRole('tab', { name: 'Windows event log' }),
    ).toHaveAttribute('aria-selected', 'true');
  });

  it('[1.10 T1] Syslog/Traps ON: two distinct tabs; the device Logs tab shows Syslog/Traps, not the Windows log', async () => {
    mockFetch(routes({ logs: true }));
    await wrap('/devices/7?tab=winlogs');
    await screen.findByTestId('win-logs');
    const tabs = within(screen.getByTestId('server-tabs'));
    expect(tabs.getAllByRole('tab', { name: 'Logs' })).toHaveLength(1);
    expect(tabs.getAllByRole('tab', { name: 'Windows event log' })).toHaveLength(1);
    expect(tabs.getAllByRole('tab', { selected: true })).toHaveLength(1);
    fireEvent.click(tabs.getByRole('tab', { name: 'Logs' }));
    await waitFor(() => expect(screen.queryByTestId('win-logs')).toBeNull());
    expect(tabs.getByRole('tab', { name: 'Logs' })).toHaveAttribute('aria-selected', 'true');
    expect(screen.getByRole('button', { name: 'Syslog' })).toBeInTheDocument();
  });

  it('Hebrew at phone width: the card and the Logs tab in Hebrew', async () => {
    stubViewport(390);
    mockFetch(routes({ lang: 'he', host: excessHost() }));
    await wrap('/devices/7?tab=winlogs');
    await waitFor(() => expect(i18n.language).toBe('he'));
    const card = await screen.findByTestId('win-card');
    expect(screen.getByRole('heading', { name: 'שרת Windows' })).toBeInTheDocument();
    expect(card).toHaveTextContent('חשבון דומיין');
    expect(within(card).getByTestId('win-blocked')).toHaveTextContent('האיסוף חסום');
    expect(within(card).getByTestId('win-pending-reboot')).toHaveTextContent('ממתין להפעלה מחדש');
    await screen.findByTestId('win-logs');
    expect(screen.getByRole('heading', { name: 'יומני אירועים של Windows' })).toBeInTheDocument();
    // [1.11 stage B] one tab bar for every device, also at phone width (it scrolls sideways)
    const tabs = within(screen.getByTestId('server-tabs'));
    expect(tabs.getByRole('tab', { name: 'יומן אירועי Windows', selected: true })).toBeTruthy();
    expect(screen.queryByTestId('server-tab-select')).toBeNull();
  });
});
