// [dash-D1] D1-F12: the "Infrastructure and dashboards" switches in Settings › Features.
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
      'infra_servers',
      'infra_virtualization',
      'infra_storage',
      'infra_hardware',
      'infra_applications',
      // [infra-S6] option B
      'infra_mgmt_cmdlets',
      // [1.10] AWS inventory
      'aws_inventory',
      // [idea-S4] connection health
      'connection_health',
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
    ).toEqual({ ...off, dashboards: true, infra_storage: true });
  });

  it('every switch OFF by default; a switch PUTs its key', async () => {
    const calls = setup((b) => ({ status: 200, body: { ...(b as object) } }));
    render(
      <DashWrap>
        <InfraFeatureSection settings={base} />
      </DashWrap>,
    );
    expect(screen.getByText('Infrastructure and dashboards')).toBeInTheDocument();
    const sw = screen.getAllByRole('switch');
    expect(sw.map((s) => s.getAttribute('aria-label'))).toEqual([
      'Dashboards',
      'User teams',
      'Servers',
      'Virtualization',
      'Storage',
      'Server hardware',
      'Applications',
      'Exchange management cmdlets',
      'AWS inventory',
      'Connection health',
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
    expect(screen.getByText('תשתיות ולוחות מחוונים')).toBeInTheDocument();
    expect(screen.getAllByRole('switch').map((s) => s.getAttribute('aria-label'))).toEqual([
      'לוחות מחוונים',
      'צוותי משתמשים',
      'שרתים',
      'וירטואליזציה',
      'אחסון',
      'חומרת שרתים',
      'יישומים',
      'פקודות ניהול של Exchange',
      'מלאי AWS',
      'בריאות החיבורים',
    ]);
  });

  it('[infra-S6] cmdlets sit under Applications: disabled and OFF while it is OFF, with the reason; enabled with it', async () => {
    const calls = setup((b) => ({ status: 200, body: { ...(b as object) } }));
    const sw = (name: string) => screen.getByRole('switch', { name }) as HTMLButtonElement;
    const v = render(
      <DashWrap>
        <InfraFeatureSection
          settings={{ feature_infra_mgmt_cmdlets_enabled: true } as unknown as Settings}
        />
      </DashWrap>,
    );
    const row = document.querySelector('[data-feature="infra_mgmt_cmdlets"]') as HTMLElement;
    expect(row).toHaveAttribute('data-parent', 'infra_applications');
    // stored ON, but Applications is OFF: shown OFF and disabled, with the reason
    expect(sw('Exchange management cmdlets')).toHaveAttribute('aria-checked', 'false');
    expect(sw('Exchange management cmdlets').disabled).toBe(true);
    // stored ON: said as inactive (it resumes with Applications)
    expect(within(row).getByTestId('feature-needs')).toHaveTextContent(
      'Inactive — requires Applications monitoring.',
    );
    v.unmount();
    render(
      <DashWrap>
        <InfraFeatureSection
          settings={{ feature_infra_applications_enabled: true } as unknown as Settings}
        />
      </DashWrap>,
    );
    expect(sw('Exchange management cmdlets').disabled).toBe(false);
    expect(screen.queryByTestId('feature-needs')).toBeNull();
    fireEvent.click(sw('Exchange management cmdlets'));
    await waitFor(() => expect(calls.some((c) => c.method === 'PUT')).toBe(true));
    expect(calls.find((c) => c.method === 'PUT')!.body).toEqual({
      feature_infra_mgmt_cmdlets_enabled: true,
    });
  });

  it.each(['en', 'he'] as const)(
    '[infra-S6] stored ON while Applications is OFF: "inactive — requires Applications" (%s)',
    async (lang) => {
      await i18n.changeLanguage(lang);
      setup(() => ({ status: 200, body: {} }));
      render(
        <DashWrap>
          <InfraFeatureSection
            settings={{ feature_infra_mgmt_cmdlets_enabled: true } as unknown as Settings}
          />
        </DashWrap>,
      );
      const n = screen.getByTestId('feature-needs');
      expect(n).toHaveAttribute('data-inactive', 'true');
      expect(n.textContent).toBe(
        i18n.t('infra.features.inactive', {
          lng: lang,
          name: i18n.t('infra.features.name.infra_applications', { lng: lang }),
        }),
      );
      expect(n.textContent).toMatch(
        lang === 'en' ? /^Inactive — requires Applications/ : /^לא פעיל — דורש/,
      );
      await i18n.changeLanguage('en');
    },
  );

  it('[infra-S6] turning Applications OFF asks first only while cmdlets are stored ON; the toast says it after the save', async () => {
    // cmdlets not stored ON: no confirm, a direct PUT
    let calls = setup((b) => ({ status: 200, body: { ...(b as object) } }));
    const v = render(
      <DashWrap>
        <InfraFeatureSection
          settings={{ feature_infra_applications_enabled: true } as unknown as Settings}
        />
      </DashWrap>,
    );
    fireEvent.click(screen.getByRole('switch', { name: 'Applications' }));
    await waitFor(() => expect(calls.some((c) => c.method === 'PUT')).toBe(true));
    expect(screen.queryByText(/resumes automatically/)).toBeNull();
    v.unmount();
    vi.unstubAllGlobals();
    // stored ON: the confirm says it plainly; nothing is sent before it
    calls = setup((b) => ({ status: 200, body: { ...(b as object) } }));
    render(
      <DashWrap>
        <InfraFeatureSection
          settings={
            {
              feature_infra_applications_enabled: true,
              feature_infra_mgmt_cmdlets_enabled: true,
            } as unknown as Settings
          }
        />
      </DashWrap>,
    );
    fireEvent.click(screen.getByRole('switch', { name: 'Applications' }));
    const dlg = await screen.findByRole('dialog');
    expect(dlg).toHaveTextContent(
      'Exchange management cmdlets is on and needs Applications: it stops now and resumes automatically when Applications is turned back on.',
    );
    expect(calls.some((c) => c.method === 'PUT')).toBe(false);
    fireEvent.click(within(dlg).getByRole('button', { name: 'Turn off' }));
    await waitFor(() => expect(calls.some((c) => c.method === 'PUT')).toBe(true));
    expect(calls.find((c) => c.method === 'PUT')!.body).toEqual({
      feature_infra_applications_enabled: false,
    });
    // after the save: the same text as a toast (from the saved values, no server notice)
    await waitFor(() =>
      expect(
        screen.getAllByText(/resumes automatically when Applications is turned back on/).length,
      ).toBeGreaterThan(0),
    );
  });
});
