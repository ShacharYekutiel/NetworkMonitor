// [infra-S1] S1-F5: the `vsphere` credential kind (data-model § [infra-S1] Credential kind `vsphere`;
// api.md § [infra-S1] connection test), contract-mocked: form rules (password write-only, port, pin
// only together with certificate checks off), the profile kind, the group / device section, the
// connection test with its five steps, version, privilege report and pin offer; he / en, phone.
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
import type { PrivilegeReport, VsphereCredentials } from '../../../api/infraVsphere';
import type { Device } from '../../../api/types';
import { PrivilegeReportView } from '../vsphere/PrivilegeReport';
import { VsphereTestDialog } from './VsphereTestDialog';
import {
  vsphereFailureOf,
  vsphereFormErrors,
  vsphereFormFrom,
  vsphereFormToInput,
} from './vsphereForm';

const PIN = 'cd'.repeat(32);
const SECRET = 'Vc-Secret#1';
const stored: VsphereCredentials = {
  username: 'monitor@vsphere.local',
  password: null,
  password_set: true,
  port: 443,
  verify_tls: true,
  ca_pem: null,
  pinned_sha256: null,
};
const dev = {
  id: 7,
  group_id: 1,
  name: 'vc1',
  host: '10.0.0.20',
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
  method: 'has_privilege_on_entities',
  excess: [],
  digest: null,
  checked_at: '2026-12-03T09:00:00Z',
  blocking: false,
  message_l10n: { en: 'The account has read rights only.', he: 'לחשבון הרשאות קריאה בלבד.' },
  ...extra,
});
const excess = priv({
  state: 'excess',
  blocking: true,
  digest: 'e'.repeat(64),
  excess: [
    { privilege: 'VirtualMachine.Interact.PowerOff', entities: ['Datacenter', 'web01'], more: 0 },
    {
      privilege: 'Host.Config.Maintenance',
      entities: ['esx1', 'esx2', 'esx3', 'esx4', 'esx5'],
      more: 7,
    },
  ],
  message_l10n: {
    en: 'The account has 2 privileges beyond read.',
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
      return { status: 200, body: { items: [nodeState('http_api'), nodeState('vsphere')] } };
    if (/\/node-credentials\/vsphere$/.test(url) && m === 'PUT')
      return {
        status: 200,
        body: nodeState('vsphere', { mode: 'manual', credentials: stored as never }),
      };
    if (url === '/api/devices/7' && m === 'PATCH') return { status: 200, body: dev };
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

const ON = { infra_virtualization: true };

beforeEach(async () => {
  stubViewport(1280);
  await i18n.changeLanguage('en');
});
afterEach(async () => {
  vi.unstubAllGlobals();
  await i18n.changeLanguage('en');
});

describe('[infra-S1] S1-F5 vsphere form logic', () => {
  it('needs a user name and a password unless one is stored; port range', () => {
    const f = vsphereFormFrom(null);
    expect(vsphereFormErrors(f, null)).toEqual(['username', 'password']);
    expect(vsphereFormErrors({ ...f, username: 'm', password: 'x' }, null)).toEqual([]);
    // a stored password is kept by an empty field, but not when cleared
    const g = vsphereFormFrom(stored);
    expect(g.password).toBe('');
    expect(vsphereFormErrors(g, stored)).toEqual([]);
    expect(vsphereFormErrors({ ...g, passwordClear: true }, stored)).toEqual(['password']);
    expect(vsphereFormErrors({ ...g, port: '0' }, stored)).toEqual(['port']);
    expect(vsphereFormErrors({ ...g, port: '8443' }, stored)).toEqual([]);
    expect(vsphereFormErrors({ ...g, username: 'x'.repeat(257) }, stored)).toEqual(['username']);
  });

  it('a pin is required with certificate checks off, and must be 64 hex characters', () => {
    const g = vsphereFormFrom(stored);
    expect(vsphereFormErrors({ ...g, verify_tls: false }, stored)).toEqual(['pinRequired']);
    expect(
      vsphereFormErrors({ ...g, verify_tls: false, pinned_sha256: PIN.toUpperCase() }, stored),
    ).toEqual([]);
    expect(vsphereFormErrors({ ...g, pinned_sha256: 'ab:cd' }, stored)).toEqual(['pinFormat']);
    // a pin with checks on is allowed (checked as well)
    expect(vsphereFormErrors({ ...g, pinned_sha256: PIN }, stored)).toEqual([]);
  });

  it('request: password only when typed, "" when cleared; port default 443; pin normalised', () => {
    const g = vsphereFormFrom({ ...stored, port: 8443 });
    expect(g.port).toBe('8443');
    expect(vsphereFormToInput(g)).toEqual({
      username: 'monitor@vsphere.local',
      port: 8443,
      verify_tls: true,
      ca_pem: null,
      pinned_sha256: null,
    });
    expect(vsphereFormToInput({ ...g, port: '', password: SECRET })).toMatchObject({
      port: 443,
      password: SECRET,
    });
    expect(vsphereFormToInput({ ...g, passwordClear: true }).password).toBe('');
    const pin = PIN.match(/../g)!.join(':').toUpperCase();
    expect(vsphereFormToInput({ ...g, pinned_sha256: pin }).pinned_sha256).toBe(PIN);
  });

  it('reads the 502 vsphere_error details', () => {
    const e = new ApiError(502, 'vsphere_error', 'tls: certificate not trusted', [
      { step: 'tls', steps: [], certificate_sha256: PIN } as never,
    ]);
    expect(vsphereFailureOf(e)).toEqual({ step: 'tls', steps: [], certificate_sha256: PIN });
    expect(vsphereFailureOf(new ApiError(502, 'http_error', 'x', null))).toBeNull();
  });
});

describe('[infra-S1] S1-F5 privilege report', () => {
  it.each([
    ['read_only', priv(), 'Read-only'],
    ['excess', excess, 'More than read rights'],
    ['unknown', priv({ state: 'unknown', method: 'none' }), 'Could not be read'],
    ['not_checked', priv({ state: 'not_checked', checked_at: null }), 'Not checked yet'],
  ])('%s: state word with glyph', (state, report, word) => {
    render(<PrivilegeReportView report={report} />);
    const badge = screen.getByTestId('vs-priv-state');
    expect(badge).toHaveAttribute('data-state', state);
    expect(badge).toHaveTextContent(word);
    expect(badge.querySelector('svg')).not.toBeNull();
  });

  it('excess: the list (≤ 5 entities and "and N more"), blocking said', () => {
    render(<PrivilegeReportView report={excess} />);
    const items = screen.getAllByTestId('vs-priv-item');
    expect(items).toHaveLength(2);
    expect(items[0]).toHaveTextContent('VirtualMachine.Interact.PowerOff on Datacenter, web01');
    expect(items[1]).toHaveTextContent('and 7 more');
    expect(screen.getByTestId('vs-priv-blocking')).toHaveTextContent(
      'Collection is blocked until an administrator accepts the risk.',
    );
    expect(screen.getByText('The account has 2 privileges beyond read.')).toBeInTheDocument();
  });

  it('Hebrew: state and the server text in Hebrew; privilege ids isolated as LTR', async () => {
    await i18n.changeLanguage('he');
    render(<PrivilegeReportView report={excess} />);
    expect(screen.getByTestId('vs-priv-state')).toHaveTextContent('יותר מהרשאות קריאה');
    expect(screen.getByText('לחשבון 2 הרשאות מעבר לקריאה.')).toBeInTheDocument();
    expect(screen.getAllByTestId('vs-priv-item')[0].querySelector('code')).toHaveAttribute(
      'dir',
      'ltr',
    );
  });
});

describe('[infra-S1] S1-F5 connection test', () => {
  const ok = (privileges: PrivilegeReport) => ({
    ok: true,
    kind: 'vsphere',
    host: '10.0.0.20',
    port: 443,
    ms: 380,
    steps: [
      { step: 'connect', ok: true, detail: '10.0.0.20:443', ms: 4 },
      { step: 'tls', ok: true, detail: 'TLSv1.3', ms: 12 },
      { step: 'auth', ok: true, detail: '', ms: 120 },
      { step: 'about', ok: true, detail: 'VirtualCenter 8.0.3', ms: 20 },
      { step: 'privileges', ok: true, detail: '', ms: 200 },
    ],
    about: {
      api_type: 'VirtualCenter',
      version: '8.0.3',
      build: '24022515',
      product: 'VMware vCenter Server',
    },
    privileges,
    certificate_sha256: PIN,
  });

  it('unsaved credentials: kind vsphere, no port key when empty; five steps, version, report', async () => {
    const calls = mockFetch(
      routes(ON, (m, url) =>
        m === 'POST' && url === '/api/connection-profiles/test'
          ? { status: 200, body: ok(excess) }
          : undefined,
      ),
    );
    const input = vsphereFormToInput({ ...vsphereFormFrom(null), username: 'm', password: SECRET });
    wrap(
      <VsphereTestDialog
        open
        onClose={() => undefined}
        name="vc1"
        deviceId={7}
        credentials={input}
      />,
    );
    fireEvent.click(await screen.findByTestId('vsphere-test-run'));
    const res = await screen.findByTestId('vsphere-test-result');
    const body = calls.find((c) => c.url === '/api/connection-profiles/test')!.body;
    expect(body).toEqual({ kind: 'vsphere', device_id: 7, credentials: input });
    expect(
      within(screen.getByTestId('vsphere-test-steps'))
        .getAllByRole('listitem')
        .map((li) => li.textContent?.split(':')[0]),
    ).toEqual(['Connection', 'Certificate (TLS)', 'Sign-in', 'Version', 'Privileges']);
    expect(screen.getByTestId('vsphere-test-about')).toHaveTextContent(
      'VMware vCenter Server 8.0.3 (build 24022515)',
    );
    expect(within(res).getByTestId('vs-priv-state')).toHaveAttribute('data-state', 'excess');
    // a test never accepts: no accept control here
    expect(screen.queryByRole('button', { name: /accept/i })).toBeNull();
  });

  it('saved profile: the profile test path, a typed port is sent', async () => {
    const calls = mockFetch(
      routes(ON, (m, url) =>
        m === 'POST' && url === '/api/connection-profiles/9/test'
          ? { status: 200, body: { ...ok(priv()), port: 8443 } }
          : undefined,
      ),
    );
    wrap(<VsphereTestDialog open onClose={() => undefined} name="VC read-only" profileId={9} />);
    fireEvent.click(await screen.findByRole('radio', { name: 'An address' }));
    fireEvent.change(screen.getByTestId('vsphere-test-host'), {
      target: { value: 'vc.example.test' },
    });
    fireEvent.change(screen.getByTestId('vsphere-test-port'), { target: { value: '8443' } });
    fireEvent.click(screen.getByTestId('vsphere-test-run'));
    await screen.findByTestId('vsphere-test-result');
    expect(calls.find((c) => c.url === '/api/connection-profiles/9/test')!.body).toEqual({
      host: 'vc.example.test',
      port: 8443,
    });
  });

  it('502 at the TLS step: failing step shown, the certificate offered; pin fills the form', async () => {
    mockFetch(
      routes(ON, (m, url) =>
        m === 'POST' && url === '/api/connection-profiles/test'
          ? {
              status: 502,
              body: {
                error: {
                  code: 'vsphere_error',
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
            }
          : undefined,
      ),
    );
    const onPin = vi.fn();
    wrap(
      <VsphereTestDialog
        open
        onClose={() => undefined}
        name="vc1"
        deviceId={7}
        credentials={vsphereFormToInput({ ...vsphereFormFrom(null), username: 'm', password: 'p' })}
        verifyTls
        onPin={onPin}
      />,
    );
    fireEvent.click(await screen.findByTestId('vsphere-test-run'));
    const steps = await screen.findByTestId('vsphere-test-steps');
    expect(
      within(steps)
        .getAllByRole('listitem')
        .map((li) => li.getAttribute('data-ok')),
    ).toEqual(['true', 'false']);
    expect(screen.getByTestId('vsphere-test-cert')).toHaveTextContent(PIN);
    // with checks on, how a self-signed certificate is pinned is explained (nothing changed silently)
    expect(screen.getByTestId('vsphere-test-verify-hint')).toBeInTheDocument();
    fireEvent.click(screen.getByTestId('vsphere-test-pin'));
    expect(onPin).toHaveBeenCalledWith(PIN);
  });

  // a694d2c: NoPermission at Login → step `auth`, the fix in `details.message_l10n`
  const NO_PERM = {
    en: 'The account logged in but has no permission on the vCenter: assign it the Read-only role on the vCenter object (top of Hosts and Clusters, or Global Permissions) with Propagate to children',
    he: 'החשבון התחבר אבל אין לו הרשאה ב-vCenter: יש לתת לו את התפקיד Read-only על האובייקט של ה-vCenter (בראש העץ Hosts and Clusters, או ב-Global Permissions) עם Propagate to children',
  };
  const authFail = (l10n: object | null | undefined, lang: 'en' | 'he' = 'en') =>
    routes(
      ON,
      (m, url) =>
        m === 'POST' && url === '/api/connection-profiles/test'
          ? {
              status: 502,
              body: {
                error: {
                  code: 'vsphere_error',
                  message: `vSphere test failed at auth: ${NO_PERM.en}`,
                  details: [
                    {
                      step: 'auth',
                      steps: [
                        { step: 'connect', ok: true, detail: '', ms: 3 },
                        { step: 'tls', ok: true, detail: '', ms: 4 },
                        { step: 'auth', ok: false, detail: NO_PERM.en, ms: 0 },
                      ],
                      certificate_sha256: null,
                      ...(l10n === undefined ? {} : { message_l10n: l10n }),
                    },
                  ],
                },
              },
            }
          : undefined,
      lang,
    );
  const runAuthFail = async () => {
    wrap(
      <VsphereTestDialog
        open
        onClose={() => undefined}
        name="vc1"
        deviceId={7}
        credentials={vsphereFormToInput({ ...vsphereFormFrom(null), username: 'm', password: 'p' })}
      />,
    );
    fireEvent.click(await screen.findByTestId('vsphere-test-run'));
    await screen.findByTestId('vsphere-test-steps');
  };

  it.each([
    ['en', NO_PERM.en],
    ['he', NO_PERM.he],
  ] as const)(
    '502 at auth with message_l10n (%s): the fix in the viewer’s language',
    async (lang, text) => {
      await i18n.changeLanguage(lang);
      mockFetch(authFail(NO_PERM, lang));
      await runAuthFail();
      const reason = screen.getByTestId('vsphere-test-reason');
      expect(reason).toHaveTextContent(text);
      expect(reason).toHaveAttribute('data-step', 'auth');
      // the plain English error is not repeated next to it
      expect(screen.queryByText(`vSphere test failed at auth: ${NO_PERM.en}`)).toBeNull();
    },
  );

  it.each([
    ['null', null],
    ['absent (older server)', undefined],
  ])('502 with message_l10n %s: the plain error as before', async (_label, l10n) => {
    mockFetch(authFail(l10n));
    await runAuthFail();
    expect(screen.queryByTestId('vsphere-test-reason')).toBeNull();
    expect(screen.getByText(`vSphere test failed at auth: ${NO_PERM.en}`)).toBeInTheDocument();
  });
});

describe('[infra-S1] S1-F5 profile kind and node section', () => {
  it('the kind is offered while infrastructure is in use, whatever area', async () => {
    mockFetch(routes({ infra_applications: true }));
    wrap(<ProfileForm open onClose={() => undefined} />);
    const kinds = await screen.findByTestId('profile-kind');
    // [1.11 stage D] no area switch: every infrastructure kind while infrastructure is in use (any of
    // them), none while it is not
    await waitFor(() => expect(within(kinds).getAllByRole('radio')).toHaveLength(9));
    expect(within(kinds).getByRole('radio', { name: 'vSphere' })).toBeInTheDocument();
  });

  it('ON: a new vsphere profile; certificate checks off need a pin; the request', async () => {
    const calls = mockFetch(
      routes(ON, (m, url) =>
        m === 'POST' && url === '/api/connection-profiles'
          ? {
              status: 201,
              body: {
                id: 9,
                kind: 'vsphere',
                name: 'VC read-only',
                description: '',
                credentials: stored,
              },
            }
          : undefined,
      ),
    );
    wrap(<ProfileForm open onClose={() => undefined} />);
    const kinds = await screen.findByTestId('profile-kind');
    fireEvent.click(await within(kinds).findByRole('radio', { name: 'vSphere' }));
    expect(screen.getByText('vSphere credentials')).toBeInTheDocument();
    fireEvent.change(screen.getByRole('textbox', { name: /Name/ }), {
      target: { value: 'VC read-only' },
    });
    fireEvent.change(screen.getByTestId('vsphere-username'), {
      target: { value: 'monitor@vsphere.local' },
    });
    fireEvent.change(screen.getByTestId('vsphere-password'), { target: { value: SECRET } });
    fireEvent.click(screen.getByLabelText('Check the server certificate'));
    const save = screen.getByRole('button', { name: 'Save' }) as HTMLButtonElement;
    expect(screen.getByTestId('vsphere-pin').getAttribute('aria-invalid')).toBe('true');
    expect(save.disabled).toBe(true);
    fireEvent.change(screen.getByTestId('vsphere-pin'), { target: { value: PIN } });
    await waitFor(() => expect(save.disabled).toBe(false));
    fireEvent.click(save);
    await waitFor(() => expect(calls.some((c) => c.method === 'POST')).toBe(true));
    expect(calls.find((c) => c.method === 'POST')!.body).toEqual({
      kind: 'vsphere',
      name: 'VC read-only',
      description: '',
      credentials: {
        username: 'monitor@vsphere.local',
        password: SECRET,
        port: 443,
        verify_tls: false,
        ca_pem: null,
        pinned_sha256: PIN,
      },
    });
  });

  it('device form: OFF no vsphere section; ON manual credentials PUT after the PATCH', async () => {
    // [1.11 stage D] "OFF" = infrastructure not in use
    let calls = mockFetch(routes({}));
    const { unmount } = wrap(<DeviceFormModal open onClose={() => undefined} device={dev} />);
    await screen.findByRole('button', { name: 'Save' });
    await new Promise((r) => setTimeout(r, 20));
    expect(screen.queryByTestId('vsphere-section')).toBeNull();
    unmount();
    vi.unstubAllGlobals();

    calls = mockFetch(routes(ON));
    wrap(<DeviceFormModal open onClose={() => undefined} device={dev} />);
    const sec = await screen.findByTestId('vsphere-section');
    fireEvent.click(
      within(within(sec).getByTestId('vsphere-mode')).getByRole('radio', { name: 'Manual' }),
    );
    fireEvent.change(within(sec).getByTestId('vsphere-username'), { target: { value: 'm' } });
    fireEvent.change(within(sec).getByTestId('vsphere-password'), { target: { value: SECRET } });
    fireEvent.change(within(sec).getByTestId('vsphere-port'), { target: { value: '8443' } });
    const save = screen.getByRole('button', { name: 'Save' }) as HTMLButtonElement;
    await waitFor(() => expect(save.disabled).toBe(false));
    fireEvent.click(save);
    await waitFor(() => expect(calls.some((c) => c.method === 'PUT')).toBe(true));
    const patchAt = calls.findIndex((c) => c.method === 'PATCH');
    const putAt = calls.findIndex((c) => c.method === 'PUT');
    expect(putAt).toBeGreaterThan(patchAt);
    expect(calls[putAt].url).toBe('/api/devices/7/node-credentials/vsphere');
    expect(calls[putAt].body).toEqual({
      credentials: {
        username: 'm',
        password: SECRET,
        port: 8443,
        verify_tls: true,
        ca_pem: null,
        pinned_sha256: null,
      },
    });
    expect(calls.some((c) => c.url.includes(SECRET))).toBe(false);
    // the http_api section is untouched: no PUT for it
    expect(calls.some((c) => c.url.endsWith('/node-credentials/http_api'))).toBe(false);
  });

  it('Hebrew, phone width: section and fields in Hebrew', async () => {
    stubViewport(390);
    mockFetch(routes(ON, undefined, 'he'));
    wrap(<DeviceFormModal open onClose={() => undefined} device={dev} />);
    const sec = await screen.findByTestId('vsphere-section');
    await waitFor(() =>
      expect(within(sec).getByText('פרטי התחברות ל-vSphere')).toBeInTheDocument(),
    );
    fireEvent.click(
      within(within(sec).getByTestId('vsphere-mode')).getByRole('radio', { name: 'ידני' }),
    );
    expect(within(sec).getByText('שם משתמש')).toBeInTheDocument();
    expect(within(sec).getByTestId('vsphere-username')).toHaveAttribute('dir', 'ltr');
  });
});
