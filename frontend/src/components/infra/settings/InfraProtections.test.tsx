// [infra-F0] IT-X4: the "Protections" switches of the infrastructure section of Settings › Features.
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import i18n from '../../../i18n';
import type { Settings } from '../../../api/types';
import { mockFetch } from '../../../test/v13';
import { DashWrap, dashRoutes } from '../../../test/dash';
import { InfraFeatureSection } from './InfraFeatureSection';
import { protectionValues } from './InfraProtections';

function setup(lang: 'en' | 'he' = 'en') {
  return mockFetch(
    dashRoutes({ lang }, (m, url, body) =>
      m === 'PUT' && url === '/api/settings' ? { status: 200, body: body as object } : undefined,
    ),
  );
}
const show = (s: object) =>
  render(
    <DashWrap>
      <InfraFeatureSection settings={s as Settings} />
    </DashWrap>,
  );
const row = (key: string) => document.querySelector(`[data-protection="${key}"]`) as HTMLElement;

beforeEach(async () => {
  await i18n.changeLanguage('en');
});
afterEach(() => vi.unstubAllGlobals());

describe('[infra-F0] IT-X4 protections', () => {
  it('hidden while every infra_* area is OFF (dashboards / user teams do not count)', () => {
    setup();
    show({ feature_dashboards_enabled: true, feature_user_teams_enabled: true });
    expect(screen.queryByTestId('infra-protections')).toBeNull();
  });

  it('shown with an area ON; defaults: user SQL off, auto-upgrade off, back-off on, unknown on', () => {
    setup();
    expect(protectionValues({})).toEqual({
      infra_user_sql_allowed: false,
      templates_auto_upgrade: false,
      infra_auth_backoff_enabled: true,
      infra_unknown_on_collection_failure: true,
    });
    show({ feature_infra_storage_enabled: true });
    const sec = screen.getByTestId('infra-protections');
    expect(within(sec).getByText('Protections')).toBeTruthy();
    expect(within(sec).getAllByRole('switch').map((s) => s.getAttribute('aria-checked'))).toEqual([
      'false',
      'false',
      'true',
      'true',
    ]);
  });

  it('user SQL: confirmation with the warning, then PUT; cancel writes nothing', async () => {
    const calls = setup();
    show({ feature_infra_applications_enabled: true });
    fireEvent.click(within(row('infra_user_sql_allowed')).getByRole('switch'));
    const dlg = await screen.findByRole('dialog');
    expect(dlg.textContent).toContain('that check is not a guarantee');
    fireEvent.click(within(dlg).getByRole('button', { name: /cancel/i }));
    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull());
    expect(calls.some((c) => c.method === 'PUT')).toBe(false);
    fireEvent.click(within(row('infra_user_sql_allowed')).getByRole('switch'));
    fireEvent.click(within(await screen.findByRole('dialog')).getByRole('button', { name: 'Allow user SQL' }));
    await waitFor(() => expect(calls.some((c) => c.method === 'PUT')).toBe(true));
    expect(calls.find((c) => c.method === 'PUT')!.body).toEqual({ infra_user_sql_allowed: true });
  });

  it('the other switches PUT at once (no confirmation)', async () => {
    const calls = setup();
    show({ feature_infra_servers_enabled: true });
    fireEvent.click(within(row('infra_auth_backoff_enabled')).getByRole('switch'));
    await waitFor(() => expect(calls.some((c) => c.method === 'PUT')).toBe(true));
    expect(calls.find((c) => c.method === 'PUT')!.body).toEqual({ infra_auth_backoff_enabled: false });
    expect(screen.queryByRole('dialog')).toBeNull();
  });

  it('Hebrew texts', async () => {
    setup('he');
    await i18n.changeLanguage('he');
    show({ feature_infra_servers_enabled: true });
    const sec = screen.getByTestId('infra-protections');
    expect(within(sec).getByText('הגנות')).toBeTruthy();
    expect(row('infra_user_sql_allowed').textContent).toContain('הבדיקה אינה ערובה');
  });
});
