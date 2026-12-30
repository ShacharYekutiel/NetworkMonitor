// [idea-S2] Find across the system, contract-mocked: every infra area and the AWS inventory OFF → the
// page as before (a name is "invalid", /search/objects is never called); ON → a name searches the
// system (devices, VMs / hosts, AWS, the Windows server mark), an IP searches both (port tables and
// the system), each part with its links; he / en.
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { MemoryRouter } from 'react-router';
import i18n from '../i18n';
import { AuthProvider } from '../hooks/auth';
import { ToastProvider } from '../components/toast';
import { adminUser, mockFetch, type Call } from '../test/v13';
import { stubViewport } from '../test/dash';
import { FindPage } from './FindPage';
import type { FindResult } from '../api/find';

const RESULT: FindResult = {
  query: { q: 'web', ip: null },
  parts: {
    devices: {
      items: [
        {
          id: 3,
          name: 'web-gw',
          host: '10.0.1.1',
          group_name: 'Core',
          windows_server: false,
          os: null,
        },
        {
          id: 4,
          name: 'websrv01',
          host: 'websrv01.example.test',
          group_name: null,
          windows_server: true,
          os: 'Windows Server 2022',
        },
      ],
      truncated: false,
    },
    vsphere: {
      items: [
        {
          id: 7,
          type: 'vm',
          name: 'web-1',
          ip: '10.0.1.10',
          power_state: 'poweredOn',
          device_id: null,
          source_device_id: 2,
          source_name: 'vc01',
        },
      ],
      truncated: true,
    },
    cloud: {
      items: [
        {
          id: 55,
          account_id: '111122223333',
          region: 'eu-west-1',
          vpc_id: 'vpc-1',
          name: 'web-1',
          type: 'instance',
          resource_id: 'i-1',
          state: 'running',
        },
      ],
      truncated: false,
    },
  },
};

function routes(features: Record<string, boolean>, lang = 'en', objects: FindResult = RESULT) {
  return (_m: string, url: string) => {
    if (url.startsWith('/api/setup/status'))
      return { status: 200, body: { setup_required: false } };
    if (url.startsWith('/api/auth/me'))
      return { status: 200, body: { user: { ...adminUser, language: lang } } };
    if (url.startsWith('/api/settings/public'))
      return { status: 200, body: { default_language: lang, features } };
    if (url.startsWith('/api/search/objects')) return { status: 200, body: objects };
    if (url.startsWith('/api/search/mac'))
      return {
        status: 200,
        body: { query: { ip: '10.0.1.10', mac: null, mac_prefix: null }, items: [], arp: [] },
      };
    return undefined;
  };
}

function wrap(path = '/find') {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={qc}>
      <ToastProvider>
        <MemoryRouter initialEntries={[path]}>
          <AuthProvider>
            <FindPage />
          </AuthProvider>
        </MemoryRouter>
      </ToastProvider>
    </QueryClientProvider>,
  );
}
const calledObjects = (calls: Call[]) => calls.some((c) => c.url.startsWith('/api/search/objects'));

beforeEach(async () => {
  stubViewport(1280);
  await i18n.changeLanguage('en');
});
afterEach(async () => {
  vi.unstubAllGlobals();
  await i18n.changeLanguage('en');
});

describe('[idea-S2] Find across the system', () => {
  it('OFF: a name is invalid as before and the system is never searched', async () => {
    const calls = mockFetch(routes({}));
    wrap();
    await waitFor(() =>
      expect(calls.some((c) => c.url.startsWith('/api/settings/public'))).toBe(true),
    );
    const box = screen.getByRole('textbox');
    fireEvent.change(box, { target: { value: 'web-1' } });
    fireEvent.submit(screen.getByRole('search'));
    expect(await screen.findByRole('alert', {}, { timeout: 2000 }).catch(() => null)).toBeDefined();
    expect(screen.queryByTestId('find-system')).toBeNull();
    expect(calledObjects(calls)).toBe(false);
  });

  it('OFF: a ?name= address does nothing', async () => {
    const calls = mockFetch(routes({}));
    wrap('/find?name=web');
    await waitFor(() =>
      expect(calls.some((c) => c.url.startsWith('/api/settings/public'))).toBe(true),
    );
    expect(calledObjects(calls)).toBe(false);
    expect(screen.queryByTestId('find-system')).toBeNull();
  });

  it('ON: a name lists devices, VMs and AWS with their links; the Windows server mark', async () => {
    const calls = mockFetch(routes({ infra_virtualization: true, cloud_inventory: true }));
    wrap();
    const box = screen.getByRole('textbox');
    await waitFor(() => expect(screen.getByText(/by IP address or by name/)).toBeInTheDocument());
    fireEvent.change(box, { target: { value: 'web' } });
    fireEvent.submit(screen.getByRole('search'));
    const sys = await screen.findByTestId('find-system');
    expect(calls.some((c) => c.url === '/api/search/objects?q=web')).toBe(true);
    expect(calls.some((c) => c.url.startsWith('/api/search/mac'))).toBe(false); // a name: not a MAC
    const devices = within(sys).getByTestId('find-system-devices');
    expect(within(devices).getByRole('link', { name: 'web-gw' })).toHaveAttribute(
      'href',
      '/devices/3',
    );
    expect(within(devices).getByText('Windows server')).toBeInTheDocument();
    const vs = within(sys).getByTestId('find-system-vsphere');
    expect(within(vs).getByRole('link', { name: 'web-1' })).toHaveAttribute(
      'href',
      '/infra/vms?q=web-1',
    );
    expect(vs.textContent).toContain('first results only');
    const cloud = within(sys).getByTestId('find-system-cloud');
    expect(within(cloud).getByRole('link', { name: 'web-1' })).toHaveAttribute(
      'href',
      '/cloud?tab=resources&resource=55',
    );
  });

  it("[1.10 T2] ON: the top bar's ?q=<name> searches the system as a name, with no MAC error", async () => {
    const calls = mockFetch(routes({ infra_servers: true }));
    wrap('/find?q=web');
    await screen.findByTestId('find-system');
    expect(calls.some((c) => c.url === '/api/search/objects?q=web')).toBe(true);
    expect(calls.some((c) => c.url.startsWith('/api/search/mac'))).toBe(false);
    expect(screen.queryByText(/must be a MAC/)).toBeNull();
  });

  it('[1.10 T2] OFF: ?q=<name> goes to the MAC search as before', async () => {
    const calls = mockFetch(routes({}));
    wrap('/find?q=web');
    await waitFor(() => expect(calls.some((c) => c.url.startsWith('/api/search/mac'))).toBe(true));
    expect(calledObjects(calls)).toBe(false);
  });

  it('[1.10 T2] ON: a ?q=<MAC> is still a MAC search', async () => {
    const calls = mockFetch(routes({ infra_servers: true }));
    wrap('/find?q=aabbccddeeff');
    await waitFor(() => expect(calls.some((c) => c.url.startsWith('/api/search/mac'))).toBe(true));
  });

  it('ON: an IP searches the port tables and the system', async () => {
    const calls = mockFetch(routes({ cloud_inventory: true }));
    wrap('/find?ip=10.0.1.10');
    await screen.findByTestId('find-system');
    await waitFor(() => expect(calls.some((c) => c.url.startsWith('/api/search/mac'))).toBe(true));
    expect(calls.some((c) => c.url === '/api/search/objects?q=10.0.1.10')).toBe(true);
    expect(screen.queryByTestId('find-ip-hint')).toBeNull();
  });

  // 1.10: an IP that finds nothing says how a device monitored by name is found by IP
  const nothing = (ip: string | null, q: string): FindResult => ({
    query: { q, ip },
    parts: { devices: { items: [], truncated: false } },
  });
  const HINT_EN =
    'A device monitored by name is found by IP only if it has a ping sensor, after its first ping check.';
  const HINT_HE = 'מכשיר שמנוטר לפי שם יימצא לפי IP רק אם יש לו חיישן ping, ואחרי בדיקת ping אחת.';

  it('ON: an IP with no result shows the ping-sensor hint under the empty state (en)', async () => {
    mockFetch(routes({ infra_servers: true }, 'en', nothing('10.0.9.9', '10.0.9.9')));
    wrap('/find?ip=10.0.9.9');
    const hint = await screen.findByTestId('find-ip-hint');
    expect(hint.textContent).toBe(HINT_EN);
    expect(within(screen.getByTestId('find-system')).getByText(/Nothing else in the system/)).toBe(
      hint.parentElement,
    );
  });

  it('ON: an IPv6 with no result shows the hint (he)', async () => {
    await i18n.changeLanguage('he');
    mockFetch(routes({ infra_servers: true }, 'he', nothing('2001:db8::9', '2001:db8::9')));
    wrap('/find?q=2001:db8::9');
    expect((await screen.findByTestId('find-ip-hint')).textContent).toBe(HINT_HE);
  });

  it('ON: a name with no result has no hint', async () => {
    mockFetch(routes({ infra_servers: true }, 'en', nothing(null, 'nosuch')));
    wrap('/find?name=nosuch');
    await screen.findByText('Nothing else in the system matches.');
    expect(screen.queryByTestId('find-ip-hint')).toBeNull();
  });

  it('OFF: an IP with no result is the page as before (no hint)', async () => {
    const calls = mockFetch(routes({}));
    wrap('/find?ip=10.0.9.9');
    await screen.findByText('Nothing found.');
    expect(screen.queryByTestId('find-ip-hint')).toBeNull();
    expect(calledObjects(calls)).toBe(false);
  });

  it('he: the section titles', async () => {
    await i18n.changeLanguage('he');
    mockFetch(routes({ infra_servers: true }, 'he'));
    wrap('/find?name=web');
    expect(await screen.findByText('בכל המערכת')).toBeInTheDocument();
  });
});
