// [1.11 stage G] "Add devices" in one place (dup 6): the ways offered by feature state, the one device
// form opened from the card, and the AD import opened from it; network-only = one device + scan.
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import i18n from '../../i18n';
import { mockFetch } from '../../test/v13';
import { DashWrap, dashRoutes, stubViewport } from '../../test/dash';
import { AddDevicesCard, addDeviceWays } from './AddDevicesCard';

function setup(features: Record<string, boolean>, lang: 'en' | 'he' = 'en') {
  const base = dashRoutes({ lang }, (_m, url) => {
    if (url === '/api/discovery/ad-import/sources')
      return {
        status: 200,
        body: {
          login_settings: {
            available: false,
            reason: 'not_configured',
            domain: null,
            servers: [],
            servers_from_dns: false,
            security: 'ldaps',
            tls_verify: true,
          },
          ldap_profiles: [],
        },
      }; // fmt: skip
    return undefined;
  });
  return mockFetch((m, url, body) =>
    url.startsWith('/api/settings/public')
      ? { status: 200, body: { default_language: lang, features } }
      : base(m, url, body),
  );
}
const show = () =>
  render(
    <DashWrap>
      <AddDevicesCard />
    </DashWrap>,
  );

beforeEach(async () => {
  stubViewport(1280);
  await i18n.changeLanguage('en');
});
afterEach(async () => {
  vi.unstubAllGlobals();
  await i18n.changeLanguage('en');
});

describe('[1.11 stage G] Add devices', () => {
  it('pure: one device and scan always; AD import for an admin while servers are in use; VMs; new devices', () => {
    const none = { admin: true, servers: false, vms: false, newDevices: false };
    expect(addDeviceWays(none)).toEqual(['device', 'scan']);
    expect(addDeviceWays({ ...none, servers: true })).toEqual(['device', 'scan', 'ad']);
    expect(addDeviceWays({ ...none, admin: false, servers: true })).toEqual(['device', 'scan']);
    expect(addDeviceWays({ admin: true, servers: true, vms: true, newDevices: true })).toEqual([
      'device',
      'scan',
      'ad',
      'vms',
      'seen',
    ]); // fmt: skip
  });

  it('network only: one device and scan; no infrastructure request', async () => {
    const calls = setup({});
    show();
    await screen.findByTestId('add-devices-device-row');
    await waitFor(() =>
      expect(calls.some((c) => c.url.startsWith('/api/settings/public'))).toBe(true),
    );
    expect(screen.getByTestId('add-devices-scan-row')).toBeInTheDocument();
    for (const id of ['add-devices-ad-row', 'add-devices-vms-row', 'add-devices-seen-row'])
      expect(screen.queryByTestId(id)).toBeNull();
    expect(calls.some((c) => c.url.includes('ad-import'))).toBe(false);
  });

  it('new devices ON: the way to New devices', async () => {
    setup({ new_device_alerts: true });
    show();
    expect(await screen.findByTestId('add-devices-seen')).toHaveAttribute('href', '/new-devices');
  });

  it('one device opens the device form', async () => {
    setup({});
    show();
    fireEvent.click(await screen.findByTestId('add-devices-device'));
    expect(await screen.findByRole('dialog')).toBeInTheDocument();
  });

  it('he: the card in Hebrew', async () => {
    await i18n.changeLanguage('he');
    setup({}, 'he');
    show();
    expect(await screen.findByText('הוספת התקנים')).toBeInTheDocument();
    expect(screen.getByText('סריקת רשת')).toBeInTheDocument();
  });
});
