// [infra-S5] S5-F1: the `db` credential form, pure (architecture § IT.10.4, data-model § [infra-S5]
// Credential kind `db`). The password is write-only: the form never holds a stored one; an empty
// field keeps it, "clear" sends "", a typed value replaces it. Required fields follow the auth; NTLM
// follows its protection; encryption is always `mandatory` (no "off"; `strict` is never sent).
import { isApiError } from '../../../api/client';
import { WINRM_KDC_MAX } from '../../../api/infraServers';
import {
  type DbAuth,
  type DbCredentials,
  type DbCredentialsInput,
  type DbTestFailure,
} from '../../../api/infraSql';
import { normalisePin, parsePort, PIN_RE } from './httpApiForm';
import { kdcList } from './winrmForm';

export const DB_USERNAME_MAX = 256;
export const DB_INSTANCE_MAX = 128;

export type DbForm = {
  auth: DbAuth;
  username: string;
  password: string;
  passwordClear: boolean;
  realm: string;
  /** one host per line (or comma separated) */
  kdc: string;
  spn_host: string;
  /** "" = the default (1433, or the Browser's answer when it is used) */
  port: string;
  instance: string;
  use_browser: boolean;
  verify_tls: boolean;
  ca_pem: string;
  pinned_sha256: string;
};

/**
 * What the form follows: the `infra_ntlm_allowed` protection, and the server's
 * `capabilities.db_service_identity` (lead ruling; absent = not available on this installation).
 */
export type DbProtections = {
  ntlmAllowed: boolean;
  serviceIdentity?: { available: boolean; reason: string | null } | null;
};
export function dbProtectionsOf(settings: object | undefined): DbProtections {
  const s = (settings ?? {}) as Record<string, unknown>;
  return { ntlmAllowed: s.infra_ntlm_allowed === true };
}

export function dbFormFrom(c: DbCredentials | null | undefined): DbForm {
  return {
    auth: c?.auth ?? 'sql',
    username: c?.username ?? '',
    password: '',
    passwordClear: false,
    realm: c?.realm ?? '',
    kdc: (c?.kdc ?? []).join('\n'),
    spn_host: c?.spn_host ?? '',
    port: c?.port ? String(c.port) : '',
    instance: c?.instance ?? '',
    use_browser: c?.use_browser ?? false,
    verify_tls: c?.verify_tls ?? true,
    ca_pem: c?.ca_pem ?? '',
    pinned_sha256: c?.pinned_sha256 ?? '',
  };
}

export type DbFormError =
  | 'username'
  | 'password'
  | 'kdc'
  | 'port'
  | 'instance'
  | 'ntlmNotAllowed'
  | 'serviceIdentityUnavailable'
  | 'pinRequired'
  | 'pinFormat'
  | 'caFormat';

const USES_LOGIN: DbAuth[] = ['sql', 'kerberos', 'ntlm'];
export const dbUsesLogin = (a: DbAuth) => USES_LOGIN.includes(a);

/** What blocks saving; `existing` = the stored object the request merges over (null = a new one). */
export function dbFormErrors(
  f: DbForm,
  existing: DbCredentials | null | undefined,
  p: DbProtections,
): DbFormError[] {
  const e: DbFormError[] = [];
  if (dbUsesLogin(f.auth)) {
    const user = f.username.trim();
    if (!user || user.length > DB_USERNAME_MAX) e.push('username');
    const hasPassword = !!f.password || (!!existing?.password_set && !f.passwordClear);
    if (!hasPassword) e.push('password');
  }
  if (f.auth === 'kerberos') {
    const kdc = kdcList(f.kdc);
    if (kdc.length > WINRM_KDC_MAX || kdc.some((h) => /\s/.test(h) || h.length > 255))
      e.push('kdc');
  }
  if (parsePort(f.port) === 'invalid') e.push('port');
  const inst = f.instance.trim();
  if (inst.length > DB_INSTANCE_MAX || /[\s\\/]/.test(inst)) e.push('instance');
  if (f.auth === 'ntlm' && !p.ntlmAllowed) e.push('ntlmNotAllowed');
  if (f.auth === 'service_identity' && p.serviceIdentity?.available !== true)
    e.push('serviceIdentityUnavailable');
  const pin = normalisePin(f.pinned_sha256);
  if (pin && !PIN_RE.test(pin)) e.push('pinFormat');
  if (!f.verify_tls && !pin) e.push('pinRequired');
  const ca = f.ca_pem.trim();
  if (ca && !/-----BEGIN CERTIFICATE-----/.test(ca)) e.push('caFormat');
  return e;
}

/** The Browser is asked only without a port: with both, the port wins (`browser_ignored`). */
export const browserIgnored = (f: DbForm) => f.use_browser && typeof parsePort(f.port) === 'number';

/** The request object; the password only when typed or cleared. `encrypt` is always `mandatory`. */
export function dbFormToInput(f: DbForm): DbCredentialsInput {
  const port = parsePort(f.port);
  const login = dbUsesLogin(f.auth);
  const krb = f.auth === 'kerberos';
  const kdc = kdcList(f.kdc);
  const out: DbCredentialsInput = {
    auth: f.auth,
    username: login ? f.username.trim() || null : null,
    realm: krb ? f.realm.trim() || null : null,
    kdc: krb && kdc.length ? kdc : null,
    spn_host: krb ? f.spn_host.trim() || null : null,
    port: typeof port === 'number' ? port : null,
    instance: f.instance.trim() || null,
    use_browser: f.use_browser,
    encrypt: 'mandatory',
    verify_tls: f.verify_tls,
    ca_pem: f.ca_pem.trim() || null,
    pinned_sha256: normalisePin(f.pinned_sha256) || null,
  };
  if (f.passwordClear) out.password = '';
  else if (f.password && login) out.password = f.password;
  return out;
}

/** A stored password exists that a test of unsaved values cannot use (the client never has it). */
export function dbStoredSecretsUnused(
  f: DbForm,
  existing: DbCredentials | null | undefined,
): boolean {
  return !!existing?.password_set && !f.password && !f.passwordClear;
}

/** The failing step, steps, certificate and reason of a `502 db_error` (details[0]). */
export function dbFailureOf(err: unknown): DbTestFailure | null {
  if (!isApiError(err) || err.code !== 'db_error') return null;
  const d = (err.details as unknown[] | null | undefined)?.[0];
  return d && typeof d === 'object' ? (d as DbTestFailure) : null;
}
