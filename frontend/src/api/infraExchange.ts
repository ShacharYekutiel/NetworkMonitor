// [infra-S6] Exchange Server: the types and endpoints of the slice (docs/api.md § [infra-S6],
// data-model § [infra-S6], architecture § IT.11). Paths and fields as the contract; nothing invented.
// Option A needs `infra_applications`; the cmdlet parts (option B: credential kind `psrp`, the PSRP
// test, the organisation's cmdlets) need `infra_mgmt_cmdlets` too. OFF → 409 feature_disabled:
// callers only ask while the toggles are ON. NL-3: no answer carries a password, keytab, LDAP filter
// value or command line, so nothing here has a field for one.
import { api } from './client';
import type { L10n } from './dashboards';
import type { Binding, CollectionState } from './infra';
import type { SetCap } from './infraStorage';
import type { PrivilegeReport } from './infraVsphere';

export const LDAP = 'ldap';
export const PSRP = 'psrp';
export const EXCHANGE_FEATURE = 'infra_applications';
export const CMDLETS_FEATURE = 'infra_mgmt_cmdlets';
export const EXCHANGE_ORG_TEMPLATE = 'exchange_org';
export const EXCHANGE_SERVER_TEMPLATE = 'exchange_server';
export const EXCHANGE_ENDPOINTS_TEMPLATE = 'exchange_endpoints';

/** architecture § IT.11.4: 1–4 hosts; ports 636 (ldaps) / 389 (starttls); 443 / 80 for psrp */
export const LDAP_HOSTS_MAX = 4;
export const LDAP_PORT = { ldaps: 636, starttls: 389 } as const;
export const PSRP_PORT = { https: 443, http: 80 } as const;
export type LdapSource = 'credential' | 'login_settings';
export type LdapSecurity = 'ldaps' | 'starttls';
export type PsrpTransport = 'https' | 'http';

// ---------------------------------------------------------------------------------------------
// S6-F1: credential kinds `ldap` and `psrp` and their connection tests
// ---------------------------------------------------------------------------------------------

export type LdapCredentials = {
  source: LdapSource;
  hosts: string[] | null;
  domain: string | null;
  security: LdapSecurity;
  port: number | null;
  username: string | null;
  password: null;
  password_set: boolean;
  verify_tls: boolean;
  ca_pem: string | null;
  pinned_sha256: string | null;
  credentials_unreadable?: boolean;
};
export type LdapCredentialsInput = {
  source: LdapSource;
  hosts: string[] | null;
  domain: string | null;
  security: LdapSecurity;
  port: number | null;
  username: string | null;
  password?: string | null;
  verify_tls: boolean;
  ca_pem: string | null;
  pinned_sha256: string | null;
};

export type PsrpCredentials = {
  username: string | null;
  password: null;
  password_set: boolean;
  keytab: null;
  keytab_set: boolean;
  realm: string | null;
  kdc: string[] | null;
  transport: PsrpTransport;
  port: number | null;
  verify_tls: boolean;
  ca_pem: string | null;
  pinned_sha256: string | null;
  credentials_unreadable?: boolean;
  /** `kdc_required_with_sso` (as S3) */
  warnings?: string[];
};
export type PsrpCredentialsInput = {
  username: string | null;
  password?: string | null;
  keytab?: string | null;
  realm: string | null;
  kdc: string[] | null;
  transport: PsrpTransport;
  port: number | null;
  verify_tls: boolean;
  ca_pem: string | null;
  pinned_sha256: string | null;
};

export type ExTestStep = { step: string; ok: boolean; detail: string; ms: number };
export type LdapTestResult = {
  ok: true;
  kind: 'ldap';
  server: string;
  ms: number;
  steps: ExTestStep[];
  org: { name: string; guid: string } | null;
  certificate_sha256: string | null;
  address_tried: number;
};
export type PsrpTestResult = {
  ok: true;
  kind: 'psrp';
  server: string;
  ms: number;
  steps: ExTestStep[];
  privileges: PrivilegeReport;
  certificate_sha256: string | null;
  address_tried: number;
};
export const LDAP_REASONS = [
  'plain_ldap_refused',
  'login_settings_not_configured',
  'tls',
  'bind_failed',
  'no_exchange_org',
  'srv_not_found',
  'refused',
  'unreachable',
  'timeout',
] as const;
export const PSRP_REASONS = [
  'https_required',
  'kdc_required_with_sso',
  'clock_skew',
  'ip_address_kerberos',
  'auth_failed',
  'endpoint_not_found',
  'runspace_refused',
  'tls',
  'refused',
  'unreachable',
  'timeout',
  'not_installed',
] as const;
/** `details[0]` of a `502 ldap_error` / `psrp_error`. */
export type ExTestFailure = {
  step?: string;
  steps?: ExTestStep[];
  certificate_sha256?: string | null;
  reason?: string | null;
  message_l10n?: L10n | null;
};

export const ldapCredApi = {
  testProfile: (
    id: number,
    body: { device_id: number; credentials?: Partial<LdapCredentialsInput> },
  ) => api.post<LdapTestResult>(`/connection-profiles/${id}/test`, body),
  testCredentials: (body: { device_id: number; credentials: LdapCredentialsInput }) =>
    api.post<LdapTestResult>('/connection-profiles/test', { kind: LDAP, ...body }),
};
export type PsrpTestInput = { device_id: number; server_device_id?: number };
export const psrpCredApi = {
  testProfile: (
    id: number,
    body: PsrpTestInput & { credentials?: Partial<PsrpCredentialsInput> },
  ) => api.post<PsrpTestResult>(`/connection-profiles/${id}/test`, body),
  testCredentials: (body: PsrpTestInput & { credentials: PsrpCredentialsInput }) =>
    api.post<PsrpTestResult>('/connection-profiles/test', { kind: PSRP, ...body }),
};

// ---------------------------------------------------------------------------------------------
// S6-F2…F4: bind block, organisation card
// ---------------------------------------------------------------------------------------------

export type ExchangeServerRow = {
  name: string;
  dns_name: string | null;
  version: string | null;
  roles: string[];
  dag: string | null;
  device_id: number | null;
  action: 'link' | 'create' | 'skip';
  candidates: { device_id: number; name: string }[];
  /** owner finding (duplicate members): the organisation device is this server itself */
  self?: boolean;
  /** why the match was not linked automatically (several devices / another DNS domain) */
  warning_l10n?: L10n | null;
};
export type ExchangeVersion = {
  version: string;
  servers: number;
  version_status: Binding['version_status'];
  support: Binding['support'];
};
export type ExchangePreview = {
  org: { name: string; guid: string } | null;
  org_error: {
    step: 'resolve' | 'connect' | 'tls' | 'bind' | 'read';
    reason: string | null;
    message_l10n: L10n;
  } | null;
  servers: ExchangeServerRow[];
  dags: { name: string; servers: number }[];
  databases: number;
  versions: ExchangeVersion[];
  counts: Record<
    string,
    { rows: number; with_sensor: number; capped: boolean; cap: SetCap | null }
  >;
};
export type ExchangeRisk = {
  accepted: boolean;
  accepted_at: string | null;
  accepted_by: string | null;
  digest: string | null;
  current: boolean;
};
export type ExchangeCmdlets = {
  /** effective: true only when `feature_state` is "on" */
  feature_on: boolean;
  /** lead ruling (B8): "inactive" = stored ON while infra_applications is OFF; absent on an older server */
  feature_state?: 'on' | 'off' | 'inactive';
  opt_in: boolean;
  opt_in_by: string | null;
  opt_in_at: string | null;
  credential: boolean;
  privileges: PrivilegeReport;
  risk: ExchangeRisk;
  serving_server: { device_id: number; name: string } | null;
  server_failures: { device_id: number; name: string; reason: string; at: string }[];
};
export type ExchangeOrg = {
  binding_id: number;
  device_id: number;
  device_name: string;
  org: { name: string; guid: string } | null;
  version_status: Binding['version_status'];
  support: Binding['support'];
  versions: ExchangeVersion[];
  members: {
    device_id: number;
    name: string;
    removed: boolean;
    version: string | null;
    /** the organisation device itself, one of its own servers (no relation to itself) */
    self?: boolean;
  }[];
  member_notices: { server: string; change: 'new' | 'removed'; at: string }[];
  dags: { name: string; servers: number; cluster_binding_id: number | null }[];
  databases_not_preferred: { database: string; mounted_on: string; preferred: string }[];
  certificates_expiring: {
    device_id: number;
    port: number;
    days_left: number;
    subject_cn: string;
  }[];
  queues: { device_id: number; total: number; poison: number }[];
  cmdlets: ExchangeCmdlets;
  stale: boolean;
  collection: CollectionState | null;
};
export type ExchangeMemberItem = {
  server: string;
  action: 'link' | 'create' | 'skip';
  device_id?: number;
  group_id?: number;
  bind: ('exchange_server' | 'exchange_endpoints')[];
};

export const qkExchange = {
  all: ['infra', 'exchange'] as const,
  list: (q: object) => ['infra', 'exchange', 'list', q] as const,
  org: (bindingId: number) => ['infra', 'exchange', 'org', bindingId] as const,
  membersPreview: (bindingId: number) =>
    ['infra', 'exchange', 'membersPreview', bindingId] as const,
};
const org = (b: number) => `/infra/exchange/${b}`;
export const exchangeApi = {
  list: (q: { q?: string; cursor?: string; limit?: number }) =>
    api.get<{ items: ExchangeOrg[]; next_cursor: string | null }>('/infra/exchange', q),
  org: (b: number) => api.get<ExchangeOrg>(org(b)),
  /** the organisation's current servers from the stored set, no remote call (re-confirm on the card) */
  membersPreview: (b: number) =>
    api.get<{ items: ExchangeServerRow[] }>(`${org(b)}/members/preview`),
  members: (b: number, items: ExchangeMemberItem[]) =>
    api.post<{ linked: number; created: number; bound: number; skipped: number }>(
      `${org(b)}/members`,
      { items },
    ),
  serverOrder: (b: number, device_ids: number[]) =>
    api.put<ExchangeOrg>(`${org(b)}/server-order`, { device_ids }),
  /** option B opt-in: enabling needs the explicit confirm */
  setCmdlets: (b: number, enabled: boolean) =>
    api.put<ExchangeCmdlets>(
      `${org(b)}/cmdlets`,
      enabled ? { enabled: true, confirm: 'enable_cmdlets' } : { enabled: false },
    ),
  checkPrivileges: (b: number) => api.post<ExchangeCmdlets>(`${org(b)}/privileges/check`),
  acceptRisk: (b: number, digest: string) =>
    api.post<ExchangeCmdlets>(`${org(b)}/privileges/accept`, { digest, confirm: 'accept_risk' }),
  withdrawRisk: (b: number) => api.del<ExchangeCmdlets>(`${org(b)}/privileges/accept`),
};

/**
 * The fixed allow-list of option B (architecture § IT.11.6, code-side, never extended by a template):
 * shown as information only. `Get-Command` is used by the privilege check alone.
 */
export const EXCHANGE_CMDLETS = [
  'Get-MailboxDatabaseCopyStatus',
  'Get-MailboxDatabase -Status',
  'Get-DatabaseAvailabilityGroup -Status',
  'Get-ExchangeServer',
  'Get-ServerComponentState',
  'Get-Queue',
  'Get-ExchangeCertificate',
] as const;
