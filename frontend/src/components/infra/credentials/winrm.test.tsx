// [infra-S3] S3-F1: the `winrm` credential kind (architecture § IT.8.3, IT.8.7; api.md § [infra-S3]),
// contract-mocked: required fields per sign-in method, the protections (HTTPS only, NTLM), write-only
// secrets (password, keytab, client key), the keytab upload limit, the profile kind only while
// `infra_servers` is ON, the group / device section, the connection test (seven steps, Windows
// version, privilege report with `uac_filtered`, every reason in he / en, pin only with checks off),
// and the [1.8.1] stored-secret gate for the winrm secrets; he / en, phone.
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { MemoryRouter } from 'react-router';
import { useState as useStateLike, type ReactNode } from 'react';
import i18n from '../../../i18n';
import { AuthProvider } from '../../../hooks/auth';
import { ToastProvider } from '../../toast';
import { DeviceFormModal } from '../../EntityForms';
import { ProfileForm } from '../../profiles/ProfileForm';
import { adminUser, mockFetch, type Call } from '../../../test/v13';
import { stubViewport } from '../../../test/dash';
import type { NodeCredentialState } from '../../../api/infra';
import { WINRM_REASONS, WINRM_SI_REASONS, type WinrmCredentials } from '../../../api/infraServers';
import type { PrivilegeReport } from '../../../api/infraVsphere';
import type { Device } from '../../../api/types';
import { serviceIdentityReasonText, WinrmFields } from './WinrmFields';
import { WinrmTestDialog } from './WinrmTestDialog';
import { storedSecretsUsed } from './testSecrets';
import infraEn from '../../../i18n/locales/infra.en.json';
import infraHe from '../../../i18n/locales/infra.he.json';
import {
  keytabBase64,
  winrmFormErrors,
  winrmFormFrom,
  winrmFormToInput,
  winrmProtectionsOf,
  type WinrmForm,
  type WinrmProtections,
} from './winrmForm';

const PIN = 'ef'.repeat(32);
const SECRET = 'Win-Secret#9';
const CERT = '-----BEGIN CERTIFICATE-----\nMIIB\n-----END CERTIFICATE-----';
const KEY = '-----BEGIN PRIVATE KEY-----\nMIIE\n-----END PRIVATE KEY-----';
const SAFE = { httpsOnly: true, ntlmAllowed: false };
const OPEN = { httpsOnly: false, ntlmAllowed: true };
const stored: WinrmCredentials = {
  auth: 'kerberos',
  username: 'netmon@EXAMPLE.TEST',
  password: null,
  password_set: true,
  realm: 'EXAMPLE.TEST',
  kdc: ['dc01.example.test'],
  spn_host: null,
  keytab: null,
  keytab_set: true,
  keytab_principals: ['netmon@EXAMPLE.TEST'],
  client_cert_pem: null,
  client_key_pem: null,
  client_key_set: false,
  transport: 'https',
  port: null,
  verify_tls: true,
  ca_pem: null,
  pinned_sha256: null,
};
const dev = {
  id: 8,
  group_id: 1,
  name: 'srv01',
  host: 'srv01.example.test',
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
  infra_kind: 'server',
  created_at: '2026-11-01T00:00:00Z',
  updated_at: '2026-11-01T00:00:00Z',
} as unknown as Device;
const origin = {
  source: 'none',
  group_id: null,
  group_name: null,
  mode: null,
  profile_id: null,
  profile_name: null,
};
const nodeState = (kind: string, extra: Partial<NodeCredentialState> = {}) =>
  ({
    kind,
    mode: 'inherit',
    profile_id: null,
    profile_name: null,
    has_saved_manual: false,
    credentials: null,
    effective: origin,
    ...extra,
  }) as NodeCredentialState;
const priv = (extra: Partial<PrivilegeReport> = {}): PrivilegeReport => ({
  state: 'excess',
  method: 'check_access',
  excess: [{ privilege: 'member of Administrators', entities: [], more: 0 }],
  digest: 'a'.repeat(64),
  checked_at: '2026-12-04T09:00:00Z',
  blocking: true,
  message_l10n: { en: 'The account can change this server.', he: 'החשבון יכול לשנות את השרת.' },
  notes: ['uac_filtered'],
  ...extra,
});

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
      return {
        status: 200,
        body: { default_language: lang, features: o.features ?? { infra_servers: true } },
      };
    if (url === '/api/settings')
      return {
        status: 200,
        body: o.settings ?? { infra_winrm_https_only: true, infra_ntlm_allowed: false },
      };
    if (url.startsWith('/api/connection-profiles?'))
      return { status: 200, body: { items: [], total: 0, page: 1, page_size: 1000 } };
    if (/\/node-credentials$/.test(url) && m === 'GET')
      return { status: 200, body: { items: [nodeState('http_api'), nodeState('winrm')] } };
    if (/\/node-credentials\/winrm$/.test(url) && m === 'PUT')
      return {
        status: 200,
        body: nodeState('winrm', { mode: 'manual', credentials: stored as never }),
      };
    if (url === '/api/devices/8' && m === 'PATCH') return { status: 200, body: dev };
    if (url.startsWith('/api/tree'))
      return {
        status: 200,
        body: {
          groups: [
            {
              id: 1,
              name: 'Servers',
              children: [],
              devices: [{ id: 8, name: 'srv01', host: 'srv01.example.test', status: 'up' }],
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

describe('[infra-S3] S3-F1 winrm form logic', () => {
  const f = (x: Partial<WinrmForm> = {}): WinrmForm => ({ ...winrmFormFrom(null), ...x });

  it('protections read protective defaults when absent', () => {
    expect(winrmProtectionsOf({})).toEqual(SAFE);
    expect(winrmProtectionsOf({ infra_winrm_https_only: false, infra_ntlm_allowed: true })).toEqual(
      OPEN,
    );
  });

  it('required fields per sign-in method', () => {
    // kerberos (default): user name and a password or a keytab
    expect(winrmFormErrors(f(), null, SAFE)).toEqual(['username', 'kerberosSecret']);
    expect(winrmFormErrors(f({ username: 'u@R', password: 'p' }), null, SAFE)).toEqual([]);
    expect(winrmFormErrors(f({ username: 'u@R', keytab: 'AAAA' }), null, SAFE)).toEqual([]);
    // a stored keytab is enough; cleared it is not
    const g = winrmFormFrom({ ...stored, password_set: false });
    expect(winrmFormErrors(g, { ...stored, password_set: false }, SAFE)).toEqual([]);
    expect(
      winrmFormErrors({ ...g, keytabClear: true }, { ...stored, password_set: false }, SAFE),
    ).toEqual(['kerberosSecret']);
    // ntlm / basic: user name and password
    expect(winrmFormErrors(f({ auth: 'basic' }), null, SAFE)).toEqual(['username', 'password']);
    expect(
      winrmFormErrors(f({ auth: 'ntlm', username: 'D\\u', password: 'p' }), null, OPEN),
    ).toEqual([]);
    // certificate: cert and key, no user name
    expect(winrmFormErrors(f({ auth: 'certificate' }), null, SAFE)).toEqual([
      'clientCert',
      'clientKey',
    ]);
    expect(
      winrmFormErrors(
        f({ auth: 'certificate', client_cert_pem: CERT, client_key_pem: KEY }),
        null,
        SAFE,
      ),
    ).toEqual([]);
    // service identity: nothing to enter
    expect(winrmFormErrors(f({ auth: 'service_identity' }), null, SAFE)).toEqual([]);
  });

  it('protections: NTLM refused while not allowed; HTTP refused while HTTPS-only; Basic / certificate never over HTTP', () => {
    const ntlm = f({ auth: 'ntlm', username: 'u', password: 'p' });
    expect(winrmFormErrors(ntlm, null, SAFE)).toEqual(['ntlmNotAllowed']);
    const http = f({ username: 'u@R', password: 'p', transport: 'http' });
    expect(winrmFormErrors(http, null, SAFE)).toEqual(['httpNotAllowed']);
    expect(winrmFormErrors(http, null, OPEN)).toEqual([]);
    expect(winrmFormErrors({ ...http, auth: 'basic' }, null, OPEN)).toEqual(['basicNeedsHttps']);
    expect(
      winrmFormErrors(
        f({ auth: 'certificate', client_cert_pem: CERT, client_key_pem: KEY, transport: 'http' }),
        null,
        OPEN,
      ),
    ).toEqual(['basicNeedsHttps']);
  });

  it('kdc at most 4; port range; the pin rule over HTTPS', () => {
    const ok = f({ username: 'u@R', password: 'p' });
    expect(winrmFormErrors({ ...ok, kdc: 'a\nb\nc\nd\ne' }, null, SAFE)).toEqual(['kdc']);
    expect(winrmFormErrors({ ...ok, kdc: 'a, b' }, null, SAFE)).toEqual([]);
    expect(winrmFormErrors({ ...ok, port: '70000' }, null, SAFE)).toEqual(['port']);
    expect(winrmFormErrors({ ...ok, verify_tls: false }, null, SAFE)).toEqual(['pinRequired']);
    expect(winrmFormErrors({ ...ok, verify_tls: false, pinned_sha256: PIN }, null, SAFE)).toEqual(
      [],
    );
  });

  it('request: secrets only when typed / uploaded, "" when cleared; kdc as a list; default port null', () => {
    const g = winrmFormFrom(stored);
    expect(g.password).toBe('');
    expect(g.keytab).toBe('');
    const input = winrmFormToInput(g);
    expect(input).toEqual({
      auth: 'kerberos',
      username: 'netmon@EXAMPLE.TEST',
      realm: 'EXAMPLE.TEST',
      kdc: ['dc01.example.test'],
      spn_host: null,
      client_cert_pem: null,
      transport: 'https',
      port: null,
      verify_tls: true,
      ca_pem: null,
      pinned_sha256: null,
    });
    expect('password' in input || 'keytab' in input || 'client_key_pem' in input).toBe(false);
    expect(winrmFormToInput({ ...g, password: SECRET }).password).toBe(SECRET);
    expect(winrmFormToInput({ ...g, keytabClear: true }).keytab).toBe('');
    expect(winrmFormToInput({ ...g, client_key_pem: KEY }).client_key_pem).toBe(KEY);
  });

  it('keytab upload: base64 of the bytes; over 64 KiB encoded → refused', async () => {
    const small = new File([new Uint8Array([5, 2, 0, 1])], 'a.keytab');
    expect(await keytabBase64(small)).toBe('BQIAAQ==');
    const big = new File([new Uint8Array(50 * 1024)], 'b.keytab');
    expect(await keytabBase64(big)).toBeNull();
  });

  it('stored secrets a typed address needs: per sign-in method', () => {
    expect(storedSecretsUsed({ credentials: stored })).toEqual(['password', 'keytab']);
    expect(storedSecretsUsed({ credentials: stored }, { auth: 'kerberos', password: 'x' })).toEqual(
      ['keytab'],
    );
    expect(
      storedSecretsUsed({ credentials: { ...stored, auth: 'certificate', client_key_set: true } }),
    ).toEqual(['client_key_pem']);
    expect(storedSecretsUsed({ credentials: { ...stored, auth: 'service_identity' } })).toEqual([]);
  });
});

describe('[infra-S3] S3-F1 winrm fields', () => {
  function Fields({
    init,
    existing = null,
    p = SAFE,
    kdcRequired,
  }: {
    init?: Partial<WinrmForm>;
    existing?: WinrmCredentials | null;
    p?: WinrmProtections;
    kdcRequired?: boolean;
  }) {
    const [v, setV] = useStateLike({ ...winrmFormFrom(existing), ...init });
    return (
      <WinrmFields
        value={v}
        onChange={setV}
        existing={existing}
        protections={p}
        kdcRequired={kdcRequired}
      />
    );
  }
  const show = (node: ReactNode) => {
    mockFetch(routes({}));
    return wrap(node);
  };

  it('Kerberos shows password, keytab, realm, SPN host, KDCs; Basic only user name and password; certificate only cert and key', () => {
    show(<Fields />);
    const fields = screen.getByTestId('winrm-fields');
    for (const id of [
      'winrm-username',
      'winrm-password',
      'winrm-keytab',
      'winrm-realm',
      'winrm-spn-host',
      'winrm-kdc',
    ])
      expect(within(fields).getByTestId(id)).toBeInTheDocument();
    fireEvent.change(screen.getByTestId('winrm-auth'), { target: { value: 'basic' } });
    expect(screen.queryByTestId('winrm-keytab')).toBeNull();
    expect(screen.queryByTestId('winrm-realm')).toBeNull();
    expect(screen.getByTestId('winrm-password')).toBeInTheDocument();
    fireEvent.change(screen.getByTestId('winrm-auth'), { target: { value: 'certificate' } });
    expect(screen.queryByTestId('winrm-username')).toBeNull();
    expect(screen.getByTestId('winrm-client-cert')).toBeInTheDocument();
    expect(screen.getByTestId('winrm-client-key')).toBeInTheDocument();
  });

  it('protection states: NTLM marked "not allowed", HTTP explained with a link to the protections', () => {
    show(<Fields />);
    const auth = screen.getByTestId('winrm-auth');
    expect(
      within(auth).getByRole('option', { name: 'NTLM — not allowed (protection)' }),
    ).toBeInTheDocument();
    fireEvent.change(auth, { target: { value: 'ntlm' } });
    expect(screen.getByTestId('winrm-err-ntlmNotAllowed')).toHaveTextContent('NTLM is not allowed');
    expect(screen.getByTestId('winrm-https-only')).toHaveTextContent('WinRM over HTTPS only');
    expect(within(screen.getByTestId('winrm-https-only')).getByRole('link')).toHaveAttribute(
      'href',
      '/settings?tab=features#infra-protections',
    );
    fireEvent.click(
      within(screen.getByTestId('winrm-transport')).getByRole('radio', {
        name: 'HTTP (port 5985)',
      }),
    );
    expect(screen.getByTestId('winrm-err-httpNotAllowed')).toBeInTheDocument();
    // HTTP has no certificate checks
    expect(screen.queryByTestId('winrm-pin')).toBeNull();
  });

  it('protections open: NTLM plain, HTTP allowed with its note; Basic over HTTP refused', () => {
    show(<Fields p={OPEN} init={{ auth: 'basic' }} />);
    expect(
      within(screen.getByTestId('winrm-auth')).getByRole('option', { name: 'NTLM' }),
    ).toBeInTheDocument();
    fireEvent.click(
      within(screen.getByTestId('winrm-transport')).getByRole('radio', {
        name: 'HTTP (port 5985)',
      }),
    );
    expect(screen.getByTestId('winrm-err-basicNeedsHttps')).toBeInTheDocument();
  });

  it('stored keytab: principals by name, never the content; an upload replaces it; a too-big file is refused', async () => {
    show(<Fields existing={stored} />);
    expect(screen.getByTestId('winrm-keytab-state')).toHaveTextContent(
      'A keytab is stored (hidden)',
    );
    expect(screen.getByTestId('winrm-keytab-principals')).toHaveTextContent('netmon@EXAMPLE.TEST');
    expect((screen.getByTestId('winrm-password') as HTMLInputElement).value).toBe('');
    fireEvent.change(screen.getByTestId('winrm-keytab-file'), {
      target: { files: [new File([new Uint8Array([5, 2])], 'new.keytab')] },
    });
    await waitFor(() =>
      expect(screen.getByTestId('winrm-keytab-state')).toHaveTextContent(
        'Keytab file to save: new.keytab',
      ),
    );
    expect(document.body.textContent).not.toContain('BQI');
    fireEvent.change(screen.getByTestId('winrm-keytab-file'), {
      target: { files: [new File([new Uint8Array(50 * 1024)], 'big.keytab')] },
    });
    expect(await screen.findByTestId('winrm-err-keytabSize')).toBeInTheDocument();
  });

  const siOption = () =>
    within(screen.getByTestId('winrm-auth')).getByRole('option', {
      name: /Service identity/,
    }) as HTMLOptionElement;
  const SI_OFF = (reason: string | null) => ({
    ...SAFE,
    serviceIdentity: { available: false, reason, identity: null },
  });
  const SI_ON = {
    ...SAFE,
    serviceIdentity: { available: true, reason: null, identity: 'EXAMPLE\\netmon-gmsa$' },
  };

  it('service identity is always listed: disabled with the reason when the server says it is not available', () => {
    show(<Fields p={SI_OFF('container')} />);
    expect(siOption().disabled).toBe(true);
    expect(siOption().textContent).toBe('Service identity (Windows install) — not available here');
    expect(screen.getByTestId('winrm-si-reason')).toHaveTextContent(
      'Service identity is not available: NetworkMonitor runs in a container here',
    );
  });

  it('not read yet / older server: listed, disabled, the generic text; nothing blocked', () => {
    show(<Fields />);
    expect(siOption().disabled).toBe(true);
    expect(screen.getByTestId('winrm-si-reason')).toHaveTextContent(
      'not offered by this NetworkMonitor server',
    );
    expect(winrmFormErrors(winrmFormFrom(null), null, SAFE)).not.toContain(
      'serviceIdentityUnavailable',
    );
  });

  it('available: selectable, nothing to enter, admins see the identity it signs in as', () => {
    show(<Fields p={SI_ON} />);
    expect(siOption().disabled).toBe(false);
    expect(screen.queryByTestId('winrm-si-reason')).toBeNull();
    fireEvent.change(screen.getByTestId('winrm-auth'), { target: { value: 'service_identity' } });
    expect(screen.getByTestId('winrm-service-identity')).toBeInTheDocument();
    expect(screen.getByTestId('winrm-si-identity')).toHaveTextContent(
      'Signs in as EXAMPLE\\netmon-gmsa$',
    );
    expect(screen.queryByTestId('winrm-username')).toBeNull();
    expect(
      winrmFormErrors({ ...winrmFormFrom(null), auth: 'service_identity' }, null, SI_ON),
    ).toEqual([]);
  });

  it('a credential that already uses it stays editable when not available: save blocked, switch allowed', () => {
    const existing = { ...stored, auth: 'service_identity' as const };
    show(<Fields existing={existing} p={SI_OFF('not_windows')} />);
    expect(siOption().disabled).toBe(false);
    expect(screen.getByTestId('winrm-err-serviceIdentityUnavailable')).toHaveTextContent(
      'NetworkMonitor is not installed on Windows here',
    );
    expect(winrmFormErrors(winrmFormFrom(existing), existing, SI_OFF('not_windows'))).toContain(
      'serviceIdentityUnavailable',
    );
    fireEvent.change(screen.getByTestId('winrm-auth'), { target: { value: 'kerberos' } });
    expect(screen.getByTestId('winrm-fields')).toHaveAttribute('data-auth', 'kerberos');
    expect(screen.queryByTestId('winrm-err-serviceIdentityUnavailable')).toBeNull();
    // still listed and still selectable (the stored credential uses it)
    expect(siOption().disabled).toBe(false);
  });

  it('Kerberos not available here (45f1a82): a warning with the reason; saving is still allowed', async () => {
    // available or not read: no warning
    const first = show(<Fields />);
    expect(screen.queryByTestId('winrm-kerberos-unavailable')).toBeNull();
    first.unmount();
    const KRB_OFF = {
      ...SAFE,
      kerberos: { available: false, reason: 'password_extension_missing' },
    };
    const { unmount } = show(<Fields p={KRB_OFF} />);
    expect(screen.getByTestId('winrm-kerberos-unavailable')).toHaveTextContent(
      'cannot sign in with a password; use a keytab file instead',
    );
    expect(
      winrmFormErrors(
        { ...winrmFormFrom(null), username: 'u@EXAMPLE.TEST', password: 'x' },
        null,
        KRB_OFF,
      ),
    ).toEqual([]);
    fireEvent.change(screen.getByTestId('winrm-auth'), { target: { value: 'basic' } });
    expect(screen.queryByTestId('winrm-kerberos-unavailable')).toBeNull();
    unmount();
    await i18n.changeLanguage('he');
    show(<Fields p={{ ...SAFE, kerberos: { available: false, reason: 'gssapi_missing' } }} />);
    expect(screen.getByTestId('winrm-kerberos-unavailable')).toHaveTextContent('ספריית Kerberos');
    await i18n.changeLanguage('en');
  });

  // The texts come from the pure `serviceIdentityReasonText` (one render per reason made this test
  // slow enough to pass the 5 s test limit under a loaded CI); one render shows the field uses it.
  it.each(['en', 'he'] as const)('every reason has its own text (%s)', async (lang) => {
    await i18n.changeLanguage(lang);
    const ti = ((k: string, o?: Record<string, unknown>) =>
      i18n.t(`infra.${k}`, o ?? {})) as Parameters<typeof serviceIdentityReasonText>[0];
    const texts = new Set<string>();
    for (const r of [...WINRM_SI_REASONS, null]) {
      const t = serviceIdentityReasonText(ti, SI_OFF(r).serviceIdentity);
      expect(t).not.toMatch(/s3\.si\./);
      expect(t).not.toBe('');
      texts.add(t);
    }
    expect(texts.size).toBe(WINRM_SI_REASONS.length + 1);
    show(<Fields p={SI_OFF('container')} />);
    expect(screen.getByTestId('winrm-si-reason')).toHaveTextContent(
      serviceIdentityReasonText(ti, SI_OFF('container').serviceIdentity),
    );
  });

  it('KDC with SSO Kerberos (b7346f3): the help line; the saved warning at the field until a KDC is entered', () => {
    const { unmount } = show(<Fields />);
    expect(
      screen.getByText(/If the NetworkMonitor web login uses Kerberos \(SSO\)/),
    ).toBeInTheDocument();
    expect(screen.queryByTestId('winrm-kdc-required')).toBeNull();
    unmount();
    show(
      <Fields
        existing={{ ...stored, kdc: null, warnings: ['kdc_required_with_sso'] }}
        init={{ kdc: '' }}
      />,
    );
    expect(screen.getByTestId('winrm-kdc-required')).toHaveTextContent(
      'domain controllers are not looked up in DNS: enter the KDC',
    );
    fireEvent.change(screen.getByTestId('winrm-kdc'), { target: { value: 'dc01.example.test' } });
    expect(screen.queryByTestId('winrm-kdc-required')).toBeNull();
  });

  it('a test answering kdc_required_with_sso shows the hint at the field (prop)', () => {
    show(<Fields kdcRequired init={{ kdc: '' }} />);
    expect(screen.getByTestId('winrm-kdc-required')).toBeInTheDocument();
  });

  it('Hebrew at phone width: the fields in Hebrew, user name LTR', async () => {
    stubViewport(390);
    await i18n.changeLanguage('he');
    show(<Fields />);
    expect(screen.getByText('שיטת כניסה')).toBeInTheDocument();
    expect(
      within(screen.getByTestId('winrm-auth')).getByRole('option', { name: 'Kerberos (מומלץ)' }),
    ).toBeInTheDocument();
    expect(screen.getByTestId('winrm-username')).toHaveAttribute('dir', 'ltr');
  });
});

describe('[infra-S3] S3-F1 winrm connection test', () => {
  const ok = {
    ok: true,
    kind: 'winrm',
    host: 'srv01.example.test',
    port: 5986,
    ms: 420,
    steps: ['resolve', 'connect', 'tls', 'auth', 'identify', 'query', 'privileges'].map((s) => ({
      step: s,
      ok: true,
      detail: '',
      ms: 5,
    })),
    about: {
      caption: 'Microsoft Windows Server 2022 Standard',
      version: '10.0.20348',
      product_type: 3,
    },
    privileges: priv(),
    certificate_sha256: PIN,
  };
  const input = winrmFormToInput({ ...winrmFormFrom(null), username: 'u@R', password: SECRET });

  it('unsaved credentials: kind winrm; seven steps; Windows version; privilege report with the UAC note; no accept', async () => {
    const calls = mockFetch(
      routes({}, (m, url) =>
        m === 'POST' && url === '/api/connection-profiles/test'
          ? { status: 200, body: ok }
          : undefined,
      ),
    );
    wrap(
      <WinrmTestDialog
        open
        onClose={() => undefined}
        name="srv01"
        deviceId={8}
        credentials={input}
      />,
    );
    fireEvent.click(await screen.findByTestId('winrm-test-run'));
    const res = await screen.findByTestId('winrm-test-result');
    expect(tests(calls)[0].body).toEqual({ kind: 'winrm', device_id: 8, credentials: input });
    expect(
      within(screen.getByTestId('winrm-test-steps'))
        .getAllByRole('listitem')
        .map((li) => li.textContent?.split(':')[0]),
    ).toEqual([
      'Name lookup',
      'Connection',
      'Certificate (TLS)',
      'Sign-in',
      'WS-Management identify',
      'Request',
      'Privileges',
    ]);
    expect(screen.getByTestId('winrm-about')).toHaveTextContent(
      'Microsoft Windows Server 2022 Standard · 10.0.20348 · server',
    );
    expect(within(res).getByTestId('vs-priv-state')).toHaveAttribute('data-state', 'excess');
    expect(within(res).getByTestId('priv-note')).toHaveAttribute('data-note', 'uac_filtered');
    expect(screen.queryByRole('button', { name: /accept/i })).toBeNull();
  });

  const failWith = (reason: string | null, l10n: { en: string; he: string } | null) => ({
    status: 502,
    body: {
      error: {
        code: 'winrm_error',
        message: 'plain English failure',
        details: [
          {
            step: 'auth',
            steps: [{ step: 'resolve', ok: true, detail: '', ms: 2 }],
            certificate_sha256: null,
            reason,
            message_l10n: l10n,
          },
        ],
      },
    },
  });
  async function runFail(resp: ReturnType<typeof failWith>, lang: 'en' | 'he' = 'en') {
    mockFetch(
      routes({ lang }, (m, url) =>
        m === 'POST' && url === '/api/connection-profiles/test' ? resp : undefined,
      ),
    );
    const v = wrap(
      <WinrmTestDialog
        open
        onClose={() => undefined}
        name="srv01"
        deviceId={8}
        credentials={input}
      />,
    );
    fireEvent.click(await screen.findByTestId('winrm-test-run'));
    await screen.findByTestId('winrm-test-steps');
    return v;
  }

  it.each(WINRM_REASONS)(
    'reason %s renders in English and Hebrew (own text without message_l10n)',
    async (reason) => {
      const en = await runFail(failWith(reason, null));
      const t1 = screen.getByTestId('winrm-test-reason');
      expect(t1).toHaveAttribute('data-reason', reason);
      expect(t1.textContent).toBe(i18n.t(`infra.s3.reason.${reason}`, { lng: 'en' }));
      expect(t1.textContent).not.toBe(`infra.s3.reason.${reason}`);
      en.unmount();
      vi.unstubAllGlobals();
      await i18n.changeLanguage('he');
      await runFail(failWith(reason, null), 'he');
      const t2 = screen.getByTestId('winrm-test-reason');
      expect(t2.textContent).toBe(i18n.t(`infra.s3.reason.${reason}`, { lng: 'he' }));
      expect(t2.textContent).toMatch(/[֐-׿]/);
    },
  );

  it('the test reports its reason to the form (kdc_required_with_sso)', async () => {
    const got: string[] = [];
    mockFetch(
      routes({}, (m, url) =>
        m === 'POST' && url === '/api/connection-profiles/test'
          ? failWith('kdc_required_with_sso', null)
          : undefined,
      ),
    );
    wrap(
      <WinrmTestDialog
        open
        onClose={() => undefined}
        name="srv01"
        deviceId={8}
        credentials={input}
        onReason={(r) => got.push(r)}
      />,
    );
    fireEvent.click(await screen.findByTestId('winrm-test-run'));
    await screen.findByTestId('winrm-test-reason');
    expect(got).toContain('kdc_required_with_sso');
  });

  it('message_l10n wins over the own text; an unknown reason without it → the plain error', async () => {
    const v = await runFail(
      failWith('clock_skew', { en: 'Server says: skew 7 min.', he: 'השרת אומר: הפרש 7 דקות.' }),
    );
    expect(screen.getByTestId('winrm-test-reason')).toHaveTextContent('Server says: skew 7 min.');
    v.unmount();
    vi.unstubAllGlobals();
    await runFail(failWith('something_new', null));
    expect(screen.queryByTestId('winrm-test-reason')).toBeNull();
    expect(screen.getByText('plain English failure')).toBeInTheDocument();
  });

  it('pin offer only with certificate checks off', async () => {
    mockFetch(
      routes({}, (m, url) =>
        m === 'POST' && url === '/api/connection-profiles/test'
          ? { status: 200, body: ok }
          : undefined,
      ),
    );
    const onPin = vi.fn();
    const v = wrap(
      <WinrmTestDialog
        open
        onClose={() => undefined}
        name="srv01"
        deviceId={8}
        credentials={input}
        verifyTls
        onPin={onPin}
      />,
    );
    fireEvent.click(await screen.findByTestId('winrm-test-run'));
    await screen.findByTestId('winrm-test-cert');
    expect(screen.queryByTestId('winrm-test-pin')).toBeNull();
    expect(screen.getByTestId('winrm-test-verify-hint')).toBeInTheDocument();
    v.unmount();
    wrap(
      <WinrmTestDialog
        open
        onClose={() => undefined}
        name="srv01"
        deviceId={8}
        credentials={{ ...input, verify_tls: false, pinned_sha256: 'cd'.repeat(32) }}
        verifyTls={false}
        onPin={onPin}
      />,
    );
    fireEvent.click(await screen.findByTestId('winrm-test-run'));
    fireEvent.click(await screen.findByTestId('winrm-test-pin'));
    expect(onPin).toHaveBeenCalledWith(PIN);
  });

  it('[1.8.1] saved profile, device outside it: 422 names password and keytab → write-only inputs → retry sends them', async () => {
    const calls = mockFetch(
      routes({}, (m, url, body) => {
        if (m !== 'POST' || url !== '/api/connection-profiles/9/test') return undefined;
        const c = ((body as { credentials?: Record<string, unknown> }).credentials ?? {}) as Record<
          string,
          unknown
        >;
        return c.password && c.keytab
          ? { status: 200, body: ok }
          : {
              status: 422,
              body: {
                error: {
                  code: 'secret_required',
                  message: 'x',
                  details: ['password', 'keytab'].map((f) => ({
                    loc: ['body', 'credentials', f],
                    msg: 'required for this target',
                  })),
                },
              },
            };
      }),
    );
    wrap(
      <WinrmTestDialog open onClose={() => undefined} name="Win ro" profileId={9} deviceId={8} />,
    );
    fireEvent.click(await screen.findByTestId('winrm-test-run'));
    expect(await screen.findByTestId('winrm-test-secret-required')).toBeInTheDocument();
    const box = screen.getByTestId('winrm-test-secrets');
    expect(box).toHaveTextContent('Keytab file');
    const pw = within(box).getByTestId('winrm-test-secret-password') as HTMLInputElement;
    expect(pw.type).toBe('password');
    fireEvent.change(pw, { target: { value: SECRET } });
    fireEvent.change(within(box).getByTestId('winrm-test-secret-keytab'), {
      target: { files: [new File([new Uint8Array([5, 2, 0, 1])], 'k.keytab')] },
    });
    await within(box).findByText('Keytab read for this test.');
    fireEvent.click(screen.getByTestId('winrm-test-run'));
    await screen.findByTestId('winrm-test-result');
    expect(
      (tests(calls, '/api/connection-profiles/9/test')[1].body as { credentials: unknown })
        .credentials,
    ).toEqual({
      password: SECRET,
      keytab: 'BQIAAQ==',
    });
  });

  it('QA2: manual values (no profile): after 422 the typed password is sent with them; manual wording (en / he)', async () => {
    // a stored password is kept (none typed): the manual values carry no password
    const noPw = winrmFormToInput({ ...winrmFormFrom(null), username: 'u@R' });
    const calls = mockFetch(
      routes({}, (m, url, body) => {
        if (m !== 'POST' || url !== '/api/connection-profiles/test') return undefined;
        const c = (body as { credentials?: Record<string, unknown> }).credentials ?? {};
        return c.password
          ? { status: 200, body: ok }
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
      <WinrmTestDialog
        open
        onClose={() => undefined}
        name="srv01"
        deviceId={8}
        credentials={noPw}
      />,
    );
    fireEvent.click(await screen.findByTestId('winrm-test-run'));
    const req = await screen.findByTestId('winrm-test-secret-required');
    expect(req).toHaveTextContent('The stored secret is not sent with these changed settings');
    expect(req.textContent).not.toMatch(/profile/);
    fireEvent.change(
      within(screen.getByTestId('winrm-test-secrets')).getByTestId('winrm-test-secret-password'),
      {
        target: { value: SECRET },
      },
    );
    fireEvent.click(screen.getByTestId('winrm-test-run'));
    await screen.findByTestId('winrm-test-result');
    const sent = tests(calls);
    expect(sent).toHaveLength(2);
    expect(
      (sent[0].body as { credentials: Record<string, unknown> }).credentials.password,
    ).toBeUndefined();
    expect((sent[1].body as { credentials: unknown }).credentials).toEqual({
      ...input,
      password: SECRET,
    });
    expect(i18n.t('infra.f0.secret.requiredManual', { lng: 'he' })).toMatch(/[\u0590-\u05FF]/);
  });

  it('[1.8.1] typed address with a stored certificate key: asked up front', async () => {
    const calls = mockFetch(
      routes({}, (m, url) => {
        if (m === 'GET' && url === '/api/connection-profiles/9')
          return {
            status: 200,
            body: {
              id: 9,
              kind: 'winrm',
              name: 'p',
              description: '',
              credentials: { ...stored, auth: 'certificate', client_key_set: true },
            },
          };
        if (m === 'POST' && url === '/api/connection-profiles/9/test')
          return { status: 200, body: ok };
        return undefined;
      }),
    );
    wrap(
      <WinrmTestDialog open onClose={() => undefined} name="Win cert" profileId={9} deviceId={8} />,
    );
    fireEvent.click(await screen.findByRole('radio', { name: 'An address' }));
    const box = await screen.findByTestId('winrm-test-secrets');
    expect(screen.getByTestId('winrm-test-secret-upfront')).toBeInTheDocument();
    expect(within(box).queryByTestId('winrm-test-secret-password')).toBeNull();
    fireEvent.change(within(box).getByTestId('winrm-test-secret-client_key_pem'), {
      target: { value: KEY },
    });
    fireEvent.change(screen.getByTestId('winrm-test-host'), {
      target: { value: 'srv02.example.test' },
    });
    fireEvent.click(screen.getByTestId('winrm-test-run'));
    await screen.findByTestId('winrm-test-result');
    expect(tests(calls, '/api/connection-profiles/9/test')).toHaveLength(1);
    expect(
      (tests(calls, '/api/connection-profiles/9/test')[0].body as { credentials: unknown })
        .credentials,
    ).toEqual({
      client_key_pem: KEY,
    });
  });
});

describe('[infra-S3] S3-F1 profile kind and node section', () => {
  it('[1.11 stage D] not in use: the kind is not offered and the capability is not read', async () => {
    const calls = mockFetch(routes({ features: {} }));
    wrap(<ProfileForm open onClose={() => undefined} />);
    const kinds = await screen.findByTestId('profile-kind');
    await new Promise((r) => setTimeout(r, 20));
    expect(within(kinds).queryByRole('radio', { name: 'WinRM' })).toBeNull();
    expect(calls.some((c) => c.url.startsWith('/api/infra/kinds'))).toBe(false);
  });

  it('the profile form reads the capability from GET /api/infra/kinds (ON only)', async () => {
    const calls = mockFetch(
      routes({}, (_m, url) =>
        url === '/api/infra/kinds'
          ? {
              status: 200,
              body: {
                items: [],
                capabilities: {
                  winrm_service_identity: {
                    available: true,
                    reason: null,
                    identity: 'EXAMPLE\\netmon-gmsa$',
                  },
                },
              },
            }
          : undefined,
      ),
    );
    wrap(<ProfileForm open onClose={() => undefined} />);
    const kinds = await screen.findByTestId('profile-kind');
    fireEvent.click(await within(kinds).findByRole('radio', { name: 'WinRM' }));
    await waitFor(() =>
      expect(
        (
          within(screen.getByTestId('winrm-auth')).getByRole('option', {
            name: /Service identity/,
          }) as HTMLOptionElement
        ).disabled,
      ).toBe(false),
    );
    expect(calls.filter((c) => c.url === '/api/infra/kinds')).toHaveLength(1);
  });

  it('ON: a new winrm profile (Kerberos with a password); the request', async () => {
    const calls = mockFetch(
      routes({}, (m, url) =>
        m === 'POST' && url === '/api/connection-profiles'
          ? {
              status: 201,
              body: { id: 9, kind: 'winrm', name: 'Win ro', description: '', credentials: stored },
            }
          : undefined,
      ),
    );
    wrap(<ProfileForm open onClose={() => undefined} />);
    const kinds = await screen.findByTestId('profile-kind');
    fireEvent.click(await within(kinds).findByRole('radio', { name: 'WinRM' }));
    expect(screen.getByText('WinRM credentials (Windows)')).toBeInTheDocument();
    fireEvent.change(screen.getByRole('textbox', { name: /Name/ }), {
      target: { value: 'Win ro' },
    });
    fireEvent.change(screen.getByTestId('winrm-username'), {
      target: { value: 'netmon@EXAMPLE.TEST' },
    });
    const save = screen.getByRole('button', { name: 'Save' }) as HTMLButtonElement;
    expect(save.disabled).toBe(true);
    fireEvent.change(screen.getByTestId('winrm-password'), { target: { value: SECRET } });
    await waitFor(() => expect(save.disabled).toBe(false));
    fireEvent.click(save);
    await waitFor(() => expect(calls.some((c) => c.method === 'POST')).toBe(true));
    expect(calls.find((c) => c.method === 'POST')!.body).toEqual({
      kind: 'winrm',
      name: 'Win ro',
      description: '',
      credentials: {
        auth: 'kerberos',
        username: 'netmon@EXAMPLE.TEST',
        password: SECRET,
        realm: null,
        kdc: null,
        spn_host: null,
        client_cert_pem: null,
        transport: 'https',
        port: null,
        verify_tls: true,
        ca_pem: null,
        pinned_sha256: null,
      },
    });
  });

  it('device form: OFF no winrm section; ON manual credentials PUT after the PATCH, no secret in a URL', async () => {
    // [1.11 stage D] "OFF" = infrastructure not in use
    let calls = mockFetch(routes({ features: {} }));
    const { unmount } = wrap(<DeviceFormModal open onClose={() => undefined} device={dev} />);
    await screen.findByRole('button', { name: 'Save' });
    await new Promise((r) => setTimeout(r, 20));
    expect(screen.queryByTestId('winrm-section')).toBeNull();
    unmount();
    vi.unstubAllGlobals();

    calls = mockFetch(routes({}));
    wrap(<DeviceFormModal open onClose={() => undefined} device={dev} />);
    const sec = await screen.findByTestId('winrm-section');
    fireEvent.click(
      within(within(sec).getByTestId('winrm-mode')).getByRole('radio', { name: 'Manual' }),
    );
    fireEvent.change(within(sec).getByTestId('winrm-username'), { target: { value: 'u@R' } });
    fireEvent.change(within(sec).getByTestId('winrm-password'), { target: { value: SECRET } });
    const save = screen.getByRole('button', { name: 'Save' }) as HTMLButtonElement;
    await waitFor(() => expect(save.disabled).toBe(false));
    fireEvent.click(save);
    await waitFor(() => expect(calls.some((c) => c.method === 'PUT')).toBe(true));
    const putAt = calls.findIndex((c) => c.method === 'PUT');
    expect(putAt).toBeGreaterThan(calls.findIndex((c) => c.method === 'PATCH'));
    expect(calls[putAt].url).toBe('/api/devices/8/node-credentials/winrm');
    expect((calls[putAt].body as { credentials: { password: string } }).credentials.password).toBe(
      SECRET,
    );
    expect(calls.some((c) => c.url.includes(SECRET))).toBe(false);
  });

  it('Hebrew at phone width: the section in Hebrew', async () => {
    stubViewport(390);
    mockFetch(routes({ lang: 'he' }));
    wrap(<DeviceFormModal open onClose={() => undefined} device={dev} />);
    const sec = await screen.findByTestId('winrm-section');
    await waitFor(() =>
      expect(within(sec).getByText('פרטי התחברות ל-WinRM ‏(Windows)')).toBeInTheDocument(),
    );
  });
});

describe('"In effect now" with no credential: each section its own text', () => {
  it.each([
    ['en', infraEn],
    ['he', infraHe],
  ] as const)(
    'WinRM says no WinRM credential; the HTTPS API keeps its own (%s)',
    async (lang, L) => {
      await i18n.changeLanguage(lang);
      mockFetch(routes({ lang }));
      wrap(<DeviceFormModal open onClose={() => undefined} device={dev} />);
      const winrm = await screen.findByTestId('winrm-section');
      await waitFor(() =>
        expect(within(winrm).getByText(L.s3.cred.originNone)).toBeInTheDocument(),
      );
      expect(within(winrm).queryByText(L.f0.cred.originNone)).toBeNull();
      expect(L.s3.cred.originNone).not.toBe(L.f0.cred.originNone);
      const http = screen.getByTestId('http-api-section');
      expect(within(http).getByText(L.f0.cred.originNone)).toBeInTheDocument();
    },
  );
});

describe('[infra-S5] 422 ntlm_disabled on save (winrm)', () => {
  const refuse = {
    status: 422,
    body: { error: { code: 'ntlm_disabled', message: 'NTLM disabled', details: null } },
  };
  it.each(['en', 'he'] as const)(
    'profile form: the protection named with a link to it (%s)',
    async (lang) => {
      await i18n.changeLanguage(lang);
      mockFetch(
        routes(
          { lang, settings: { infra_winrm_https_only: true, infra_ntlm_allowed: true } },
          (m, url) => (m === 'POST' && url === '/api/connection-profiles' ? refuse : undefined),
        ),
      );
      wrap(<ProfileForm open onClose={() => undefined} />);
      const kinds = await screen.findByTestId('profile-kind');
      fireEvent.click(await within(kinds).findByRole('radio', { name: 'WinRM' }));
      fireEvent.change(
        screen.getByRole('textbox', {
          name: new RegExp(`^${i18n.t('profiles.name', { lng: lang })}\\s*\\*?$`),
        }),
        { target: { value: 'p' } },
      );
      fireEvent.change(screen.getByTestId('winrm-auth'), { target: { value: 'ntlm' } });
      fireEvent.change(screen.getByTestId('winrm-username'), { target: { value: 'D\\u' } });
      fireEvent.change(screen.getByTestId('winrm-password'), { target: { value: SECRET } });
      const save = screen.getByRole('button', {
        name: i18n.t('common.save', { lng: lang }),
      }) as HTMLButtonElement;
      await waitFor(() => expect(save.disabled).toBe(false));
      fireEvent.click(save);
      const n = await screen.findByTestId('ntlm-disabled');
      expect(n.textContent).toBe(
        `${i18n.t('infra.s5.ntlmOff', { lng: lang })} ${i18n.t('infra.s3.cred.protectionLink', { lng: lang })}`,
      );
      expect(within(n).getByRole('link')).toHaveAttribute(
        'href',
        '/settings?tab=features#infra-protections',
      );
      expect(screen.queryByText('NTLM disabled')).toBeNull();
    },
  );

  it('device form: the section says it with the link; the form error in the viewer language', async () => {
    mockFetch(
      routes({ settings: { infra_winrm_https_only: true, infra_ntlm_allowed: true } }, (m, url) =>
        m === 'PUT' && url === '/api/devices/8/node-credentials/winrm' ? refuse : undefined,
      ),
    );
    wrap(<DeviceFormModal open onClose={() => undefined} device={dev} />);
    const sec = await screen.findByTestId('winrm-section');
    fireEvent.click(
      within(within(sec).getByTestId('winrm-mode')).getByRole('radio', { name: 'Manual' }),
    );
    fireEvent.change(within(sec).getByTestId('winrm-auth'), { target: { value: 'ntlm' } });
    fireEvent.change(within(sec).getByTestId('winrm-username'), { target: { value: 'D\\u' } });
    fireEvent.change(within(sec).getByTestId('winrm-password'), { target: { value: SECRET } });
    const save = screen.getByRole('button', { name: 'Save' }) as HTMLButtonElement;
    await waitFor(() => expect(save.disabled).toBe(false));
    fireEvent.click(save);
    const n = await within(sec).findByTestId('ntlm-disabled');
    expect(within(n).getByRole('link', { name: 'Settings › Protections' })).toBeInTheDocument();
    expect(screen.getByRole('alert')).toHaveTextContent(
      'NTLM is turned off under Settings › Protections',
    );
  });
});
