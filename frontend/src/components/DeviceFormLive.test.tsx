// [1.8.1] An open device / group form keeps what the user changed when the node's data changes in the
// background (WebSocket: device.status patches the cache, config.changed refetches it). The form
// re-initialised from every new `device` object before: "Manual" + the typed community / port, and a
// typed name, were silently replaced by the saved values and Save sent no snmp_credentials
// (e2e 96 test 4 on the 1.8.1 candidate).
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { QueryClient, QueryClientProvider, useQuery } from '@tanstack/react-query';
import { MemoryRouter } from 'react-router';
import { useState } from 'react';
import i18n, { setLanguage } from '../i18n';
import { endpoints, qk } from '../api/endpoints';
import type { CredentialOrigin, Device, Group, WsMessage } from '../api/types';
import { AuthProvider } from '../hooks/auth';
import { ThemeProvider } from '../hooks/theme';
import { applyLiveMessage, InvalidationBatcher } from '../lib/liveCache';
import { authRoutes, mockFetch, type Call } from '../test/v13';
import { ToastProvider } from './toast';
import { DeviceFormModal, GroupFormModal } from './EntityForms';

const counts = { up: 1, warning: 0, down: 0, paused: 0, unknown: 0, unreachable: 0, total: 1 };
const TREE = {
  groups: [
    {
      id: 5,
      name: 'Site',
      parent_id: null,
      status: 'up',
      status_counts: counts,
      children: [],
      devices: [],
    },
  ],
};
const origin = (profileName: string): CredentialOrigin => ({
  source: 'group',
  group_id: 5,
  group_name: 'Site',
  mode: 'profile',
  profile_id: 1,
  profile_name: profileName,
});
const none: CredentialOrigin = {
  source: 'none',
  group_id: null,
  group_name: null,
  mode: null,
  profile_id: null,
  profile_name: null,
};
const refs = (profileName: string) => ({
  snmp_mode: 'inherit' as const,
  snmp_profile_id: null,
  snmp_profile_name: null,
  ssh_mode: 'inherit' as const,
  ssh_profile_id: null,
  ssh_profile_name: null,
  effective_snmp: origin(profileName),
  effective_ssh: none,
  snmp_has_saved_manual: false,
  ssh_has_saved_manual: false,
});

function mkDevice(profileName: string): Device {
  return {
    id: 7,
    group_id: 5,
    name: 'sw1',
    host: '10.0.0.7',
    description: '',
    enabled: true,
    snmp_credentials: null,
    effective_snmp_source: 'group',
    effective_snmp_group_id: 5,
    sort_order: 0,
    status: 'up',
    status_counts: counts,
    dependency: { mode: 'auto', device_id: null, sensor_id: null },
    effective_dependency: null,
    in_maintenance: false,
    maintenance: null,
    identity: null,
    port_inventory: 'auto',
    arp_collect: 'auto',
    ports_effective: false,
    arp_effective: false,
    effective_class: 'switch',
    ssh_credentials: null,
    created_at: '',
    updated_at: '',
    ...refs(profileName),
  } as unknown as Device;
}

function mkGroup(profileName: string): Group {
  return {
    id: 9,
    parent_id: null,
    name: 'Floor',
    description: '',
    sort_order: 0,
    status: 'up',
    status_counts: counts,
    snmp_credentials: null,
    ssh_credentials: null,
    dependency: { mode: 'auto', device_id: null, sensor_id: null },
    created_at: '',
    updated_at: '',
    ...refs(profileName),
  } as unknown as Group;
}

let server: { device: Device; group: Group };
let calls: Call[];

beforeEach(async () => {
  setLanguage('en', false);
  await i18n.changeLanguage('en');
  server = { device: mkDevice('Core v2'), group: mkGroup('Core v2') };
  calls = mockFetch((method, url, body) => {
    const a = authRoutes(method, url);
    if (a) return a;
    if (url.startsWith('/api/settings/public'))
      return { status: 200, body: { default_language: 'en', features: {} } };
    if (url.startsWith('/api/tree')) return { status: 200, body: TREE };
    if (url === '/api/devices/7')
      return method === 'GET'
        ? { status: 200, body: server.device }
        : { status: 200, body: { ...server.device, ...(body as object) } };
    if (url === '/api/groups/9')
      return method === 'GET'
        ? { status: 200, body: server.group }
        : { status: 200, body: { ...server.group, ...(body as object) } };
    if (method === 'GET')
      return { status: 200, body: { items: [], total: 0, page: 1, page_size: 1000 } };
    return undefined;
  });
});
afterEach(() => vi.unstubAllGlobals());

/** The device page: the form gets the live query data, as DevicePage / WithDevice pass it. */
function DevicePageLike() {
  const q = useQuery({ queryKey: qk.device(7), queryFn: () => endpoints.device(7) });
  const [open, setOpen] = useState(true);
  if (!q.data) return null;
  return <DeviceFormModal open={open} onClose={() => setOpen(false)} device={q.data} />;
}
function GroupPageLike() {
  const q = useQuery({ queryKey: qk.group(9), queryFn: () => endpoints.group(9) });
  const [open, setOpen] = useState(true);
  if (!q.data) return null;
  return <GroupFormModal open={open} onClose={() => setOpen(false)} group={q.data} />;
}

function renderWith(node: React.ReactNode) {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(
    <QueryClientProvider client={qc}>
      <ThemeProvider>
        <ToastProvider>
          <MemoryRouter>
            <AuthProvider>{node}</AuthProvider>
          </MemoryRouter>
        </ToastProvider>
      </ThemeProvider>
    </QueryClientProvider>,
  );
  const batch = new InvalidationBatcher(qc, 0);
  const live = async (msg: WsMessage) => {
    await act(async () => {
      applyLiveMessage(qc, msg, batch);
      batch.flush();
    });
  };
  return { qc, live };
}

const gets = (url: string) => calls.filter((c) => c.method === 'GET' && c.url === url).length;
const patches = (url: string) =>
  calls
    .filter((c) => c.method === 'PATCH' && c.url === url)
    .map((c) => c.body as Record<string, unknown>);

async function editManual(dlg: HTMLElement) {
  fireEvent.change(within(dlg).getByRole('textbox', { name: /^Name/ }), {
    target: { value: 'sw1-renamed' },
  });
  const modes = within(dlg).getByTestId('cred-mode-snmp');
  fireEvent.click(within(modes).getByRole('radio', { name: 'Manual' }));
  const picker = within(dlg).getByTestId('cred-picker-snmp');
  fireEvent.change(within(picker).getByLabelText(/^Community/), { target: { value: 'public' } });
  fireEvent.change(within(picker).getByLabelText(/^Port/), { target: { value: '16161' } });
}

function expectEditsKept(dlg: HTMLElement) {
  const modes = within(dlg).getByTestId('cred-mode-snmp');
  expect(within(modes).getByRole('radio', { name: 'Manual' })).toHaveAttribute(
    'aria-checked',
    'true',
  );
  const picker = within(dlg).getByTestId('cred-picker-snmp');
  expect((within(picker).getByLabelText(/^Port/) as HTMLInputElement).value).toBe('16161');
  expect((within(dlg).getByRole('textbox', { name: /^Name/ }) as HTMLInputElement).value).toBe(
    'sw1-renamed',
  );
}

describe('device form: background data updates while the form is open', () => {
  it('device.status (cache patch, a new device object) keeps Manual, the typed values and the name', async () => {
    const { live } = renderWith(<DevicePageLike />);
    const dlg = await screen.findByRole('dialog');
    await editManual(dlg);
    await live({
      type: 'device.status',
      ts: '',
      data: { id: 7, status: 'warning', status_counts: { ...counts, up: 0, warning: 1 } },
    } as WsMessage);
    expectEditsKept(dlg);
    fireEvent.click(within(dlg).getByRole('button', { name: 'Save' }));
    await waitFor(() => expect(patches('/api/devices/7')).toHaveLength(1));
    const body = patches('/api/devices/7')[0];
    expect(body.snmp_credentials).toMatchObject({ community: 'public', port: 16161 });
    expect(body).not.toHaveProperty('snmp_profile_id');
    expect(body.name).toBe('sw1-renamed');
  });

  it('a profile rename (config.changed -> refetch) keeps the edits; the origin line follows live', async () => {
    const { live } = renderWith(<DevicePageLike />);
    const dlg = await screen.findByRole('dialog');
    expect(within(dlg).getByTestId('cred-origin-snmp')).toHaveTextContent('Core v2');
    await editManual(dlg);
    const before = gets('/api/devices/7');
    server.device = mkDevice('Core v2 renamed');
    await live({
      type: 'config.changed',
      ts: '',
      data: { entity: 'connection_profile', id: 1, action: 'updated' },
    } as WsMessage);
    await waitFor(() => expect(gets('/api/devices/7')).toBeGreaterThan(before));
    await waitFor(() =>
      expect(within(dlg).getByTestId('cred-origin-snmp')).toHaveTextContent('Core v2 renamed'),
    );
    expectEditsKept(dlg);
    fireEvent.click(within(dlg).getByRole('button', { name: 'Save' }));
    await waitFor(() => expect(patches('/api/devices/7')).toHaveLength(1));
    const body = patches('/api/devices/7')[0];
    expect(body.snmp_credentials).toMatchObject({ community: 'public', port: 16161 });
    expect(body.name).toBe('sw1-renamed');
  });

  it('an untouched field changed by someone else is not sent back with the old value', async () => {
    const { live } = renderWith(<DevicePageLike />);
    const dlg = await screen.findByRole('dialog');
    fireEvent.change(within(dlg).getByRole('textbox', { name: /^Name/ }), {
      target: { value: 'sw1-renamed' },
    });
    server.device = { ...mkDevice('Core v2'), port_inventory: 'off' };
    await live({
      type: 'config.changed',
      ts: '',
      data: { entity: 'device', id: 7, action: 'updated' },
    } as WsMessage);
    await waitFor(() => expect(gets('/api/devices/7')).toBeGreaterThan(1));
    fireEvent.click(within(dlg).getByRole('button', { name: 'Save' }));
    await waitFor(() => expect(patches('/api/devices/7')).toHaveLength(1));
    const body = patches('/api/devices/7')[0];
    expect(body.name).toBe('sw1-renamed');
    expect(body).not.toHaveProperty('port_inventory');
    expect(body).not.toHaveProperty('snmp_credentials');
  });
});

describe('group form: background data updates while the form is open', () => {
  it('a refetch of the group keeps Manual, the typed values and the name', async () => {
    const { live } = renderWith(<GroupPageLike />);
    const dlg = await screen.findByRole('dialog');
    fireEvent.change(within(dlg).getByRole('textbox', { name: /^Name/ }), {
      target: { value: 'Floor 2' },
    });
    const modes = within(dlg).getByTestId('cred-mode-snmp');
    fireEvent.click(within(modes).getByRole('radio', { name: 'Manual' }));
    const picker = within(dlg).getByTestId('cred-picker-snmp');
    fireEvent.change(within(picker).getByLabelText(/^Community/), { target: { value: 'public' } });
    const before = gets('/api/groups/9');
    server.group = mkGroup('Core v2 renamed');
    await live({
      type: 'config.changed',
      ts: '',
      data: { entity: 'connection_profile', id: 1, action: 'updated' },
    } as WsMessage);
    await waitFor(() => expect(gets('/api/groups/9')).toBeGreaterThan(before));
    await waitFor(() =>
      expect(within(dlg).getByTestId('cred-origin-snmp')).toHaveTextContent('Core v2 renamed'),
    );
    expect((within(dlg).getByRole('textbox', { name: /^Name/ }) as HTMLInputElement).value).toBe(
      'Floor 2',
    );
    fireEvent.click(within(dlg).getByRole('button', { name: 'Save' }));
    await waitFor(() => expect(patches('/api/groups/9')).toHaveLength(1));
    const body = patches('/api/groups/9')[0];
    expect(body.name).toBe('Floor 2');
    expect(body.snmp_credentials).toMatchObject({ community: 'public' });
  });
});

describe('device form: reopening reads the current data', () => {
  it('closed and reopened, the form starts from the latest saved device', async () => {
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    function Toggle() {
      const q = useQuery({ queryKey: qk.device(7), queryFn: () => endpoints.device(7) });
      const [open, setOpen] = useState(true);
      if (!q.data) return null;
      return (
        <>
          <button type="button" onClick={() => setOpen(true)}>
            reopen
          </button>
          <DeviceFormModal open={open} onClose={() => setOpen(false)} device={q.data} />
        </>
      );
    }
    render(
      <QueryClientProvider client={qc}>
        <ThemeProvider>
          <ToastProvider>
            <MemoryRouter>
              <AuthProvider>
                <Toggle />
              </AuthProvider>
            </MemoryRouter>
          </ToastProvider>
        </ThemeProvider>
      </QueryClientProvider>,
    );
    let dlg = await screen.findByRole('dialog');
    fireEvent.click(within(dlg).getByRole('button', { name: 'Cancel' }));
    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull());
    await act(async () => {
      qc.setQueryData(qk.device(7), { ...mkDevice('Core v2'), name: 'sw1-elsewhere' });
    });
    fireEvent.click(screen.getByRole('button', { name: 'reopen' }));
    dlg = await screen.findByRole('dialog');
    await waitFor(() =>
      expect((within(dlg).getByRole('textbox', { name: /^Name/ }) as HTMLInputElement).value).toBe(
        'sw1-elsewhere',
      ),
    );
  });
});
