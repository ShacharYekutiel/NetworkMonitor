// [1.8.1] UI of the security hardening (docs/api.md [1.8.1]).
import { afterEach, beforeAll, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import i18n from '../i18n';
import { ApiError } from '../api/client';
import { errorMessage } from '../lib/errors';
import { securitySettingsErrors } from '../lib/security';
import { SetupPage, isSetupTokenError } from './Setup';
import { AccountPage } from './AccountPage';
import { ThemeProvider } from '../hooks/theme';
import { SecurityCard } from '../components/settings/SecuritySettings';
import {
  ProfileTestDialog,
  secretRequiredFields,
  storedSecretsUsed,
} from '../components/profiles/ProfileTestDialog';
import { TableDownload } from '../components/assistant/TableDownload';
import { ActionRow } from '../components/kit';
import { adminUser, authRoutes, mockFetch, Wrap } from '../test/v13';
import type { ConnectionProfile, Settings } from '../api/types';

beforeAll(async () => {
  await i18n.changeLanguage('en');
});
afterEach(async () => {
  vi.unstubAllGlobals();
  await i18n.changeLanguage('en');
});

const snmpProfile = (over: Record<string, unknown> = {}): ConnectionProfile =>
  ({
    id: 4,
    kind: 'snmp',
    name: 'core',
    description: '',
    credentials: {
      version: 'v2c',
      port: 161,
      timeout_s: 2,
      retries: 1,
      community: null,
      community_set: true,
      v3_username: null,
      v3_security_level: null,
      v3_auth_protocol: null,
      v3_auth_key: null,
      v3_auth_key_set: false,
      v3_priv_protocol: null,
      v3_priv_key: null,
      v3_priv_key_set: false,
      ...over,
    },
  }) as unknown as ConnectionProfile;

describe('[1.8.1] API error texts', () => {
  it('413 payload_too_large and 400 invalid_value read as friendly sentences in he and en', async () => {
    const big = new ApiError(413, 'payload_too_large', 'Request body too large');
    const bad = new ApiError(400, 'invalid_value', 'invalid');
    expect(errorMessage(i18n.t, big)).toMatch(/too large/);
    expect(errorMessage(i18n.t, bad)).toMatch(/cannot be stored/);
    await i18n.changeLanguage('he');
    expect(errorMessage(i18n.t, big)).toMatch(/גדולה מדי/);
    expect(errorMessage(i18n.t, bad)).toMatch(/לא ניתן לשמירה/);
  });
});

describe('[1.8.1] login slowdown setting', () => {
  it('accepts 0–1000 (0 = off) and rejects anything else', () => {
    const base = { maxAge: '168', ipCap: '20', ancestors: '' };
    expect(securitySettingsErrors({ ...base, userSlow: '0' }).userSlow).toBe(false);
    expect(securitySettingsErrors({ ...base, userSlow: '1000' }).userSlow).toBe(false);
    expect(securitySettingsErrors({ ...base, userSlow: '1001' }).userSlow).toBe(true);
    expect(securitySettingsErrors({ ...base, userSlow: '-1' }).userSlow).toBe(true);
    expect(securitySettingsErrors({ ...base, userSlow: '2.5' }).userSlow).toBe(true);
  });

  it('shows the saved value, says it never locks, and saves the number', async () => {
    const calls = mockFetch((m, u) => {
      if (m === 'PUT' && u === '/api/settings') return { status: 200, body: {} };
      return authRoutes(m, u);
    });
    render(
      <Wrap>
        <SecurityCard settings={{ login_user_slowdown_after: 7 } as Settings} />
      </Wrap>,
    );
    const input = screen.getByTestId('security-login-user-slowdown') as HTMLInputElement;
    expect(input.value).toBe('7');
    expect(screen.getByText(/never locks an account/)).toBeTruthy();
    fireEvent.change(input, { target: { value: '0' } });
    fireEvent.click(screen.getByRole('button', { name: 'Save' }));
    await waitFor(() => expect(calls.some((c) => c.method === 'PUT')).toBe(true));
    const put = calls.find((c) => c.method === 'PUT')!;
    expect((put.body as Record<string, unknown>).login_user_slowdown_after).toBe(0);
  });
});

describe('[1.8.1] loopback turned on by the upgrade (proposed egress_allow_loopback_auto)', () => {
  it('names the target, says what else it allows and that it can be turned off; hidden without the flag', () => {
    mockFetch((m, u) => authRoutes(m, u));
    const auto = {
      at: '2026-12-02T10:00:00Z',
      targets: [{ kind: 'smtp' as const, host: 'localhost:25' }],
    };
    const { unmount } = render(
      <Wrap>
        <SecurityCard
          settings={{ egress_allow_loopback: true, egress_allow_loopback_auto: auto } as Settings}
        />
      </Wrap>,
    );
    const n = screen.getByTestId('loopback-auto-notice');
    expect(n).toHaveTextContent('because the mail server (localhost:25) is on this server');
    expect(n).toHaveTextContent('HTTP sensors can also reach');
    expect(n).toHaveTextContent('turn the switch off');
    unmount();
    render(
      <Wrap>
        <SecurityCard settings={{ egress_allow_loopback: true } as Settings} />
      </Wrap>,
    );
    expect(screen.queryByTestId('loopback-auto-notice')).toBeNull();
  });
});

describe('[1.8.1] setup token', () => {
  const setupRoutes = (required: boolean, answer: () => { status: number; body?: unknown }) =>
    mockFetch((m, u) => {
      if (m === 'GET' && u.startsWith('/api/setup/status'))
        return { status: 200, body: { setup_required: true, setup_token_required: required } };
      if (m === 'POST' && u === '/api/setup') return answer();
      return undefined;
    });

  async function fillAdmin() {
    fireEvent.click(screen.getByRole('button', { name: 'Next' }));
    fireEvent.change(screen.getByLabelText(/^Password/), { target: { value: 'Admin-pass-1' } });
    fireEvent.change(screen.getByLabelText(/^Confirm password/), {
      target: { value: 'Admin-pass-1' },
    });
  }

  it('asks for the token, sends it, and maps 403 setup_token_invalid to the field', async () => {
    const calls = setupRoutes(true, () => ({
      status: 403,
      body: {
        error: {
          code: 'setup_token_invalid',
          message: 'x',
          details: [{ loc: ['body', 'setup_token'], msg: 'invalid' }],
        },
      },
    }));
    render(
      <Wrap auth>
        <ThemeProvider>
          <SetupPage />
        </ThemeProvider>
      </Wrap>,
    );
    await fillAdmin();
    const token = await screen.findByTestId('setup-token');
    expect(screen.getByText(/printed once in the server log/)).toBeTruthy();
    // the button waits for the token
    expect(screen.getByRole('button', { name: 'Create administrator' })).toBeDisabled();
    fireEvent.change(token, { target: { value: ' wrong-token ' } });
    fireEvent.click(screen.getByRole('button', { name: 'Create administrator' }));
    expect(await screen.findByTestId('setup-token-error')).toHaveTextContent(
      /setup token is missing or wrong/,
    );
    expect(token.getAttribute('aria-invalid')).toBe('true');
    // shown at the field only, not again as a form error
    expect(screen.queryByRole('alert')).toBeNull();
    const post = calls.find((c) => c.method === 'POST')!;
    expect((post.body as Record<string, unknown>).setup_token).toBe('wrong-token');
    // typing again clears the error
    fireEvent.change(token, { target: { value: 'right' } });
    expect(screen.queryByTestId('setup-token-error')).toBeNull();
  });

  it('no token field (and none sent) when the server does not require it', async () => {
    const calls = setupRoutes(false, () => ({ status: 201, body: { user: adminUser } }));
    render(
      <Wrap auth>
        <ThemeProvider>
          <SetupPage />
        </ThemeProvider>
      </Wrap>,
    );
    await waitFor(() =>
      expect(calls.some((c) => c.url.startsWith('/api/setup/status'))).toBe(true),
    );
    await fillAdmin();
    expect(screen.queryByTestId('setup-token')).toBeNull();
    fireEvent.click(screen.getByRole('button', { name: 'Create administrator' }));
    await waitFor(() => expect(calls.some((c) => c.method === 'POST')).toBe(true));
    const post = calls.find((c) => c.method === 'POST')!;
    expect('setup_token' in (post.body as object)).toBe(false);
  });

  it('isSetupTokenError only for that code', () => {
    expect(isSetupTokenError(new ApiError(403, 'setup_token_invalid', ''))).toBe(true);
    expect(isSetupTokenError(new ApiError(403, 'forbidden', ''))).toBe(false);
  });
});

describe('[1.8.1] revoke API tokens with a new password / sign out everywhere', () => {
  const token = (id: number, state = 'active') => ({
    id,
    name: `t${id}`,
    prefix: 'nm_x',
    role: 'admin',
    user_id: 1,
    username: 'admin',
    created_at: '',
    expires_at: '',
    last_used_at: null,
    last_used_ip: null,
    revoked_at: null,
    state,
  });

  function routes(after: () => unknown[]) {
    let changed = false;
    return mockFetch((m, u) => {
      const a = authRoutes(m, u);
      if (a) return a;
      if (m === 'GET' && u.startsWith('/api/tokens'))
        return { status: 200, body: { items: changed ? after() : [token(1), token(2)] } };
      if (m === 'POST' && u === '/api/auth/change-password') {
        changed = true;
        return { status: 204 };
      }
      if (m === 'POST' && u === '/api/auth/logout') return { status: 204 };
      if (u.startsWith('/api/auth/sessions')) return { status: 200, body: { items: [] } };
      if (u.startsWith('/api/chat-links')) return { status: 200, body: { items: [] } };
      if (u.startsWith('/api/features') || u.startsWith('/api/settings/public'))
        return { status: 200, body: {} };
      return undefined;
    });
  }

  const renderAccount = () =>
    render(
      <Wrap auth>
        <ThemeProvider>
          <AccountPage />
        </ThemeProvider>
      </Wrap>,
    );

  async function changePw() {
    fireEvent.change(screen.getByLabelText(/^Current password/), {
      target: { value: 'old-pass-1' },
    });
    fireEvent.change(screen.getByLabelText(/^New password/), { target: { value: 'New-pass-12' } });
    fireEvent.change(screen.getByLabelText(/^Confirm new password/), {
      target: { value: 'New-pass-12' },
    });
    fireEvent.click(screen.getByRole('button', { name: 'Change password' }));
  }

  it('checked by default; the count of active tokens; the revoked count after the change', async () => {
    const calls = routes(() => [token(1, 'revoked'), token(2, 'revoked')]);
    renderAccount();
    const box = await screen.findByTestId('revoke-api-tokens');
    expect(within(box).getByRole('checkbox')).toBeChecked();
    expect(within(box).getByText('Also revoke API tokens')).toBeTruthy();
    await waitFor(() =>
      expect(within(box).getByTestId('revoke-api-tokens-count')).toHaveTextContent(
        '2 active API tokens will be revoked.',
      ),
    );
    await changePw();
    expect(await screen.findByText(/Password changed\. 2 API tokens were revoked\./)).toBeTruthy();
    const post = calls.find((c) => c.url === '/api/auth/change-password')!;
    expect((post.body as Record<string, unknown>).revoke_api_tokens).toBe(true);
  });

  it('unchecked keeps the tokens (revoke_api_tokens: false)', async () => {
    const calls = routes(() => [token(1), token(2)]);
    renderAccount();
    const box = await screen.findByTestId('revoke-api-tokens');
    fireEvent.click(within(box).getByRole('checkbox'));
    await waitFor(() =>
      expect(within(box).getByTestId('revoke-api-tokens-count')).toHaveTextContent(
        '2 active API tokens stay valid.',
      ),
    );
    await changePw();
    await screen.findByText('Password changed.');
    const post = calls.find((c) => c.url === '/api/auth/change-password')!;
    expect((post.body as Record<string, unknown>).revoke_api_tokens).toBe(false);
  });

  it('sign out everywhere carries the choice', async () => {
    const calls = routes(() => []);
    renderAccount();
    fireEvent.click(await screen.findByTestId('logout-everywhere'));
    const dialog = await screen.findByRole('dialog');
    const box = within(dialog).getByTestId('revoke-api-tokens');
    expect(within(box).getByRole('checkbox')).toBeChecked();
    fireEvent.click(within(box).getByRole('checkbox'));
    fireEvent.click(within(dialog).getByTestId('logout-everywhere-confirm'));
    await waitFor(() => expect(calls.some((c) => c.url === '/api/auth/logout')).toBe(true));
    const post = calls.find((c) => c.url === '/api/auth/logout')!;
    expect(post.body).toEqual({ everywhere: true, revoke_api_tokens: false });
  });
});

describe('[1.8.1] profile test: stored secret only for a device that uses the profile', () => {
  it('storedSecretsUsed follows the server rule', () => {
    expect(storedSecretsUsed(snmpProfile())).toEqual(['community']);
    expect(storedSecretsUsed(snmpProfile(), { community: 'typed' })).toEqual([]);
    expect(
      storedSecretsUsed(
        snmpProfile({ version: 'v3', v3_auth_key_set: true, v3_priv_key_set: true }),
      ),
    ).toEqual(['v3_auth_key', 'v3_priv_key']);
    // the unsaved version wins: v3 in the form, nothing v3 stored
    expect(storedSecretsUsed(snmpProfile(), { version: 'v3' })).toEqual([]);
    const ssh = {
      id: 5,
      kind: 'ssh',
      name: 's',
      credentials: {
        password_set: true,
        private_key_set: false,
        passphrase_set: false,
        enable_password_set: true,
      },
    } as unknown as ConnectionProfile;
    expect(storedSecretsUsed(ssh)).toEqual(['password', 'enable_password']);
    expect(storedSecretsUsed(undefined)).toEqual([]);
  });

  it('secretRequiredFields reads details[].loc', () => {
    const e = new ApiError(422, 'secret_required', 'x', [
      { loc: ['body', 'credentials', 'community'], msg: 'required' },
    ]);
    expect(secretRequiredFields(e)).toEqual(['community']);
    expect(secretRequiredFields(new ApiError(422, 'validation_error', 'x'))).toBeNull();
  });

  function dialogRoutes() {
    return mockFetch((m, u, body) => {
      const a = authRoutes(m, u);
      if (a) return a;
      if (m === 'GET' && u === '/api/connection-profiles/4')
        return { status: 200, body: snmpProfile() };
      if (m === 'GET' && u.startsWith('/api/devices'))
        return {
          status: 200,
          body: { items: [{ id: 9, name: 'edge-sw', host: '10.9.9.9' }], total: 1 },
        };
      if (m === 'POST' && u === '/api/connection-profiles/4/test') {
        const b = body as { credentials?: { community?: string } };
        if (!b.credentials?.community)
          return {
            status: 422,
            body: {
              error: {
                code: 'secret_required',
                message: 'Enter the secret again',
                details: [{ loc: ['body', 'credentials', 'community'], msg: 'required' }],
              },
            },
          };
        return {
          status: 200,
          body: {
            kind: 'snmp',
            ok: true,
            host: '10.0.0.5',
            ms: 3,
            version: 'v2c',
            sys_name: 'x',
            sys_descr: null,
            sys_object_id: null,
          },
        };
      }
      return undefined;
    });
  }

  it('typed address: explains the mode and asks for the community up front', async () => {
    const calls = dialogRoutes();
    render(
      <Wrap auth>
        <ProfileTestDialog open onClose={() => {}} kind="snmp" name="core" profileId={4} />
      </Wrap>,
    );
    const dialog = await screen.findByTestId('profile-test-dialog');
    expect(within(dialog).getByTestId('profile-test-mode')).toHaveTextContent(
      /uses this profile .* stored secret/,
    );
    fireEvent.click(within(dialog).getByRole('radio', { name: 'An address' }));
    expect(within(dialog).getByTestId('profile-test-mode')).toHaveTextContent(
      /never sent to a typed address/,
    );
    const community = await within(dialog).findByTestId('profile-test-secret-community');
    fireEvent.change(within(dialog).getByPlaceholderText('10.0.0.5'), {
      target: { value: '10.0.0.5' },
    });
    fireEvent.change(community, { target: { value: 's3cret' } });
    fireEvent.click(within(dialog).getByRole('button', { name: 'Run test' }));
    await within(dialog).findByTestId('profile-test-result');
    const post = calls.find((c) => c.method === 'POST')!;
    expect(post.body).toEqual({ host: '10.0.0.5', credentials: { community: 's3cret' } });
  });

  it('422 secret_required: a clear message and the named field highlighted', async () => {
    dialogRoutes();
    render(
      <Wrap auth>
        <ProfileTestDialog open onClose={() => {}} kind="snmp" name="core" profileId={4} />
      </Wrap>,
    );
    const dialog = await screen.findByTestId('profile-test-dialog');
    fireEvent.click(within(dialog).getByRole('radio', { name: 'An address' }));
    fireEvent.change(within(dialog).getByPlaceholderText('10.0.0.5'), {
      target: { value: '10.0.0.5' },
    });
    fireEvent.click(within(dialog).getByRole('button', { name: 'Run test' }));
    expect(await within(dialog).findByTestId('profile-test-secret-required')).toHaveTextContent(
      /not sent to a typed address/,
    );
    const field = within(dialog).getByTestId('profile-test-secret-community');
    expect(field.getAttribute('aria-invalid')).toBe('true');
    expect(within(dialog).getByText('Required for this target.')).toBeTruthy();
    // no generic error box on top of it
    expect(within(dialog).queryByRole('alert')).toBeNull();
  });
});

describe('[1.8.1] assistant table download caption', () => {
  it('says the file holds the full data behind the answer (he + en)', async () => {
    const { unmount } = render(
      <Wrap>
        <TableDownload source={{ kind: 'data', ref: 'table/12/3' }} />
      </Wrap>,
    );
    expect(screen.getByTestId('table-download-note')).toHaveTextContent(
      'The file holds the full data behind this answer',
    );
    unmount();
    await i18n.changeLanguage('he');
    render(
      <Wrap>
        <TableDownload source={{ kind: 'data', ref: 'table/12/3' }} />
      </Wrap>,
    );
    expect(screen.getByTestId('table-download-note')).toHaveTextContent(
      'הקובץ מכיל את הנתונים המלאים שמאחורי התשובה',
    );
  });
});

describe('[1.8.1] rows with several controls (channel / rule rows)', () => {
  it('the text block can shrink and break; the controls get their own line on a phone', () => {
    render(
      <ul>
        <ActionRow
          testId="channel-row"
          wrap
          title="Teams"
          subtitle="prod-123.westeurope.logic.azure.com"
          onClick={() => {}}
          end={<button type="button">Test</button>}
        />
      </ul>,
    );
    const row = screen.getByTestId('channel-row');
    expect(row.className).toMatch(/min-w-0/);
    expect(row.className).toMatch(/max-sm:flex-wrap/);
    const end = screen.getByTestId('channel-row-end');
    expect(end.className).toMatch(/max-sm:w-full/);
    expect(end.className).toMatch(/min-w-0/);
    const sub = screen.getByText('prod-123.westeurope.logic.azure.com');
    expect(sub.className).toMatch(/overflow-wrap:anywhere/);
  });
});
