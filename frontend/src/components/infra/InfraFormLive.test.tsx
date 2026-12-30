// An open device form keeps the user's infra choices when the stored values change in the background
// (another admin, a refetch): the infra kind (useInfraKindField) and the node credential sections
// (useHttpApiNodeField: http_api, vsphere). They re-initialised whenever the stored kind / the stored
// credential state changed while the form was open, so the user's unsaved choice was replaced and
// Save sent the stored value (or nothing). Same bug class as DeviceFormLive.test.tsx (80cc40c).
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { QueryClient, QueryClientProvider, useQuery } from '@tanstack/react-query';
import { MemoryRouter } from 'react-router';
import { useState } from 'react';
import i18n, { setLanguage } from '../../i18n';
import { endpoints, qk } from '../../api/endpoints';
import type { NodeCredentialState } from '../../api/infra';
import type { Device, WsMessage } from '../../api/types';
import { AuthProvider } from '../../hooks/auth';
import { ThemeProvider } from '../../hooks/theme';
import { applyLiveMessage, InvalidationBatcher } from '../../lib/liveCache';
import { adminUser, mockFetch, type Call } from '../../test/v13';
import { stubViewport } from '../../test/dash';
import { ToastProvider } from '../toast';
import { DeviceFormModal } from '../EntityForms';

const counts = { up: 1, warning: 0, down: 0, paused: 0, unknown: 0, unreachable: 0, total: 1 };
const none = {
  source: 'none',
  group_id: null,
  group_name: null,
  mode: null,
  profile_id: null,
  profile_name: null,
};

function mkDevice(infraKind: string | null): Device {
  return {
    id: 7,
    group_id: 5,
    name: 'esx1',
    host: '10.0.0.7',
    description: '',
    enabled: true,
    snmp_credentials: null,
    sort_order: 0,
    status: 'up',
    status_counts: counts,
    dependency: { mode: 'auto', device_id: null, sensor_id: null },
    port_inventory: 'auto',
    arp_collect: 'auto',
    infra_kind: infraKind,
    created_at: '',
    updated_at: '',
  } as unknown as Device;
}

const nodeState = (kind: string, extra: Partial<NodeCredentialState> = {}) =>
  ({
    kind,
    mode: 'inherit',
    profile_id: null,
    profile_name: null,
    has_saved_manual: false,
    credentials: null,
    effective: none,
    ...extra,
  }) as NodeCredentialState;

const profile = (id: number, kind: string, name: string) => ({
  id,
  kind,
  name,
  description: '',
  credentials: {},
  usage: { groups: 0, devices: 0, discovery_profiles: 0, devices_effective: 0 },
  created_at: '2026-11-01T00:00:00Z',
  updated_at: '2026-11-01T00:00:00Z',
});

let server: {
  device: Device;
  creds: NodeCredentialState[];
  /** how many of the next PUTs of a kind answer 500 */
  fail: Record<string, number>;
};
let calls: Call[];

beforeEach(async () => {
  stubViewport(1280);
  setLanguage('en', false);
  await i18n.changeLanguage('en');
  server = {
    // [1.11 stage G] a kind whose form offers vSphere and the HTTPS API
    device: mkDevice('hypervisor'),
    creds: [nodeState('http_api'), nodeState('vsphere')],
    fail: {},
  };
  calls = mockFetch((m, url, body) => {
    if (url.startsWith('/api/setup/status'))
      return { status: 200, body: { setup_required: false } };
    if (url.startsWith('/api/auth/me')) return { status: 200, body: { user: adminUser } };
    if (url.startsWith('/api/settings/public'))
      return {
        status: 200,
        body: { default_language: 'en', features: { infra_virtualization: true } },
      };
    if (url.startsWith('/api/connection-profiles?') && url.includes('kind=http_api'))
      return {
        status: 200,
        body: {
          items: [profile(5, 'http_api', 'Appliance API'), profile(7, 'http_api', 'Backup API')],
          total: 2,
          page: 1,
          page_size: 1000,
        },
      };
    if (url.startsWith('/api/connection-profiles?') && url.includes('kind=vsphere'))
      return {
        status: 200,
        body: {
          items: [profile(6, 'vsphere', 'vCenter RO'), profile(8, 'vsphere', 'vCenter 2')],
          total: 2,
          page: 1,
          page_size: 1000,
        },
      };
    if (url === '/api/devices/7/node-credentials' && m === 'GET')
      return { status: 200, body: { items: server.creds } };
    const put = /^\/api\/devices\/7\/node-credentials\/(\w+)$/.exec(url);
    if (put && m === 'PUT') {
      const kind = put[1];
      if ((server.fail[kind] ?? 0) > 0) {
        server.fail[kind] -= 1;
        return {
          status: 500,
          body: { error: { code: 'internal_error', message: 'boom', details: null } },
        };
      }
      const b = body as { profile_id?: number | null };
      const r = nodeState(kind, { mode: 'profile', profile_id: b.profile_id ?? null });
      // stored: a later GET (the invalidation after the save) answers it
      server.creds = [...server.creds.filter((x) => x.kind !== kind), r];
      return { status: 200, body: r };
    }
    if (url === '/api/devices/7')
      return m === 'GET'
        ? { status: 200, body: server.device }
        : { status: 200, body: { ...server.device, ...(body as object) } };
    if (url.startsWith('/api/tree')) return { status: 200, body: { groups: [] } };
    if (m === 'GET')
      return { status: 200, body: { items: [], total: 0, page: 1, page_size: 1000 } };
    return undefined;
  });
});
afterEach(() => vi.unstubAllGlobals());

/** The device page: the form gets the live query data, as DevicePage passes it. */
function DevicePageLike() {
  const q = useQuery({ queryKey: qk.device(7), queryFn: () => endpoints.device(7) });
  const [open, setOpen] = useState(true);
  if (!q.data) return null;
  return <DeviceFormModal open={open} onClose={() => setOpen(false)} device={q.data} />;
}

function renderPage() {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(
    <QueryClientProvider client={qc}>
      <ThemeProvider>
        <ToastProvider>
          <MemoryRouter>
            <AuthProvider>
              <DevicePageLike />
            </AuthProvider>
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
  /** Another admin saved node credentials: what a save elsewhere does to this query (refetch). */
  const credsRefetch = async (prefix: 'http' | 'vsphere', origin: RegExp) => {
    const before = gets('/api/devices/7/node-credentials');
    await act(async () => {
      await qc.invalidateQueries({ queryKey: ['infra', 'nodeCreds'] });
    });
    await waitFor(() => expect(gets('/api/devices/7/node-credentials')).toBeGreaterThan(before));
    // the form has rendered the refetched state: its "In effect" line follows it live
    await waitFor(() => expect(screen.getByTestId(`${prefix}-origin`)).toHaveTextContent(origin));
  };
  return { qc, live, credsRefetch };
}

const gets = (url: string) => calls.filter((c) => c.method === 'GET' && c.url === url).length;
const sent = (m: string, url: string) =>
  calls
    .filter((c) => c.method === m && c.url === url)
    .map((c) => c.body as Record<string, unknown>);
const deviceChanged = {
  type: 'config.changed',
  ts: '',
  data: { entity: 'device', id: 7, action: 'updated' },
} as WsMessage;

async function pickProfile(prefix: 'http' | 'vsphere', id: string) {
  const sec = await screen.findByTestId(prefix === 'http' ? 'http-api-section' : 'vsphere-section');
  fireEvent.click(
    within(within(sec).getByTestId(`${prefix}-mode`)).getByRole('radio', { name: 'Profile' }),
  );
  const sel = within(sec).getByTestId(`${prefix}-profile`);
  await waitFor(() => expect(within(sel).getAllByRole('option')).toHaveLength(3));
  fireEvent.change(sel, { target: { value: id } });
}

function expectProfileKept(prefix: 'http' | 'vsphere', id: string) {
  const sec = screen.getByTestId(prefix === 'http' ? 'http-api-section' : 'vsphere-section');
  expect(
    within(within(sec).getByTestId(`${prefix}-mode`)).getByRole('radio', { name: 'Profile' }),
  ).toHaveAttribute('aria-checked', 'true');
  expect((within(sec).getByTestId(`${prefix}-profile`) as HTMLSelectElement).value).toBe(id);
}

async function save(dlg: HTMLElement) {
  fireEvent.click(within(dlg).getByRole('button', { name: 'Save' }));
  await waitFor(() => expect(sent('PATCH', '/api/devices/7')).toHaveLength(1));
}

describe('device form infra kind: the stored kind changes while the form is open', () => {
  it("keeps the user's kind and Save sends it, not the stored one", async () => {
    const { live } = renderPage();
    const dlg = await screen.findByRole('dialog');
    const sel = (await within(dlg).findByTestId('device-infra-kind')) as HTMLSelectElement;
    expect(sel.value).toBe('hypervisor');
    fireEvent.change(sel, { target: { value: 'server' } });
    const before = gets('/api/devices/7');
    server.device = mkDevice('storage');
    await live(deviceChanged);
    await waitFor(() => expect(gets('/api/devices/7')).toBeGreaterThan(before));
    // the form re-rendered with the refetched device
    await act(async () => {
      await new Promise((r) => setTimeout(r, 20));
    });
    expect((within(dlg).getByTestId('device-infra-kind') as HTMLSelectElement).value).toBe(
      'server',
    );
    await save(dlg);
    expect(sent('PATCH', '/api/devices/7')[0].infra_kind).toBe('server');
  });

  it('an untouched kind changed by someone else is not sent back with the old value', async () => {
    const { live } = renderPage();
    const dlg = await screen.findByRole('dialog');
    await within(dlg).findByTestId('device-infra-kind');
    fireEvent.change(within(dlg).getByRole('textbox', { name: /^Name/ }), {
      target: { value: 'esx1-renamed' },
    });
    const before = gets('/api/devices/7');
    server.device = mkDevice('storage');
    await live(deviceChanged);
    await waitFor(() => expect(gets('/api/devices/7')).toBeGreaterThan(before));
    await save(dlg);
    const body = sent('PATCH', '/api/devices/7')[0];
    expect(body.name).toBe('esx1-renamed');
    expect(body).not.toHaveProperty('infra_kind');
  });
});

describe('device form node credentials: the stored state changes while the form is open', () => {
  it("http_api: keeps the user's profile choice and Save sends it", async () => {
    const { credsRefetch } = renderPage();
    const dlg = await screen.findByRole('dialog');
    await pickProfile('http', '5');
    server.creds = [
      nodeState('http_api', {
        mode: 'manual',
        credentials: {} as never,
        effective: { ...none, source: 'self', mode: 'manual' } as never,
      }),
      nodeState('vsphere'),
    ];
    await credsRefetch('http', /Manual/);
    expectProfileKept('http', '5');
    await save(dlg);
    await waitFor(() =>
      expect(sent('PUT', '/api/devices/7/node-credentials/http_api')).toHaveLength(1),
    );
    expect(sent('PUT', '/api/devices/7/node-credentials/http_api')[0]).toEqual({ profile_id: 5 });
    expect(sent('PUT', '/api/devices/7/node-credentials/vsphere')).toHaveLength(0);
  });

  it("vsphere: keeps the user's profile choice and Save sends it", async () => {
    const { credsRefetch } = renderPage();
    const dlg = await screen.findByRole('dialog');
    await pickProfile('vsphere', '6');
    server.creds = [
      nodeState('http_api'),
      nodeState('vsphere', {
        mode: 'profile',
        profile_id: 99,
        profile_name: 'Other',
        effective: {
          ...none,
          source: 'self',
          mode: 'profile',
          profile_id: 99,
          profile_name: 'Other',
        } as never,
      }),
    ];
    await credsRefetch('vsphere', /Profile Other/);
    expectProfileKept('vsphere', '6');
    await save(dlg);
    await waitFor(() =>
      expect(sent('PUT', '/api/devices/7/node-credentials/vsphere')).toHaveLength(1),
    );
    expect(sent('PUT', '/api/devices/7/node-credentials/vsphere')[0]).toEqual({ profile_id: 6 });
    expect(sent('PUT', '/api/devices/7/node-credentials/http_api')).toHaveLength(0);
  });

  it('an untouched credential changed by someone else is not sent back with the old value', async () => {
    server.creds = [
      nodeState('http_api', {
        mode: 'profile',
        profile_id: 5,
        profile_name: 'Appliance API',
        effective: {
          ...none,
          source: 'self',
          mode: 'profile',
          profile_id: 5,
          profile_name: 'Appliance API',
        } as never,
      }),
      nodeState('vsphere'),
    ];
    const { credsRefetch } = renderPage();
    const dlg = await screen.findByRole('dialog');
    await screen.findByTestId('http-api-section');
    expectProfileKept('http', '5');
    server.creds = [nodeState('http_api'), nodeState('vsphere')];
    await credsRefetch('http', /^(?!.*Appliance API)/);
    await save(dlg);
    // give the credential saves (after the PATCH) a moment to run, if any
    await act(async () => {
      await new Promise((r) => setTimeout(r, 20));
    });
    expect(calls.filter((c) => c.method === 'PUT')).toHaveLength(0);
  });
});

describe('device form node credentials: one section saves, another fails', () => {
  // node-credentials GETs answer a little later, so the form renders the "refetching" state too
  beforeEach(() => {
    const inner = globalThis.fetch;
    vi.stubGlobal('fetch', async (input: RequestInfo | URL, init?: RequestInit) => {
      if (String(input).endsWith('/node-credentials') && (init?.method ?? 'GET') === 'GET')
        await new Promise((r) => setTimeout(r, 15));
      return inner(input, init);
    });
  });
  const puts = (kind: string) => sent('PUT', `/api/devices/7/node-credentials/${kind}`);
  const settle = async () => {
    await act(async () => {
      await new Promise((r) => setTimeout(r, 30));
    });
  };
  const select = (prefix: 'http' | 'vsphere', id: string) =>
    fireEvent.change(screen.getByTestId(`${prefix}-profile`), { target: { value: id } });
  const failed = () => screen.findByText(/infrastructure credentials .* were not saved/);

  it("http_api saves, vsphere fails (twice): only http_api is reset, vsphere keeps the user's edits and is re-sent", async () => {
    renderPage();
    const dlg = await screen.findByRole('dialog');
    await pickProfile('http', '5');
    await pickProfile('vsphere', '6');
    // meanwhile another admin stored a different vsphere state: the refetch that http_api's
    // successful save triggers carries it, and must not refill the vsphere section
    server.creds = [
      nodeState('http_api'),
      nodeState('vsphere', {
        mode: 'profile',
        profile_id: 99,
        profile_name: 'Other',
        effective: {
          ...none,
          source: 'self',
          mode: 'profile',
          profile_id: 99,
          profile_name: 'Other',
        } as never,
      }),
    ];
    server.fail.vsphere = 2;
    const getsBefore = gets('/api/devices/7/node-credentials');
    await save(dlg);
    await waitFor(() => expect(puts('vsphere')).toHaveLength(1));
    await failed();
    // http_api's save invalidated node-credentials: the refetch (http_api now stored as profile 5)
    // reached the form and refilled neither section
    await waitFor(() =>
      expect(gets('/api/devices/7/node-credentials')).toBeGreaterThan(getsBefore),
    );
    // the refetched state reached the form (its live "In effect" line)
    await waitFor(() => expect(screen.getByTestId('vsphere-origin')).toHaveTextContent(/Other/));
    await settle();
    expect(puts('http_api')).toEqual([{ profile_id: 5 }]);
    expectProfileKept('http', '5');
    expectProfileKept('vsphere', '6');
    // the user edits the failed section again; it fails again
    select('vsphere', '8');
    fireEvent.click(within(dlg).getByRole('button', { name: 'Save' }));
    await waitFor(() => expect(puts('vsphere')).toHaveLength(2));
    await settle();
    expect(puts('vsphere')[1]).toEqual({ profile_id: 8 });
    expect(puts('http_api')).toHaveLength(1); // saved already: not re-sent
    expectProfileKept('vsphere', '8');
    expectProfileKept('http', '5');
    // third Save: vsphere goes through with the user's latest choice
    fireEvent.click(within(dlg).getByRole('button', { name: 'Save' }));
    await waitFor(() => expect(puts('vsphere')).toHaveLength(3));
    expect(puts('vsphere')[2]).toEqual({ profile_id: 8 });
    expect(puts('http_api')).toHaveLength(1);
    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull());
  });

  it('http_api fails (vsphere, saved after it, is not attempted): both keep the edits; the next Save sends both', async () => {
    const { credsRefetch } = renderPage();
    const dlg = await screen.findByRole('dialog');
    await pickProfile('http', '5');
    await pickProfile('vsphere', '6');
    server.fail.http_api = 1;
    await save(dlg);
    await waitFor(() => expect(puts('http_api')).toHaveLength(1));
    await failed();
    // a refetch with another stored http_api state while the failed edits wait
    server.creds = [
      nodeState('http_api', {
        mode: 'manual',
        credentials: {} as never,
        effective: { ...none, source: 'self', mode: 'manual' } as never,
      }),
      nodeState('vsphere'),
    ];
    await credsRefetch('http', /Manual/);
    await settle();
    expect(puts('vsphere')).toHaveLength(0);
    expectProfileKept('http', '5');
    expectProfileKept('vsphere', '6');
    select('http', '7');
    fireEvent.click(within(dlg).getByRole('button', { name: 'Save' }));
    await waitFor(() => expect(puts('vsphere')).toHaveLength(1));
    expect(puts('http_api')).toEqual([{ profile_id: 5 }, { profile_id: 7 }]);
    expect(puts('vsphere')).toEqual([{ profile_id: 6 }]);
    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull());
  });
});
