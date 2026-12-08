// [infra-F0] F0-F3: the `http_api` credential form, pure (data-model § [infra-F0] `node_credentials`).
// Secrets are write-only: the form never holds a stored secret, only what the user types; an empty
// field keeps the stored one, "clear" sends "", a typed value replaces it.
import type { CredentialMode } from '../../../api/types';
import type {
  HttpApiAuth,
  HttpApiCredentials,
  HttpApiCredentialsInput,
  HttpTestFailure,
  NodeCredentialPut,
} from '../../../api/infra';
import { isApiError } from '../../../api/client';

export type HttpApiForm = {
  auth: HttpApiAuth;
  username: string;
  password: string;
  passwordClear: boolean;
  token: string;
  tokenClear: boolean;
  verify_tls: boolean;
  ca_pem: string;
  pinned_sha256: string;
};

export function httpFormFrom(c: HttpApiCredentials | null | undefined): HttpApiForm {
  return {
    auth: c?.auth ?? 'none',
    username: c?.username ?? '',
    password: '',
    passwordClear: false,
    token: '',
    tokenClear: false,
    verify_tls: c?.verify_tls ?? true,
    ca_pem: c?.ca_pem ?? '',
    pinned_sha256: c?.pinned_sha256 ?? '',
  };
}

/** "AB:CD …" / spaces → lowercase hex; "" → "". */
export function normalisePin(v: string): string {
  return v.replace(/[\s:]/g, '').toLowerCase();
}
export const PIN_RE = /^[0-9a-f]{64}$/;

export type HttpFormError =
  'username' | 'password' | 'token' | 'pinRequired' | 'pinFormat' | 'caFormat';

/**
 * What blocks saving. `existing` = the stored object the request merges over (null when the request
 * makes a new object: a new profile, or a node switching to manual from inherit / profile).
 */
export function httpFormErrors(
  f: HttpApiForm,
  existing: HttpApiCredentials | null | undefined,
): HttpFormError[] {
  const e: HttpFormError[] = [];
  if (f.auth === 'basic') {
    if (!f.username.trim()) e.push('username');
    if (!f.password && (f.passwordClear || !existing?.password_set)) e.push('password');
  }
  if (f.auth === 'bearer' && !f.token && (f.tokenClear || !existing?.token_set)) e.push('token');
  const pin = normalisePin(f.pinned_sha256);
  if (pin && !PIN_RE.test(pin)) e.push('pinFormat');
  // the server refuses certificate checks off without a pin (422 at credentials.verify_tls)
  if (!f.verify_tls && !pin) e.push('pinRequired');
  const ca = f.ca_pem.trim();
  if (ca && !/-----BEGIN CERTIFICATE-----/.test(ca)) e.push('caFormat');
  return e;
}

/** The request object. Secrets only for the chosen method, and only when typed or cleared. */
export function httpFormToInput(f: HttpApiForm): HttpApiCredentialsInput {
  const out: HttpApiCredentialsInput = {
    auth: f.auth,
    username: f.auth === 'basic' ? f.username.trim() : null,
    verify_tls: f.verify_tls,
    ca_pem: f.ca_pem.trim() || null,
    pinned_sha256: normalisePin(f.pinned_sha256) || null,
  };
  if (f.auth === 'basic') {
    if (f.passwordClear) out.password = '';
    else if (f.password) out.password = f.password;
  }
  if (f.auth === 'bearer') {
    if (f.tokenClear) out.token = '';
    else if (f.token) out.token = f.token;
  }
  return out;
}

export type NodeChoice = {
  mode: CredentialMode;
  profileId: number | null;
  /** from mode profile with dormant manual data: switch back to it instead of new values */
  restore: boolean;
};

/**
 * The PUT body of the [profiles] mode table (`profile_id` / `credentials`), or null = nothing to send.
 * `manualTouched`: the manual fields were edited (from mode manual, unchanged fields send nothing).
 */
export function nodePutBody<M = HttpApiCredentialsInput>(a: {
  initialMode: CredentialMode;
  initialProfileId: number | null;
  savedManual: boolean;
  choice: NodeChoice;
  manualTouched: boolean;
  manual: M;
}): NodeCredentialPut<M> | null {
  const c = a.choice;
  switch (c.mode) {
    case 'inherit':
      return a.initialMode === 'inherit' ? null : { credentials: null };
    case 'profile':
      if (c.profileId === null) return null;
      if (a.initialMode === 'profile' && c.profileId === a.initialProfileId) return null;
      return { profile_id: c.profileId };
    case 'manual':
      if (a.initialMode === 'manual' && !a.manualTouched) return null;
      if (a.initialMode === 'profile' && a.savedManual && c.restore) return { profile_id: null };
      return { credentials: a.manual };
  }
}

/** The certificate fingerprint offered by a failed test (`502 http_error`, details[0]). */
export function failureOf(err: unknown): HttpTestFailure | null {
  if (!isApiError(err) || err.code !== 'http_error') return null;
  const d = (err.details as unknown[] | null | undefined)?.[0];
  return d && typeof d === 'object' ? (d as HttpTestFailure) : null;
}

/** `0` / out of range / not a whole number → invalid; "" → default (no key sent). */
export function parsePort(v: string): number | null | 'invalid' {
  const s = v.trim();
  if (!s) return null;
  if (!/^\d{1,5}$/.test(s)) return 'invalid';
  const n = Number(s);
  return n >= 1 && n <= 65535 ? n : 'invalid';
}

/** A server before IT-X16 refuses the key (`422`, loc body.port, "Extra inputs are not permitted"). */
export function portRefused(err: unknown): boolean {
  if (!isApiError(err) || err.status !== 422) return false;
  const det = (err.details as { loc?: unknown[] }[] | null | undefined) ?? [];
  return det.some((d) => Array.isArray(d.loc) && d.loc[d.loc.length - 1] === 'port');
}
