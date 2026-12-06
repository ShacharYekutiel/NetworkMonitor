// [infra-S1] S1-F5: the `vsphere` credential form, pure (data-model § [infra-S1] Credential kind
// `vsphere`: username, password, port, TLS exactly as `http_api`). The password is write-only: the
// form never holds a stored one; an empty field keeps it, "clear" sends "", a typed value replaces it.
import { isApiError } from '../../../api/client';
import type {
  VsphereCredentials,
  VsphereCredentialsInput,
  VsphereTestFailure,
} from '../../../api/infraVsphere';
import { normalisePin, parsePort, PIN_RE } from './httpApiForm';

export const VSPHERE = 'vsphere';
export const VSPHERE_DEFAULT_PORT = 443;
export const VSPHERE_USERNAME_MAX = 256;

export type VsphereForm = {
  username: string;
  password: string;
  passwordClear: boolean;
  /** "" = the default (443) */
  port: string;
  verify_tls: boolean;
  ca_pem: string;
  pinned_sha256: string;
};

export function vsphereFormFrom(c: VsphereCredentials | null | undefined): VsphereForm {
  return {
    username: c?.username ?? '',
    password: '',
    passwordClear: false,
    port: c?.port && c.port !== VSPHERE_DEFAULT_PORT ? String(c.port) : '',
    verify_tls: c?.verify_tls ?? true,
    ca_pem: c?.ca_pem ?? '',
    pinned_sha256: c?.pinned_sha256 ?? '',
  };
}

export type VsphereFormError =
  'username' | 'password' | 'port' | 'pinRequired' | 'pinFormat' | 'caFormat';

/** What blocks saving; `existing` = the stored object the request merges over (null = a new one). */
export function vsphereFormErrors(
  f: VsphereForm,
  existing: VsphereCredentials | null | undefined,
): VsphereFormError[] {
  const e: VsphereFormError[] = [];
  const user = f.username.trim();
  if (!user || user.length > VSPHERE_USERNAME_MAX) e.push('username');
  if (!f.password && (f.passwordClear || !existing?.password_set)) e.push('password');
  if (parsePort(f.port) === 'invalid') e.push('port');
  const pin = normalisePin(f.pinned_sha256);
  if (pin && !PIN_RE.test(pin)) e.push('pinFormat');
  // the server refuses certificate checks off without a pin (422 at credentials.verify_tls)
  if (!f.verify_tls && !pin) e.push('pinRequired');
  const ca = f.ca_pem.trim();
  if (ca && !/-----BEGIN CERTIFICATE-----/.test(ca)) e.push('caFormat');
  return e;
}

/** The request object; the password only when typed or cleared. */
export function vsphereFormToInput(f: VsphereForm): VsphereCredentialsInput {
  const port = parsePort(f.port);
  const out: VsphereCredentialsInput = {
    username: f.username.trim(),
    port: typeof port === 'number' ? port : VSPHERE_DEFAULT_PORT,
    verify_tls: f.verify_tls,
    ca_pem: f.ca_pem.trim() || null,
    pinned_sha256: normalisePin(f.pinned_sha256) || null,
  };
  if (f.passwordClear) out.password = '';
  else if (f.password) out.password = f.password;
  return out;
}

/** A stored password exists that a test of unsaved values cannot use (the client never has it). */
export function storedPasswordUnused(
  f: VsphereForm,
  existing: VsphereCredentials | null | undefined,
): boolean {
  return !!existing?.password_set && !f.password && !f.passwordClear;
}

/** The failing step, steps and certificate of a `502 vsphere_error` (details[0]). */
export function vsphereFailureOf(err: unknown): VsphereTestFailure | null {
  if (!isApiError(err) || err.code !== 'vsphere_error') return null;
  const d = (err.details as unknown[] | null | undefined)?.[0];
  return d && typeof d === 'object' ? (d as VsphereTestFailure) : null;
}
