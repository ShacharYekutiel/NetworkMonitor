// [1.7.0] Localized failure messages of the connection tests (connection profile test, device
// SSH test). The server answers `502 snmp_error` / `502 ssh_error` with an English `message`
// (SNMP) or a structured `details[0].error` (SSH); the known cases get a fully translated
// sentence, anything else keeps the generic message with the raw server detail.
import type { TFunction } from 'i18next';
import { isApiError } from '../api/client';
import { errorMessage } from './errors';

export type SnmpTestReason = 'timeout' | 'auth' | 'unreachable';
export type SshTestReason =
  | 'timeout'
  | 'login_timeout'
  | 'unreachable'
  | 'auth'
  | 'enable'
  | 'private_key'
  | 'host_key'
  | 'no_credentials'
  | 'prompt_timeout';

// Same markers as the backend's SNMP walk classifier (assistant/features/templates_pure.py).
const SNMP_AUTH = [
  'wrong snmp pdu digest',
  'wrongdigest',
  'unknown usm user',
  'unknownusername',
  'unknown security name',
  'unsupported snmp security level',
  'unsupportedseclevel',
  'decryption error',
  'decryptionerror',
  'authorizationerror',
  'authentication failure',
  'noaccess',
];
const SNMP_TIMEOUT = [
  'no snmp response received',
  'request timed out',
  'requesttimedout',
  'snmp test failed: timeout',
];
const SNMP_UNREACHABLE = [
  'network is unreachable',
  'no route to host',
  'connection refused',
  'cannot resolve',
  'name or service not known',
  'temporary failure in name resolution',
  'nodename nor servname',
];

/** The known reason of an SNMP test failure (from the server message), or null. */
export function snmpTestReason(message: string | null | undefined): SnmpTestReason | null {
  const m = (message ?? '').toLowerCase().replace(/_/g, ' ');
  if (!m) return null;
  if (SNMP_AUTH.some((k) => m.includes(k))) return 'auth';
  if (SNMP_TIMEOUT.some((k) => m.includes(k))) return 'timeout';
  if (SNMP_UNREACHABLE.some((k) => m.includes(k))) return 'unreachable';
  return null;
}

/** The known reason of an SSH test failure (`details[0].error` / `step`), or null. */
export function sshTestReason(
  error: string | undefined,
  step: string | undefined,
  message: string | null | undefined,
): SshTestReason | null {
  switch (error) {
    case 'connect_timeout':
      return step === 'auth' ? 'login_timeout' : 'timeout';
    case 'connect_refused':
      return 'unreachable';
    case 'auth_failed':
      if (step === 'prompt') return 'enable';
      if (/private key/i.test(message ?? '')) return 'private_key';
      return 'auth';
    case 'host_key_changed':
      return 'host_key';
    case 'no_credentials':
      return 'no_credentials';
    case 'prompt_timeout':
      return 'prompt_timeout';
    default:
      return null;
  }
}

/** The translation key of a known connection-test failure, or null. */
export function connTestErrorKey(e: unknown): string | null {
  if (!isApiError(e) || e.status !== 502) return null;
  if (e.code === 'snmp_error') {
    const r = snmpTestReason(e.message);
    return r ? `connTest.snmp.${r}` : null;
  }
  if (e.code === 'ssh_error') {
    const d = e.details?.[0];
    const r = sshTestReason(d?.error, d?.step, e.message);
    return r ? `connTest.ssh.${r}` : null;
  }
  return null;
}

/** A fully localized message for the known cases; otherwise the generic `errorMessage`. */
export function connTestErrorMessage(t: TFunction, e: unknown): string {
  const key = connTestErrorKey(e);
  return key ? t(key) : errorMessage(t, e);
}
