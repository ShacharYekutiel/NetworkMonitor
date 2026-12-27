// [infra-S6] S6-F1: the `ldap` and `psrp` credential kinds (architecture § IT.11.4; api.md
// § [infra-S6]), contract-mocked: required fields (ldap: login settings or own DCs / domain, not both,
// UPN, password, TLS only; psrp: UPN, password or keytab, HTTPS unless the protection is off), the
// write-only secrets, the profile kinds (ldap with infra_applications, psrp also infra_mgmt_cmdlets),
// the group / device sections with a save refused by a protection, the connection tests (device
// targets only, steps, the organisation, the commands as a privilege report, every reason in he / en,
// the NL-1 gate); he / en, phone.
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { MemoryRouter } from 'react-router';
import { useState, type ReactNode } from 'react';
import i18n from '../../../i18n';
import { AuthProvider } from '../../../hooks/auth';
import { ToastProvider } from '../../toast';
import { DeviceFormModal } from '../../EntityForms';
import { ProfileForm } from '../../profiles/ProfileForm';
import { adminUser, mockFetch, type Call } from '../../../test/v13';
import { stubViewport } from '../../../test/dash';
import type { NodeCredentialState } from '../../../api/infra';
import {
  LDAP_REASONS,
  PSRP_REASONS,
  type LdapCredentials,
  type PsrpCredentials,
} from '../../../api/infraExchange';
import type { Device } from '../../../api/types';
import { LdapFields, PsrpFields } from './ExchangeFields';
import { ExchangeTestDialog } from './ExchangeTestDialog';
import {
  ldapFormErrors,
  ldapFormFrom,
  ldapFormToInput,
  psrpFormErrors,
  psrpFormFrom,
  psrpFormToInput,
  type LdapForm,
  type PsrpForm,
} from './ldapForm';

const PIN = 'ab'.repeat(32);
const SECRET = 'Ex-Secret#4';
const ldapStored: LdapCredentials = {
  source: 'credential',
  hosts: ['dc01.example.test'],
  domain: null,
  security: 'ldaps',
  port: null,
  username: 'netmon-read@example.test',
  password: null,
  password_set: true,
  verify_tls: true,
  ca_pem: null,
  pinned_sha256: null,
};
const psrpStored: PsrpCredentials = {
  username: 'netmon-exch@example.test',
  password: null,
  password_set: true,
  keytab: null,
  keytab_set: false,
  realm: null,
  kdc: null,
  transport: 'https',
  port: null,
  verify_tls: true,
  ca_pem: null,
  pinned_sha256: null,
};
const dev = {
  id: 8,
  group_id: 1,
  name: 'exorg',
  host: 'exorg.example.test',
  description: '',
  enabled: true,
  snmp_credentials: null,
  effective_snmp_source: 'default',
  effective_snmp_group_id: null,
  sort_order: 0,
  status: 'up',
  status_counts: { up: 1, warning: 0, down: 0, paused: 0, unknown: 0, unreachable: 0, total: 1 },
  dependency: { mode: 'inherit', device_id: null },
  effective_dependency: null,
  in_maintenance: false,
  maintenance: null,
  identity: null,
  port_inventory: 'auto',
  arp_collect: 'auto',
  infra_kind: 'service',
  created_at: '2026-11-01T00:00:00Z',
  updated_at: '2026-11-01T00:00:00Z',
} as unknown as Device;
const nodeState = (kind: string, extra: Partial<NodeCredentialState> = {}) =>
  ({
    kind,
    mode: 'inherit',
    profile_id: null,
    profile_name: null,
    has_saved_manual: false,
    credentials: null,
    effective: {
      source: 'none',
      group_id: null,
      group_name: null,
      mode: null,
      profile_id: null,
      profile_name: null,
    },
    ...extra,
  }) as NodeCredentialState;
const BOTH = { infra_applications: true, infra_mgmt_cmdlets: true };

type Over = (
  m: string,
  url: string,
  body: unknown,
) => { status: number; body?: unknown } | undefined;
function routes(
  o: { features?: Record<string, boolean>; settings?: Record<string, unknown>; lang?: 'en' | 'he' },
  over?: Over,
) {
  const lang = o.lang ?? 'en';
  return (m: string, url: string, body: unknown) => {
    const x = over?.(m, url, body);
    if (x) return x;
    if (url.startsWith('/api/setup/status'))
      return { status: 200, body: { setup_required: false } };
    if (url.startsWith('/api/auth/me'))
      return { status: 200, body: { user: { ...adminUser, language: lang } } };
    if (url.startsWith('/api/settings/public'))
      return { status: 200, body: { default_language: lang, features: o.features ?? BOTH } };
    if (url === '/api/settings') return { status: 200, body: o.settings ?? {} };
    if (url === '/api/infra/kinds') return { status: 200, body: { items: [], capabilities: {} } };
    if (url.startsWith('/api/connection-profiles?'))
      return { status: 200, body: { items: [], total: 0, page: 1, page_size: 1000 } };
    if (/\/node-credentials$/.test(url) && m === 'GET')
      return {
        status: 200,
        body: {
          items: [nodeState('http_api'), nodeState('db'), nodeState('ldap'), nodeState('psrp')],
        },
      };
    if (url === '/api/devices/8' && m === 'PATCH') return { status: 200, body: dev };
    if (url.startsWith('/api/tree'))
      return {
        status: 200,
        body: {
          groups: [
            {
              id: 1,
              name: 'Exchange',
              children: [],
              devices: [
                { id: 8, name: 'exorg', host: 'exorg.example.test', status: 'up' },
                { id: 9, name: 'ex01', host: 'ex01.example.test', status: 'up' },
              ],
            },
          ],
          ungrouped: [],
        },
      };
    return undefined;
  };
}
function wrap(node: ReactNode) {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={qc}>
      <ToastProvider>
        <MemoryRouter>
          <AuthProvider>{node}</AuthProvider>
        </MemoryRouter>
      </ToastProvider>
    </QueryClientProvider>,
  );
}
const tests = (calls: Call[], path = '/api/connection-profiles/test') =>
  calls.filter((c) => c.method === 'POST' && c.url === path);

beforeEach(async () => {
  stubViewport(1280);
  await i18n.changeLanguage('en');
});
afterEach(async () => {
  vi.unstubAllGlobals();
  await i18n.changeLanguage('en');
});

describe('[infra-S6] S6-F1 form logic', () => {
  const l = (x: Partial<LdapForm> = {}): LdapForm => ({ ...ldapFormFrom(null), ...x });
  const p = (x: Partial<PsrpForm> = {}): PsrpForm => ({ ...psrpFormFrom(null), ...x });

  it('ldap: login settings need nothing and send no connection field', () => {
    const f = l({ source: 'login_settings', hosts: 'x', username: 'junk' });
    expect(ldapFormErrors(f, null)).toEqual([]);
    expect(ldapFormToInput(f)).toEqual({
      source: 'login_settings',
      hosts: null,
      domain: null,
      security: 'ldaps',
      port: null,
      username: null,
      verify_tls: true,
      ca_pem: null,
      pinned_sha256: null,
    });
  });

  it('ldap own: DCs or a domain (not both), a UPN, a password; TLS pin rule', () => {
    expect(ldapFormErrors(l(), null)).toEqual(['target', 'username', 'password']);
    const ok = l({
      hosts: 'dc01.example.test\ndc02.example.test',
      username: 'r@example.test',
      password: 'p',
    });
    expect(ldapFormErrors(ok, null)).toEqual([]);
    expect(ldapFormErrors({ ...ok, domain: 'example.test' }, null)).toEqual(['both']);
    expect(ldapFormErrors({ ...ok, hosts: 'a\nb\nc\nd\ne' }, null)).toEqual(['hosts']);
    expect(ldapFormErrors({ ...ok, hosts: '', domain: 'nodot' }, null)).toEqual(['domain']);
    expect(ldapFormErrors({ ...ok, username: 'EXAMPLE\\r' }, null)).toEqual(['username']);
    expect(ldapFormErrors({ ...ok, verify_tls: false }, null)).toEqual(['pinRequired']);
    expect(ldapFormErrors({ ...ok, verify_tls: false, pinned_sha256: PIN }, null)).toEqual([]);
    // a stored password is kept (never sent back); cleared it is required
    const g = ldapFormFrom(ldapStored);
    expect(ldapFormErrors(g, ldapStored)).toEqual([]);
    expect('password' in ldapFormToInput(g)).toBe(false);
    expect(ldapFormErrors({ ...g, passwordClear: true }, ldapStored)).toEqual(['password']);
    expect(ldapFormToInput({ ...g, passwordClear: true }).password).toBe('');
    expect(ldapFormToInput({ ...ok, security: 'starttls', port: '3268' })).toMatchObject({
      hosts: ['dc01.example.test', 'dc02.example.test'],
      security: 'starttls',
      port: 3268,
      password: 'p',
    });
  });

  it('psrp: UPN and a password or keytab; HTTP only while the protection is off', () => {
    expect(psrpFormErrors(p(), null, true)).toEqual(['username', 'secret']);
    expect(psrpFormErrors(p({ username: 'x@example.test', keytab: 'AAAA' }), null, true)).toEqual(
      [],
    );
    const ok = p({ username: 'x@example.test', password: 'p' });
    expect(psrpFormErrors({ ...ok, transport: 'http' }, null, true)).toEqual(['httpsRequired']);
    expect(psrpFormErrors({ ...ok, transport: 'http' }, null, false)).toEqual([]);
    expect(psrpFormErrors({ ...ok, verify_tls: false }, null, true)).toEqual(['pinRequired']);
    expect(psrpFormErrors({ ...ok, kdc: 'a\nb\nc\nd\ne' }, null, true)).toEqual(['kdc']);
    const g = psrpFormFrom(psrpStored);
    expect(psrpFormErrors(g, psrpStored, true)).toEqual([]);
    const input = psrpFormToInput(g);
    expect('password' in input || 'keytab' in input).toBe(false);
    expect(psrpFormToInput({ ...g, keytabClear: true }).keytab).toBe('');
  });
});

describe('[infra-S6] S6-F1 fields', () => {
  function L({
    init,
    existing = null,
  }: {
    init?: Partial<LdapForm>;
    existing?: LdapCredentials | null;
  }) {
    const [v, setV] = useState({ ...ldapFormFrom(existing), ...init });
    return <LdapFields value={v} onChange={setV} existing={existing} />;
  }
  function P({ init, httpsOnly = true }: { init?: Partial<PsrpForm>; httpsOnly?: boolean }) {
    const [v, setV] = useState({ ...psrpFormFrom(null), ...init });
    return <PsrpFields value={v} onChange={setV} existing={null} httpsOnly={httpsOnly} />;
  }
  const show = (n: ReactNode) => {
    mockFetch(routes({}));
    return wrap(n);
  };

  it('ldap: the login settings hide every connection field; own settings show them, plain LDAP not offered', () => {
    show(<L existing={ldapStored} />);
    expect(screen.getByTestId('ldap-hosts')).toHaveValue('dc01.example.test');
    const pw = screen.getByTestId('ldap-password') as HTMLInputElement;
    expect(pw.type).toBe('password');
    expect(pw.value).toBe('');
    expect(within(screen.getByTestId('ldap-security')).getAllByRole('radio')).toHaveLength(2);
    expect(screen.getByTestId('ldap-plain-refused')).toHaveTextContent('Plain LDAP');
    fireEvent.click(screen.getByRole('radio', { name: 'Use the AD login settings' }));
    expect(screen.queryByTestId('ldap-hosts')).toBeNull();
    expect(screen.queryByTestId('ldap-password')).toBeNull();
    expect(screen.getByTestId('ldap-source-hint')).toHaveTextContent('Nothing else to enter');
  });

  it('ldap: both DCs and a domain is refused at the fields', () => {
    show(<L init={{ hosts: 'dc01.example.test', domain: 'example.test' }} />);
    expect(screen.getByTestId('ldap-err-both')).toHaveTextContent('not both');
  });

  it('psrp: HTTP refused while HTTPS-only, with a link to the protection; allowed with a note otherwise', () => {
    const { unmount } = show(<P init={{ transport: 'http' }} />);
    const e = screen.getByTestId('psrp-err-httpsRequired');
    expect(within(e).getByRole('link', { name: 'Settings › Protections' })).toBeInTheDocument();
    unmount();
    show(<P init={{ transport: 'http' }} httpsOnly={false} />);
    expect(screen.getByTestId('psrp-http-note')).toBeInTheDocument();
    expect(screen.queryByTestId('psrp-keytab')).not.toBeNull();
  });

  it('psrp: the KDC-with-SSO warning (as winrm) from the saved warning or a test, until a KDC is entered', () => {
    function W({ warn, kdcRequired }: { warn?: boolean; kdcRequired?: boolean }) {
      const existing = { ...psrpStored, ...(warn ? { warnings: ['kdc_required_with_sso'] } : {}) };
      const [v, setV] = useState(psrpFormFrom(existing));
      return (
        <PsrpFields
          value={v}
          onChange={setV}
          existing={existing}
          httpsOnly
          kdcRequired={kdcRequired}
        />
      );
    }
    const { unmount } = show(<W />);
    expect(screen.queryByTestId('psrp-kdc-required')).toBeNull();
    unmount();
    const v = show(<W warn />);
    expect(screen.getByTestId('psrp-kdc-required')).toHaveTextContent(
      i18n.t('infra.s3.reason.kdc_required_with_sso'),
    );
    fireEvent.change(screen.getByTestId('psrp-kdc'), { target: { value: 'dc01.example.test' } });
    expect(screen.queryByTestId('psrp-kdc-required')).toBeNull();
    v.unmount();
    show(<W kdcRequired />);
    expect(screen.getByTestId('psrp-kdc-required')).toBeInTheDocument();
  });

  it('Hebrew at phone width: fields in Hebrew, hosts and UPN LTR', async () => {
    stubViewport(390);
    await i18n.changeLanguage('he');
    show(<L />);
    expect(screen.getByText('בקרי תחום')).toBeInTheDocument();
    expect(screen.getByTestId('ldap-hosts')).toHaveAttribute('dir', 'ltr');
    expect(screen.getByTestId('ldap-username')).toHaveAttribute('dir', 'ltr');
  });
});

describe('[infra-S6] S6-F1 connection tests', () => {
  const steps = (names: string[]) => names.map((s) => ({ step: s, ok: true, detail: '', ms: 3 }));
  const ldapOk = {
    ok: true,
    kind: 'ldap',
    server: 'dc01.example.test',
    ms: 40,
    steps: steps(['resolve', 'connect', 'tls', 'bind', 'read']),
    org: { name: 'Example Org', guid: '0f0f' },
    certificate_sha256: PIN,
    address_tried: 1,
  };
  const psrpOk = {
    ok: true,
    kind: 'psrp',
    server: 'ex01.example.test',
    ms: 900,
    steps: steps(['resolve', 'connect', 'tls', 'auth', 'runspace', 'commands']),
    privileges: {
      state: 'excess',
      method: 'exchange_rbac',
      excess: [{ privilege: 'Set-Mailbox', entities: [], more: 0 }],
      digest: 'd'.repeat(64),
      checked_at: null,
      blocking: true,
      message_l10n: { en: 'More than the approved commands.', he: 'יותר מהפקודות המאושרות.' },
      notes: ['missing: Get-ExchangeCertificate'],
    },
    certificate_sha256: null,
    address_tried: 1,
  };
  const ldapIn = ldapFormToInput({
    ...ldapFormFrom(null),
    hosts: 'dc01.example.test',
    username: 'r@example.test',
    password: SECRET,
  });

  it('ldap: a device target only (no typed host); steps; the organisation', async () => {
    const calls = mockFetch(
      routes({}, (m, url) =>
        m === 'POST' && url === '/api/connection-profiles/test'
          ? { status: 200, body: ldapOk }
          : undefined,
      ),
    );
    wrap(
      <ExchangeTestDialog
        kind="ldap"
        open
        onClose={() => undefined}
        name="exorg"
        deviceId={8}
        credentials={ldapIn}
      />,
    );
    expect(screen.queryByRole('radio', { name: 'An address' })).toBeNull();
    fireEvent.click(await screen.findByTestId('ldap-test-run'));
    await screen.findByTestId('ldap-test-result');
    expect(tests(calls)[0].body).toEqual({ kind: 'ldap', device_id: 8, credentials: ldapIn });
    expect(screen.getByTestId('ldap-test-org')).toHaveTextContent(
      'Exchange organisation: Example Org',
    );
    expect(within(screen.getByTestId('ldap-test-steps')).getAllByRole('listitem')).toHaveLength(5);
  });

  it('psrp: the organisation device and an optional member server; the commands as a privilege report with missing ones; no accept', async () => {
    const calls = mockFetch(
      routes({}, (m, url) =>
        m === 'POST' && url === '/api/connection-profiles/9/test'
          ? { status: 200, body: psrpOk }
          : undefined,
      ),
    );
    wrap(
      <ExchangeTestDialog
        kind="psrp"
        open
        onClose={() => undefined}
        name="Exch"
        profileId={9}
        deviceId={8}
      />,
    );
    fireEvent.click(await screen.findByTestId('psrp-test-run'));
    const res = await screen.findByTestId('psrp-test-result');
    expect(tests(calls, '/api/connection-profiles/9/test')[0].body).toEqual({ device_id: 8 });
    expect(within(res).getByTestId('vs-priv-excess')).toHaveTextContent('Set-Mailbox');
    expect(within(res).getByTestId('priv-missing')).toHaveTextContent('Get-ExchangeCertificate');
    expect(within(res).getByTestId('vs-priv-blocking')).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: /accept/i })).toBeNull();
  });

  const fail = (
    code: string,
    reason: string | null,
    l10n: { en: string; he: string } | null = null,
  ) => ({
    status: 502,
    body: {
      error: {
        code,
        message: 'plain English failure',
        details: [
          {
            step: 'bind',
            steps: [{ step: 'resolve', ok: true, detail: '', ms: 1 }],
            certificate_sha256: null,
            reason,
            message_l10n: l10n,
          },
        ],
      },
    },
  });
  async function runFail(
    kind: 'ldap' | 'psrp',
    resp: ReturnType<typeof fail>,
    lang: 'en' | 'he' = 'en',
  ) {
    mockFetch(
      routes({ lang }, (m, url) =>
        m === 'POST' && url === '/api/connection-profiles/test' ? resp : undefined,
      ),
    );
    const v = wrap(
      <ExchangeTestDialog
        kind={kind}
        open
        onClose={() => undefined}
        name="exorg"
        deviceId={8}
        credentials={
          (kind === 'ldap'
            ? ldapIn
            : psrpFormToInput({
                ...psrpFormFrom(null),
                username: 'x@example.test',
                password: SECRET,
              })) as never
        }
      />,
    );
    fireEvent.click(await screen.findByTestId(`${kind}-test-run`));
    await screen.findByTestId(`${kind}-test-steps`);
    return v;
  }

  it.each([
    ...LDAP_REASONS.map((r) => ['ldap', r] as const),
    ...PSRP_REASONS.map((r) => ['psrp', r] as const),
  ])('%s reason %s renders in English and Hebrew', async (kind, reason) => {
    const code = kind === 'ldap' ? 'ldap_error' : 'psrp_error';
    const en = await runFail(kind, fail(code, reason));
    const t1 = screen.getByTestId(`${kind}-test-reason`);
    expect(t1).toHaveAttribute('data-reason', reason);
    expect(t1.textContent).toBe(i18n.t(`infra.s6.${kind}.reason.${reason}`, { lng: 'en' }));
    en.unmount();
    vi.unstubAllGlobals();
    await i18n.changeLanguage('he');
    await runFail(kind, fail(code, reason), 'he');
    const t2 = screen.getByTestId(`${kind}-test-reason`);
    expect(t2.textContent).toBe(i18n.t(`infra.s6.${kind}.reason.${reason}`, { lng: 'he' }));
    expect(t2.textContent).toMatch(/[֐-׿]/);
  });

  it('message_l10n wins; an unknown reason → the plain error', async () => {
    const v = await runFail(
      'ldap',
      fail('ldap_error', 'bind_failed', { en: 'Server: locked.', he: 'השרת: נעול.' }),
    );
    expect(screen.getByTestId('ldap-test-reason')).toHaveTextContent('Server: locked.');
    v.unmount();
    vi.unstubAllGlobals();
    await runFail('ldap', fail('ldap_error', 'brand_new'));
    expect(screen.getByText('plain English failure')).toBeInTheDocument();
  });

  it('NL-1: manual values without the password → 422 secret_required → the typed password is sent with them', async () => {
    const noPw = ldapFormToInput({
      ...ldapFormFrom(null),
      hosts: 'dc01.example.test',
      username: 'r@example.test',
    });
    const calls = mockFetch(
      routes({}, (m, url, body) => {
        if (m !== 'POST' || url !== '/api/connection-profiles/test') return undefined;
        const c = (body as { credentials?: Record<string, unknown> }).credentials ?? {};
        return c.password
          ? { status: 200, body: ldapOk }
          : {
              status: 422,
              body: {
                error: {
                  code: 'secret_required',
                  message: 'x',
                  details: [{ loc: ['body', 'credentials', 'password'], msg: 'required' }],
                },
              },
            };
      }),
    );
    wrap(
      <ExchangeTestDialog
        kind="ldap"
        open
        onClose={() => undefined}
        name="exorg"
        deviceId={8}
        credentials={noPw}
      />,
    );
    fireEvent.click(await screen.findByTestId('ldap-test-run'));
    await screen.findByTestId('ldap-test-secret-required');
    fireEvent.change(
      within(screen.getByTestId('ldap-test-secrets')).getByTestId('ldap-test-secret-password'),
      {
        target: { value: SECRET },
      },
    );
    fireEvent.click(screen.getByTestId('ldap-test-run'));
    await screen.findByTestId('ldap-test-result');
    const sent = tests(calls);
    expect(
      (sent[0].body as { credentials: Record<string, unknown> }).credentials.password,
    ).toBeUndefined();
    expect((sent[1].body as { credentials: unknown }).credentials).toEqual({
      ...noPw,
      password: SECRET,
    });
  });
});

describe('[infra-S6] S6-F1 profile kinds and node sections', () => {
  it('[1.11 stage D] ldap and psrp while in use (no cmdlets switch any more); neither while not', async () => {
    mockFetch(routes({ features: {} }));
    const v = wrap(<ProfileForm open onClose={() => undefined} />);
    const kinds = await screen.findByTestId('profile-kind');
    await new Promise((r) => setTimeout(r, 20));
    expect(within(kinds).queryByRole('radio', { name: 'LDAP (Exchange)' })).toBeNull();
    expect(within(kinds).queryByRole('radio', { name: 'Exchange PowerShell' })).toBeNull();
    v.unmount();
    vi.unstubAllGlobals();
    mockFetch(routes({}));
    wrap(<ProfileForm open onClose={() => undefined} />);
    const k2 = await screen.findByTestId('profile-kind');
    await waitFor(() =>
      expect(within(k2).getByRole('radio', { name: 'Exchange PowerShell' })).toBeInTheDocument(),
    );
  });

  it('a new ldap profile from the login settings: the request has no connection field', async () => {
    const calls = mockFetch(
      routes({}, (m, url) =>
        m === 'POST' && url === '/api/connection-profiles'
          ? {
              status: 201,
              body: { id: 9, kind: 'ldap', name: 'AD', description: '', credentials: ldapStored },
            }
          : undefined,
      ),
    );
    wrap(<ProfileForm open onClose={() => undefined} />);
    const kinds = await screen.findByTestId('profile-kind');
    fireEvent.click(await within(kinds).findByRole('radio', { name: 'LDAP (Exchange)' }));
    fireEvent.change(screen.getByRole('textbox', { name: /^Name/ }), { target: { value: 'AD' } });
    fireEvent.click(screen.getByRole('radio', { name: 'Use the AD login settings' }));
    const save = screen.getByRole('button', { name: 'Save' }) as HTMLButtonElement;
    await waitFor(() => expect(save.disabled).toBe(false));
    fireEvent.click(save);
    await waitFor(() => expect(calls.some((c) => c.method === 'POST')).toBe(true));
    expect(calls.find((c) => c.method === 'POST')!.body).toMatchObject({
      kind: 'ldap',
      credentials: { source: 'login_settings', hosts: null, username: null },
    });
  });

  it('device form: psrp manual save refused with 422 https_required → said at the section with the link', async () => {
    mockFetch(
      routes({ settings: { infra_exchange_psrp_https_only: false } }, (m, url) =>
        m === 'PUT' && url === '/api/devices/8/node-credentials/psrp'
          ? {
              status: 422,
              body: { error: { code: 'https_required', message: 'x', details: null } },
            }
          : undefined,
      ),
    );
    wrap(<DeviceFormModal open onClose={() => undefined} device={dev} />);
    const sec = await screen.findByTestId('psrp-section');
    fireEvent.click(
      within(within(sec).getByTestId('psrp-mode')).getByRole('radio', { name: 'Manual' }),
    );
    fireEvent.change(within(sec).getByTestId('psrp-username'), {
      target: { value: 'x@example.test' },
    });
    fireEvent.change(within(sec).getByTestId('psrp-password'), { target: { value: SECRET } });
    fireEvent.click(
      within(within(sec).getByTestId('psrp-transport')).getByRole('radio', { name: /HTTP \(/ }),
    );
    const save = screen.getByRole('button', { name: 'Save' }) as HTMLButtonElement;
    await waitFor(() => expect(save.disabled).toBe(false));
    fireEvent.click(save);
    const n = await within(sec).findByTestId('ex-save-refused');
    expect(n).toHaveAttribute('data-code', 'https_required');
    expect(within(n).getByRole('link', { name: 'Settings › Protections' })).toBeInTheDocument();
  });

  it('device form OFF: no ldap / psrp section', async () => {
    // [1.11 stage D] "OFF" = infrastructure not in use
    mockFetch(routes({ features: {} }));
    wrap(<DeviceFormModal open onClose={() => undefined} device={dev} />);
    await screen.findByRole('button', { name: 'Save' });
    await new Promise((r) => setTimeout(r, 20));
    expect(screen.queryByTestId('ldap-section')).toBeNull();
    expect(screen.queryByTestId('psrp-section')).toBeNull();
  });

  it('Hebrew at phone width: the sections in Hebrew', async () => {
    stubViewport(390);
    mockFetch(routes({ lang: 'he' }));
    wrap(<DeviceFormModal open onClose={() => undefined} device={dev} />);
    const sec = await screen.findByTestId('ldap-section');
    await waitFor(() =>
      expect(within(sec).getByText('פרטי התחברות לספרייה (LDAP, ‏Exchange)')).toBeInTheDocument(),
    );
  });
});
