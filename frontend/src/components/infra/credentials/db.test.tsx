// [infra-S5] S5-F1: the `db` credential kind (architecture § IT.10.4; api.md § [infra-S5]),
// contract-mocked: required fields per sign-in method, NTLM protection, the service identity only
// with `capabilities.db_service_identity`, encryption always mandatory (strict listed, disabled,
// never sent), instance / port / Browser (port wins), the pin rule, the write-only password, the
// profile kind only while `infra_applications` is ON, the group / device section, the connection
// test (six steps, what the server is, instance in the body, privilege report, every reason in he /
// en) and the NL-1 stored-secret gate; he / en, phone.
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
import { DB_REASONS, type DbCredentials } from '../../../api/infraSql';
import type { PrivilegeReport } from '../../../api/infraVsphere';
import type { Device } from '../../../api/types';
import { DbFields } from './DbFields';
import { DbTestDialog } from './DbTestDialog';
import { storedSecretsUsed } from './testSecrets';
import {
  browserIgnored,
  dbFormErrors,
  dbFormFrom,
  dbFormToInput,
  dbProtectionsOf,
  dbStoredSecretsUnused,
  type DbForm,
  type DbProtections,
} from './dbForm';

const PIN = 'cd'.repeat(32);
const SECRET = 'Sql-Secret#7';
const SAFE: DbProtections = { ntlmAllowed: false };
const OPEN: DbProtections = {
  ntlmAllowed: true,
  serviceIdentity: { available: true, reason: null },
};
const stored: DbCredentials = {
  auth: 'sql',
  username: 'netmon_reader',
  password: null,
  password_set: true,
  realm: null,
  kdc: null,
  spn_host: null,
  port: null,
  instance: null,
  use_browser: false,
  encrypt: 'mandatory',
  verify_tls: true,
  ca_pem: null,
  pinned_sha256: null,
};
const dev = {
  id: 8,
  group_id: 1,
  name: 'sql01',
  host: 'sql01.example.test',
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
  method: 'sql_permissions',
  excess: [{ privilege: 'sysadmin', entities: [], more: 0 }],
  digest: 'a'.repeat(64),
  checked_at: '2026-12-04T09:00:00Z',
  blocking: false,
  message_l10n: { en: 'The login can change this server.', he: 'הכניסה יכולה לשנות את השרת.' },
  notes: [],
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
        body: { default_language: lang, features: o.features ?? { infra_applications: true } },
      };
    if (url === '/api/settings')
      return { status: 200, body: o.settings ?? { infra_ntlm_allowed: false } };
    if (url === '/api/infra/kinds') return { status: 200, body: { items: [], capabilities: {} } };
    if (url.startsWith('/api/connection-profiles?'))
      return { status: 200, body: { items: [], total: 0, page: 1, page_size: 1000 } };
    if (/\/node-credentials$/.test(url) && m === 'GET')
      return { status: 200, body: { items: [nodeState('http_api'), nodeState('db')] } };
    if (/\/node-credentials\/db$/.test(url) && m === 'PUT')
      return {
        status: 200,
        body: nodeState('db', { mode: 'manual', credentials: stored as never }),
      };
    if (url === '/api/devices/8' && m === 'PATCH') return { status: 200, body: dev };
    if (url.startsWith('/api/tree'))
      return {
        status: 200,
        body: {
          groups: [
            {
              id: 1,
              name: 'Databases',
              children: [],
              devices: [{ id: 8, name: 'sql01', host: 'sql01.example.test', status: 'up' }],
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

describe('[infra-S5] S5-F1 db form logic', () => {
  const f = (x: Partial<DbForm> = {}): DbForm => ({ ...dbFormFrom(null), ...x });

  it('NTLM reads its protective default', () => {
    expect(dbProtectionsOf({})).toEqual({ ntlmAllowed: false });
    expect(dbProtectionsOf({ infra_ntlm_allowed: true })).toEqual({ ntlmAllowed: true });
  });

  it('required fields per sign-in method', () => {
    // sql (default): login name and password
    expect(dbFormErrors(f(), null, SAFE)).toEqual(['username', 'password']);
    expect(dbFormErrors(f({ username: 'r', password: 'p' }), null, SAFE)).toEqual([]);
    // a stored password is enough; cleared it is not
    expect(dbFormErrors(dbFormFrom(stored), stored, SAFE)).toEqual([]);
    expect(dbFormErrors({ ...dbFormFrom(stored), passwordClear: true }, stored, SAFE)).toEqual([
      'password',
    ]);
    // kerberos: user name and password (no keytab for db)
    expect(dbFormErrors(f({ auth: 'kerberos' }), null, SAFE)).toEqual(['username', 'password']);
    expect(
      dbFormErrors(f({ auth: 'kerberos', username: 'u@R', password: 'p' }), null, SAFE),
    ).toEqual([]);
    // ntlm: user name and password, and only while allowed
    expect(dbFormErrors(f({ auth: 'ntlm', username: 'D\\u', password: 'p' }), null, SAFE)).toEqual([
      'ntlmNotAllowed',
    ]);
    expect(dbFormErrors(f({ auth: 'ntlm', username: 'D\\u', password: 'p' }), null, OPEN)).toEqual(
      [],
    );
    // service identity: nothing to enter; only when the server says it is available
    expect(dbFormErrors(f({ auth: 'service_identity' }), null, OPEN)).toEqual([]);
    expect(dbFormErrors(f({ auth: 'service_identity' }), null, SAFE)).toEqual([
      'serviceIdentityUnavailable',
    ]);
  });

  it('kdc at most 4; port and instance; the pin rule (verify off needs a pin)', () => {
    const ok = f({ username: 'r', password: 'p' });
    expect(dbFormErrors({ ...ok, auth: 'kerberos', kdc: 'a\nb\nc\nd\ne' }, null, SAFE)).toEqual([
      'kdc',
    ]);
    expect(dbFormErrors({ ...ok, port: '0' }, null, SAFE)).toEqual(['port']);
    expect(dbFormErrors({ ...ok, port: '65536' }, null, SAFE)).toEqual(['port']);
    expect(dbFormErrors({ ...ok, port: '1433' }, null, SAFE)).toEqual([]);
    expect(dbFormErrors({ ...ok, instance: 'SQL EXPRESS' }, null, SAFE)).toEqual(['instance']);
    expect(dbFormErrors({ ...ok, instance: 'a'.repeat(129) }, null, SAFE)).toEqual(['instance']);
    expect(dbFormErrors({ ...ok, verify_tls: false }, null, SAFE)).toEqual(['pinRequired']);
    expect(dbFormErrors({ ...ok, verify_tls: false, pinned_sha256: PIN }, null, SAFE)).toEqual([]);
    expect(dbFormErrors({ ...ok, pinned_sha256: 'xyz' }, null, SAFE)).toEqual(['pinFormat']);
    expect(dbFormErrors({ ...ok, ca_pem: 'nope' }, null, SAFE)).toEqual(['caFormat']);
  });

  it('request: password only when typed, "" when cleared; encrypt always mandatory; Kerberos fields only with Kerberos', () => {
    const a = dbFormToInput(
      f({ username: ' r ', password: SECRET, port: '14330', instance: 'BI' }),
    );
    expect(a).toEqual({
      auth: 'sql',
      username: 'r',
      password: SECRET,
      realm: null,
      kdc: null,
      spn_host: null,
      port: 14330,
      instance: 'BI',
      use_browser: false,
      encrypt: 'mandatory',
      verify_tls: true,
      ca_pem: null,
      pinned_sha256: null,
    });
    expect('password' in dbFormToInput(dbFormFrom(stored))).toBe(false);
    expect(dbFormToInput({ ...dbFormFrom(stored), passwordClear: true }).password).toBe('');
    const k = dbFormToInput(
      f({ auth: 'kerberos', username: 'u@R', realm: 'R', kdc: 'dc1, dc2', spn_host: 'h' }),
    );
    expect(k).toMatchObject({ realm: 'R', kdc: ['dc1', 'dc2'], spn_host: 'h' });
    // switching away from Kerberos drops its fields; service identity sends no login
    const s = dbFormToInput(
      f({ auth: 'service_identity', username: 'x', realm: 'R', password: 'p' }),
    );
    expect(s).toMatchObject({ username: null, realm: null });
    expect('password' in s).toBe(false);
    // never "strict", whatever was stored
    expect(dbFormToInput(dbFormFrom({ ...stored, encrypt: 'strict' })).encrypt).toBe('mandatory');
  });

  it('Browser with a port: the port wins', () => {
    expect(browserIgnored(f({ use_browser: true }))).toBe(false);
    expect(browserIgnored(f({ use_browser: true, port: '1500' }))).toBe(true);
  });

  it('stored secrets: a typed address needs the stored password; unused while editing', () => {
    expect(storedSecretsUsed({ credentials: stored })).toEqual(['password']);
    expect(storedSecretsUsed({ credentials: { ...stored, auth: 'service_identity' } })).toEqual([]);
    expect(dbStoredSecretsUnused(dbFormFrom(stored), stored)).toBe(true);
    expect(dbStoredSecretsUnused({ ...dbFormFrom(stored), password: 'x' }, stored)).toBe(false);
  });
});

describe('[infra-S5] S5-F1 db fields', () => {
  function Fields({
    init,
    existing = null,
    p = SAFE,
    kdcRequired,
  }: {
    init?: Partial<DbForm>;
    existing?: DbCredentials | null;
    p?: DbProtections;
    kdcRequired?: boolean;
  }) {
    const [v, setV] = useStateLike({ ...dbFormFrom(existing), ...init });
    return (
      <DbFields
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
  const opt = (name: RegExp) =>
    within(screen.getByTestId('db-auth')).getByRole('option', { name }) as HTMLOptionElement;

  it('SQL login: login name and password (write-only); Kerberos adds realm, SPN host, KDCs; service identity nothing', () => {
    show(<Fields p={OPEN} existing={stored} />);
    const pw = screen.getByTestId('db-password') as HTMLInputElement;
    expect(pw.type).toBe('password');
    expect(pw.value).toBe('');
    expect(pw.placeholder).toBe('Saved (hidden)');
    expect(screen.queryByTestId('db-realm')).toBeNull();
    fireEvent.change(screen.getByTestId('db-auth'), { target: { value: 'kerberos' } });
    expect(screen.getByTestId('db-realm')).toBeInTheDocument();
    expect(screen.getByTestId('db-spn-host')).toBeInTheDocument();
    expect(screen.getByTestId('db-kdc')).toBeInTheDocument();
    fireEvent.change(screen.getByTestId('db-auth'), { target: { value: 'service_identity' } });
    expect(screen.queryByTestId('db-username')).toBeNull();
    expect(screen.queryByTestId('db-password')).toBeNull();
    expect(screen.getByTestId('db-service-identity')).toBeInTheDocument();
  });

  it('encryption: Mandatory chosen; Strict (TDS 8) listed, disabled, "not supported by NetworkMonitor yet"', () => {
    show(<Fields />);
    expect(screen.getByTestId('db-encrypt-mandatory')).toBeChecked();
    expect(screen.getByTestId('db-encrypt-strict')).toBeDisabled();
    expect(screen.getByTestId('db-encrypt')).toHaveTextContent('Strict (TDS 8)');
    expect(screen.getByTestId('db-encrypt')).toHaveTextContent(
      'not supported by NetworkMonitor yet',
    );
  });

  it('NTLM marked "not allowed" with a link to the protections', () => {
    show(<Fields init={{ auth: 'ntlm' }} />);
    expect(opt(/NTLM/).textContent).toMatch(/not allowed/);
    const n = screen.getByTestId('db-err-ntlmNotAllowed');
    expect(within(n).getByRole('link', { name: 'Settings › Protections' })).toBeInTheDocument();
  });

  it('service identity: capability absent → disabled, "not available on this installation"; available → selectable', () => {
    const { unmount } = show(<Fields />);
    expect(opt(/Service identity/).disabled).toBe(true);
    expect(screen.getByTestId('db-si-reason')).toHaveTextContent(
      'not available on this installation',
    );
    unmount();
    show(<Fields p={OPEN} />);
    expect(opt(/Service identity/).disabled).toBe(false);
    expect(screen.queryByTestId('db-si-reason')).toBeNull();
  });

  it('a credential that already uses it stays visible when not available: save blocked, switch allowed', () => {
    const si = {
      ...stored,
      auth: 'service_identity' as const,
      username: null,
      password_set: false,
    };
    show(<Fields existing={si} />);
    expect(opt(/Service identity/).disabled).toBe(false);
    expect(screen.getByTestId('db-err-serviceIdentityUnavailable')).toBeInTheDocument();
  });

  it('KDC with SSO Kerberos: the help line; the saved warning until a KDC is entered; the test prop', () => {
    const { unmount } = show(
      <Fields
        existing={{ ...stored, auth: 'kerberos', warnings: ['kdc_required_with_sso'] }}
        init={{ kdc: '' }}
      />,
    );
    expect(
      screen.getByText(/If the NetworkMonitor web login uses Kerberos \(SSO\)/),
    ).toBeInTheDocument();
    expect(screen.getByTestId('db-kdc-required')).toBeInTheDocument();
    fireEvent.change(screen.getByTestId('db-kdc'), { target: { value: 'dc01.example.test' } });
    expect(screen.queryByTestId('db-kdc-required')).toBeNull();
    unmount();
    show(<Fields kdcRequired init={{ auth: 'kerberos' }} />);
    expect(screen.getByTestId('db-kdc-required')).toBeInTheDocument();
  });

  it('Browser and a port: "the port wins" note', () => {
    show(<Fields />);
    fireEvent.click(screen.getByRole('checkbox', { name: /SQL Server Browser/ }));
    expect(screen.queryByTestId('db-browser-ignored')).toBeNull();
    fireEvent.change(screen.getByTestId('db-port'), { target: { value: '1500' } });
    expect(screen.getByTestId('db-browser-ignored')).toHaveTextContent('the port wins');
  });

  it('verify off: the pin becomes required', () => {
    show(<Fields init={{ username: 'r', password: 'p' }} />);
    fireEvent.click(screen.getByRole('checkbox', { name: 'Check the server certificate' }));
    expect(
      screen.getByText('With certificate checks off, a pinned certificate is required.'),
    ).toBeInTheDocument();
  });

  it('Hebrew at phone width: the fields in Hebrew; login, instance and port LTR', async () => {
    stubViewport(390);
    await i18n.changeLanguage('he');
    show(<Fields />);
    expect(screen.getByText('שיטת כניסה')).toBeInTheDocument();
    expect(opt(/כניסת SQL Server/)).toBeInTheDocument();
    expect(screen.getByTestId('db-encrypt')).toHaveTextContent('עדיין לא נתמכת ב-NetworkMonitor');
    for (const id of ['db-username', 'db-instance', 'db-port'])
      expect(screen.getByTestId(id)).toHaveAttribute('dir', 'ltr');
  });
});

describe('[infra-S5] S5-F1 db connection test', () => {
  const ok = {
    ok: true,
    kind: 'db',
    host: 'sql01.example.test',
    port: 1433,
    ms: 180,
    steps: ['resolve', 'connect', 'tls', 'login', 'about', 'privileges'].map((s) => ({
      step: s,
      ok: true,
      detail: '',
      ms: 5,
    })),
    about: {
      product_version: '16.0.4135.4',
      product_level: 'RTM',
      edition: 'Express Edition (64-bit)',
      engine_edition: 4,
      host_os: 'Windows',
      instance_name: 'SQLEXPRESS',
      clustered: false,
      hadr: false,
      encryption: 'mandatory',
    },
    privileges: priv(),
    certificate_sha256: PIN,
    address_tried: 1,
  };
  const input = dbFormToInput({ ...dbFormFrom(null), username: 'r', password: SECRET });
  const RO_MSG = { en: 'The login only reads.', he: 'הכניסה רק קוראת.' };

  it('unsaved credentials: kind db; instance and port in the body; six steps; what the server is; privilege report; no accept', async () => {
    const calls = mockFetch(
      routes({}, (m, url) =>
        m === 'POST' && url === '/api/connection-profiles/test'
          ? { status: 200, body: ok }
          : undefined,
      ),
    );
    wrap(
      <DbTestDialog open onClose={() => undefined} name="sql01" deviceId={8} credentials={input} />,
    );
    fireEvent.change(await screen.findByTestId('db-test-instance'), {
      target: { value: 'SQLEXPRESS' },
    });
    fireEvent.change(screen.getByTestId('db-test-port'), { target: { value: '1433' } });
    fireEvent.click(screen.getByTestId('db-test-run'));
    const res = await screen.findByTestId('db-test-result');
    expect(tests(calls)[0].body).toEqual({
      kind: 'db',
      device_id: 8,
      port: 1433,
      instance: 'SQLEXPRESS',
      credentials: input,
    });
    expect(
      within(screen.getByTestId('db-test-steps'))
        .getAllByRole('listitem')
        .map((li) => li.textContent?.split(':')[0]),
    ).toEqual([
      'Name lookup',
      'Connection',
      'Certificate (TLS)',
      'Sign-in',
      'Version',
      'Privileges',
    ]);
    expect(screen.getByTestId('sql-about')).toHaveTextContent(
      'Express Edition (64-bit) · 16.0.4135.4 RTM · Windows · instance SQLEXPRESS · Express (no SQL Server Agent)',
    );
    expect(within(res).getByTestId('vs-priv-state')).toHaveAttribute('data-state', 'excess');
    expect(within(res).getByTestId('vs-priv-blocking')).toHaveTextContent(
      'The login can change the server',
    );
    expect(screen.queryByRole('button', { name: /accept/i })).toBeNull();
  });

  it('an invalid instance blocks the run', async () => {
    mockFetch(routes({}));
    wrap(
      <DbTestDialog open onClose={() => undefined} name="sql01" deviceId={8} credentials={input} />,
    );
    fireEvent.change(await screen.findByTestId('db-test-instance'), { target: { value: 'a b' } });
    expect(screen.getByTestId('db-test-run')).toBeDisabled();
  });

  // owner item 58, decided b (2026-12-06): a read-only login in a SQL Agent role gets the
  // `agent_own_jobs` information line in the connection test's result, in en and he; it is not a
  // warning, not an error and not a block (the report stays read-only).
  it.each([
    [
      'en',
      "Information: the login's SQL Agent role also lets it manage its own jobs",
      'This role also lets the login create and manage its own SQL Agent jobs (they run with its own rights only). NetworkMonitor only reads: it never creates or changes jobs.',
    ],
    [
      'he',
      'לידיעה: תפקיד ה-SQL Agent של החשבון מאפשר לו גם לנהל משימות משלו',
      'התפקיד הזה מאפשר לחשבון גם ליצור ולנהל משימות SQL Agent משלו (הן רצות רק עם ההרשאות של החשבון עצמו). NetworkMonitor רק קורא: הוא לעולם לא יוצר משימות ולא משנה אותן.',
    ],
  ] as const)(
    'owner item 58: the SQL Agent information line in the test result (%s)',
    async (lang, title, body) => {
      await i18n.changeLanguage(lang);
      const roAgent = priv({ state: 'read_only', excess: [], message_l10n: RO_MSG, notes: ['agent_own_jobs'] }); // prettier-ignore
      mockFetch(
        routes({ lang }, (m, url) =>
          m === 'POST' && url === '/api/connection-profiles/test'
            ? { status: 200, body: { ...ok, privileges: roAgent } }
            : undefined,
        ),
      );
      wrap(
        <DbTestDialog
          open
          onClose={() => undefined}
          name="sql01"
          deviceId={8}
          credentials={input}
        />,
      );
      fireEvent.click(await screen.findByTestId('db-test-run'));
      const res = await screen.findByTestId('db-test-result');
      const line = within(res).getByTestId('priv-note');
      expect(line).toHaveAttribute('data-note', 'agent_own_jobs');
      expect(line).toHaveAttribute('data-tone', 'info');
      expect(line).toHaveAttribute('role', 'note');
      expect(line).toHaveTextContent(title);
      expect(line).toHaveTextContent(body);
      // information: no warning / error styling, not an alert, the report read-only and not blocking
      expect(line.className).not.toMatch(/status-(warning|down)|danger|error/);
      expect(line.querySelector('[class*="status-warning"], [class*="status-down"]')).toBeNull();
      expect(within(res).queryByRole('alert')).toBeNull();
      expect(within(res).getByTestId('vs-priv-state')).toHaveAttribute('data-state', 'read_only');
      expect(within(res).queryByTestId('vs-priv-blocking')).toBeNull();
      expect(screen.queryByTestId('db-test-reason')).toBeNull();
    },
  );

  it('owner item 58: no SQL Agent line when the report has no such note', async () => {
    const ro = priv({ state: 'read_only', excess: [], message_l10n: RO_MSG, notes: [] });
    mockFetch(
      routes({}, (m, url) =>
        m === 'POST' && url === '/api/connection-profiles/test'
          ? { status: 200, body: { ...ok, privileges: ro } }
          : undefined,
      ),
    );
    wrap(
      <DbTestDialog open onClose={() => undefined} name="sql01" deviceId={8} credentials={input} />,
    );
    fireEvent.click(await screen.findByTestId('db-test-run'));
    const res = await screen.findByTestId('db-test-result');
    expect(within(res).queryByTestId('priv-note')).toBeNull();
  });

  const failWith = (reason: string | null, l10n: { en: string; he: string } | null) => ({
    status: 502,
    body: {
      error: {
        code: 'db_error',
        message: 'plain English failure',
        details: [
          {
            step: 'login',
            steps: [{ step: 'resolve', ok: true, detail: '', ms: 2 }],
            certificate_sha256: null,
            reason,
            message_l10n: l10n,
          },
        ],
      },
    },
  });
  async function runFail(
    resp: ReturnType<typeof failWith>,
    lang: 'en' | 'he' = 'en',
    onReason?: (r: string) => void,
  ) {
    mockFetch(
      routes({ lang }, (m, url) =>
        m === 'POST' && url === '/api/connection-profiles/test' ? resp : undefined,
      ),
    );
    const v = wrap(
      <DbTestDialog
        open
        onClose={() => undefined}
        name="sql01"
        deviceId={8}
        credentials={input}
        onReason={onReason}
      />,
    );
    fireEvent.click(await screen.findByTestId('db-test-run'));
    await screen.findByTestId('db-test-steps');
    return v;
  }

  it.each(DB_REASONS)('reason %s renders in English and Hebrew', async (reason) => {
    const en = await runFail(failWith(reason, null));
    const t1 = screen.getByTestId('db-test-reason');
    expect(t1).toHaveAttribute('data-reason', reason);
    expect(t1.textContent).toBe(i18n.t(`infra.s5.reason.${reason}`, { lng: 'en' }));
    expect(t1.textContent).not.toBe(`infra.s5.reason.${reason}`);
    en.unmount();
    vi.unstubAllGlobals();
    await i18n.changeLanguage('he');
    await runFail(failWith(reason, null), 'he');
    const t2 = screen.getByTestId('db-test-reason');
    expect(t2.textContent).toBe(i18n.t(`infra.s5.reason.${reason}`, { lng: 'he' }));
    expect(t2.textContent).toMatch(/[֐-׿]/);
  });

  it('message_l10n wins; an unknown reason → the plain error; the reason goes to the form', async () => {
    const got: string[] = [];
    const v = await runFail(
      failWith('kdc_required_with_sso', { en: 'Server says: no KDC.', he: 'השרת אומר: אין KDC.' }),
      'en',
      (r) => got.push(r),
    );
    expect(screen.getByTestId('db-test-reason')).toHaveTextContent('Server says: no KDC.');
    expect(got).toContain('kdc_required_with_sso');
    v.unmount();
    vi.unstubAllGlobals();
    await runFail(failWith('something_new', null));
    expect(screen.queryByTestId('db-test-reason')).toBeNull();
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
    const pinned: string[] = [];
    const { unmount } = wrap(
      <DbTestDialog
        open
        onClose={() => undefined}
        name="sql01"
        deviceId={8}
        credentials={input}
        verifyTls
        onPin={(s) => pinned.push(s)}
      />,
    );
    fireEvent.click(await screen.findByTestId('db-test-run'));
    await screen.findByTestId('db-test-result');
    expect(screen.getByTestId('db-test-verify-hint')).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Pin this certificate' })).toBeNull();
    unmount();
    wrap(
      <DbTestDialog
        open
        onClose={() => undefined}
        name="sql01"
        deviceId={8}
        credentials={{ ...input, verify_tls: false }}
        verifyTls={false}
        onPin={(s) => pinned.push(s)}
      />,
    );
    fireEvent.click(await screen.findByTestId('db-test-run'));
    fireEvent.click(await screen.findByRole('button', { name: 'Pin this certificate' }));
    expect(pinned).toEqual([PIN]);
  });

  it('NL-1: manual values without the password → 422 secret_required → the typed password is sent with them', async () => {
    const noPw = dbFormToInput({ ...dbFormFrom(null), username: 'r' });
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
      <DbTestDialog open onClose={() => undefined} name="sql01" deviceId={8} credentials={noPw} />,
    );
    fireEvent.click(await screen.findByTestId('db-test-run'));
    await screen.findByTestId('db-test-secret-required');
    expect(screen.queryByTestId('db-test-reason')).toBeNull();
    fireEvent.change(
      within(screen.getByTestId('db-test-secrets')).getByTestId('db-test-secret-password'),
      { target: { value: SECRET } },
    );
    fireEvent.click(screen.getByTestId('db-test-run'));
    await screen.findByTestId('db-test-result');
    const sent = tests(calls);
    expect(sent).toHaveLength(2);
    expect((sent[0].body as { credentials: Record<string, unknown> }).credentials.password).toBe(
      undefined,
    );
    expect((sent[1].body as { credentials: unknown }).credentials).toEqual({
      ...noPw,
      password: SECRET,
    });
  });

  it('saved profile, typed address with a stored password: asked up front, sent only as credentials', async () => {
    const calls = mockFetch(
      routes({}, (m, url) => {
        if (m === 'GET' && url === '/api/connection-profiles/9')
          return {
            status: 200,
            body: { id: 9, kind: 'db', name: 'SQL ro', description: '', credentials: stored },
          };
        if (m === 'POST' && url === '/api/connection-profiles/9/test')
          return { status: 200, body: ok };
        return undefined;
      }),
    );
    wrap(<DbTestDialog open onClose={() => undefined} name="SQL ro" profileId={9} deviceId={8} />);
    fireEvent.click(await screen.findByRole('radio', { name: 'An address' }));
    const box = await screen.findByTestId('db-test-secrets');
    fireEvent.change(within(box).getByTestId('db-test-secret-password'), {
      target: { value: SECRET },
    });
    fireEvent.change(screen.getByTestId('db-test-host'), {
      target: { value: 'sql02.example.test' },
    });
    fireEvent.click(screen.getByTestId('db-test-run'));
    await screen.findByTestId('db-test-result');
    const sent = tests(calls, '/api/connection-profiles/9/test');
    expect(sent[0].body).toEqual({ host: 'sql02.example.test', credentials: { password: SECRET } });
    expect(calls.some((c) => c.url.includes(SECRET))).toBe(false);
  });
});

describe('[infra-S5] S5-F1 profile kind and node section', () => {
  it('the kind is offered only while infra_applications is ON', async () => {
    mockFetch(routes({ features: { infra_servers: true } }));
    wrap(<ProfileForm open onClose={() => undefined} />);
    const kinds = await screen.findByTestId('profile-kind');
    await waitFor(() =>
      expect(within(kinds).getByRole('radio', { name: 'WinRM' })).toBeInTheDocument(),
    );
    expect(within(kinds).queryByRole('radio', { name: 'SQL Server' })).toBeNull();
  });

  it('ON: a new db profile (SQL login); the request carries encrypt mandatory and no strict', async () => {
    const calls = mockFetch(
      routes({}, (m, url) =>
        m === 'POST' && url === '/api/connection-profiles'
          ? {
              status: 201,
              body: { id: 9, kind: 'db', name: 'SQL ro', description: '', credentials: stored },
            }
          : undefined,
      ),
    );
    wrap(<ProfileForm open onClose={() => undefined} />);
    const kinds = await screen.findByTestId('profile-kind');
    fireEvent.click(await within(kinds).findByRole('radio', { name: 'SQL Server' }));
    expect(screen.getByText('SQL Server credentials')).toBeInTheDocument();
    fireEvent.change(screen.getByRole('textbox', { name: /Name/ }), {
      target: { value: 'SQL ro' },
    });
    fireEvent.change(screen.getByTestId('db-username'), { target: { value: 'netmon_reader' } });
    const save = screen.getByRole('button', { name: 'Save' }) as HTMLButtonElement;
    expect(save.disabled).toBe(true);
    fireEvent.change(screen.getByTestId('db-password'), { target: { value: SECRET } });
    await waitFor(() => expect(save.disabled).toBe(false));
    fireEvent.click(save);
    await waitFor(() => expect(calls.some((c) => c.method === 'POST')).toBe(true));
    expect(calls.find((c) => c.method === 'POST')!.body).toEqual({
      kind: 'db',
      name: 'SQL ro',
      description: '',
      credentials: {
        auth: 'sql',
        username: 'netmon_reader',
        password: SECRET,
        realm: null,
        kdc: null,
        spn_host: null,
        port: null,
        instance: null,
        use_browser: false,
        encrypt: 'mandatory',
        verify_tls: true,
        ca_pem: null,
        pinned_sha256: null,
      },
    });
    expect(calls.filter((c) => c.url === '/api/infra/kinds').length).toBeGreaterThan(0);
  });

  it('device form: OFF no db section; ON manual credentials PUT after the PATCH, no secret in a URL', async () => {
    let calls = mockFetch(routes({ features: { infra_servers: true } }));
    const { unmount } = wrap(<DeviceFormModal open onClose={() => undefined} device={dev} />);
    await screen.findByTestId('http-api-section');
    expect(screen.queryByTestId('db-section')).toBeNull();
    unmount();
    vi.unstubAllGlobals();

    calls = mockFetch(routes({}));
    wrap(<DeviceFormModal open onClose={() => undefined} device={dev} />);
    const sec = await screen.findByTestId('db-section');
    fireEvent.click(
      within(within(sec).getByTestId('db-mode')).getByRole('radio', { name: 'Manual' }),
    );
    fireEvent.change(within(sec).getByTestId('db-username'), { target: { value: 'r' } });
    fireEvent.change(within(sec).getByTestId('db-password'), { target: { value: SECRET } });
    const save = screen.getByRole('button', { name: 'Save' }) as HTMLButtonElement;
    await waitFor(() => expect(save.disabled).toBe(false));
    fireEvent.click(save);
    await waitFor(() => expect(calls.some((c) => c.method === 'PUT')).toBe(true));
    const putAt = calls.findIndex((c) => c.method === 'PUT');
    expect(putAt).toBeGreaterThan(calls.findIndex((c) => c.method === 'PATCH'));
    expect(calls[putAt].url).toBe('/api/devices/8/node-credentials/db');
    expect((calls[putAt].body as { credentials: { password: string } }).credentials.password).toBe(
      SECRET,
    );
    expect(calls.some((c) => c.url.includes(SECRET))).toBe(false);
  });

  it('Hebrew at phone width: the section in Hebrew', async () => {
    stubViewport(390);
    mockFetch(routes({ lang: 'he' }));
    wrap(<DeviceFormModal open onClose={() => undefined} device={dev} />);
    const sec = await screen.findByTestId('db-section');
    await waitFor(() =>
      expect(within(sec).getByText('פרטי התחברות ל-SQL Server')).toBeInTheDocument(),
    );
  });
});

describe('[infra-S5] 422 ntlm_disabled on save (db)', () => {
  const refuse = {
    status: 422,
    body: { error: { code: 'ntlm_disabled', message: 'NTLM disabled', details: null } },
  };
  it.each(['en', 'he'] as const)(
    'profile form: the protection named with a link to it (%s)',
    async (lang) => {
      await i18n.changeLanguage(lang);
      mockFetch(
        routes({ lang, settings: { infra_ntlm_allowed: true } }, (m, url) =>
          m === 'POST' && url === '/api/connection-profiles' ? refuse : undefined,
        ),
      );
      wrap(<ProfileForm open onClose={() => undefined} />);
      const kinds = await screen.findByTestId('profile-kind');
      fireEvent.click(await within(kinds).findByRole('radio', { name: 'SQL Server' }));
      fireEvent.change(
        screen.getByRole('textbox', {
          name: new RegExp(`^${i18n.t('profiles.name', { lng: lang })}\\s*\\*?$`),
        }),
        { target: { value: 'p' } },
      );
      fireEvent.change(screen.getByTestId('db-auth'), { target: { value: 'ntlm' } });
      fireEvent.change(screen.getByTestId('db-username'), { target: { value: 'D\\u' } });
      fireEvent.change(screen.getByTestId('db-password'), { target: { value: SECRET } });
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
      routes({ settings: { infra_ntlm_allowed: true } }, (m, url) =>
        m === 'PUT' && url === '/api/devices/8/node-credentials/db' ? refuse : undefined,
      ),
    );
    wrap(<DeviceFormModal open onClose={() => undefined} device={dev} />);
    const sec = await screen.findByTestId('db-section');
    fireEvent.click(
      within(within(sec).getByTestId('db-mode')).getByRole('radio', { name: 'Manual' }),
    );
    fireEvent.change(within(sec).getByTestId('db-auth'), { target: { value: 'ntlm' } });
    fireEvent.change(within(sec).getByTestId('db-username'), { target: { value: 'D\\u' } });
    fireEvent.change(within(sec).getByTestId('db-password'), { target: { value: SECRET } });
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
