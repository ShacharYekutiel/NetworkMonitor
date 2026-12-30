// [1.11 stage G] The add-device form shows only the credentials for the kind (design-1.11 §11.2 item 5):
// with infrastructure in use, a network device (no kind) gets the HTTPS API section only, a server the
// Windows ones (WinRM, SQL Server, LDAP, PowerShell) and the HTTPS API, a hypervisor vSphere; a set
// credential is always shown; "Show all connection types" shows the rest; SNMP / SSH stay.
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { MemoryRouter } from 'react-router';
import type { ReactNode } from 'react';
import i18n from '../../../i18n';
import { AuthProvider } from '../../../hooks/auth';
import { ToastProvider } from '../../toast';
import { DeviceFormModal } from '../../EntityForms';
import { adminUser, mockFetch } from '../../../test/v13';
import { stubViewport } from '../../../test/dash';
import type { NodeCredentialState } from '../../../api/infra';
import type { Device } from '../../../api/types';

const ALL = ['http_api', 'vsphere', 'storage_api', 'winrm', 'db', 'ldap', 'psrp'];
const FEATURES = {
  infra_servers: true,
  infra_virtualization: true,
  infra_storage: true,
  infra_applications: true,
  infra_mgmt_cmdlets: true,
};
const origin = {
  source: 'none',
  group_id: null,
  group_name: null,
  mode: null,
  profile_id: null,
  profile_name: null,
}; // fmt: skip
const nodeState = (kind: string, extra: Partial<NodeCredentialState> = {}) =>
  ({
    kind,
    mode: 'inherit',
    profile_id: null,
    profile_name: null,
    has_saved_manual: false,
    credentials: null,
    effective: origin,
    ...extra,
  }) as NodeCredentialState; // fmt: skip
const device = (infra_kind: string | null) =>
  ({
    id: 8,
    group_id: 1,
    name: 'n1',
    host: 'n1.example.test',
    description: '',
    enabled: true,
    snmp_credentials: null,
    effective_snmp_source: 'default',
    effective_snmp_group_id: null,
    sort_order: 0,
    status: 'up',
    status_counts: { up: 1, warning: 0, down: 0, paused: 0, unknown: 0, unreachable: 0, total: 1 },
    dependency: { mode: 'inherit', device_id: null },
    effective_dependency: null,
    in_maintenance: false,
    maintenance: null,
    identity: null,
    port_inventory: 'auto',
    arp_collect: 'auto',
    infra_kind,
    created_at: '2026-11-01T00:00:00Z',
    updated_at: '2026-11-01T00:00:00Z',
  }) as unknown as Device; // fmt: skip

function routes(states: NodeCredentialState[], features: Record<string, boolean> = FEATURES) {
  return (m: string, url: string) => {
    if (url.startsWith('/api/setup/status'))
      return { status: 200, body: { setup_required: false } };
    if (url.startsWith('/api/auth/me'))
      return { status: 200, body: { user: { ...adminUser, language: 'en' } } };
    if (url.startsWith('/api/settings/public'))
      return { status: 200, body: { default_language: 'en', features } };
    if (url === '/api/settings') return { status: 200, body: {} };
    if (url.startsWith('/api/connection-profiles?'))
      return { status: 200, body: { items: [], total: 0, page: 1, page_size: 1000 } };
    if (/\/node-credentials$/.test(url) && m === 'GET')
      return { status: 200, body: { items: states } };
    if (url.startsWith('/api/tree'))
      return {
        status: 200,
        body: { groups: [{ id: 1, name: 'G', children: [], devices: [] }], ungrouped: [] },
      }; // fmt: skip
    return undefined;
  };
}
function wrap(node: ReactNode) {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={qc}>
      <ToastProvider>
        <MemoryRouter>
          <AuthProvider>{node}</AuthProvider>
        </MemoryRouter>
      </ToastProvider>
    </QueryClientProvider>,
  );
}
beforeEach(async () => {
  stubViewport(1280);
  await i18n.changeLanguage('en');
});
afterEach(() => vi.unstubAllGlobals());

describe('[1.11 stage G] the device form by kind', () => {
  it('a server: the Windows sections and the HTTPS API; not vSphere / storage; "show all" adds them', async () => {
    mockFetch(routes(ALL.map((k) => nodeState(k))));
    wrap(<DeviceFormModal open onClose={() => undefined} device={device('server')} />);
    await screen.findByTestId('winrm-section');
    await screen.findByTestId('http-api-section');
    expect(screen.queryByTestId('vsphere-section')).toBeNull();
    expect(screen.queryByTestId('storage-section')).toBeNull();
    fireEvent.click(screen.getByTestId('cred-show-all'));
    expect(await screen.findByTestId('vsphere-section')).toBeInTheDocument();
    expect(screen.queryByTestId('cred-show-all')).toBeNull();
  });

  it('the kind select changes the sections; a network device: the HTTPS API only', async () => {
    mockFetch(routes(ALL.map((k) => nodeState(k))));
    wrap(<DeviceFormModal open onClose={() => undefined} device={device('server')} />);
    await screen.findByTestId('winrm-section');
    fireEvent.change(screen.getByTestId('device-infra-kind'), { target: { value: 'hypervisor' } });
    expect(await screen.findByTestId('vsphere-section')).toBeInTheDocument();
    expect(screen.queryByTestId('winrm-section')).toBeNull();
    fireEvent.change(screen.getByTestId('device-infra-kind'), { target: { value: '' } });
    await waitFor(() => expect(screen.queryByTestId('vsphere-section')).toBeNull());
    expect(screen.getByTestId('http-api-section')).toBeInTheDocument();
    expect(screen.getByTestId('cred-show-all')).toBeInTheDocument();
  });

  it('a credential set on the device is shown whatever the kind', async () => {
    mockFetch(
      routes(
        ALL.map((k) =>
          k === 'vsphere'
            ? nodeState(k, { mode: 'profile', profile_id: 3, profile_name: 'vc' })
            : nodeState(k),
        ),
      ),
    );
    wrap(<DeviceFormModal open onClose={() => undefined} device={device('server')} />);
    await screen.findByTestId('winrm-section');
    expect(await screen.findByTestId('vsphere-section')).toBeInTheDocument();
    expect(screen.queryByTestId('storage-section')).toBeNull();
  });

  // [1.11 stage E] a hypervisor adds WinRM (Hyper-V) and a BMC the IPMI section, each only while its
  // collector is ON (with "Server and hardware collectors"); OFF: as above
  it('[1.11 stage E] a hypervisor with Hyper-V ON: vSphere and WinRM; a BMC with IPMI ON: IPMI', async () => {
    const on = { ...FEATURES, server_collectors: true, hyperv: true, ipmi: true };
    mockFetch(
      routes(
        [...ALL, 'ipmi'].map((k) => nodeState(k)),
        on,
      ),
    );
    wrap(<DeviceFormModal open onClose={() => undefined} device={device('hypervisor')} />);
    expect(await screen.findByTestId('vsphere-section')).toBeInTheDocument();
    expect(await screen.findByTestId('winrm-section')).toBeInTheDocument();
    expect(screen.queryByTestId('ipmi-section')).toBeNull();
    fireEvent.change(screen.getByTestId('device-infra-kind'), { target: { value: 'bmc' } });
    expect(await screen.findByTestId('ipmi-section')).toBeInTheDocument();
    expect(screen.getByTestId('http-api-section')).toBeInTheDocument();
    await waitFor(() => expect(screen.queryByTestId('winrm-section')).toBeNull());
  });

  it('[1.11 stage E] with the collectors OFF a BMC shows the HTTPS API only (as before)', async () => {
    mockFetch(routes(ALL.map((k) => nodeState(k))));
    wrap(<DeviceFormModal open onClose={() => undefined} device={device('bmc')} />);
    await screen.findByTestId('http-api-section');
    expect(screen.queryByTestId('ipmi-section')).toBeNull();
    expect(screen.queryByTestId('winrm-section')).toBeNull();
  });
});
