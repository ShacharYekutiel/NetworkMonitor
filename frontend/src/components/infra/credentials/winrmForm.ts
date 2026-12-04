// [infra-S3] S3-F1: the `winrm` credential form, pure (architecture § IT.8.3, data-model § [infra-S3]
// Credential kind `winrm`). Secrets (password, keytab, client key) are write-only: the form never
// holds a stored one; an empty field keeps it, "clear" sends "", a typed / uploaded value replaces
// it. Required fields follow the auth; HTTP transport and NTLM follow the two protections.
import { isApiError } from '../../../api/client';
import {
  WINRM_KDC_MAX,
  WINRM_KEYTAB_MAX_BYTES,
  WINRM_PORT,
  type WinrmAuth,
  type WinrmCredentials,
  type WinrmCredentialsInput,
  type WinrmTestFailure,
  type WinrmKerberosCapability,
  type WinrmServiceIdentity,
  type WinrmTransport,
} from '../../../api/infraServers';
import { normalisePin, parsePort, PIN_RE } from './httpApiForm';

export const WINRM_USERNAME_MAX = 256;

export type WinrmForm = {
  auth: WinrmAuth;
  username: string;
  password: string;
  passwordClear: boolean;
  realm: string;
  /** one host per line (or comma separated) */
  kdc: string;
  spn_host: string;
  /** base64 of an uploaded keytab file ("" = none uploaded) */
  keytab: string;
  keytabName: string;
  /** an uploaded file larger than 64 KiB (refused, never kept) */
  keytabTooBig: boolean;
  keytabClear: boolean;
  client_cert_pem: string;
  client_key_pem: string;
  clientKeyClear: boolean;
  transport: WinrmTransport;
  /** "" = the transport's default (5986 / 5985) */
  port: string;
  verify_tls: boolean;
  ca_pem: string;
  pinned_sha256: string;
};

/**
 * The two protections the form follows (data-model § [infra-S3] Settings keys), and the server's
 * `service_identity` capability (`GET /api/infra/kinds`, 7bfa1ce; absent = not read yet or an older
 * server: the option is offered disabled without a reason and nothing is blocked here).
 */
export type WinrmProtections = {
  httpsOnly: boolean;
  ntlmAllowed: boolean;
  serviceIdentity?: WinrmServiceIdentity | null;
  /** 45f1a82: false → a warning on Kerberos, never a block */
  kerberos?: WinrmKerberosCapability | null;
};
/** Absent keys (an older server) read as their protective defaults. */
export function winrmProtectionsOf(settings: object | undefined): WinrmProtections {
  const s = (settings ?? {}) as Record<string, unknown>;
  return {
    httpsOnly: s.infra_winrm_https_only !== false,
    ntlmAllowed: s.infra_ntlm_allowed === true,
  };
}

export function winrmFormFrom(c: WinrmCredentials | null | undefined): WinrmForm {
  const transport = c?.transport ?? 'https';
  return {
    auth: c?.auth ?? 'kerberos',
    username: c?.username ?? '',
    password: '',
    passwordClear: false,
    realm: c?.realm ?? '',
    kdc: (c?.kdc ?? []).join('\n'),
    spn_host: c?.spn_host ?? '',
    keytab: '',
    keytabName: '',
    keytabTooBig: false,
    keytabClear: false,
    client_cert_pem: c?.client_cert_pem ?? '',
    client_key_pem: '',
    clientKeyClear: false,
    transport,
    port: c?.port && c.port !== WINRM_PORT[transport] ? String(c.port) : '',
    verify_tls: c?.verify_tls ?? true,
    ca_pem: c?.ca_pem ?? '',
    pinned_sha256: c?.pinned_sha256 ?? '',
  };
}

export const kdcList = (v: string): string[] =>
  v
    .split(/[\n,]/)
    .map((x) => x.trim())
    .filter(Boolean);

export type WinrmFormError =
  | 'username'
  | 'password'
  | 'kerberosSecret'
  | 'clientCert'
  | 'clientKey'
  | 'keytabSize'
  | 'kdc'
  | 'port'
  | 'ntlmNotAllowed'
  | 'httpNotAllowed'
  | 'basicNeedsHttps'
  | 'pinRequired'
  | 'pinFormat'
  | 'caFormat'
  | 'serviceIdentityUnavailable';

/** Which secrets the auth uses (the others are kept but not required). */
const USES_USERNAME: WinrmAuth[] = ['kerberos', 'ntlm', 'basic'];

/** What blocks saving; `existing` = the stored object the request merges over (null = a new one). */
export function winrmFormErrors(
  f: WinrmForm,
  existing: WinrmCredentials | null | undefined,
  p: WinrmProtections,
): WinrmFormError[] {
  const e: WinrmFormError[] = [];
  const user = f.username.trim();
  if (USES_USERNAME.includes(f.auth) && (!user || user.length > WINRM_USERNAME_MAX))
    e.push('username');
  const hasPassword = !!f.password || (!!existing?.password_set && !f.passwordClear);
  const hasKeytab = !!f.keytab || (!!existing?.keytab_set && !f.keytabClear);
  const hasKey = !!f.client_key_pem || (!!existing?.client_key_set && !f.clientKeyClear);
  if (f.auth === 'kerberos' && !hasPassword && !hasKeytab) e.push('kerberosSecret');
  if ((f.auth === 'ntlm' || f.auth === 'basic') && !hasPassword) e.push('password');
  if (f.auth === 'certificate') {
    if (!/-----BEGIN CERTIFICATE-----/.test(f.client_cert_pem)) e.push('clientCert');
    if (!hasKey) e.push('clientKey');
  }
  if (f.keytabTooBig) e.push('keytabSize');
  const kdc = kdcList(f.kdc);
  if (kdc.length > WINRM_KDC_MAX || kdc.some((h) => /\s/.test(h) || h.length > 255)) e.push('kdc');
  if (parsePort(f.port) === 'invalid') e.push('port');
  if (f.auth === 'ntlm' && !p.ntlmAllowed) e.push('ntlmNotAllowed');
  // the server would answer 422 not_available_here; the stored choice stays switchable
  if (f.auth === 'service_identity' && p.serviceIdentity?.available === false)
    e.push('serviceIdentityUnavailable');
  if (f.transport === 'http') {
    if (p.httpsOnly) e.push('httpNotAllowed');
    if (f.auth === 'basic' || f.auth === 'certificate') e.push('basicNeedsHttps');
  } else {
    const pin = normalisePin(f.pinned_sha256);
    if (pin && !PIN_RE.test(pin)) e.push('pinFormat');
    if (!f.verify_tls && !pin) e.push('pinRequired');
    const ca = f.ca_pem.trim();
    if (ca && !/-----BEGIN CERTIFICATE-----/.test(ca)) e.push('caFormat');
  }
  return e;
}

/** The request object; each secret only when typed / uploaded or cleared. */
export function winrmFormToInput(f: WinrmForm): WinrmCredentialsInput {
  const port = parsePort(f.port);
  const kdc = kdcList(f.kdc);
  const out: WinrmCredentialsInput = {
    auth: f.auth,
    username: f.username.trim() || null,
    realm: f.realm.trim() || null,
    kdc: kdc.length ? kdc : null,
    spn_host: f.spn_host.trim() || null,
    client_cert_pem: f.client_cert_pem.trim() || null,
    transport: f.transport,
    port: typeof port === 'number' ? port : null,
    verify_tls: f.verify_tls,
    ca_pem: f.ca_pem.trim() || null,
    pinned_sha256: normalisePin(f.pinned_sha256) || null,
  };
  if (f.passwordClear) out.password = '';
  else if (f.password) out.password = f.password;
  if (f.keytabClear) out.keytab = '';
  else if (f.keytab) out.keytab = f.keytab;
  if (f.clientKeyClear) out.client_key_pem = '';
  else if (f.client_key_pem) out.client_key_pem = f.client_key_pem;
  return out;
}

/** Stored secrets exist that a test of unsaved values cannot use (the client never has them). */
export function storedSecretsUnused(
  f: WinrmForm,
  existing: WinrmCredentials | null | undefined,
): boolean {
  return (
    (!!existing?.password_set && !f.password && !f.passwordClear) ||
    (!!existing?.keytab_set && !f.keytab && !f.keytabClear) ||
    (!!existing?.client_key_set && !f.client_key_pem && !f.clientKeyClear)
  );
}

/** base64 of a file's bytes (keytab upload); null when the base64 text exceeds 64 KiB (the
 * contract's limit is on the encoded value: "keytab ≤ 64 KiB base64"). */
export async function keytabBase64(file: File): Promise<string | null> {
  if (Math.ceil(file.size / 3) * 4 > WINRM_KEYTAB_MAX_BYTES) return null;
  const bytes = new Uint8Array(await file.arrayBuffer());
  let bin = '';
  for (let i = 0; i < bytes.length; i++) bin += String.fromCharCode(bytes[i]);
  const b64 = btoa(bin);
  return b64.length > WINRM_KEYTAB_MAX_BYTES ? null : b64;
}

/** The failing step, steps, certificate and reason of a `502 winrm_error` (details[0]). */
export function winrmFailureOf(err: unknown): WinrmTestFailure | null {
  if (!isApiError(err) || err.code !== 'winrm_error') return null;
  const d = (err.details as unknown[] | null | undefined)?.[0];
  return d && typeof d === 'object' ? (d as WinrmTestFailure) : null;
}

/**
 * Whether the `service_identity` option can be chosen: the server says it is available, or the
 * credential (stored or being edited) already uses it, so it can still be switched to another method.
 */
export function serviceIdentitySelectable(
  p: WinrmProtections,
  current: WinrmAuth,
  existing: WinrmCredentials | null | undefined,
): boolean {
  return (
    p.serviceIdentity?.available === true ||
    current === 'service_identity' ||
    existing?.auth === 'service_identity'
  );
}
