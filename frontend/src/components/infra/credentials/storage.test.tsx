// [infra-S2] S2-F1: the `storage_api` credential kind (data-model § [infra-S2] Credential kind
// `storage_api`; api.md § [infra-S2] connection test), contract-mocked: form rules (auth basic,
// password write-only, pin only with certificate checks off), the profile kind (only while
// `infra_storage` is ON), the group / device section, the connection test with its five steps, the
// cluster read, the account scope, the privilege report with the excess list and the `broad_read`
// information line, the pin offer only with certificate checks off, the < 9.6 message; he / en, phone.
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { MemoryRouter } from 'react-router';
import i18n from '../../../i18n';
import { ApiError } from '../../../api/client';
import { AuthProvider } from '../../../hooks/auth';
import { ToastProvider } from '../../toast';
import { DeviceFormModal } from '../../EntityForms';
import { ProfileForm } from '../../profiles/ProfileForm';
import { adminUser, mockFetch } from '../../../test/v13';
import { stubViewport } from '../../../test/dash';
import type { NodeCredentialState } from '../../../api/infra';
import type { StorageCredentials } from '../../../api/infraStorage';
import type { PrivilegeReport } from '../../../api/infraVsphere';
import type { Device } from '../../../api/types';
import { PrivilegeReportView } from '../vsphere/PrivilegeReport';
import { StorageTestDialog } from './StorageTestDialog';
import {
  storageFailureOf,
  storageFormErrors,
  storageFormFrom,
  storageFormToInput,
} from './storageForm';

const PIN = 'ab'.repeat(32);
const SECRET = 'Ontap-Secret#7';
const stored: StorageCredentials = {
  auth: 'basic',
  username: 'netmon-ro',
  password: null,
  password_set: true,
  port: 443,
  verify_tls: true,
  ca_pem: null,
  pinned_sha256: null,
};
const dev = {
  id: 8,
  group_id: 1,
  name: 'cluster1',
  host: '10.0.0.30',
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
  state: 'read_only',
  method: 'ontap_role',
  excess: [],
  digest: null,
  checked_at: '2026-12-03T09:00:00Z',
  blocking: false,
  message_l10n: { en: 'The account has read rights only.', he: 'לחשבון הרשאות קריאה בלבד.' },
  notes: [],
  ...extra,
});
const broad = priv({ notes: ['broad_read'] });
const excess = priv({
  state: 'excess',
  blocking: true,
  digest: 'f'.repeat(64),
  excess: [
    { privilege: 'role admin (predefined)', entities: ['http', 'ontapi', 'ssh'], more: 0 },
    { privilege: 'role ops: /api/storage/volumes all', entities: ['http'], more: 0 },
  ],
  message_l10n: {
    en: 'The account has 2 rights beyond read.',
    he: 'לחשבון 2 הרשאות מעבר לקריאה.',
  },
});

type Over = (
  m: string,
  url: string,
  body: unknown,
) => { status: number; body?: unknown } | undefined;
function routes(features: Record<string, boolean>, over?: Over, lang: 'en' | 'he' = 'en') {
  return (m: string, url: string, body: unknown) => {
    const o = over?.(m, url, body);
    if (o) return o;
    if (url.startsWith('/api/setup/status'))
      return { status: 200, body: { setup_required: false } };
    if (url.startsWith('/api/auth/me'))
      return { status: 200, body: { user: { ...adminUser, language: lang } } };
    if (url.startsWith('/api/settings/public'))
      return { status: 200, body: { default_language: lang, features } };
    if (url.startsWith('/api/connection-profiles?'))
      return { status: 200, body: { items: [], total: 0, page: 1, page_size: 1000 } };
    if (/\/node-credentials$/.test(url) && m === 'GET')
      return {
        status: 200,
        body: { items: [nodeState('http_api'), nodeState('storage_api')] },
      };
    if (/\/node-credentials\/storage_api$/.test(url) && m === 'PUT')
      return {
        status: 200,
        body: nodeState('storage_api', { mode: 'manual', credentials: stored as never }),
      };
    if (url === '/api/devices/8' && m === 'PATCH') return { status: 200, body: dev };
    if (url.startsWith('/api/tree')) return { status: 200, body: { groups: [], ungrouped: [] } };
    return undefined;
  };
}

function wrap(node: React.ReactNode) {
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

const ON = { infra_storage: true };

beforeEach(async () => {
  stubViewport(1280);
  await i18n.changeLanguage('en');
});
afterEach(async () => {
  vi.unstubAllGlobals();
  await i18n.changeLanguage('en');
});

describe('[infra-S2] S2-F1 storage_api form logic', () => {
  it('needs a user name and a password unless one is stored; port range', () => {
    const f = storageFormFrom(null);
    expect(storageFormErrors(f, null)).toEqual(['username', 'password']);
    expect(storageFormErrors({ ...f, username: 'm', password: 'x' }, null)).toEqual([]);
    const g = storageFormFrom(stored);
    expect(g.password).toBe('');
    expect(storageFormErrors(g, stored)).toEqual([]);
    expect(storageFormErrors({ ...g, passwordClear: true }, stored)).toEqual(['password']);
    expect(storageFormErrors({ ...g, port: '70000' }, stored)).toEqual(['port']);
  });

  it('certificate checks off need a pin of 64 hex characters', () => {
    const g = storageFormFrom(stored);
    expect(storageFormErrors({ ...g, verify_tls: false }, stored)).toEqual(['pinRequired']);
    expect(storageFormErrors({ ...g, verify_tls: false, pinned_sha256: PIN }, stored)).toEqual([]);
    expect(storageFormErrors({ ...g, pinned_sha256: 'zz' }, stored)).toEqual(['pinFormat']);
  });

  it('request: auth basic; the password only when typed, "" when cleared; never a stored one', () => {
    const g = storageFormFrom({ ...stored, port: 8443 });
    expect(storageFormToInput(g)).toEqual({
      auth: 'basic',
      username: 'netmon-ro',
      port: 8443,
      verify_tls: true,
      ca_pem: null,
      pinned_sha256: null,
    });
    expect(storageFormToInput({ ...g, password: SECRET }).password).toBe(SECRET);
    expect(storageFormToInput({ ...g, passwordClear: true }).password).toBe('');
  });

  it('reads the 502 storage_api_error details only', () => {
    const e = new ApiError(502, 'storage_api_error', 'about: ONTAP REST is available from 9.6', [
      { step: 'about', steps: [], certificate_sha256: null } as never,
    ]);
    expect(storageFailureOf(e)).toEqual({ step: 'about', steps: [], certificate_sha256: null });
    expect(storageFailureOf(new ApiError(502, 'vsphere_error', 'x', null))).toBeNull();
  });
});

describe('[infra-S2] S2-F1 privilege report of an ONTAP account', () => {
  it('broad_read: an information line with the custom-role recipe; read-only state', () => {
    render(<PrivilegeReportView report={broad} source="storage" />);
    expect(screen.getByTestId('vs-priv-state')).toHaveAttribute('data-state', 'read_only');
    const note = screen.getByTestId('priv-note');
    expect(note).toHaveAttribute('data-note', 'broad_read');
    expect(note).toHaveTextContent('built-in readonly role reads more than needed');
    expect(note).toHaveTextContent('custom role');
    expect(screen.queryByTestId('vs-priv-blocking')).toBeNull();
  });

  it('excess: the entries with their applications; warning-only in ONTAP words', () => {
    render(<PrivilegeReportView report={{ ...excess, blocking: false }} source="storage" />);
    const items = screen.getAllByTestId('vs-priv-item');
    expect(items[0]).toHaveTextContent('role admin (predefined) on http, ontapi, ssh');
    expect(items[1]).toHaveTextContent('role ops: /api/storage/volumes all');
    expect(screen.getByTestId('vs-priv-blocking')).toHaveTextContent('can change the cluster');
  });

  it('a vSphere report without notes (older server) shows no note line', () => {
    const { notes: _n, ...old } = priv({ method: 'has_privilege_on_entities' });
    void _n;
    render(<PrivilegeReportView report={old as PrivilegeReport} />);
    expect(screen.queryByTestId('priv-note')).toBeNull();
  });
});

describe('[infra-S2] S2-F1 connection test', () => {
  const ok = (
    privileges: PrivilegeReport,
    account: { scope: string; svm: string | null } = { scope: 'cluster', svm: null },
  ) => ({
    ok: true,
    kind: 'storage_api',
    host: '10.0.0.30',
    port: 443,
    ms: 410,
    steps: [
      { step: 'connect', ok: true, detail: '10.0.0.30:443', ms: 4 },
      { step: 'tls', ok: true, detail: 'TLSv1.3', ms: 12 },
      { step: 'auth', ok: true, detail: '', ms: 90 },
      { step: 'about', ok: true, detail: 'NetApp Release 9.12.1', ms: 30 },
      { step: 'privileges', ok: true, detail: '', ms: 60 },
    ],
    about: {
      product: 'ONTAP',
      version: '9.12.1',
      cluster_name: 'cluster1',
      cluster_uuid: '00000000-0000-4000-8000-000000000001',
    },
    account,
    privileges,
    certificate_sha256: PIN,
  });

  it('unsaved credentials: kind storage_api, five steps, version, account, report, no accept', async () => {
    const calls = mockFetch(
      routes(ON, (m, url) =>
        m === 'POST' && url === '/api/connection-profiles/test'
          ? { status: 200, body: ok(excess) }
          : undefined,
      ),
    );
    const input = storageFormToInput({ ...storageFormFrom(null), username: 'm', password: SECRET });
    wrap(
      <StorageTestDialog
        open
        onClose={() => undefined}
        name="cluster1"
        deviceId={8}
        credentials={input}
      />,
    );
    fireEvent.click(await screen.findByTestId('storage-test-run'));
    const res = await screen.findByTestId('storage-test-result');
    const body = calls.find((c) => c.url === '/api/connection-profiles/test')!.body;
    expect(body).toEqual({ kind: 'storage_api', device_id: 8, credentials: input });
    expect(
      within(screen.getByTestId('storage-test-steps'))
        .getAllByRole('listitem')
        .map((li) => li.textContent?.split(':')[0]),
    ).toEqual(['Connection', 'Certificate (TLS)', 'Sign-in', 'Version', 'Privileges']);
    expect(screen.getByTestId('storage-test-about')).toHaveTextContent(
      'ONTAP 9.12.1 · cluster cluster1',
    );
    expect(screen.getByTestId('storage-account')).toHaveTextContent('Cluster account');
    expect(within(res).getByTestId('vs-priv-state')).toHaveAttribute('data-state', 'excess');
    expect(within(res).getAllByTestId('vs-priv-item')).toHaveLength(2);
    expect(screen.queryByRole('button', { name: /accept/i })).toBeNull();
  });

  it('SVM account and broad_read note; saved profile path', async () => {
    const calls = mockFetch(
      routes(ON, (m, url) =>
        m === 'POST' && url === '/api/connection-profiles/4/test'
          ? { status: 200, body: ok(broad, { scope: 'svm', svm: 'svm_nfs' }) }
          : undefined,
      ),
    );
    wrap(<StorageTestDialog open onClose={() => undefined} name="ONTAP ro" profileId={4} />);
    fireEvent.click(await screen.findByRole('radio', { name: 'An address' }));
    fireEvent.change(screen.getByTestId('storage-test-host'), {
      target: { value: 'cluster1.example.test' },
    });
    fireEvent.click(screen.getByTestId('storage-test-run'));
    await screen.findByTestId('storage-test-result');
    expect(calls.find((c) => c.url === '/api/connection-profiles/4/test')!.body).toEqual({
      host: 'cluster1.example.test',
    });
    expect(screen.getByTestId('storage-account')).toHaveTextContent('SVM account (svm_nfs)');
    expect(screen.getByTestId('priv-note')).toHaveAttribute('data-note', 'broad_read');
    // no form: the fingerprint is shown, nothing to pin
    expect(screen.getByTestId('storage-test-cert')).toHaveTextContent(PIN);
    expect(screen.queryByTestId('storage-test-pin')).toBeNull();
  });

  const tlsFail = {
    status: 502,
    body: {
      error: {
        code: 'storage_api_error',
        message: 'tls: certificate not trusted',
        details: [
          {
            step: 'tls',
            steps: [
              { step: 'connect', ok: true, detail: '', ms: 3 },
              { step: 'tls', ok: false, detail: 'self-signed certificate', ms: 8 },
            ],
            certificate_sha256: PIN,
          },
        ],
      },
    },
  };

  it('pin rules: with certificate checks on, no pin button, the form is told how', async () => {
    mockFetch(
      routes(ON, (m, url) =>
        m === 'POST' && url === '/api/connection-profiles/test' ? tlsFail : undefined,
      ),
    );
    const onPin = vi.fn();
    wrap(
      <StorageTestDialog
        open
        onClose={() => undefined}
        name="cluster1"
        deviceId={8}
        credentials={storageFormToInput({ ...storageFormFrom(null), username: 'm', password: 'p' })}
        verifyTls
        onPin={onPin}
      />,
    );
    fireEvent.click(await screen.findByTestId('storage-test-run'));
    const steps = await screen.findByTestId('storage-test-steps');
    expect(
      within(steps)
        .getAllByRole('listitem')
        .map((li) => li.getAttribute('data-ok')),
    ).toEqual(['true', 'false']);
    expect(screen.getByTestId('storage-test-cert')).toHaveTextContent(PIN);
    expect(screen.queryByTestId('storage-test-pin')).toBeNull();
    expect(screen.getByTestId('storage-test-verify-hint')).toHaveTextContent(
      'The cluster certificate is not trusted',
    );
    expect(onPin).not.toHaveBeenCalled();
  });

  it('pin rules: with certificate checks off, "pin this certificate" fills the form', async () => {
    mockFetch(
      routes(ON, (m, url) =>
        m === 'POST' && url === '/api/connection-profiles/test' ? tlsFail : undefined,
      ),
    );
    const onPin = vi.fn();
    wrap(
      <StorageTestDialog
        open
        onClose={() => undefined}
        name="cluster1"
        deviceId={8}
        credentials={storageFormToInput({
          ...storageFormFrom(null),
          username: 'm',
          password: 'p',
          verify_tls: false,
          pinned_sha256: 'cd'.repeat(32),
        })}
        verifyTls={false}
        onPin={onPin}
      />,
    );
    fireEvent.click(await screen.findByTestId('storage-test-run'));
    fireEvent.click(await screen.findByTestId('storage-test-pin'));
    expect(onPin).toHaveBeenCalledWith(PIN);
    expect(screen.queryByTestId('storage-test-verify-hint')).toBeNull();
  });

  const failWith = (
    step: string,
    reason: string | null,
    l10n: { en: string; he: string } | null,
  ) => ({
    status: 502,
    body: {
      error: {
        code: 'storage_api_error',
        message: `${step}: plain English`,
        details: [
          {
            step,
            steps: [{ step: 'connect', ok: true, detail: '', ms: 3 }],
            certificate_sha256: null,
            reason,
            message_l10n: l10n,
          },
        ],
      },
    },
  });
  const runFail = async (resp: ReturnType<typeof failWith>, lang: 'en' | 'he' = 'en') => {
    mockFetch(
      routes(
        ON,
        (m, url) => (m === 'POST' && url === '/api/connection-profiles/test' ? resp : undefined),
        lang,
      ),
    );
    wrap(
      <StorageTestDialog
        open
        onClose={() => undefined}
        name="cluster1"
        deviceId={8}
        credentials={storageFormToInput({ ...storageFormFrom(null), username: 'm', password: 'p' })}
      />,
    );
    fireEvent.click(await screen.findByTestId('storage-test-run'));
    await screen.findByTestId('storage-test-steps');
  };

  it('another reason (not_ontap) at step about: the server text, not the 9.6 line', async () => {
    await runFail(
      failWith('about', 'not_ontap', {
        en: 'This system answered, but not as ONTAP.',
        he: 'המערכת ענתה, אבל לא כ-ONTAP.',
      }),
    );
    expect(screen.getByTestId('storage-test-reason')).toHaveTextContent('not as ONTAP');
    expect(screen.queryByTestId('storage-test-rest96')).toBeNull();
    expect(screen.queryByText('about: plain English')).toBeNull();
  });

  it('auth_failed in Hebrew: message_l10n in Hebrew', async () => {
    await i18n.changeLanguage('he');
    await runFail(
      failWith('auth', 'auth_failed', { en: 'Sign-in refused.', he: 'הכניסה נדחתה.' }),
      'he',
    );
    expect(screen.getByTestId('storage-test-reason')).toHaveTextContent('הכניסה נדחתה.');
  });

  it('no reason and no message_l10n (older server): the plain error, no 9.6 line', async () => {
    await runFail(failWith('about', null, null));
    expect(screen.getByText('about: plain English')).toBeInTheDocument();
    expect(screen.queryByTestId('storage-test-rest96')).toBeNull();
  });

  it('below ONTAP 9.6: fails at step about with the REST-from-9.6 message', async () => {
    mockFetch(
      routes(ON, (m, url) =>
        m === 'POST' && url === '/api/connection-profiles/test'
          ? {
              status: 502,
              body: {
                error: {
                  code: 'storage_api_error',
                  message: 'about: ONTAP REST is available from 9.6',
                  details: [
                    {
                      step: 'about',
                      steps: [
                        { step: 'connect', ok: true, detail: '', ms: 3 },
                        { step: 'tls', ok: true, detail: '', ms: 8 },
                        { step: 'auth', ok: true, detail: '', ms: 40 },
                        { step: 'about', ok: false, detail: 'HTTP 404', ms: 9 },
                      ],
                      certificate_sha256: null,
                      reason: 'rest_unavailable',
                      message_l10n: {
                        en: 'ONTAP REST is available from ONTAP 9.6',
                        he: 'ממשק REST של ONTAP קיים מגרסה 9.6',
                      },
                    },
                  ],
                },
              },
            }
          : undefined,
      ),
    );
    wrap(
      <StorageTestDialog
        open
        onClose={() => undefined}
        name="cluster1"
        deviceId={8}
        credentials={storageFormToInput({ ...storageFormFrom(null), username: 'm', password: 'p' })}
      />,
    );
    fireEvent.click(await screen.findByTestId('storage-test-run'));
    expect(await screen.findByTestId('storage-test-rest96')).toHaveTextContent(
      'ONTAP has a REST API from release 9.6',
    );
    expect(screen.queryByTestId('storage-test-cert')).toBeNull();
  });
});

describe('[infra-S2] S2-F1 profile kind and node section', () => {
  it('[1.11 stage D] not in use: the kind is not offered; in use (any area): offered', async () => {
    mockFetch(routes({}));
    const v = wrap(<ProfileForm open onClose={() => undefined} />);
    const kinds = await screen.findByTestId('profile-kind');
    await new Promise((r) => setTimeout(r, 20));
    expect(within(kinds).queryByRole('radio', { name: 'Storage API' })).toBeNull();
    v.unmount();
    vi.unstubAllGlobals();
    mockFetch(routes({ infra_virtualization: true }));
    wrap(<ProfileForm open onClose={() => undefined} />);
    const k2 = await screen.findByTestId('profile-kind');
    await waitFor(() =>
      expect(within(k2).getByRole('radio', { name: 'Storage API' })).toBeInTheDocument(),
    );
  });

  it('ON: a new storage_api profile; the request carries auth basic and the typed password', async () => {
    const calls = mockFetch(
      routes(ON, (m, url) =>
        m === 'POST' && url === '/api/connection-profiles'
          ? {
              status: 201,
              body: {
                id: 4,
                kind: 'storage_api',
                name: 'ONTAP ro',
                description: '',
                credentials: stored,
              },
            }
          : undefined,
      ),
    );
    wrap(<ProfileForm open onClose={() => undefined} />);
    const kinds = await screen.findByTestId('profile-kind');
    fireEvent.click(await within(kinds).findByRole('radio', { name: 'Storage API' }));
    expect(screen.getByText('Storage API credentials')).toBeInTheDocument();
    fireEvent.change(screen.getByRole('textbox', { name: /Name/ }), {
      target: { value: 'ONTAP ro' },
    });
    fireEvent.change(screen.getByTestId('storage-username'), { target: { value: 'netmon-ro' } });
    fireEvent.change(screen.getByTestId('storage-password'), { target: { value: SECRET } });
    fireEvent.click(screen.getByLabelText('Check the server certificate'));
    const save = screen.getByRole('button', { name: 'Save' }) as HTMLButtonElement;
    expect(screen.getByTestId('storage-pin').getAttribute('aria-invalid')).toBe('true');
    expect(save.disabled).toBe(true);
    fireEvent.change(screen.getByTestId('storage-pin'), { target: { value: PIN } });
    await waitFor(() => expect(save.disabled).toBe(false));
    fireEvent.click(save);
    await waitFor(() => expect(calls.some((c) => c.method === 'POST')).toBe(true));
    expect(calls.find((c) => c.method === 'POST')!.body).toEqual({
      kind: 'storage_api',
      name: 'ONTAP ro',
      description: '',
      credentials: {
        auth: 'basic',
        username: 'netmon-ro',
        password: SECRET,
        port: 443,
        verify_tls: false,
        ca_pem: null,
        pinned_sha256: PIN,
      },
    });
  });

  it('editing a stored profile: the password field is empty and nothing secret is echoed', async () => {
    mockFetch(routes(ON));
    wrap(
      <ProfileForm
        open
        onClose={() => undefined}
        profile={
          {
            id: 4,
            kind: 'storage_api',
            name: 'ONTAP ro',
            description: '',
            credentials: stored,
            usage: { groups: 0, devices: 1, discovery_profiles: 0, devices_effective: 1 },
            created_at: '2026-11-01T00:00:00Z',
            updated_at: '2026-11-01T00:00:00Z',
          } as never
        }
      />,
    );
    const pw = (await screen.findByTestId('storage-password')) as HTMLInputElement;
    expect(pw.value).toBe('');
    expect(pw.type).toBe('password');
    expect(screen.getByTestId('storage-username')).toHaveValue('netmon-ro');
  });

  it('device form: OFF no storage section; ON manual credentials PUT after the PATCH', async () => {
    // [1.11 stage D] "OFF" = infrastructure not in use
    let calls = mockFetch(routes({}));
    const { unmount } = wrap(<DeviceFormModal open onClose={() => undefined} device={dev} />);
    await screen.findByRole('button', { name: 'Save' });
    await new Promise((r) => setTimeout(r, 20));
    expect(screen.queryByTestId('storage-section')).toBeNull();
    expect(calls.some((c) => c.url.includes('storage'))).toBe(false);
    unmount();
    vi.unstubAllGlobals();

    calls = mockFetch(routes(ON));
    wrap(<DeviceFormModal open onClose={() => undefined} device={dev} />);
    const sec = await screen.findByTestId('storage-section');
    fireEvent.click(
      within(within(sec).getByTestId('storage-mode')).getByRole('radio', { name: 'Manual' }),
    );
    fireEvent.change(within(sec).getByTestId('storage-username'), { target: { value: 'm' } });
    fireEvent.change(within(sec).getByTestId('storage-password'), { target: { value: SECRET } });
    const save = screen.getByRole('button', { name: 'Save' }) as HTMLButtonElement;
    await waitFor(() => expect(save.disabled).toBe(false));
    fireEvent.click(save);
    await waitFor(() => expect(calls.some((c) => c.method === 'PUT')).toBe(true));
    const patchAt = calls.findIndex((c) => c.method === 'PATCH');
    const putAt = calls.findIndex((c) => c.method === 'PUT');
    expect(putAt).toBeGreaterThan(patchAt);
    expect(calls[putAt].url).toBe('/api/devices/8/node-credentials/storage_api');
    expect(calls[putAt].body).toEqual({
      credentials: {
        auth: 'basic',
        username: 'm',
        password: SECRET,
        port: 443,
        verify_tls: true,
        ca_pem: null,
        pinned_sha256: null,
      },
    });
    expect(calls.some((c) => c.url.includes(SECRET))).toBe(false);
    expect(calls.some((c) => c.url.endsWith('/node-credentials/http_api'))).toBe(false);
  });

  it('Hebrew, phone width: section, fields and the test texts in Hebrew', async () => {
    stubViewport(390);
    mockFetch(routes(ON, undefined, 'he'));
    wrap(<DeviceFormModal open onClose={() => undefined} device={dev} />);
    const sec = await screen.findByTestId('storage-section');
    await waitFor(() =>
      expect(within(sec).getByText('פרטי התחברות ל-API אחסון')).toBeInTheDocument(),
    );
    fireEvent.click(
      within(within(sec).getByTestId('storage-mode')).getByRole('radio', { name: 'ידני' }),
    );
    expect(within(sec).getByText('שם משתמש')).toBeInTheDocument();
    expect(within(sec).getByTestId('storage-username')).toHaveAttribute('dir', 'ltr');
  });

  it('Hebrew: the broad_read line and the account scope in Hebrew', async () => {
    await i18n.changeLanguage('he');
    render(<PrivilegeReportView report={broad} source="storage" />);
    expect(screen.getByTestId('priv-note')).toHaveTextContent('התפקיד המובנה readonly');
  });
});
