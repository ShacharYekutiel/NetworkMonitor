// [infra-S6] S6-F1: the `ldap` and `psrp` credential forms, pure (architecture § IT.11.4, data-model
// § [infra-S6] Credential kinds). Secrets are write-only: an empty field keeps the stored one, "clear"
// sends "", a typed / uploaded value replaces it. `ldap`: the AD login settings as the source (no other
// field), or own domain controllers (1–4 hosts) or a domain — not both —, a UPN and a password, LDAPS or
// StartTLS only. `psrp`: Kerberos only (UPN and a password or keytab), HTTPS unless the protection
// "cmdlets over HTTPS only" is off.
import { isApiError } from '../../../api/client';
import {
  LDAP_HOSTS_MAX,
  type ExTestFailure,
  type LdapCredentials,
  type LdapCredentialsInput,
  type LdapSecurity,
  type LdapSource,
  type PsrpCredentials,
  type PsrpCredentialsInput,
  type PsrpTransport,
} from '../../../api/infraExchange';
import { WINRM_KDC_MAX } from '../../../api/infraServers';
import { normalisePin, parsePort, PIN_RE } from './httpApiForm';
import { kdcList } from './winrmForm';

const UPN_RE = /^[^\s@]+@[^\s@]+\.[^\s@]+$/;
const HOST_RE = /^[A-Za-z0-9.:[\]-]{1,255}$/;
const DOMAIN_RE = /^(?=.{1,253}$)[A-Za-z0-9-]+(\.[A-Za-z0-9-]+)+$/;

type Tls = { verify_tls: boolean; ca_pem: string; pinned_sha256: string };
function tlsErrors(f: Tls): ('pinRequired' | 'pinFormat' | 'caFormat')[] {
  const e: ('pinRequired' | 'pinFormat' | 'caFormat')[] = [];
  const pin = normalisePin(f.pinned_sha256);
  if (pin && !PIN_RE.test(pin)) e.push('pinFormat');
  if (!f.verify_tls && !pin) e.push('pinRequired');
  const ca = f.ca_pem.trim();
  if (ca && !/-----BEGIN CERTIFICATE-----/.test(ca)) e.push('caFormat');
  return e;
}

// ---------------------------------------------------------------------------------------------
// ldap
// ---------------------------------------------------------------------------------------------

export type LdapForm = Tls & {
  source: LdapSource;
  /** one per line (or comma separated) */
  hosts: string;
  domain: string;
  security: LdapSecurity;
  port: string;
  username: string;
  password: string;
  passwordClear: boolean;
};
export function ldapFormFrom(c: LdapCredentials | null | undefined): LdapForm {
  return {
    source: c?.source ?? 'credential',
    hosts: (c?.hosts ?? []).join('\n'),
    domain: c?.domain ?? '',
    security: c?.security ?? 'ldaps',
    port: c?.port ? String(c.port) : '',
    username: c?.username ?? '',
    password: '',
    passwordClear: false,
    verify_tls: c?.verify_tls ?? true,
    ca_pem: c?.ca_pem ?? '',
    pinned_sha256: c?.pinned_sha256 ?? '',
  };
}
export type LdapFormError =
  | 'target'
  | 'both'
  | 'hosts'
  | 'domain'
  | 'username'
  | 'password'
  | 'port'
  | 'pinRequired'
  | 'pinFormat'
  | 'caFormat';

export function ldapFormErrors(
  f: LdapForm,
  existing: LdapCredentials | null | undefined,
): LdapFormError[] {
  if (f.source === 'login_settings') return [];
  const e: LdapFormError[] = [];
  const hosts = kdcList(f.hosts);
  const domain = f.domain.trim();
  if (!hosts.length && !domain) e.push('target');
  if (hosts.length && domain) e.push('both');
  if (hosts.length > LDAP_HOSTS_MAX || hosts.some((h) => !HOST_RE.test(h))) e.push('hosts');
  if (domain && !DOMAIN_RE.test(domain)) e.push('domain');
  if (!UPN_RE.test(f.username.trim())) e.push('username');
  const hasPassword = !!f.password || (!!existing?.password_set && !f.passwordClear);
  if (!hasPassword) e.push('password');
  if (parsePort(f.port) === 'invalid') e.push('port');
  return [...e, ...tlsErrors(f)];
}

/** The request: `login_settings` sends no connection field; the password only when typed or cleared. */
export function ldapFormToInput(f: LdapForm): LdapCredentialsInput {
  if (f.source === 'login_settings')
    return {
      source: 'login_settings',
      hosts: null,
      domain: null,
      security: 'ldaps',
      port: null,
      username: null,
      verify_tls: true,
      ca_pem: null,
      pinned_sha256: null,
    };
  const hosts = kdcList(f.hosts);
  const port = parsePort(f.port);
  const out: LdapCredentialsInput = {
    source: 'credential',
    hosts: hosts.length ? hosts : null,
    domain: f.domain.trim() || null,
    security: f.security,
    port: typeof port === 'number' ? port : null,
    username: f.username.trim() || null,
    verify_tls: f.verify_tls,
    ca_pem: f.ca_pem.trim() || null,
    pinned_sha256: normalisePin(f.pinned_sha256) || null,
  };
  if (f.passwordClear) out.password = '';
  else if (f.password) out.password = f.password;
  return out;
}
export const ldapStoredSecretsUnused = (
  f: LdapForm,
  existing: LdapCredentials | null | undefined,
) => f.source === 'credential' && !!existing?.password_set && !f.password && !f.passwordClear;

// ---------------------------------------------------------------------------------------------
// psrp
// ---------------------------------------------------------------------------------------------

export type PsrpForm = Tls & {
  username: string;
  password: string;
  passwordClear: boolean;
  /** base64 of an uploaded keytab ("" = none); the S3 keytab rules */
  keytab: string;
  keytabName: string;
  keytabTooBig: boolean;
  keytabClear: boolean;
  realm: string;
  kdc: string;
  transport: PsrpTransport;
  port: string;
};
export function psrpFormFrom(c: PsrpCredentials | null | undefined): PsrpForm {
  return {
    username: c?.username ?? '',
    password: '',
    passwordClear: false,
    keytab: '',
    keytabName: '',
    keytabTooBig: false,
    keytabClear: false,
    realm: c?.realm ?? '',
    kdc: (c?.kdc ?? []).join('\n'),
    transport: c?.transport ?? 'https',
    port: c?.port ? String(c.port) : '',
    verify_tls: c?.verify_tls ?? true,
    ca_pem: c?.ca_pem ?? '',
    pinned_sha256: c?.pinned_sha256 ?? '',
  };
}
export type PsrpFormError =
  | 'username'
  | 'secret'
  | 'keytabSize'
  | 'kdc'
  | 'port'
  | 'httpsRequired'
  | 'pinRequired'
  | 'pinFormat'
  | 'caFormat';

/** `httpsOnly` = the protection `infra_exchange_psrp_https_only` (absent = ON, protective). */
export function psrpFormErrors(
  f: PsrpForm,
  existing: PsrpCredentials | null | undefined,
  httpsOnly: boolean,
): PsrpFormError[] {
  const e: PsrpFormError[] = [];
  if (!UPN_RE.test(f.username.trim())) e.push('username');
  const hasPassword = !!f.password || (!!existing?.password_set && !f.passwordClear);
  const hasKeytab = !!f.keytab || (!!existing?.keytab_set && !f.keytabClear);
  if (!hasPassword && !hasKeytab) e.push('secret');
  if (f.keytabTooBig) e.push('keytabSize');
  const kdc = kdcList(f.kdc);
  if (kdc.length > WINRM_KDC_MAX || kdc.some((h) => /\s/.test(h) || h.length > 255)) e.push('kdc');
  if (parsePort(f.port) === 'invalid') e.push('port');
  if (f.transport === 'http') {
    if (httpsOnly) e.push('httpsRequired');
    return e;
  }
  return [...e, ...tlsErrors(f)];
}
export function psrpFormToInput(f: PsrpForm): PsrpCredentialsInput {
  const port = parsePort(f.port);
  const kdc = kdcList(f.kdc);
  const out: PsrpCredentialsInput = {
    username: f.username.trim() || null,
    realm: f.realm.trim() || null,
    kdc: kdc.length ? kdc : null,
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
  return out;
}
export const psrpStoredSecretsUnused = (
  f: PsrpForm,
  existing: PsrpCredentials | null | undefined,
) =>
  (!!existing?.password_set && !f.password && !f.passwordClear) ||
  (!!existing?.keytab_set && !f.keytab && !f.keytabClear);

/** `details[0]` of a `502 ldap_error` / `psrp_error`. */
export function exFailureOf(err: unknown, code: 'ldap_error' | 'psrp_error'): ExTestFailure | null {
  if (!isApiError(err) || err.code !== code) return null;
  const d = (err.details as unknown[] | null | undefined)?.[0];
  return d && typeof d === 'object' ? (d as ExTestFailure) : null;
}
