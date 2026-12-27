// [infra-F0] F0-F3 + IT-X16: node credentials of kind `http_api` (group / device form section, profile
// kind), the connection test with steps / port / pin, collection status with back-off, the load banner.
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { MemoryRouter } from 'react-router';
import i18n from '../../../i18n';
import { ApiError } from '../../../api/client';
import { AuthProvider } from '../../../hooks/auth';
import { ToastProvider } from '../../toast';
import { DeviceFormModal, GroupFormModal } from '../../EntityForms';
import { ProfileForm } from '../../profiles/ProfileForm';
import { adminUser, mockFetch } from '../../../test/v13';
import { stubViewport } from '../../../test/dash';
import type { CollectionState, InfraLoad, NodeCredentialState } from '../../../api/infra';
import type { Device, Group } from '../../../api/types';
import {
  failureOf,
  httpFormErrors,
  httpFormFrom,
  httpFormToInput,
  nodePutBody,
  normalisePin,
  parsePort,
  portRefused,
} from './httpApiForm';
import { applyCollectionFrame, CollectionStatus } from './CollectionStatus';
import { HttpApiTestDialog } from './HttpApiTestDialog';
import { LoadBanner, loadBannerShown } from '../LoadBanner';

const PIN = 'ab'.repeat(32);
const SECRET = 'S3cret-value!';
const zero = { up: 0, warning: 0, down: 0, paused: 0, unknown: 0, unreachable: 0, total: 0 };
const dev = {
  id: 7,
  group_id: 1,
  name: 'nas-1',
  host: '10.0.0.7',
  description: '',
  enabled: true,
  snmp_credentials: null,
  effective_snmp_source: 'default',
  effective_snmp_group_id: null,
  sort_order: 0,
  status: 'up',
  status_counts: { ...zero, up: 1, total: 1 },
  dependency: { mode: 'inherit', device_id: null },
  effective_dependency: null,
  in_maintenance: false,
  maintenance: null,
  identity: null,
  port_inventory: 'auto',
  arp_collect: 'auto',
  infra_kind: 'storage',
  created_at: '2026-11-01T00:00:00Z',
  updated_at: '2026-11-01T00:00:00Z',
} as unknown as Device;
const group = {
  id: 3,
  parent_id: null,
  name: 'Storage',
  description: '',
  sort_order: 0,
  dependency: { mode: 'inherit', device_id: null },
  snmp_credentials: null,
  status_counts: zero,
} as unknown as Group;

const origin = {
  source: 'none',
  group_id: null,
  group_name: null,
  mode: null,
  profile_id: null,
  profile_name: null,
};
const state = (extra: Partial<NodeCredentialState> = {}): NodeCredentialState => ({
  kind: 'http_api',
  mode: 'inherit',
  profile_id: null,
  profile_name: null,
  has_saved_manual: false,
  credentials: null,
  effective: origin as NodeCredentialState['effective'],
  ...extra,
});
const stored = {
  auth: 'basic' as const,
  username: 'monitor',
  password: null,
  password_set: true,
  token: null,
  token_set: false,
  verify_tls: true,
  ca_pem: null,
  pinned_sha256: null,
};
const httpProfile = {
  id: 5,
  kind: 'http_api',
  name: 'Appliance API',
  description: '',
  credentials: { ...stored },
  usage: { groups: 0, devices: 1, discovery_profiles: 0, devices_effective: 1 },
  created_at: '2026-11-01T00:00:00Z',
  updated_at: '2026-11-01T00:00:00Z',
};

type Over = (
  m: string,
  url: string,
  body: unknown,
) => { status: number; body?: unknown } | undefined;
function routes(
  features: Record<string, boolean>,
  over?: Over,
  nodeState: NodeCredentialState = state(),
) {
  return (m: string, url: string, body: unknown) => {
    const o = over?.(m, url, body);
    if (o) return o;
    if (url.startsWith('/api/setup/status'))
      return { status: 200, body: { setup_required: false } };
    if (url.startsWith('/api/auth/me')) return { status: 200, body: { user: adminUser } };
    if (url.startsWith('/api/settings/public'))
      return { status: 200, body: { default_language: 'en', features } };
    if (url.startsWith('/api/connection-profiles?') && url.includes('kind=http_api'))
      return { status: 200, body: { items: [httpProfile], total: 1, page: 1, page_size: 1000 } };
    if (url.startsWith('/api/connection-profiles?'))
      return { status: 200, body: { items: [], total: 0, page: 1, page_size: 1000 } };
    if (/\/node-credentials$/.test(url) && m === 'GET')
      return { status: 200, body: { items: [nodeState] } };
    if (/\/node-credentials\/http_api$/.test(url) && m === 'PUT')
      return { status: 200, body: state({ mode: 'manual', credentials: stored }) };
    if (url === '/api/devices/7' && m === 'PATCH') return { status: 200, body: dev };
    if (url === '/api/groups/3' && m === 'PATCH') return { status: 200, body: group };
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

const ON = { infra_applications: true };

beforeEach(async () => {
  stubViewport(1280);
  await i18n.changeLanguage('en');
});
afterEach(async () => {
  vi.unstubAllGlobals();
  await i18n.changeLanguage('en');
});

describe('[infra-F0] F0-F3 http_api form logic', () => {
  it('errors: basic needs user and a password unless one is stored; bearer a token; pin rules', () => {
    const f = httpFormFrom(null);
    expect(httpFormErrors(f, null)).toEqual([]);
    expect(httpFormErrors({ ...f, auth: 'basic' }, null)).toEqual(['username', 'password']);
    expect(httpFormErrors({ ...f, auth: 'basic', username: 'u' }, stored)).toEqual([]);
    expect(
      httpFormErrors({ ...f, auth: 'basic', username: 'u', passwordClear: true }, stored),
    ).toEqual(['password']);
    expect(httpFormErrors({ ...f, auth: 'bearer' }, null)).toEqual(['token']);
    expect(httpFormErrors({ ...f, verify_tls: false }, null)).toEqual(['pinRequired']);
    expect(httpFormErrors({ ...f, verify_tls: false, pinned_sha256: 'xyz' }, null)).toEqual([
      'pinFormat',
    ]);
    expect(
      httpFormErrors(
        { ...f, verify_tls: false, pinned_sha256: PIN.toUpperCase().match(/../g)!.join(':') },
        null,
      ),
    ).toEqual([]);
    expect(httpFormErrors({ ...f, ca_pem: 'garbage' }, null)).toEqual(['caFormat']);
    expect(normalisePin(' AB:CD ef ')).toBe('abcdef');
  });

  it('request: an empty secret is omitted (kept), clear sends "", typed replaces; never pre-filled', () => {
    const f = httpFormFrom(stored);
    expect(f.password).toBe('');
    const keep = httpFormToInput(f);
    expect(keep).not.toHaveProperty('password');
    expect(keep).toMatchObject({
      auth: 'basic',
      username: 'monitor',
      verify_tls: true,
      ca_pem: null,
      pinned_sha256: null,
    });
    expect(httpFormToInput({ ...f, passwordClear: true }).password).toBe('');
    expect(httpFormToInput({ ...f, password: SECRET }).password).toBe(SECRET);
    const bearer = httpFormToInput({ ...f, auth: 'bearer', token: 'tok' });
    expect(bearer).toMatchObject({ auth: 'bearer', username: null, token: 'tok' });
    expect(bearer).not.toHaveProperty('password');
  });

  it('PUT body follows the [profiles] mode table', () => {
    const manual = httpFormToInput(httpFormFrom(null));
    const base = { initialProfileId: null, savedManual: false, manualTouched: false, manual };
    const c = (
      mode: 'inherit' | 'profile' | 'manual',
      profileId: number | null = null,
      restore = true,
    ) => ({ mode, profileId, restore });
    expect(nodePutBody({ ...base, initialMode: 'inherit', choice: c('inherit') })).toBeNull();
    expect(nodePutBody({ ...base, initialMode: 'manual', choice: c('inherit') })).toEqual({
      credentials: null,
    });
    expect(nodePutBody({ ...base, initialMode: 'inherit', choice: c('profile', 5) })).toEqual({
      profile_id: 5,
    });
    expect(
      nodePutBody({
        ...base,
        initialMode: 'profile',
        initialProfileId: 5,
        choice: c('profile', 5),
      }),
    ).toBeNull();
    expect(nodePutBody({ ...base, initialMode: 'manual', choice: c('manual') })).toBeNull();
    expect(
      nodePutBody({ ...base, initialMode: 'manual', manualTouched: true, choice: c('manual') }),
    ).toEqual({ credentials: manual });
    expect(
      nodePutBody({ ...base, initialMode: 'profile', savedManual: true, choice: c('manual') }),
    ).toEqual({ profile_id: null });
    expect(
      nodePutBody({
        ...base,
        initialMode: 'profile',
        savedManual: true,
        choice: c('manual', null, false),
      }),
    ).toEqual({ credentials: manual });
    expect(nodePutBody({ ...base, initialMode: 'inherit', choice: c('manual') })).toEqual({
      credentials: manual,
    });
  });

  it('port parsing, a refused port (server before IT-X16), the 502 failure details', () => {
    expect(parsePort('')).toBeNull();
    expect(parsePort('8443')).toBe(8443);
    expect(parsePort('0')).toBe('invalid');
    expect(parsePort('70000')).toBe('invalid');
    expect(parsePort('8a')).toBe('invalid');
    const refused = new ApiError(422, 'validation_error', 'x', [
      { loc: ['body', 'port'], msg: 'Extra inputs are not permitted' },
    ]);
    expect(portRefused(refused)).toBe(true);
    expect(
      portRefused(
        new ApiError(422, 'validation_error', 'x', [{ loc: ['body', 'host'], msg: 'x' }]),
      ),
    ).toBe(false);
    const f = new ApiError(502, 'http_error', 'tls: certificate verify failed', [
      {
        step: 'tls',
        steps: [{ step: 'connect', ok: true, detail: '', ms: 1 }],
        certificate_sha256: PIN,
      } as never,
    ]);
    expect(failureOf(f)?.certificate_sha256).toBe(PIN);
    expect(failureOf(refused)).toBeNull();
  });
});

describe('[infra-F0] F0-F3 group / device section', () => {
  it("OFF: no section, no node-credentials call, the save sends exactly today's request", async () => {
    const calls = mockFetch(routes({}));
    wrap(<DeviceFormModal open onClose={() => undefined} device={dev} />);
    const dlg = await screen.findByRole('dialog');
    await new Promise((r) => setTimeout(r, 30));
    expect(screen.queryByTestId('http-api-section')).toBeNull();
    fireEvent.submit(dlg.querySelector('form') as HTMLFormElement);
    await waitFor(() => expect(calls.some((c) => c.method === 'PATCH')).toBe(true));
    expect(calls.some((c) => c.url.includes('node-credentials'))).toBe(false);
  });

  it('ON, device: manual basic credentials with certificate checks off need a pin; PUT after the PATCH', async () => {
    const calls = mockFetch(routes(ON));
    wrap(<DeviceFormModal open onClose={() => undefined} device={dev} />);
    const sec = await screen.findByTestId('http-api-section');
    await waitFor(() =>
      expect(within(sec).getByTestId('http-origin').textContent).toContain('None'),
    );
    fireEvent.click(
      within(within(sec).getByTestId('http-mode')).getByRole('radio', { name: 'Manual' }),
    );
    fireEvent.click(
      within(within(sec).getByTestId('http-auth')).getByRole('radio', {
        name: 'User name and password',
      }),
    );
    fireEvent.change(within(sec).getByTestId('http-username'), { target: { value: 'monitor' } });
    fireEvent.change(within(sec).getByTestId('http-password'), { target: { value: SECRET } });
    fireEvent.click(within(sec).getByLabelText('Check the server certificate'));
    const pin = within(sec).getByTestId('http-pin');
    expect(pin.getAttribute('aria-invalid')).toBe('true');
    const save = screen.getByRole('button', { name: 'Save' }) as HTMLButtonElement;
    expect(save.disabled).toBe(true);
    fireEvent.change(pin, { target: { value: PIN } });
    expect(pin.getAttribute('aria-invalid')).toBe('false');
    await waitFor(() => expect(save.disabled).toBe(false));
    fireEvent.click(save);
    await waitFor(() => expect(calls.some((c) => c.method === 'PUT')).toBe(true));
    const patchAt = calls.findIndex((c) => c.method === 'PATCH');
    const putAt = calls.findIndex((c) => c.method === 'PUT');
    expect(patchAt).toBeGreaterThanOrEqual(0);
    expect(putAt).toBeGreaterThan(patchAt);
    expect(calls[putAt].url).toBe('/api/devices/7/node-credentials/http_api');
    expect(calls[putAt].body).toEqual({
      credentials: {
        auth: 'basic',
        username: 'monitor',
        password: SECRET,
        verify_tls: false,
        ca_pem: null,
        pinned_sha256: PIN,
      },
    });
    // the secret never leaves in a URL or in the device PATCH
    expect(calls.some((c) => c.url.includes(SECRET))).toBe(false);
    expect(JSON.stringify(calls[patchAt].body)).not.toContain(SECRET);
  });

  it('stored secret: "saved (hidden)", an untouched field keeps it (no key sent)', async () => {
    const calls = mockFetch(
      routes(
        ON,
        undefined,
        state({
          mode: 'manual',
          credentials: stored,
          effective: { ...origin, source: 'self', mode: 'manual' } as never,
        }),
      ),
    );
    wrap(<DeviceFormModal open onClose={() => undefined} device={dev} />);
    const sec = await screen.findByTestId('http-api-section');
    const pw = (await within(sec).findByTestId('http-password')) as HTMLInputElement;
    expect(pw.value).toBe('');
    expect(pw.placeholder).toBe('Saved (hidden)');
    expect(within(sec).getByTestId('http-origin').textContent).toContain('Manual');
    fireEvent.change(within(sec).getByTestId('http-username'), { target: { value: 'reader' } });
    fireEvent.click(screen.getByRole('button', { name: 'Save' }));
    await waitFor(() => expect(calls.some((c) => c.method === 'PUT')).toBe(true));
    const body = calls.find((c) => c.method === 'PUT')!.body as {
      credentials: Record<string, unknown>;
    };
    expect(body.credentials.username).toBe('reader');
    expect(body.credentials).not.toHaveProperty('password');
  });

  it('unchanged section: no PUT', async () => {
    const calls = mockFetch(routes(ON));
    wrap(<DeviceFormModal open onClose={() => undefined} device={dev} />);
    await screen.findByTestId('http-api-section');
    fireEvent.click(screen.getByRole('button', { name: 'Save' }));
    await waitFor(() => expect(calls.some((c) => c.method === 'PATCH')).toBe(true));
    await new Promise((r) => setTimeout(r, 20));
    expect(calls.some((c) => c.method === 'PUT')).toBe(false);
  });

  it('group: a profile reference, and copy into manual (saved at once)', async () => {
    const calls = mockFetch(
      routes(ON, (m, url) =>
        m === 'POST' && url.endsWith('/copy-from-profile')
          ? { status: 200, body: state({ mode: 'manual', credentials: stored }) }
          : undefined,
      ),
    );
    wrap(<GroupFormModal open onClose={() => undefined} group={group} />);
    const sec = await screen.findByTestId('http-api-section');
    fireEvent.click(
      within(within(sec).getByTestId('http-mode')).getByRole('radio', { name: 'Profile' }),
    );
    const sel = within(sec).getByTestId('http-profile');
    await waitFor(() => expect(within(sel).getAllByRole('option')).toHaveLength(2));
    fireEvent.change(sel, { target: { value: '5' } });
    fireEvent.click(within(sec).getByTestId('http-copy'));
    await waitFor(() => expect(calls.some((c) => c.url.endsWith('/copy-from-profile'))).toBe(true));
    const copy = calls.find((c) => c.url.endsWith('/copy-from-profile'))!;
    expect(copy.url).toBe('/api/groups/3/node-credentials/http_api/copy-from-profile');
    expect(copy.body).toEqual({ profile_id: 5 });
    // the copied state is shown: manual, with the stored password hidden
    expect(
      ((await within(sec).findByTestId('http-password')) as HTMLInputElement).placeholder,
    ).toBe('Saved (hidden)');
  });

  it('group: profile choice → PUT {profile_id} to the group', async () => {
    const calls = mockFetch(routes(ON));
    wrap(<GroupFormModal open onClose={() => undefined} group={group} />);
    const sec = await screen.findByTestId('http-api-section');
    fireEvent.click(
      within(within(sec).getByTestId('http-mode')).getByRole('radio', { name: 'Profile' }),
    );
    const sel = within(sec).getByTestId('http-profile');
    await waitFor(() => expect(within(sel).getAllByRole('option')).toHaveLength(2));
    fireEvent.change(sel, { target: { value: '5' } });
    fireEvent.click(screen.getByRole('button', { name: 'Save' }));
    await waitFor(() => expect(calls.some((c) => c.method === 'PUT')).toBe(true));
    const put = calls.find((c) => c.method === 'PUT')!;
    expect(put.url).toBe('/api/groups/3/node-credentials/http_api');
    expect(put.body).toEqual({ profile_id: 5 });
  });

  it('Hebrew: section and fields in Hebrew', async () => {
    await i18n.changeLanguage('he');
    mockFetch(
      routes(ON, (_m, url) =>
        url.startsWith('/api/auth/me')
          ? { status: 200, body: { user: { ...adminUser, language: 'he' } } }
          : undefined,
      ),
    );
    wrap(<DeviceFormModal open onClose={() => undefined} device={dev} />);
    const sec = await screen.findByTestId('http-api-section');
    expect(sec.textContent).toContain('פרטי התחברות ל-API ב-HTTPS');
    fireEvent.click(
      within(within(sec).getByTestId('http-mode')).getByRole('radio', {
        name: i18n.t('credMode.manual'),
      }),
    );
    expect(within(sec).getByText('בדיקת אישור השרת')).toBeTruthy();
  });
});

describe('[infra-F0] F0-F3 / IT-X16 connection test', () => {
  const ok = (extra: Record<string, unknown> = {}) => ({
    ok: true,
    kind: 'http_api',
    host: '10.0.0.7',
    ms: 41,
    steps: [
      { step: 'connect', ok: true, detail: '', ms: 3 },
      { step: 'tls', ok: true, detail: 'TLSv1.3', ms: 9 },
      { step: 'auth', ok: true, detail: 'HTTP 200', ms: 29 },
    ],
    http_status: 200,
    certificate_sha256: PIN,
    ...extra,
  });

  it('port sent when typed, steps shown, the answered port echoed; pin fills the form', async () => {
    const calls = mockFetch(
      routes(ON, (m, url) =>
        m === 'POST' && url === '/api/connection-profiles/test'
          ? { status: 200, body: ok({ port: 8443 }) }
          : undefined,
      ),
    );
    const onPin = vi.fn();
    wrap(
      <HttpApiTestDialog
        open
        onClose={() => undefined}
        name="nas-1"
        deviceId={7}
        credentials={httpFormToInput(httpFormFrom(null))}
        onPin={onPin}
      />,
    );
    const port = await screen.findByTestId('http-test-port');
    fireEvent.change(port, { target: { value: '70000' } });
    expect(port.getAttribute('aria-invalid')).toBe('true');
    expect((screen.getByTestId('http-test-run') as HTMLButtonElement).disabled).toBe(true);
    fireEvent.change(port, { target: { value: '8443' } });
    fireEvent.click(screen.getByTestId('http-test-run'));
    const res = await screen.findByTestId('http-test-result');
    const body = calls.find((c) => c.url === '/api/connection-profiles/test')!.body as Record<
      string,
      unknown
    >;
    expect(body).toMatchObject({ kind: 'http_api', device_id: 7, path: '/', port: 8443 });
    expect(res.textContent).toContain('10.0.0.7:8443');
    expect(screen.queryByTestId('http-test-port-mismatch')).toBeNull();
    expect(
      within(res)
        .getAllByRole('listitem')
        .map((li) => li.getAttribute('data-ok')),
    ).toEqual(['true', 'true', 'true']);
    fireEvent.click(screen.getByTestId('http-test-pin'));
    expect(onPin).toHaveBeenCalledWith(PIN);
  });

  it('empty port: no key sent (443); a server that ignores a typed port is named', async () => {
    const calls = mockFetch(
      routes(ON, (m, url) =>
        m === 'POST' && url === '/api/connection-profiles/5/test'
          ? { status: 200, body: ok() }
          : undefined,
      ),
    );
    wrap(
      <HttpApiTestDialog
        open
        onClose={() => undefined}
        name="Appliance API"
        profileId={5}
        deviceId={7}
      />,
    );
    fireEvent.click(await screen.findByTestId('http-test-run'));
    await screen.findByTestId('http-test-result');
    expect(calls.find((c) => c.url.endsWith('/5/test'))!.body).not.toHaveProperty('port');
    expect(screen.queryByTestId('http-test-port-mismatch')).toBeNull();
    fireEvent.change(screen.getByTestId('http-test-port'), { target: { value: '8443' } });
    fireEvent.click(screen.getByTestId('http-test-run'));
    await waitFor(() =>
      expect(screen.getByTestId('http-test-port-mismatch').textContent).toContain('443'),
    );
  });

  it('a server before IT-X16 refuses the port: told plainly, one click tests 443', async () => {
    const calls = mockFetch(
      routes(ON, (m, url, body) => {
        if (m !== 'POST' || url !== '/api/connection-profiles/test') return undefined;
        return (body as { port?: number }).port !== undefined
          ? {
              status: 422,
              body: {
                error: {
                  code: 'validation_error',
                  message: 'v',
                  details: [{ loc: ['body', 'port'], msg: 'Extra inputs are not permitted' }],
                },
              },
            }
          : { status: 200, body: ok() };
      }),
    );
    wrap(
      <HttpApiTestDialog
        open
        onClose={() => undefined}
        name="x"
        deviceId={7}
        credentials={httpFormToInput(httpFormFrom(null))}
      />,
    );
    fireEvent.change(await screen.findByTestId('http-test-port'), { target: { value: '8443' } });
    fireEvent.click(screen.getByTestId('http-test-run'));
    await screen.findByTestId('http-test-port-refused');
    fireEvent.click(screen.getByRole('button', { name: 'Test on port 443' }));
    await screen.findByTestId('http-test-result');
    const posts = calls.filter((c) => c.url === '/api/connection-profiles/test');
    expect(posts).toHaveLength(2);
    expect(posts[1].body).not.toHaveProperty('port');
  });

  it('502 http_error: the failing step, and the certificate offered for pinning', async () => {
    mockFetch(
      routes(ON, (m, url) =>
        m === 'POST' && url === '/api/connection-profiles/test'
          ? {
              status: 502,
              body: {
                error: {
                  code: 'http_error',
                  message: 'tls: certificate verify failed: self-signed certificate',
                  details: [
                    {
                      step: 'tls',
                      steps: [
                        { step: 'connect', ok: true, detail: '', ms: 2 },
                        { step: 'tls', ok: false, detail: 'self-signed certificate', ms: 5 },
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
      <HttpApiTestDialog
        open
        onClose={() => undefined}
        name="x"
        deviceId={7}
        credentials={httpFormToInput(httpFormFrom(null))}
        onPin={onPin}
      />,
    );
    fireEvent.click(await screen.findByTestId('http-test-run'));
    const steps = await screen.findByTestId('http-test-steps');
    expect(within(steps).getAllByRole('listitem')[1].textContent).toContain(
      'Certificate (TLS): failed',
    );
    expect(screen.getByRole('alert').textContent).toContain('self-signed');
    fireEvent.click(screen.getByTestId('http-test-pin'));
    expect(onPin).toHaveBeenCalledWith(PIN);
    expect(screen.getByTestId('http-test-cert').textContent).toContain('Copied into the form');
  });

  it('stored secrets the test cannot use are named', async () => {
    mockFetch(routes(ON));
    wrap(
      <HttpApiTestDialog
        open
        onClose={() => undefined}
        name="x"
        deviceId={7}
        storedSecretsUnused
      />,
    );
    expect((await screen.findByTestId('http-test-dialog')).textContent).toContain(
      'not available to the test',
    );
  });
});

describe('[infra-F0] F0-F3 profile kind', () => {
  it('OFF: the kind is not offered', async () => {
    mockFetch(routes({}));
    wrap(<ProfileForm open onClose={() => undefined} />);
    const kinds = await screen.findByTestId('profile-kind');
    await new Promise((r) => setTimeout(r, 20));
    expect(
      within(kinds)
        .getAllByRole('radio')
        .map((r) => r.textContent),
    ).toEqual(['SNMP', 'SSH']);
  });

  it('ON: a new http_api profile is created with its credentials', async () => {
    const calls = mockFetch(
      routes(ON, (m, url) =>
        m === 'POST' && url === '/api/connection-profiles'
          ? { status: 201, body: httpProfile }
          : undefined,
      ),
    );
    wrap(<ProfileForm open onClose={() => undefined} />);
    const kinds = await screen.findByTestId('profile-kind');
    // [1.11 stage D] no area switch: every infrastructure kind while infrastructure is in use (any of
    // them), none while it is not
    await waitFor(() => expect(within(kinds).getAllByRole('radio')).toHaveLength(9));
    fireEvent.click(within(kinds).getByRole('radio', { name: 'HTTPS API' }));
    fireEvent.change(screen.getByRole('textbox', { name: /Name/ }), {
      target: { value: 'Appliance API' },
    });
    fireEvent.click(within(screen.getByTestId('http-auth')).getByRole('radio', { name: 'Token' }));
    fireEvent.change(screen.getByTestId('http-token'), { target: { value: 'tok-1' } });
    fireEvent.click(screen.getByRole('button', { name: 'Save' }));
    await waitFor(() =>
      expect(calls.some((c) => c.method === 'POST' && c.url === '/api/connection-profiles')).toBe(
        true,
      ),
    );
    expect(calls.find((c) => c.method === 'POST')!.body).toEqual({
      kind: 'http_api',
      name: 'Appliance API',
      description: '',
      credentials: {
        auth: 'bearer',
        username: null,
        token: 'tok-1',
        verify_tls: true,
        ca_pem: null,
        pinned_sha256: null,
      },
    });
  });

  it('editing a stored profile: no credentials sent unless edited', async () => {
    const calls = mockFetch(
      routes(ON, (m, url) =>
        m === 'PATCH' && url === '/api/connection-profiles/5'
          ? { status: 200, body: httpProfile }
          : undefined,
      ),
    );
    wrap(<ProfileForm open onClose={() => undefined} profile={httpProfile as never} />);
    expect(((await screen.findByTestId('http-password')) as HTMLInputElement).placeholder).toBe(
      'Saved (hidden)',
    );
    fireEvent.click(screen.getByRole('button', { name: 'Save' }));
    await waitFor(() => expect(calls.some((c) => c.method === 'PATCH')).toBe(true));
    expect(calls.find((c) => c.method === 'PATCH')!.body).toEqual({
      name: 'Appliance API',
      description: '',
    });
  });
});

describe('[infra-F0] F0-F3 collection status', () => {
  const row = (extra: Partial<CollectionState> = {}): CollectionState => ({
    device_id: 7,
    source: 'http',
    state: 'ok',
    last_success_at: '2026-12-02T10:00:00Z',
    last_attempt_at: '2026-12-02T10:00:00Z',
    error_step: null,
    error_class: null,
    error: null,
    backoff_until: null,
    credential: null,
    ...extra,
  });

  it('a live frame replaces its source', () => {
    expect(applyCollectionFrame([row()], row({ state: 'failed' }))).toEqual([
      row({ state: 'failed' }),
    ]);
    expect(applyCollectionFrame(undefined, row())).toEqual([row()]);
    expect(applyCollectionFrame([row()], row({ source: 'winrm' }))).toHaveLength(2);
  });

  it('back-off: paused until, the step and error, the credential, Retry for admins', async () => {
    const calls = mockFetch(
      routes(ON, (m, url) => {
        if (url === '/api/devices/7/infra/collection')
          return {
            status: 200,
            body: {
              items: [
                row({
                  state: 'backoff',
                  error_step: 'auth',
                  error_class: 'auth_failed',
                  error: 'HTTP 401 for user monitor',
                  backoff_until: '2026-12-02T11:00:00Z',
                  credential: 'Appliance API',
                }),
              ],
            },
          };
        if (m === 'POST' && url.endsWith('/retry')) return { status: 202 };
        return undefined;
      }),
    );
    wrap(<CollectionStatus deviceId={7} />);
    const c = await screen.findByTestId('collection');
    expect(c.getAttribute('data-state')).toBe('backoff');
    expect(c.textContent).toContain('Paused after failures');
    expect(screen.getByTestId('collection-backoff').textContent).toContain('paused until');
    expect(c.textContent).toContain('Sign-in: HTTP 401 for user monitor');
    expect(c.textContent).toContain('credential Appliance API');
    expect(c.querySelector('svg')).not.toBeNull();
    fireEvent.click(await screen.findByTestId('collection-retry'));
    await waitFor(() =>
      expect(calls.some((x) => x.url === '/api/devices/7/infra/collection/http/retry')).toBe(true),
    );
  });
});

describe('[infra-F0] F0-F3 load banner', () => {
  const load = (extra: Partial<InfraLoad> = {}): InfraLoad => ({
    state: 'ok',
    lag_p50_s: 0.1,
    lag_p95_s: 0.4,
    lag_max_s: 1,
    runs_per_s: 3,
    result_queue: 0,
    result_queue_max: 10000,
    rows_per_s: 2,
    write_failures: 0,
    stretched_sensors: 0,
    slowest: [],
    since: '2026-12-02T10:00:00Z',
    ...extra,
  });

  it('shown only when degraded / overloaded or results were lost', () => {
    expect(loadBannerShown(undefined)).toBe(false);
    expect(loadBannerShown(load())).toBe(false);
    expect(loadBannerShown(load({ state: 'degraded' }))).toBe(true);
    expect(loadBannerShown(load({ write_failures: 2 }))).toBe(true);
  });

  it('degraded: p95, stretched count, the slowest sensors on request', async () => {
    mockFetch(
      routes(ON, (_m, url) =>
        url === '/api/infra/load'
          ? {
              status: 200,
              body: load({
                state: 'degraded',
                lag_p95_s: 45.2,
                stretched_sensors: 12,
                slowest: [{ sensor_id: 9, name: 'Volume data', device_name: 'nas-1', lag_s: 61 }],
              }),
            }
          : undefined,
      ),
    );
    wrap(<LoadBanner />);
    const b = await screen.findByTestId('load-banner');
    expect(b.getAttribute('data-state')).toBe('degraded');
    expect(b.textContent).toContain('Monitoring is running late');
    expect(b.textContent).toContain('45 s');
    expect(b.textContent).toContain('12 sensors run less often');
    const more = within(b).getByRole('button', { name: 'Show the 1 slowest' });
    expect(more.getAttribute('aria-expanded')).toBe('false');
    fireEvent.click(more);
    expect(within(b).getByRole('link').textContent).toContain('Volume data');
    expect(b.textContent).toContain('61 s late');
  });

  it('OFF, viewers, older servers: nothing (and no request while OFF)', async () => {
    const calls = mockFetch(
      routes({}, (_m, url) =>
        url === '/api/infra/load'
          ? { status: 200, body: load({ state: 'overloaded' }) }
          : undefined,
      ),
    );
    wrap(<LoadBanner />);
    await act(() => new Promise((r) => setTimeout(r, 30)));
    expect(screen.queryByTestId('load-banner')).toBeNull();
    expect(calls.some((c) => c.url === '/api/infra/load')).toBe(false);
    vi.unstubAllGlobals();
    mockFetch(
      routes(ON, (_m, url) =>
        url === '/api/infra/load'
          ? { status: 404, body: { error: { code: 'not_found', message: 'nf', details: null } } }
          : undefined,
      ),
    );
    wrap(<LoadBanner />);
    await act(() => new Promise((r) => setTimeout(r, 30)));
    expect(screen.queryByTestId('load-banner')).toBeNull();
  });
});
