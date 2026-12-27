// [1.11 stage D] the 8 protections of Settings › Features (api.md § [1.11 stage D] "Protections (8)"):
// read from GET /api/infra/protections, shown while infrastructure is in use; the merged ones name the
// 1.10 switches they replace and the areas they cover; an exception kept from 1.10 makes the row
// "On, with exceptions" (never plainly "On") and an admin ends it after a confirmation (DELETE).
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import i18n from '../../../i18n';
import type { Settings } from '../../../api/types';
import type { Protection, Protections } from '../../../api/fewerToggles';
import { mockFetch } from '../../../test/v13';
import { DashWrap, dashRoutes } from '../../../test/dash';
import { InfraFeatureSection } from './InfraFeatureSection';
import { protectionState } from './InfraProtections';

const P = (key: string, value: boolean, extra: Partial<Protection> = {}): Protection => ({
  key,
  value,
  default: value,
  merged_from: [],
  areas: [],
  exceptions: [],
  ...extra,
});
const ITEMS = (): Protection[] => [
  P('infra_user_sql_allowed', false),
  P('templates_auto_upgrade', false),
  P('infra_auth_backoff_enabled', true),
  P('infra_unknown_on_collection_failure', true),
  P('infra_maintenance_follows_host', true),
  P('infra_block_excess_privileges', true, {
    merged_from: [
      'infra_vsphere_block_excess_privileges',
      'infra_storage_block_excess_privileges',
      'infra_winrm_block_excess_privileges',
      'infra_sql_block_excess_privileges',
      'infra_mgmt_cmdlets_block_excess',
    ],
    areas: ['vsphere', 'storage', 'winrm', 'sql', 'exchange_cmdlets'],
    exceptions: [
      {
        area: 'storage',
        from_key: 'infra_storage_block_excess_privileges',
        since: '2026-12-27T10:00:00Z',
      },
    ],
  }),
  P('infra_encrypted_transport_only', true, {
    merged_from: ['infra_winrm_https_only', 'infra_exchange_psrp_https_only'],
    areas: ['winrm', 'exchange_psrp'],
  }),
  P('infra_ntlm_allowed', false),
];

function setup({
  inUse = true,
  role = 'admin' as 'admin' | 'viewer',
  lang = 'en' as 'en' | 'he',
} = {}) {
  let items = ITEMS();
  return mockFetch(
    dashRoutes({ role, lang }, (m, url, body) => {
      if (m === 'GET' && url.startsWith('/api/sensor-types'))
        return {
          status: 200,
          body: {
            items: inUse
              ? [{ type: 'ping' }, { type: 'infra_query', binding_only: true }]
              : [{ type: 'ping' }],
          },
        };
      if (m === 'GET' && url === '/api/infra/protections')
        return { status: 200, body: { items } satisfies Protections };
      if (m === 'DELETE' && url.startsWith('/api/infra/protections/')) {
        items = items.map((p) => (url.includes(`/${p.key}/`) ? { ...p, exceptions: [] } : p));
        return { status: 200, body: { items } };
      }
      if (m === 'PUT' && url === '/api/settings') return { status: 200, body: body as object };
      return undefined;
    }),
  );
}
const show = (s: object = {}) =>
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

describe('[1.11 stage D] protections', () => {
  it('the state word: off, on, on with exceptions', () => {
    expect(protectionState({ value: false, exceptions: [] })).toBe('off');
    expect(protectionState({ value: true, exceptions: [] })).toBe('on');
    expect(
      protectionState({ value: true, exceptions: [{ area: 'sql', from_key: 'x', since: null }] }),
    ).toBe('partial');
  });

  it('hidden while infrastructure is not in use (a network-only install)', async () => {
    const calls = setup({ inUse: false });
    show({ feature_dashboards_enabled: true });
    await waitFor(() =>
      expect(calls.some((c) => c.url.startsWith('/api/sensor-types'))).toBe(true),
    );
    expect(screen.queryByTestId('infra-protections')).toBeNull();
    expect(calls.some((c) => c.url === '/api/infra/protections')).toBe(false);
  });

  it('in use: the 8 rows in order; no area switch; the merged rows name what they replace', async () => {
    setup();
    show();
    const sec = await screen.findByTestId('infra-protections');
    await waitFor(() => expect(sec.querySelectorAll('[data-protection]').length).toBe(8));
    expect(
      [...sec.querySelectorAll('[data-protection]')].map((r) => r.getAttribute('data-protection')),
    ).toEqual(ITEMS().map((p) => p.key));
    expect(within(sec).getAllByRole('switch')).toHaveLength(8);
    expect(document.querySelector('[data-feature^="infra_"]')).toBeNull();
    const merged = row('infra_block_excess_privileges');
    expect(within(merged).getByTestId('protection-merged').textContent).toContain(
      'Block over-privileged vCenter accounts',
    );
    expect(within(merged).getByTestId('protection-areas').textContent).toContain('SQL Server');
    expect(row('infra_encrypted_transport_only').textContent).toContain('WinRM over HTTPS only');
  });

  it('an exception: "On, with exceptions", never plain "On"; ending it asks, then DELETE once', async () => {
    const calls = setup();
    show();
    await screen.findByTestId('protection-exceptions');
    const r = row('infra_block_excess_privileges');
    expect(r.getAttribute('data-state')).toBe('partial');
    expect(within(r).getByTestId('protection-state').textContent).toBe('On, with exceptions');
    expect(within(r).getByTestId('protection-exception').textContent).toContain('Storage');
    fireEvent.click(within(r).getByTestId('protection-end'));
    const dlg = await screen.findByRole('dialog');
    expect(dlg.textContent).toContain('cannot be undone');
    fireEvent.click(within(dlg).getByRole('button', { name: 'End exception' }));
    await waitFor(() =>
      expect(row('infra_block_excess_privileges').getAttribute('data-state')).toBe('on'),
    );
    const del = calls.filter((c) => c.method === 'DELETE');
    expect(del.map((c) => c.url)).toEqual([
      '/api/infra/protections/infra_block_excess_privileges/exceptions/storage',
    ]);
  });

  it('user SQL: confirmation with the warning, then PUT; the others PUT at once', async () => {
    const calls = setup();
    show();
    await waitFor(() => expect(row('infra_user_sql_allowed')).toBeTruthy());
    fireEvent.click(within(row('infra_user_sql_allowed')).getByRole('switch'));
    const dlg = await screen.findByRole('dialog');
    expect(dlg.textContent).toContain('that check is not a guarantee');
    fireEvent.click(within(dlg).getByRole('button', { name: 'Allow user SQL' }));
    await waitFor(() => expect(calls.some((c) => c.method === 'PUT')).toBe(true));
    expect(calls.find((c) => c.method === 'PUT')!.body).toEqual({ infra_user_sql_allowed: true });
    fireEvent.click(within(row('infra_encrypted_transport_only')).getByRole('switch'));
    await waitFor(() => expect(calls.filter((c) => c.method === 'PUT')).toHaveLength(2));
    expect(calls.filter((c) => c.method === 'PUT')[1].body).toEqual({
      infra_encrypted_transport_only: false,
    });
  });

  it('a viewer sees the state, no end button and no live switch (he)', async () => {
    await i18n.changeLanguage('he');
    setup({ role: 'viewer', lang: 'he' });
    show();
    await screen.findByTestId('protection-exceptions');
    expect(screen.queryByTestId('protection-end')).toBeNull();
    expect(
      within(row('infra_block_excess_privileges')).getByTestId('protection-state').textContent,
    ).toBe('פעיל, עם חריגים');
  });
});
