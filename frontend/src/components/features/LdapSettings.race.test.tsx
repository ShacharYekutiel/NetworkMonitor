// Stale-closure race: "Test user" right after the stored AD settings changed must test the values
// the form shows.
import { afterEach, beforeAll, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import i18n from '../../i18n';
import type { LdapSettings, Settings } from '../../api/types';
import { clickWhenReady, RaceProbe, stubFetch, swappable, valueOf } from '../../test/mutationRace';
import { Wrap } from '../../test/v13';
import { LdapCard } from './LdapSettings';

beforeAll(async () => {
  await i18n.changeLanguage('en');
});
afterEach(() => vi.unstubAllGlobals());

const ldap = (domain: string): LdapSettings => ({
  servers: [`dc1.${domain}`],
  security: 'ldaps',
  tls_verify: true,
  domain,
  netbios_domain: domain.split('.')[0].toUpperCase(),
  base_dn: '',
  bind_dn: `svc-netmon@${domain}`,
  bind_password: null,
  bind_password_set: true,
  bind_password_unreadable: false,
  admin_group_dn: '',
  viewer_group_dn: '',
  timeout_s: 5,
});
const settings = (domain: string) =>
  ({ feature_ldap_enabled: true, ldap: ldap(domain) }) as unknown as Settings;

describe('AD settings: Test user after the stored settings changed', () => {
  it('tests the settings the form shows, not the previous ones', async () => {
    const calls = stubFetch((method, url) =>
      method === 'POST' && url === '/api/ldap/test-user'
        ? {
            status: 200,
            body: { ok: false, reason: 'not_found', steps: [], user: null, role: null },
          }
        : undefined,
    );
    const { Host, swap } = swappable(settings('old.example'));
    render(
      <Wrap>
        <RaceProbe>
          <Host render={(s) => <LdapCard settings={s} />} />
        </RaceProbe>
      </Wrap>,
    );
    fireEvent.change(screen.getByPlaceholderText('EXAMPLE\\jdoe'), {
      target: { value: 'jdoe' },
    });
    const form = screen.getByPlaceholderText('EXAMPLE\\jdoe').closest('form')!;
    fireEvent.change(form.querySelector('input[type="password"]')!, {
      target: { value: 'user-pw' },
    });
    // the stored settings change (a refetch, another administrator's save)
    const clicked = clickWhenReady(
      () => valueOf(screen.queryByPlaceholderText('example.net')) === 'new.example',
      () => form.querySelector('button[type="submit"]'),
    );
    swap(settings('new.example'));
    await clicked;
    await waitFor(() => expect(calls.some((c) => c.url === '/api/ldap/test-user')).toBe(true));
    const body = calls.find((c) => c.url === '/api/ldap/test-user')!.body as {
      username: string;
      password: string;
      ldap: { domain: string; servers: string[] };
    };
    expect(body.username).toBe('jdoe');
    expect(body.password).toBe('user-pw');
    expect(body.ldap.domain).toBe('new.example');
    expect(body.ldap.servers).toEqual(['dc1.new.example']);
  });
});
