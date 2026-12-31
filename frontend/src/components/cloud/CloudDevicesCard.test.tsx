import { afterEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import '../../i18n';
import i18n from '../../i18n';
import type { Settings } from '../../api/types';
import type { CloudDevice, CloudDevicePage } from '../../api/typesAwsInventory';
import { adminUser, authRoutes, Wrap } from '../../test/v13';
import { mockAwsFetch, type Route } from '../../test/aws';
import { expectEveryFieldHasHelp, HelpOn } from '../../test/help';
import { CloudTab } from './CloudTab';

afterEach(() => {
  vi.unstubAllGlobals();
  void i18n.changeLanguage('en');
});

const settings = (extra: Record<string, unknown> = {}) =>
  ({
    feature_cloud_inventory_enabled: true,
    cloud_inventory_devices_enabled: false,
    cloud_inventory_tag_keys: [],
    ...extra,
  }) as unknown as Settings;

const pendingRow: CloudDevice = {
  id: 7,
  provider: 'aws',
  account_id: '123456789012',
  location: 'eu-west-1',
  type: 'instance',
  kind: 'vm',
  resource_id: 'i-0aaaaaaaaaaaaaaa1',
  name: 'web-1',
  ips: ['10.0.1.10'],
  device_id: null,
  device_name: null,
  link: 'pending',
  reason: 'ambiguous',
  candidates: [
    { id: 11, name: 'web-1' },
    { id: 12, name: 'web-1-old' },
  ],
  gone: false,
  first_seen: '2026-12-30T10:00:00Z',
  last_seen: '2026-12-30T10:00:00Z',
  decided_by: null,
  decided_at: null,
};

const page = (items: CloudDevice[], total = items.length): CloudDevicePage => ({
  enabled: true,
  pending: items.filter((x) => x.link === 'pending').length,
  items,
  total,
  page: 1,
  page_size: 50,
});

function routes(extra: Route = () => undefined): Route {
  return (m, url, body) => {
    const r = extra(m, url, body) ?? authRoutes(m, url);
    if (r) return r;
    if (m === 'GET' && url === '/api/cloud/connections') return { status: 200, body: [] };
    if (m === 'GET' && url === '/api/cloud/accounts') return { status: 200, body: [] };
    if (m === 'GET' && url === '/api/cloud/status')
      return { status: 200, body: { running: false, queued: false, accounts: [] } };
    if (m === 'GET' && url.startsWith('/api/cloud/devices?link=pending'))
      return { status: 200, body: page([pendingRow]) };
    if (m === 'GET' && url.startsWith('/api/cloud/devices'))
      return { status: 200, body: page([pendingRow], 3) };
    return undefined;
  };
}

describe('[1.11 stage I] Settings → Cloud', () => {
  it('one part per provider: the AWS part holds the 1.10 cards, then the shared devices card', async () => {
    mockAwsFetch(routes());
    render(
      <Wrap auth>
        <CloudTab settings={settings()} />
      </Wrap>,
    );
    const aws = screen.getByTestId('aws-settings');
    expect(within(aws).getByRole('heading', { name: 'AWS' })).toBeTruthy();
    expect(await screen.findByTestId('cloud-devices-card')).toBeTruthy();
    expect(aws.contains(screen.getByTestId('cloud-devices-card'))).toBe(false);
  });

  it('cloud_inventory OFF: no devices card and /api/cloud/devices is never requested', async () => {
    const calls = mockAwsFetch(routes());
    render(
      <Wrap auth>
        <CloudTab settings={settings({ feature_cloud_inventory_enabled: false })} />
      </Wrap>,
    );
    await waitFor(() => expect(calls.some((c) => c.url === '/api/cloud/connections')).toBe(true));
    expect(screen.queryByTestId('cloud-devices-card')).toBeNull();
    expect(calls.some((c) => c.url.startsWith('/api/cloud/devices'))).toBe(false);
  });
});

describe('[1.11 stage I, H12] Cloud devices card', () => {
  it('the setting is OFF by default and is saved with PUT /api/settings', async () => {
    const calls = mockAwsFetch(
      routes((m, url) =>
        m === 'PUT' && url === '/api/settings'
          ? { status: 200, body: settings({ cloud_inventory_devices_enabled: true }) }
          : undefined,
      ),
    );
    render(
      <Wrap auth>
        <CloudTab settings={settings()} />
      </Wrap>,
    );
    const card = await screen.findByTestId('cloud-devices-card');
    const box = within(card).getByRole('checkbox') as HTMLInputElement;
    expect(box.checked).toBe(false);
    fireEvent.click(box);
    fireEvent.click(within(card).getByRole('button', { name: 'Save' }));
    await waitFor(() => expect(calls.some((c) => c.method === 'PUT')).toBe(true));
    expect(calls.find((c) => c.method === 'PUT')!.body).toEqual({
      cloud_inventory_devices_enabled: true,
    });
  });

  it('a pending match: the reason, the candidates, Same device and Separate device', async () => {
    const calls = mockAwsFetch(
      routes((m, url) => {
        if (m === 'POST' && url === '/api/cloud/devices/7/approve')
          return { status: 200, body: { ...pendingRow, link: 'joined', device_id: 12 } };
        if (m === 'POST' && url === '/api/cloud/devices/7/reject')
          return { status: 200, body: { ...pendingRow, link: 'created', device_id: 99 } };
        return undefined;
      }),
    );
    render(
      <Wrap auth>
        <CloudTab settings={settings({ cloud_inventory_devices_enabled: true })} />
      </Wrap>,
    );
    const row = await screen.findByTestId('cloud-device-pending-7');
    expect(row.textContent).toContain('Several devices match');
    expect(row.textContent).toContain('10.0.1.10');
    expect(screen.getByText('Matches to approve (1)')).toBeTruthy();
    expect(screen.getByTestId('cloud-devices-total').textContent).toContain(
      '2 cloud resources linked',
    );
    fireEvent.change(screen.getByTestId('cloud-device-pick-7'), { target: { value: '12' } });
    fireEvent.click(screen.getByTestId('cloud-device-approve-7'));
    await waitFor(() =>
      expect(calls.some((c) => c.url === '/api/cloud/devices/7/approve')).toBe(true),
    );
    expect(calls.find((c) => c.url === '/api/cloud/devices/7/approve')!.body).toEqual({
      device_id: 12,
    });
    fireEvent.click(screen.getByTestId('cloud-device-reject-7'));
    await waitFor(() =>
      expect(calls.some((c) => c.url === '/api/cloud/devices/7/reject')).toBe(true),
    );
  });

  it('every setting has its (i) help', async () => {
    mockAwsFetch(routes());
    render(
      <HelpOn>
        <Wrap auth>
          <CloudTab settings={settings()} />
        </Wrap>
      </HelpOn>,
    );
    const card = await screen.findByTestId('cloud-devices-card');
    await screen.findByTestId('cloud-device-pending-7');
    expect(
      expectEveryFieldHasHelp(card, {
        optOut: { 'cd-pick-7': 'a row selection: which device the match joins' },
      }),
    ).toEqual({ fields: 2, covered: 1 });
  });

  it('he: the card is translated', async () => {
    // the signed-in user's language is Hebrew (the provider applies it after /api/auth/me)
    mockAwsFetch(
      routes((m, url) =>
        m === 'GET' && url.startsWith('/api/auth/me')
          ? { status: 200, body: { user: { ...adminUser, language: 'he' } } }
          : undefined,
      ),
    );
    await i18n.changeLanguage('he');
    render(
      <Wrap auth>
        <CloudTab settings={settings()} />
      </Wrap>,
    );
    expect(await screen.findByText('התקני ענן')).toBeTruthy();
    expect(await screen.findByText('כמה התקנים תואמים')).toBeTruthy();
  });
});

describe('[1.11] a site-to-site VPN connection in the Cloud devices card', () => {
  const vpnRow: CloudDevice = {
    ...pendingRow,
    id: 8,
    type: 'vpn_connection',
    kind: 'router',
    resource_id: 'vpn-0a1b2c3d4e5f60718',
    name: 'to-branch',
    ips: ['198.51.100.10', '198.51.100.20'],
    reason: 'ip_only',
    candidates: [{ id: 21, name: 'edge-fw' }],
  };
  const vpnRoutes = (lang: 'en' | 'he') =>
    routes((m, url) => {
      if (m === 'GET' && url.startsWith('/api/auth/me'))
        return { status: 200, body: { user: { ...adminUser, language: lang } } };
      if (m === 'GET' && url.startsWith('/api/cloud/devices'))
        return { status: 200, body: page([vpnRow]) };
      return undefined;
    });

  it('en: the type, both tunnel addresses and the reason', async () => {
    mockAwsFetch(vpnRoutes('en'));
    render(
      <Wrap auth>
        <CloudTab settings={settings({ cloud_inventory_devices_enabled: true })} />
      </Wrap>,
    );
    const row = await screen.findByTestId('cloud-device-pending-8');
    expect(row.textContent).toContain('VPN connection');
    expect(row.textContent).toContain('198.51.100.10, 198.51.100.20');
    expect(row.textContent).toContain('Only the address matches');
    expect(row.textContent).toContain('vpn-0a1b2c3d4e5f60718');
  });

  it('he: the type is translated', async () => {
    mockAwsFetch(vpnRoutes('he'));
    await i18n.changeLanguage('he');
    render(
      <Wrap auth>
        <CloudTab settings={settings({ cloud_inventory_devices_enabled: true })} />
      </Wrap>,
    );
    const row = await screen.findByTestId('cloud-device-pending-8');
    expect(row.textContent).toContain('חיבור VPN');
  });
});

describe('[1.11 cloud fixes] Cloud devices card', () => {
  it('B: a name-only match (one candidate) says "Only the name matches", not "Several"', async () => {
    const one: CloudDevice = { ...pendingRow, id: 8, candidates: [{ id: 11, name: 'web-1' }] };
    mockAwsFetch(
      routes((m, url) =>
        m === 'GET' && url.startsWith('/api/cloud/devices?link=pending')
          ? { status: 200, body: page([pendingRow, one]) }
          : undefined,
      ),
    );
    render(
      <Wrap auth>
        <CloudTab settings={settings({ cloud_inventory_devices_enabled: true })} />
      </Wrap>,
    );
    const row = await screen.findByTestId('cloud-device-pending-8');
    expect(row.querySelector('[data-reason]')!.getAttribute('data-reason')).toBe('name_only');
    expect(row.textContent).toContain('Only the name matches');
    expect(row.textContent).not.toContain('Several devices match');
    const two = screen.getByTestId('cloud-device-pending-7');
    expect(two.textContent).toContain('Several devices match');
  });

  it('C: while the inventory refreshes the card says so, then when the next refresh is due', async () => {
    let busy = true;
    const acct = (b: boolean) => ({
      id: 1,
      account_id: '111122223333',
      name: 'Prod',
      enabled: true,
      running: b,
      queued: false,
      last_refresh: '2026-12-31T10:00:00Z',
      next_refresh: '2026-12-31T10:15:00Z',
      status: {},
    });
    const calls = mockAwsFetch(
      routes((m, url) =>
        m === 'GET' && url === '/api/cloud/status'
          ? { status: 200, body: { running: busy, counts: {}, accounts: [acct(busy)] } }
          : undefined,
      ),
    );
    render(
      <Wrap auth>
        <CloudTab settings={settings({ cloud_inventory_devices_enabled: true })} />
      </Wrap>,
    );
    const line = await screen.findByTestId('cloud-devices-refresh');
    expect(line.getAttribute('data-state')).toBe('refreshing');
    expect(line.textContent).toContain('Refreshing the inventory');
    busy = false;
    const n = calls.filter((c) => c.url.startsWith('/api/cloud/devices')).length;
    await waitFor(
      () =>
        expect(screen.getByTestId('cloud-devices-refresh').getAttribute('data-state')).toBe('idle'),
      { timeout: 15_000 },
    );
    expect(screen.getByTestId('cloud-devices-refresh').textContent).toContain(
      'Next inventory refresh',
    );
    // the refresh ended: the lists are read again
    await waitFor(() =>
      expect(calls.filter((c) => c.url.startsWith('/api/cloud/devices')).length).toBeGreaterThan(n),
    );
  }, 20_000);

  it('C: a refresh that began and ended between two status reads still rereads the lists', async () => {
    let last = '2026-12-31T10:00:00Z';
    const acct = () => ({
      id: 1,
      account_id: '111122223333',
      name: 'Prod',
      enabled: true,
      running: false,
      queued: false,
      last_refresh: last,
      next_refresh: '2026-12-31T10:15:00Z',
      status: {},
    });
    const calls = mockAwsFetch(
      routes((m, url) =>
        m === 'GET' && url === '/api/cloud/status'
          ? { status: 200, body: { running: false, counts: {}, accounts: [acct()] } }
          : m === 'PUT' && url === '/api/settings'
            ? { status: 200, body: settings({ cloud_inventory_devices_enabled: true }) }
            : undefined,
      ),
    );
    render(
      <Wrap auth>
        <CloudTab settings={settings({ cloud_inventory_devices_enabled: true })} />
      </Wrap>,
    );
    const line = await screen.findByTestId('cloud-devices-refresh');
    expect(line.getAttribute('data-state')).toBe('idle');
    await waitFor(() =>
      expect(calls.filter((c) => c.url.startsWith('/api/cloud/devices')).length).toBeGreaterThan(0),
    );
    const n = calls.filter((c) => c.url.startsWith('/api/cloud/devices')).length;
    // the refresh ran and ended unseen; Save rereads the status (never busy in between)
    last = '2026-12-31T10:00:07Z';
    fireEvent.click(
      within(screen.getByTestId('cloud-devices-card')).getByRole('button', { name: 'Save' }),
    );
    await waitFor(() =>
      expect(calls.filter((c) => c.url.startsWith('/api/cloud/devices')).length).toBeGreaterThan(n),
    );
  });

  it('C: the setting OFF → no refresh line', async () => {
    mockAwsFetch(routes());
    render(
      <Wrap auth>
        <CloudTab settings={settings()} />
      </Wrap>,
    );
    await screen.findByTestId('cloud-device-pending-7');
    expect(screen.queryByTestId('cloud-devices-refresh')).toBeNull();
  });

  it('he: the new reason and the refresh line are translated', async () => {
    const one: CloudDevice = { ...pendingRow, id: 8, candidates: [{ id: 11, name: 'web-1' }] };
    mockAwsFetch(
      routes((m, url) => {
        if (m === 'GET' && url.startsWith('/api/auth/me'))
          return { status: 200, body: { user: { ...adminUser, language: 'he' } } };
        if (m === 'GET' && url.startsWith('/api/cloud/devices?link=pending'))
          return { status: 200, body: page([one]) };
        if (m === 'GET' && url === '/api/cloud/status')
          return { status: 200, body: { running: true, counts: {}, accounts: [] } };
        return undefined;
      }),
    );
    await i18n.changeLanguage('he');
    render(
      <Wrap auth>
        <CloudTab settings={settings({ cloud_inventory_devices_enabled: true })} />
      </Wrap>,
    );
    expect(await screen.findByText('רק השם תואם')).toBeTruthy();
    expect((await screen.findByTestId('cloud-devices-refresh')).textContent).toContain(
      'המלאי מתרענן',
    );
  });
});
