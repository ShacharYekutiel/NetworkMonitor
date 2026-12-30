// [infra-S3] Windows servers over WinRM: the types and endpoints of the server line (docs/api.md
// § [infra-S3], data-model § [infra-S3], architecture § IT.8). Paths and fields as the contract;
// nothing invented. Every endpoint needs the `infra_servers` feature (OFF → 409 feature_disabled):
// callers only ask while it is ON.
import { api } from './client';
import type { L10n } from './dashboards';
import type { Binding, CollectionState, QueryStatus } from './infra';
import type { SetCap } from './infraStorage';
import type { PrivilegeReport } from './infraVsphere';

/** The node-table kind (data-model § [infra-S3] Credential kind `winrm`). */
export const WINRM = 'winrm';

/** architecture § IT.8.3; `kerberos` is the default. */
export const WINRM_AUTHS = [
  'kerberos',
  'ntlm',
  'basic',
  'certificate',
  'service_identity',
] as const;
export type WinrmAuth = (typeof WINRM_AUTHS)[number];
export type WinrmTransport = 'https' | 'http';
export const WINRM_PORT: Record<WinrmTransport, number> = { https: 5986, http: 5985 };
/** `kdc` holds at most 4 hosts; a keytab is at most 64 KiB (base64). */
export const WINRM_KDC_MAX = 4;
export const WINRM_KEYTAB_MAX_BYTES = 64 * 1024;

// ---------------------------------------------------------------------------------------------
// S3-F1: the `winrm` credential kind and its connection test
// ---------------------------------------------------------------------------------------------

/** The stored form as the API returns it: secrets always null; `*_set` says one is stored. */
export type WinrmCredentials = {
  auth: WinrmAuth;
  username: string | null;
  password: null;
  password_set: boolean;
  realm: string | null;
  kdc: string[] | null;
  spn_host: string | null;
  keytab: null;
  keytab_set: boolean;
  /** principal names in the stored keytab (names only) */
  keytab_principals?: string[];
  client_cert_pem: string | null;
  client_key_pem: null;
  client_key_set: boolean;
  transport: WinrmTransport;
  port: number | null;
  verify_tls: boolean;
  ca_pem: string | null;
  pinned_sha256: string | null;
  credentials_unreadable?: boolean;
  /** b7346f3: `kdc_required_with_sso` — Kerberos without a KDC while SSO Kerberos is on (save succeeds) */
  warnings?: string[];
};
/** Request form: a secret omitted / null keeps the stored one, "" clears it, a string replaces it. */
export type WinrmCredentialsInput = {
  auth: WinrmAuth;
  username: string | null;
  password?: string | null;
  realm: string | null;
  kdc: string[] | null;
  spn_host: string | null;
  /** base64 of the keytab file */
  keytab?: string | null;
  client_cert_pem: string | null;
  client_key_pem?: string | null;
  transport: WinrmTransport;
  port: number | null;
  verify_tls: boolean;
  ca_pem: string | null;
  pinned_sha256: string | null;
};

export type WinrmTestStep = {
  step: 'resolve' | 'connect' | 'tls' | 'auth' | 'identify' | 'query' | 'privileges' | string;
  ok: boolean;
  detail: string;
  ms: number;
};
export type WinrmTestInput = ({ device_id: number } | { host: string }) & { port?: number };
/** `about` of the test: `Win32_OperatingSystem` Caption, Version, ProductType (1 workstation, 2 DC, 3 server). */
export type WinrmAbout = {
  caption: string | null;
  version: string | null;
  /** null: not read, or a value this build does not know (the UI then leaves it out) */
  product_type: 1 | 2 | 3 | null;
};

/** 1 workstation, 2 domain controller, 3 server; anything else → null. */
export function productTypeOf(v: unknown): 1 | 2 | 3 | null {
  const n = typeof v === 'string' && /^\d+$/.test(v.trim()) ? Number(v) : v;
  return n === 1 || n === 2 || n === 3 ? n : null;
}

/**
 * The `about` of a winrm test or bind preview, read defensively: api.md names it `{caption, version,
 * product_type}`; servers before the 2025 owner fix sent the connection test's `about` with the WMI
 * names (`Caption`, `Version`, `ProductType`), so both spellings are read. Empty → null.
 */
export function winrmAboutOf(raw: unknown): WinrmAbout | null {
  if (!raw || typeof raw !== 'object') return null;
  const o = raw as Record<string, unknown>;
  const str = (a: unknown, b: unknown) => {
    const v = typeof a === 'string' && a.trim() ? a : typeof b === 'string' && b.trim() ? b : null;
    return v ? v.trim() : null;
  };
  const about: WinrmAbout = {
    caption: str(o.caption, o.Caption),
    version: str(o.version, o.Version),
    product_type: productTypeOf(o.product_type ?? o.ProductType),
  };
  return about.caption || about.version || about.product_type ? about : null;
}

const withAbout = (r: WinrmTestResult): WinrmTestResult => ({ ...r, about: winrmAboutOf(r.about) });
export type WinrmTestResult = {
  ok: true;
  kind: 'winrm';
  host: string;
  port: number;
  ms: number;
  steps: WinrmTestStep[];
  about: WinrmAbout | null;
  privileges: PrivilegeReport;
  certificate_sha256: string | null;
};
/** architecture § IT.8.7 reason codes of a failed test (and of `WinrmPreview.about_error`). */
export const WINRM_REASONS = [
  'ip_address_kerberos',
  'kdc_unreachable',
  'clock_skew',
  'spn_unknown',
  'realm_unknown',
  'ntlm_disabled',
  'http_not_allowed',
  'basic_needs_https',
  // b7346f3: SSO Kerberos is on, so the KDC is not looked up in DNS
  'kdc_required_with_sso',
  'auth_failed',
  'access_denied',
  'wmi_access_denied',
  'envelope_too_large',
  'tls',
  'unreachable',
  'timeout',
] as const;
export type WinrmReason = (typeof WINRM_REASONS)[number];
/** `details[0]` of a `502 winrm_error`. */
export type WinrmTestFailure = {
  step?: string;
  steps?: WinrmTestStep[];
  certificate_sha256?: string | null;
  reason?: WinrmReason | string | null;
  message_l10n?: L10n | null;
};

/**
 * The `service_identity` capability (api.md § [infra-S3] `GET /api/infra/kinds` `capabilities`,
 * 7bfa1ce): evaluated once at the server's start-up; `identity` is the service account's name
 * (`DOMAIN\\name$`, not a secret) for admins, null for viewers.
 */
export const WINRM_SI_REASONS = [
  'not_windows',
  'container',
  'sspi_missing',
  'builtin_account',
  'not_domain_account',
] as const;
export type WinrmServiceIdentity = {
  available: boolean;
  reason: (typeof WINRM_SI_REASONS)[number] | string | null;
  identity: string | null;
};
export const WINRM_KRB_REASONS = ['gssapi_missing', 'password_extension_missing'] as const;
export type WinrmKerberosCapability = {
  available: boolean;
  reason: (typeof WINRM_KRB_REASONS)[number] | string | null;
};
export type InfraKindsAnswer = {
  items: unknown[];
  /** always present on a server with 7bfa1ce; `winrm_service_identity` while `infra_servers` is ON */
  capabilities?: {
    winrm_service_identity?: WinrmServiceIdentity;
    /** 45f1a82: Kerberos sign-in usable on this server (saving is still allowed) */
    winrm_kerberos?: WinrmKerberosCapability;
    /** [infra-S5] (lead ruling): `db` sign-in with the service's own identity; absent = not available */
    db_service_identity?: { available: boolean; reason: string | null };
  };
};
export const qkInfraKinds = ['infra', 'kinds'] as const;
export const infraKindsApi = {
  kinds: () => api.get<InfraKindsAnswer>('/infra/kinds'),
};

export const winrmCredApi = {
  /** a saved profile (unsaved edits merged over it, nothing stored) */
  testProfile: (
    id: number,
    body: WinrmTestInput & { credentials?: Partial<WinrmCredentialsInput> },
  ) => api.post<WinrmTestResult>(`/connection-profiles/${id}/test`, body).then(withAbout),
  /** credentials not saved anywhere */
  testCredentials: (body: WinrmTestInput & { credentials: WinrmCredentialsInput }) =>
    api
      .post<WinrmTestResult>('/connection-profiles/test', { kind: WINRM, ...body })
      .then(withAbout),
};

// ---------------------------------------------------------------------------------------------
// S3-F2…F5: bind block, server page, privileges list, AD import (api.md § [infra-S3] Types)
// ---------------------------------------------------------------------------------------------

export type WinrmHost = {
  device_id: number;
  device_name: string;
  os: { caption: string | null; version: string | null; product_type: 1 | 2 | 3 | null };
  version_status: Binding['version_status'];
  support: Binding['support'];
  /** never the username */
  account_kind: 'domain' | 'local' | 'service' | null;
  privileges: PrivilegeReport;
  risk: {
    accepted: boolean;
    accepted_at: string | null;
    accepted_by: string | null;
    digest: string | null;
    current: boolean;
  };
  /** [reading S3-F3, 97ec680] from the windows_server binding's `uptime` sensor; null without one */
  last_boot?: string | null;
  uptime_s?: number | null;
  /** from its `pending_reboot` sensor; null without one, or paused / unknown / never collected */
  pending_reboot?: {
    pending: boolean;
    reasons: ('component_servicing' | 'windows_update' | 'file_rename_operations' | string)[];
    checked_at: string;
  } | null;
  /** [infra-S4] 6e3d396: null = not known as a cluster node; both null = in a cluster, not set up yet */
  cluster_member?: { cluster_device_id: number | null; cluster_name: string | null } | null;
  stale: boolean;
  collection:
    (Omit<CollectionState, 'state'> & { state: CollectionState['state'] | 'blocked' }) | null;
};
export type WinrmService = {
  name: string;
  display_name: string;
  start_mode: string;
  state: string;
};
export type WinrmPreview = {
  about: WinrmAbout | null;
  about_error: { step: string; reason: string | null; message_l10n: L10n } | null;
  privileges: PrivilegeReport;
  /** the `windows_app_generic` services picker (≤ infra_query_max_rows); null for other templates */
  services: WinrmService[] | null;
  counts: Record<
    string,
    {
      rows: number;
      with_sensor: number;
      capped: boolean;
      cap: SetCap | null;
      /** owner (Server 2025): the set's query failed (e.g. `denied`); absent when it was read */
      status?: QueryStatus;
    }
  >;
};
/** The `winrm` part of the bind apply body (omitted / null / {} = no acceptance). */
export type WinrmBindBody = { accept_risk_digest?: string };

export const qkServers = {
  all: ['infra', 'servers'] as const,
  list: (q: object) => ['infra', 'servers', 'list', q] as const,
  host: (d: number) => ['infra', 'servers', 'host', d] as const,
};
const sv = (d: number) => `/infra/servers/${d}`;
export const serversApi = {
  list: (q: {
    q?: string;
    cursor?: string;
    limit?: number;
    state?: 'blocked' | 'excess' | 'unknown';
    /** [infra-S4] 6e3d396 */
    cluster_member?: boolean;
    sort?: 'cluster_member';
  }) => api.get<{ items: WinrmHost[]; next_cursor: string | null }>('/infra/servers', q),
  host: (d: number) => api.get<WinrmHost>(sv(d)),
  checkPrivileges: (d: number) => api.post<WinrmHost>(`${sv(d)}/privileges/check`),
  acceptRisk: (d: number, digest: string) =>
    api.post<WinrmHost>(`${sv(d)}/privileges/accept`, { digest, confirm: 'accept_risk' }),
  withdrawRisk: (d: number) => api.del<WinrmHost>(`${sv(d)}/privileges/accept`),
  acceptBulk: (items: { device_id: number; digest: string }[]) =>
    api.post<{
      accepted: number[];
      refused: { device_id: number; reason: 'privileges_changed' | 'not_excess' | 'not_found' }[];
    }>('/infra/servers/privileges/accept-bulk', { items, confirm: 'accept_risk' }),
};

// ---------------------------------------------------------------------------------------------
// S3-F5: AD computer import (api.md § [infra-S3] `/api/discovery/ad-import/*`, architecture § IT.8.8)
// ---------------------------------------------------------------------------------------------

export type AdTls = 'ldaps' | 'starttls';
export const AD_PORT: Record<AdTls, number> = { ldaps: 636, starttls: 389 };
/** a `winrm` credential: a profile, or the effective one of a device (its UPN is the bind name) */
export type AdCredentialRef = { profile_id: number } | { device_id: number };
export type AdImportFilter = {
  server_os_only: boolean;
  skip_disabled: boolean;
  stale_days: number | null;
  name_regex: string | null;
};
/** [18fe6ab] absent / "winrm_credential" = the shape below; "login_settings" = the AD login's connection */
/** [1.11 stage G] `ldap_profile`: an LDAP connection of the one list; `winrm_credential` is deprecated */
export type AdSourceKind = 'winrm_credential' | 'login_settings' | 'ldap_profile';
export type AdImportRequest = {
  source?: AdSourceKind;
  dc_host: string;
  port?: number;
  tls: AdTls;
  credential: AdCredentialRef;
  /** the stored-secret rule: typed again unless the DC is a device using this credential; never stored */
  password?: string;
  /** omitted / null / "" = the domain root (the RootDSE's defaultNamingContext; answers carry `root_dn`) */
  base_dn?: string | null;
  filter: AdImportFilter;
  /** default true; false only with a pin (no unverified mode) */
  verify_tls?: boolean;
  /** the DC's issuing CA for this request only; omitted → the credential's own CA, else the system store */
  ca_pem?: string | null;
  pinned_sha256?: string | null;
};
/** The login-settings connection: nothing of it may be given (422); base_dn and filter only. */
export type AdImportByLoginSettings = {
  source: 'login_settings';
  base_dn?: string | null;
  filter: AdImportFilter;
};
/** [1.11 stage G] the connection is an LDAP connection profile; no connection field may be sent */
export type AdImportByLdapProfile = {
  source: 'ldap_profile';
  credential: { profile_id: number };
  base_dn?: string | null;
  filter: AdImportFilter;
};
/** [1.11 stage G] an LDAP connection of the one list (never its login) */
export type AdLdapProfile = {
  id: number;
  name: string;
  source: 'credential' | 'login_settings';
  hosts: string[];
  domain: string | null;
  security: 'ldaps' | 'starttls' | string;
};
/** `GET /api/discovery/ad-import/sources` (never the bind DN, the password or `*_set` flags) */
export type AdImportSources = {
  /** [1.11 stage G] absent from an older server */
  ldap_profiles?: AdLdapProfile[];
  login_settings: {
    available: boolean;
    reason: 'not_configured' | 'password_unreadable' | string | null;
    domain: string | null;
    servers: string[];
    servers_from_dns: boolean;
    security: 'ldaps' | 'starttls';
    tls_verify: boolean;
  };
};
export type AdOu = { dn: string; name: string; children: boolean };
export type AdAction = 'create' | 'link' | 'skip';
export type AdImportItem = {
  guid: string;
  name: string;
  dns_host_name: string | null;
  os: string | null;
  os_version: string | null;
  dn: string;
  last_logon: string | null;
  match: { device_id: number; device_name: string; by: 'dns' | 'name' } | null;
  ambiguous: boolean;
  proposed: AdAction | 'existing';
};
export type AdImportPreview = {
  /** the resolved base DN (the typed one, or the domain root) */
  root_dn: string;
  items: AdImportItem[];
  total: number;
  capped: boolean;
  cap: number;
  setting: 'infra_ad_import_max';
  skipped: { disabled: number; stale: number; not_server: number };
};
export type AdImportApply = AdAnyRequest & {
  group_id: number;
  /** ≤ AD_IMPORT_TEMPLATES_MAX */
  templates: string[];
  overrides?: Record<string, AdAction>;
};
export const AD_IMPORT_TEMPLATES_MAX = 10;
export type AdImportResult = {
  created: number;
  linked: number;
  skipped: number;
  bindings: { ok: number; failed: number };
};
/** `details[0]` of a `502 ldap_error`. */
export type AdLdapFailure = {
  step?: 'connect' | 'tls' | 'rootdse' | 'bind' | 'search' | string;
  reason?: string | null;
  message_l10n?: L10n | null;
  /** the DC's certificate on a `tls` failure (the pin offer) */
  certificate_sha256?: string | null;
};

export type AdAnyRequest = AdImportRequest | AdImportByLoginSettings | AdImportByLdapProfile;
export const adImportApi = {
  sources: () => api.get<AdImportSources>('/discovery/ad-import/sources'),
  ouTree: (
    body: (
      | Omit<AdImportRequest, 'filter'>
      | Omit<AdImportByLoginSettings, 'filter'>
      | Omit<AdImportByLdapProfile, 'filter'>
    ) & {
      parent_dn?: string;
    },
  ) => api.post<{ root_dn: string; items: AdOu[] }>('/discovery/ad-import/ou-tree', body),
  preview: (body: AdAnyRequest) => api.post<AdImportPreview>('/discovery/ad-import/preview', body),
  apply: (body: AdImportApply) => api.post<AdImportResult>('/discovery/ad-import', body),
};
