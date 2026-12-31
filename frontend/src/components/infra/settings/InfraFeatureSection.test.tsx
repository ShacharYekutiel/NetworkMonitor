// [dash-D1] D1-F12: the "Dashboards, cloud and server collectors" switches in Settings › Features.
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import i18n from '../../../i18n';
import type { Settings } from '../../../api/types';
import { mockFetch } from '../../../test/v13';
import { DashWrap, dashRoutes } from '../../../test/dash';
import { INFRA_FEATURE_NAMES, infraFeaturesFromSettings } from '../../../lib/infraFeatures';
import { FEATURE_NAMES } from '../../../api/types';
import { InfraFeatureSection } from './InfraFeatureSection';

beforeEach(async () => {
  await i18n.changeLanguage('en');
});
afterEach(() => vi.unstubAllGlobals());

const base = {} as Settings;

function setup(saved: (b: unknown) => { status: number; body?: unknown }) {
  return mockFetch(
    dashRoutes({}, (m, url, body) =>
      m === 'PUT' && url === '/api/settings' ? saved(body) : undefined,
    ),
  );
}

describe('[dash-D1] infra feature switches', () => {
  it('its own list; never in the network FEATURE_NAMES', () => {
    expect([...INFRA_FEATURE_NAMES]).toEqual([
      'dashboards',
      'user_teams',
      // [1.11 stage D] the five area switches and the cmdlets switch are removed
      // [1.10] AWS inventory
      'cloud_inventory',
      // [1.11 stage E] the server and hardware collectors: a parent and four nested switches
      'server_collectors',
      'hyperv',
      'linux_ssh',
      'redfish',
      'ipmi',
    ]);
    for (const n of INFRA_FEATURE_NAMES) expect(FEATURE_NAMES as string[]).not.toContain(n);
    const off = Object.fromEntries(INFRA_FEATURE_NAMES.map((n) => [n, false]));
    expect(infraFeaturesFromSettings({})).toEqual(off);
    // the legacy key of the former Microsoft Teams channel toggle is never read
    expect(infraFeaturesFromSettings({ feature_teams_enabled: true })).toEqual(off);
    expect(
      infraFeaturesFromSettings({
        feature_dashboards_enabled: true,
        feature_user_teams_enabled: 'yes',
        feature_infra_storage_enabled: true,
      }),
    ).toEqual({ ...off, dashboards: true });
  });

  it('every switch OFF by default; a switch PUTs its key', async () => {
    const calls = setup((b) => ({ status: 200, body: { ...(b as object) } }));
    render(
      <DashWrap>
        <InfraFeatureSection settings={base} />
      </DashWrap>,
    );
    expect(screen.getByText('Dashboards, cloud and server collectors')).toBeInTheDocument();
    const sw = screen.getAllByRole('switch');
    expect(sw.map((s) => s.getAttribute('aria-label'))).toEqual([
      'Dashboards',
      'User teams',
      'Cloud inventory',
      'Server and hardware collectors',
      'Hyper-V',
      'Linux over SSH',
      'Redfish',
      'IPMI',
    ]);
    expect(sw.every((s) => s.getAttribute('aria-checked') === 'false')).toBe(true);
    fireEvent.click(sw[0]);
    await waitFor(() => expect(calls.some((c) => c.method === 'PUT')).toBe(true));
    expect(calls.find((c) => c.method === 'PUT')!.body).toEqual({
      feature_dashboards_enabled: true,
    });
  });

  it('shows the stored state; turning off PUTs false; an error is shown on the row', async () => {
    const calls = setup(() => ({
      status: 422,
      body: { error: { code: 'validation_error', message: 'nope', details: null } },
    }));
    render(
      <DashWrap>
        <InfraFeatureSection
          settings={{ feature_user_teams_enabled: true } as unknown as Settings}
        />
      </DashWrap>,
    );
    const row = document.querySelector('[data-feature="user_teams"]') as HTMLElement;
    const sw = within(row).getByRole('switch');
    expect(sw.getAttribute('aria-checked')).toBe('true');
    fireEvent.click(sw);
    await waitFor(() => expect(within(row).getByRole('alert')).toBeInTheDocument());
    expect(calls.find((c) => c.method === 'PUT')!.body).toEqual({
      feature_user_teams_enabled: false,
    });
  });

  it('in Hebrew', async () => {
    await i18n.changeLanguage('he');
    setup((b) => ({ status: 200, body: b }));
    render(
      <DashWrap>
        <InfraFeatureSection settings={base} />
      </DashWrap>,
    );
    expect(screen.getByText('לוחות מחוונים, ענן ואוספי שרתים')).toBeInTheDocument();
    expect(screen.getAllByRole('switch').map((s) => s.getAttribute('aria-label'))).toEqual([
      'לוחות מחוונים',
      'צוותי משתמשים',
      'מלאי ענן',
      'אוספי שרתים וחומרה',
      'Hyper-V דרך WinRM',
      'Linux דרך SSH',
      'חומרה דרך Redfish',
      'חומרה דרך IPMI',
    ]);
  });

  it('[1.11 stage E] the four collector switches are disabled while their parent is OFF', () => {
    setup((b) => ({ status: 200, body: b }));
    const { unmount } = render(
      <DashWrap>
        <InfraFeatureSection settings={base} />
      </DashWrap>,
    );
    const sw = (n: string) =>
      within(document.querySelector(`[data-feature="${n}"]`) as HTMLElement).getByRole('switch');
    expect(sw('server_collectors')).not.toBeDisabled();
    for (const n of ['hyperv', 'linux_ssh', 'redfish', 'ipmi']) expect(sw(n)).toBeDisabled();
    unmount();
    render(
      <DashWrap>
        <InfraFeatureSection
          settings={{ feature_server_collectors_enabled: true } as unknown as Settings}
        />
      </DashWrap>,
    );
    for (const n of ['hyperv', 'linux_ssh', 'redfish', 'ipmi']) {
      expect(sw(n)).not.toBeDisabled();
      expect(sw(n).getAttribute('aria-checked')).toBe('false');
    }
  });
});
