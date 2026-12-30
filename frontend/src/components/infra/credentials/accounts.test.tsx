// [idea-S9] Shared credential accounts, contract-mocked: the profile form's "Sign in with" picker
// (WinRM / SQL / LDAP / PowerShell), the request with `account_id` and without a username / password,
// setting a profile back to its own login (`account_id: null`), no picker and no `account_id` key while
// no account exists (the form as before), and Settings › Shared accounts (hidden while infra is OFF and
// none exist; the password never shown; a change reaches the profiles that use it); he / en.
// [1.11 stage G] the shared logins are rows of Settings › Connection profiles (kind "Shared login"),
// no separate card.
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { MemoryRouter } from 'react-router';
import type { ReactNode } from 'react';
import i18n from '../../../i18n';
import { AuthProvider } from '../../../hooks/auth';
import { ToastProvider } from '../../toast';
import { ProfileForm } from '../../profiles/ProfileForm';
import { adminUser, mockFetch, type Call } from '../../../test/v13';
import { stubViewport } from '../../../test/dash';
import type { CredentialAccount } from '../../../api/credentialAccounts';
import type { ConnectionProfile } from '../../../api/types';
import { withAccount, withoutLoginErrors } from './accountLogin';
import { AccountForm, accountFormErrors } from './CredentialAccountsCard';
import { ConnectionProfilesTab, credentialRows } from '../../profiles/ConnectionProfilesTab';

const ACC: CredentialAccount = {
  id: 4,
  name: 'svc-netmon',
  description: 'AD reader',
  username: 'svc-netmon@example.test',
  password: null,
  password_set: true,
  credentials_unreadable: false,
  used_by: [
    { id: 11, kind: 'winrm', name: 'Windows servers' },
    { id: 12, kind: 'ldap', name: 'Directory' },
  ],
  created_at: null,
  updated_at: null,
};
const ALL_ON = {
  infra_servers: true,
  infra_applications: true,
  infra_mgmt_cmdlets: true,
};

type Over = (
  m: string,
  url: string,
  body: unknown,
) => { status: number; body?: unknown } | undefined;
function routes(
  o: { features?: Record<string, boolean>; accounts?: CredentialAccount[] | null; lang?: string },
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
      return { status: 200, body: { default_language: lang, features: o.features ?? ALL_ON } };
    if (url === '/api/settings') return { status: 200, body: {} };
    if (url === '/api/infra/kinds') return { status: 200, body: { items: [], capabilities: {} } };
    if (url.startsWith('/api/connection-profiles?'))
      return { status: 200, body: { items: [], total: 0, page: 1, page_size: 1000 } };
    if (url === '/api/credential-accounts' && m === 'GET')
      return o.accounts === null
        ? undefined // an older server: 404
        : {
            status: 200,
            body: { items: o.accounts ?? [ACC], total: (o.accounts ?? [ACC]).length },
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
const posted = (calls: Call[], m = 'POST', url = '/api/connection-profiles') =>
  calls.find((c) => c.method === m && c.url === url)?.body as
    { credentials: Record<string, unknown> } | undefined;

beforeEach(async () => {
  stubViewport(1280);
  await i18n.changeLanguage('en');
});
afterEach(async () => {
  vi.unstubAllGlobals();
  await i18n.changeLanguage('en');
});

describe('[idea-S9] pure', () => {
  it('an account answers the login errors only', () => {
    const errs = ['username', 'password', 'kerberosSecret', 'secret', 'port', 'pinRequired'];
    expect(withoutLoginErrors(errs, false)).toEqual(errs);
    expect(withoutLoginErrors(errs, true)).toEqual(['port', 'pinRequired']);
  });

  it('the request: account_id without a username / password; null only to leave one', () => {
    const input = { auth: 'kerberos', username: 'u', password: 'p', realm: 'R' };
    expect(withAccount(input, 4, false)).toEqual({ auth: 'kerberos', realm: 'R', account_id: 4 });
    expect(withAccount(input, null, true)).toEqual({ ...input, account_id: null });
    // no account before or after: exactly the input (no `account_id` key)
    const same = withAccount(input, null, false);
    expect(same).toEqual(input);
    expect('account_id' in same).toBe(false);
  });

  it('the account form: name and username always, a password for a new account', () => {
    const f = { name: ' ', description: '', username: '', password: '' };
    expect(accountFormErrors(f, true)).toEqual(['name', 'username', 'password']);
    expect(accountFormErrors({ ...f, name: 'a', username: 'u' }, false)).toEqual([]);
  });
});

describe('[idea-S9] the profile form', () => {
  it('WinRM signs in with a shared account: no username / password sent', async () => {
    const calls = mockFetch(
      routes({}, (m, url) =>
        m === 'POST' && url === '/api/connection-profiles'
          ? { status: 201, body: { id: 20, kind: 'winrm', name: 'W', credentials: {} } }
          : undefined,
      ),
    );
    wrap(<ProfileForm open onClose={() => undefined} defaultKind="winrm" />);
    const select = await screen.findByTestId('account-login-select');
    expect(screen.getByTestId('winrm-username')).toBeInTheDocument();
    fireEvent.change(select, { target: { value: '4' } });
    expect(screen.queryByTestId('winrm-username')).toBeNull();
    expect(screen.queryByTestId('winrm-password')).toBeNull();
    expect(screen.getByTestId('account-login').textContent).toContain('svc-netmon');
    fireEvent.change(screen.getByRole('textbox', { name: /^Name/ }), { target: { value: 'W' } });
    const save = screen.getByRole('button', { name: 'Save' }) as HTMLButtonElement;
    await waitFor(() => expect(save.disabled).toBe(false));
    fireEvent.click(save);
    await waitFor(() => expect(posted(calls)).toBeTruthy());
    const c = posted(calls)!.credentials;
    expect(c.account_id).toBe(4);
    expect('username' in c).toBe(false);
    expect('password' in c).toBe(false);
  });

  it('a profile with an account set back to its own login sends account_id: null', async () => {
    const profile = {
      id: 11,
      kind: 'winrm',
      name: 'Windows servers',
      description: '',
      account_id: 4,
      usage: { groups: 0, devices: 0, discovery_profiles: 0, devices_effective: 0 },
      created_at: '',
      updated_at: '',
      credentials: {
        auth: 'kerberos',
        username: 'svc-netmon@example.test',
        password: null,
        password_set: true,
        realm: null,
        kdc: [],
        spn_host: null,
        keytab: null,
        keytab_set: false,
        keytab_principals: [],
        client_cert_pem: null,
        client_key_pem: null,
        client_key_set: false,
        transport: 'https',
        port: null,
        verify_tls: true,
        ca_pem: null,
        pinned_sha256: null,
        credentials_unreadable: false,
        warnings: [],
      },
    } as unknown as ConnectionProfile;
    const calls = mockFetch(
      routes({}, (m, url) =>
        m === 'PATCH' && url === '/api/connection-profiles/11'
          ? { status: 200, body: profile }
          : undefined,
      ),
    );
    wrap(<ProfileForm open onClose={() => undefined} profile={profile} />);
    const select = (await screen.findByTestId('account-login-select')) as HTMLSelectElement;
    await waitFor(() => expect(select.value).toBe('4'));
    expect(screen.queryByTestId('winrm-username')).toBeNull();
    fireEvent.change(select, { target: { value: '' } });
    expect(screen.getByTestId('winrm-username')).toBeInTheDocument();
    const save = screen.getByRole('button', { name: 'Save' }) as HTMLButtonElement;
    await waitFor(() => expect(save.disabled).toBe(false));
    fireEvent.click(save);
    await waitFor(() => expect(posted(calls, 'PATCH', '/api/connection-profiles/11')).toBeTruthy());
    expect(posted(calls, 'PATCH', '/api/connection-profiles/11')!.credentials.account_id).toBe(
      null,
    );
  });

  it.each([
    ['no account yet', [] as CredentialAccount[]],
    ['an older server (404)', null],
  ])('%s: no picker, the request has no account_id', async (_n, accounts) => {
    const calls = mockFetch(
      routes({ accounts }, (m, url) =>
        m === 'POST' && url === '/api/connection-profiles'
          ? { status: 201, body: { id: 21, kind: 'winrm', name: 'W', credentials: {} } }
          : undefined,
      ),
    );
    wrap(<ProfileForm open onClose={() => undefined} defaultKind="winrm" />);
    const user = await screen.findByTestId('winrm-username');
    await waitFor(() => expect(calls.some((c) => c.url === '/api/credential-accounts')).toBe(true));
    expect(screen.queryByTestId('account-login')).toBeNull();
    fireEvent.change(screen.getByRole('textbox', { name: /^Name/ }), { target: { value: 'W' } });
    fireEvent.change(user, { target: { value: 'u@example.test' } });
    fireEvent.change(screen.getByTestId('winrm-password'), { target: { value: 'pw-test-only' } });
    const save = screen.getByRole('button', { name: 'Save' }) as HTMLButtonElement;
    await waitFor(() => expect(save.disabled).toBe(false));
    fireEvent.click(save);
    await waitFor(() => expect(posted(calls)).toBeTruthy());
    expect('account_id' in posted(calls)!.credentials).toBe(false);
  });

  it.each([
    ['db', 'db-username'],
    ['ldap', 'ldap-username'],
    ['psrp', 'psrp-username'],
  ] as const)('%s offers the picker too', async (kind, userId) => {
    mockFetch(routes({}));
    wrap(<ProfileForm open onClose={() => undefined} defaultKind={kind} />);
    const select = await screen.findByTestId('account-login-select');
    expect(screen.getByTestId(userId)).toBeInTheDocument();
    fireEvent.change(select, { target: { value: '4' } });
    expect(screen.queryByTestId(userId)).toBeNull();
  });
});

describe('[1.11 stage G] Settings › Connection profiles: the shared logins in the one list', () => {
  it('pure: profiles, then shared logins, then the sign-in directory; kind filter and search', () => {
    const p = { id: 1, kind: 'winrm', name: 'Windows servers' } as unknown as ConnectionProfile;
    const signin = {
      servers: ['dc1.example.test'],
      domain: 'example.test',
      name: 'Sign-in directory',
    };
    const all = credentialRows([p], [ACC], signin, 'all', '');
    expect(all.map((r) => r.key)).toEqual(['p1', 'a4', 'signin']);
    expect(credentialRows([p], [ACC], signin, 'account', '').map((r) => r.key)).toEqual(['a4']);
    expect(credentialRows([p], [ACC], signin, 'ldap', '').map((r) => r.key)).toEqual(['signin']);
    expect(credentialRows([p], [ACC], null, 'all', 'NETMON').map((r) => r.key)).toEqual(['a4']);
  });

  it('not in use and no shared login: no row, no "Shared login" filter (the table as before)', async () => {
    const calls = mockFetch(routes({ features: {}, accounts: [] }));
    wrap(<ConnectionProfilesTab />);
    await waitFor(() => expect(calls.some((c) => c.url === '/api/credential-accounts')).toBe(true));
    await screen.findByTestId('profiles-kind-filter');
    expect(screen.queryByTestId('credential-accounts')).toBeNull();
    expect(
      within(screen.getByTestId('profiles-kind-filter')).queryByRole('radio', {
        name: 'Shared login',
      }),
    ).toBeNull();
  });

  it('not in use with a shared login: listed (never hidden), no add / edit', async () => {
    mockFetch(routes({ features: {} }));
    wrap(<ConnectionProfilesTab />);
    expect(await screen.findByTestId('account-row-4')).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Edit svc-netmon' })).toBeNull();
  });

  it('in use: a row with kind "Shared login", used by its profiles; delete refused while in use; no password', async () => {
    mockFetch(routes({ features: { infra_virtualization: true } }));
    wrap(<ConnectionProfilesTab />);
    const row = await screen.findByTestId('account-row-4');
    expect(row.textContent).toContain('Shared login');
    expect(row.textContent).toContain('svc-netmon@example.test');
    expect(within(row).getByTestId('account-used-by').textContent).toContain('Windows servers');
    expect(within(row).getByTestId('account-used-by').textContent).toContain('Directory');
    expect(
      (within(row).getByRole('button', { name: 'Delete svc-netmon' }) as HTMLButtonElement)
        .disabled,
    ).toBe(true);
    expect(document.body.innerHTML).not.toContain('password_set');
    // the filter offers the shared logins; "Add profile" offers a new one
    fireEvent.click(
      within(screen.getByTestId('profiles-kind-filter')).getByRole('radio', {
        name: 'Shared login',
      }),
    );
    expect(screen.getByTestId('account-row-4')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: /Add profile/ }));
    expect(await screen.findByTestId('account-form')).toBeInTheDocument();
  });

  it('the new-profile dialog links to a new shared login', async () => {
    mockFetch(routes({ features: { infra_virtualization: true } }));
    wrap(<ConnectionProfilesTab />);
    await screen.findByTestId('account-row-4');
    fireEvent.click(screen.getByRole('button', { name: /Add profile/ }));
    fireEvent.click(await screen.findByTestId('profile-add-account'));
    expect(await screen.findByTestId('account-form')).toBeInTheDocument();
  });

  it('edit: an empty password keeps it (not sent); a new one reaches every profile', async () => {
    const calls = mockFetch(
      routes({}, (m, url) =>
        m === 'PATCH' && url === '/api/credential-accounts/4'
          ? { status: 200, body: ACC }
          : undefined,
      ),
    );
    wrap(<ConnectionProfilesTab />);
    fireEvent.click(await screen.findByRole('button', { name: 'Edit svc-netmon' }));
    expect(await screen.findByTestId('account-follows')).toHaveTextContent('2 profiles');
    expect((screen.getByTestId('account-password') as HTMLInputElement).value).toBe('');
    fireEvent.click(screen.getByRole('button', { name: 'Save' }));
    await waitFor(() => expect(posted(calls, 'PATCH', '/api/credential-accounts/4')).toBeTruthy());
    const body = posted(calls, 'PATCH', '/api/credential-accounts/4') as unknown as Record<
      string,
      unknown
    >;
    expect('password' in body).toBe(false);
    expect(body.username).toBe('svc-netmon@example.test');
  });

  it('[1.10] typing the moment the edit opens keeps the loaded name / username (no late reset)', async () => {
    const calls = mockFetch(
      routes({}, (m, url) =>
        m === 'PATCH' && url === '/api/credential-accounts/4'
          ? { status: 200, body: ACC }
          : undefined,
      ),
    );
    wrap(<ConnectionProfilesTab />);
    const edit = await screen.findByRole('button', { name: 'Edit svc-netmon' });
    // Script speed, outside act(): the click and the first keystrokes land before React runs any
    // work it scheduled for later (a reset from loaded data would land after them).
    const g = globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean };
    const actEnv = g.IS_REACT_ACT_ENVIRONMENT;
    g.IS_REACT_ACT_ENVIRONMENT = false;
    try {
      // microtasks only (what runs between two input events of a browser), never a macrotask
      const micro = async () => {
        for (let i = 0; i < 5; i++) await Promise.resolve();
      };
      edit.click();
      await micro();
      const type = (testId: string, value: string) => {
        const el = screen.getByTestId(testId) as HTMLInputElement;
        Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value')!.set!.call(el, value);
        el.dispatchEvent(new Event('input', { bubbles: true }));
      };
      // the loaded values are in the fields at once, and no secret is placed in the form
      expect((screen.getByTestId('account-name') as HTMLInputElement).value).toBe('svc-netmon');
      expect((screen.getByTestId('account-password') as HTMLInputElement).value).toBe('');
      type('account-password', 'n3w-pass');
      await micro();
      type('account-name', 'svc-netmon-2');
      await micro();
      await new Promise((r) => setTimeout(r, 50));
    } finally {
      g.IS_REACT_ACT_ENVIRONMENT = actEnv;
    }
    expect((screen.getByTestId('account-name') as HTMLInputElement).value).toBe('svc-netmon-2');
    expect((screen.getByTestId('account-username') as HTMLInputElement).value).toBe(
      'svc-netmon@example.test',
    );
    expect((screen.getByTestId('account-password') as HTMLInputElement).value).toBe('n3w-pass');
    fireEvent.click(screen.getByRole('button', { name: 'Save' }));
    await waitFor(() => expect(posted(calls, 'PATCH', '/api/credential-accounts/4')).toBeTruthy());
    expect(posted(calls, 'PATCH', '/api/credential-accounts/4')).toMatchObject({
      name: 'svc-netmon-2',
      username: 'svc-netmon@example.test',
      description: 'AD reader',
      password: 'n3w-pass',
    });
  });

  it('[1.10] account data arriving after the user typed fills only the fields not edited; never a password', async () => {
    mockFetch(routes({}));
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    const tree = (account: CredentialAccount | null, open: boolean) => (
      <QueryClientProvider client={qc}>
        <ToastProvider>
          <MemoryRouter>
            <AuthProvider>
              <AccountForm open={open} account={account} onClose={() => {}} />
            </AuthProvider>
          </MemoryRouter>
        </ToastProvider>
      </QueryClientProvider>
    );
    const view = render(tree(null, false));
    const again = (account: CredentialAccount | null, open = true) =>
      view.rerender(tree(account, open));
    const val = (id: string) => (screen.getByTestId(id) as HTMLInputElement).value;
    again(ACC);
    expect(val('account-name')).toBe('svc-netmon');
    fireEvent.change(screen.getByTestId('account-name'), { target: { value: 'typed name' } });
    fireEvent.change(screen.getByTestId('account-password'), { target: { value: 'typed-pw' } });
    // the same account loaded again (a refetch) while open, even one carrying a secret
    again({
      ...ACC,
      name: 'server name',
      username: 'other@example.test',
      password: 'leak' as never,
    });
    expect(val('account-name')).toBe('typed name');
    expect(val('account-username')).toBe('other@example.test');
    expect(val('account-password')).toBe('typed-pw');
    expect(document.body.innerHTML).not.toContain('leak');
    // closed and opened again: the loaded data, an empty password
    again(ACC, false);
    again({ ...ACC, password: 'leak' as never });
    expect(val('account-name')).toBe('svc-netmon');
    expect(val('account-username')).toBe('svc-netmon@example.test');
    expect(val('account-password')).toBe('');
    expect(document.body.innerHTML).not.toContain('leak');
  });

  it('he: the row in Hebrew', async () => {
    await i18n.changeLanguage('he');
    mockFetch(routes({ lang: 'he' }));
    wrap(<ConnectionProfilesTab />);
    const row = await screen.findByTestId('account-row-4');
    expect(row.textContent).toContain('התחברות משותפת');
  });
});
