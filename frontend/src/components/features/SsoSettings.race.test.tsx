// Stale-closure race: Save right after the stored SSO settings appear must send what the form shows.
import { afterEach, beforeAll, describe, expect, it, vi } from 'vitest';
import { render, screen, waitFor } from '@testing-library/react';
import i18n from '../../i18n';
import type { Settings } from '../../api/types';
import type { KerberosSettings, OidcSettings } from '../../api/types3';
import { clickWhenReady, RaceProbe, stubFetch, valueOf } from '../../test/mutationRace';
import { Wrap } from '../../test/v13';
import { SsoTab } from './SsoSettings';

beforeAll(async () => {
  await i18n.changeLanguage('en');
});
afterEach(() => vi.unstubAllGlobals());

const settings = {
  feature_sso_kerberos_enabled: false,
  feature_sso_oidc_enabled: false,
  feature_ldap_enabled: true,
} as unknown as Settings;

const kerberos: KerberosSettings = {
  realms: ['CORP.EXAMPLE'],
  auto_login: false,
  keytab_set: false,
  keytab_uploaded_at: null,
  keytab_entries: [],
  warnings: [],
  platform_supported: true,
  state: 'disabled',
  error: null,
};

const oidc: OidcSettings = {
  tenant_id: '11111111-2222-3333-4444-555555555555',
  client_id: 'aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee',
  client_secret: null,
  client_secret_set: true,
  client_secret_expires_at: '2027-06-30T00:00:00Z',
  role_source: 'groups',
  admin_values: ['netmon-admins'],
  viewer_values: ['netmon-viewers'],
  button_label: 'Corporate login',
  redirect_uri: 'https://netmon.example/api/auth/oidc/callback',
};

/** `late`: the card whose stored settings load later (its result must not coincide with the other). */
function setup(late: 'kerberos' | 'oidc') {
  const calls = stubFetch((method, url, body) => {
    const delayMs = method === 'GET' && url === `/api/sso/${late}` ? 300 : 0;
    if (url === '/api/sso/kerberos')
      return {
        status: 200,
        body: method === 'PUT' ? { ...kerberos, ...(body as object) } : kerberos,
        delayMs,
      };
    if (url === '/api/sso/oidc')
      return {
        status: 200,
        body: method === 'PUT' ? { ...oidc, ...(body as object) } : oidc,
        delayMs,
      };
    return undefined;
  });
  render(
    <Wrap>
      <RaceProbe>
        <SsoTab settings={settings} />
      </RaceProbe>
    </Wrap>,
  );
  return calls;
}

const submitOf = (el: Element | null) =>
  (el?.closest('form')?.querySelector('button[type="submit"]') as HTMLElement | null) ?? null;

describe('SSO settings: Save straight after load sends the loaded values', () => {
  it('Kerberos keeps the realms and the auto-login choice', async () => {
    const calls = setup('oidc');
    const realms = () => screen.queryByDisplayValue('CORP.EXAMPLE');
    await clickWhenReady(
      () => valueOf(realms()) === 'CORP.EXAMPLE',
      () => submitOf(realms()),
    );
    await waitFor(() => expect(calls.some((c) => c.method === 'PUT')).toBe(true));
    const put = calls.find((c) => c.method === 'PUT')!;
    expect(put.url).toBe('/api/sso/kerberos');
    expect(put.body).toEqual({ realms: ['CORP.EXAMPLE'], auto_login: false });
  });

  it('OIDC keeps tenant, client, role source and role values', async () => {
    const calls = setup('kerberos');
    const tenant = () => screen.queryByDisplayValue(oidc.tenant_id);
    await clickWhenReady(
      () => valueOf(tenant()) === oidc.tenant_id,
      () => submitOf(tenant()),
    );
    await waitFor(() => expect(calls.some((c) => c.method === 'PUT')).toBe(true));
    const put = calls.find((c) => c.method === 'PUT')!;
    expect(put.url).toBe('/api/sso/oidc');
    expect(put.body).toEqual({
      tenant_id: oidc.tenant_id,
      client_id: oidc.client_id,
      client_secret_expires_at: '2027-06-30',
      role_source: 'groups',
      admin_values: ['netmon-admins'],
      viewer_values: ['netmon-viewers'],
      button_label: 'Corporate login',
    });
  });
});
