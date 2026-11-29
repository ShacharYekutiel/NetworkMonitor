import { afterEach, beforeAll, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, within } from '@testing-library/react';
import i18n from '../i18n';
import { ApiError } from '../api/client';
import { adminUser, authRoutes, mockFetch, Wrap } from '../test/v13';
import { ProfileTestDialog } from '../components/profiles/ProfileTestDialog';
import {
  connTestErrorKey,
  connTestErrorMessage,
  snmpTestReason,
  sshTestReason,
} from './connTestError';

const snmpErr = (msg: string) => new ApiError(502, 'snmp_error', msg);
const sshErr = (error: string, step: string, msg = `${error}: x`) =>
  new ApiError(502, 'ssh_error', msg, [{ error, step }]);

beforeAll(async () => {
  await i18n.changeLanguage('en');
});
afterEach(async () => {
  vi.unstubAllGlobals();
  await i18n.changeLanguage('en');
});

describe('[1.7.0] connection test failures: known reasons', () => {
  it.each([
    ['SNMP test failed: No SNMP response received before timeout', 'timeout'],
    ['SNMP test failed: timeout', 'timeout'],
    ['SNMP test failed: requestTimedOut', 'timeout'],
    ['SNMP test failed: Wrong SNMP PDU digest', 'auth'],
    ['SNMP test failed: Unknown USM user', 'auth'],
    ['SNMP test failed: SNMP error: authorizationError', 'auth'],
    ['SNMP test failed: Unsupported SNMP security level', 'auth'],
    [
      'SNMP test failed: Cannot resolve nohost.example: [Errno -2] Name or service not known',
      'unreachable',
    ],
    ['SNMP test failed: [Errno 113] No route to host', 'unreachable'],
    ['SNMP test failed: SNMP error: tooBig', null],
    ['', null],
  ])('SNMP %j -> %s', (msg, reason) => {
    expect(snmpTestReason(msg)).toBe(reason);
  });

  it.each([
    ['connect_timeout', 'connect', 'timeout'],
    ['connect_timeout', 'auth', 'login_timeout'],
    ['connect_refused', 'connect', 'unreachable'],
    ['auth_failed', 'auth', 'auth'],
    ['auth_failed', 'prompt', 'enable'],
    ['host_key_changed', 'host_key', 'host_key'],
    ['no_credentials', 'auth', 'no_credentials'],
    ['prompt_timeout', 'prompt', 'prompt_timeout'],
    ['command_error', 'command', null],
    ['too_large', 'command', null],
  ])('SSH %s / %s -> %s', (error, step, reason) => {
    expect(sshTestReason(error, step, '')).toBe(reason);
  });

  it('an unreadable private key is its own case', () => {
    expect(
      sshTestReason('auth_failed', 'auth', 'auth_failed: The private key cannot be read'),
    ).toBe('private_key');
  });

  it('only 502 snmp_error / ssh_error are classified', () => {
    expect(
      connTestErrorKey(new ApiError(422, 'snmp_error', 'No SNMP response received')),
    ).toBeNull();
    expect(connTestErrorKey(new ApiError(502, 'smtp_error', 'timeout'))).toBeNull();
    expect(connTestErrorKey(new Error('No SNMP response received'))).toBeNull();
    expect(connTestErrorKey(sshErr('auth_failed', 'auth'))).toBe('connTest.ssh.auth');
  });
});

describe('[1.7.0] localized messages (en + he)', () => {
  const known = [
    snmpErr('SNMP test failed: No SNMP response received before timeout'),
    snmpErr('SNMP test failed: Wrong SNMP PDU digest'),
    snmpErr('SNMP test failed: [Errno 101] Network is unreachable'),
    sshErr('connect_timeout', 'connect', 'connect_timeout: No answer from 10.0.0.5:22'),
    sshErr('connect_timeout', 'auth', 'connect_timeout: Login timed out'),
    sshErr('connect_refused', 'connect', 'connect_refused: Connection refused by 10.0.0.5:22'),
    sshErr('auth_failed', 'auth', 'auth_failed: Permission denied (auth)'),
    sshErr('auth_failed', 'prompt', 'auth_failed: enable failed'),
    sshErr('auth_failed', 'auth', 'auth_failed: The private key cannot be read'),
    sshErr('host_key_changed', 'host_key', 'host_key_changed: The host key changed'),
    sshErr('no_credentials', 'auth', 'no_credentials: The SSH credentials cannot be decrypted'),
    sshErr('prompt_timeout', 'prompt', 'prompt_timeout: No prompt within 20 s'),
  ];

  it.each(['en', 'he'])(
    'every known case has its own %s text without the server message',
    async (lng) => {
      await i18n.changeLanguage(lng);
      const texts = known.map((e) => connTestErrorMessage(i18n.t, e));
      expect(new Set(texts).size).toBe(known.length);
      known.forEach((e, i) => {
        expect(texts[i]).not.toContain(e.message);
        expect(texts[i]).not.toMatch(/connTest\./); // a real translation, not the key
        if (lng === 'he') {
          // only the protocol names (and "enable" / "community") stay in Latin letters
          const latin = texts[i].replace(/SNMP|SSH|v1\/v2c|v3|enable|community/g, '');
          expect(latin).not.toMatch(/[A-Za-z]/);
        }
      });
    },
  );

  it('an unknown failure keeps the generic text with the raw server detail', async () => {
    const e = snmpErr('SNMP test failed: SNMP error: tooBig');
    await i18n.changeLanguage('he');
    expect(connTestErrorMessage(i18n.t, e)).toBe(
      'בקשת ה-SNMP נכשלה: SNMP test failed: SNMP error: tooBig',
    );
    const s = sshErr('command_error', 'command', 'command_error: The device closed the session');
    expect(connTestErrorMessage(i18n.t, s)).toBe(
      'בדיקת SSH נכשלה: command_error: The device closed the session',
    );
  });
});

describe('[1.7.0] the profile test dialog shows the localized failure', () => {
  it('Hebrew timeout: no English server text', async () => {
    await i18n.changeLanguage('he');
    mockFetch((m, u) => {
      // the signed-in user's language is applied at boot
      if (m === 'GET' && u.startsWith('/api/auth/me'))
        return { status: 200, body: { user: { ...adminUser, language: 'he' } } };
      const a = authRoutes(m, u);
      if (a) return a;
      if (m === 'POST' && u === '/api/connection-profiles/test')
        return {
          status: 502,
          body: {
            error: {
              code: 'snmp_error',
              message: 'SNMP test failed: No SNMP response received before timeout',
              details: null,
            },
          },
        };
      return undefined;
    });
    render(
      <Wrap auth>
        <ProfileTestDialog
          open
          onClose={() => {}}
          kind="snmp"
          name=""
          credentials={{ version: 'v2c', port: 161, timeout_s: 1, retries: 0 }}
        />
      </Wrap>,
    );
    const dialog = await screen.findByTestId('profile-test-dialog');
    fireEvent.click(within(dialog).getByRole('radio', { name: i18n.t('profiles.targetHost') }));
    fireEvent.change(within(dialog).getByPlaceholderText('10.0.0.5'), {
      target: { value: '10.0.0.5' },
    });
    fireEvent.click(within(dialog).getByRole('button', { name: i18n.t('profiles.runTest') }));
    const alert = await within(dialog).findByRole('alert');
    expect(i18n.language).toBe('he');
    expect(alert).toHaveTextContent(i18n.t('connTest.snmp.timeout'));
    expect(alert.textContent).not.toMatch(/No SNMP response|SNMP test failed|timeout/);
  });
});
