// [infra-S3] S3-F5: the AD computer import, pure (api.md § [infra-S3] `/api/discovery/ad-import/*`,
// architecture § IT.8.8). The form → the request bodies; the preview's per-row actions (an
// ambiguous match is never linked, an existing device is not offered again); the overrides sent are
// only the rows whose action differs from the proposal. The password of the stored-secret rule is
// passed in by the dialog (typed, held in memory while it is open, never stored).
import { isApiError } from '../../../api/client';
import {
  AD_IMPORT_TEMPLATES_MAX,
  type AdAction,
  type AdImportApply,
  type AdImportItem,
  type AdImportByLoginSettings,
  type AdImportByLdapProfile,
  type AdImportRequest,
  type AdSourceKind,
  type AdLdapFailure,
  type AdTls,
} from '../../../api/infraServers';
import { normalisePin, parsePort, PIN_RE } from '../credentials/httpApiForm';

export type AdForm = {
  /** [18fe6ab] the connection: a winrm credential, or the AD login settings' own */
  source: AdSourceKind;
  dcHost: string;
  tls: AdTls;
  port: string;
  credKind: 'profile' | 'device';
  profileId: number | null;
  deviceId: number | null;
  /** [1.11 stage G] the LDAP connection of the list (source `ldap_profile`) */
  ldapProfileId: number | null;
  verifyTls: boolean;
  pin: string;
  /** the DC's issuing CA (PEM), optional */
  caPem: string;
  /** empty = the domain root */
  baseDn: string;
  serverOsOnly: boolean;
  skipDisabled: boolean;
  staleOn: boolean;
  staleDays: string;
  nameRegex: string;
};

/** The contract's filter defaults: OS contains "Server", skip disabled, stale after 90 days. */
export const AD_FORM_DEFAULT: AdForm = {
  source: 'winrm_credential',
  dcHost: '',
  tls: 'ldaps',
  port: '',
  credKind: 'profile',
  profileId: null,
  deviceId: null,
  ldapProfileId: null,
  verifyTls: true,
  pin: '',
  caPem: '',
  baseDn: '',
  serverOsOnly: true,
  skipDisabled: true,
  staleOn: true,
  staleDays: '90',
  nameRegex: '',
};
export const AD_STALE_DAYS_MAX = 36_500;
export const AD_NAME_REGEX_MAX = 256;

export type AdSourceError =
  'dcHost' | 'port' | 'credential' | 'pinRequired' | 'pinFormat' | 'caFormat';
export type AdScopeError = 'baseDn' | 'staleDays' | 'nameRegex';
export const AD_BASE_DN_MAX = 1024;
export const AD_CA_MAX = 65_536;

/** What blocks reading the directory (the source step). */
export function adSourceErrors(f: AdForm): AdSourceError[] {
  const e: AdSourceError[] = [];
  // the login settings' connection: nothing of it is entered here
  if (f.source === 'login_settings') return e;
  // [1.11 stage G] an LDAP connection of the list: only which one
  if (f.source === 'ldap_profile') return f.ldapProfileId === null ? ['credential'] : e;
  const host = f.dcHost.trim();
  if (!host || /\s/.test(host) || host.length > 255) e.push('dcHost');
  if (parsePort(f.port) === 'invalid') e.push('port');
  if (f.credKind === 'profile' ? f.profileId === null : f.deviceId === null) e.push('credential');
  const pin = normalisePin(f.pin);
  if (pin && !PIN_RE.test(pin)) e.push('pinFormat');
  else if (!f.verifyTls && !pin) e.push('pinRequired');
  const ca = f.caPem.trim();
  if (ca && (!/-----BEGIN CERTIFICATE-----/.test(ca) || ca.length > AD_CA_MAX)) e.push('caFormat');
  return e;
}

/** What blocks the preview (the scope step). */
export function adScopeErrors(f: AdForm): AdScopeError[] {
  const e: AdScopeError[] = [];
  // optional: empty = the domain root (the server reads the RootDSE)
  if (f.baseDn.trim().length > AD_BASE_DN_MAX) e.push('baseDn');
  if (f.staleOn) {
    const n = Number(f.staleDays.trim());
    if (!f.staleDays.trim() || !Number.isInteger(n) || n < 1 || n > AD_STALE_DAYS_MAX)
      e.push('staleDays');
  }
  if (f.nameRegex.length > AD_NAME_REGEX_MAX) e.push('nameRegex');
  return e;
}

/**
 * The connection part shared by the three calls (no filter). `base_dn` only when typed / picked
 * (omitted = the domain root); `ca_pem` only when pasted (omitted = the credential's CA, else the
 * system store). `withBase: false` for the OU tree, which always starts at the domain root and
 * goes down with `parent_dn`.
 */
export function adSource(
  f: AdForm,
  password: string | null,
  withBase = true,
):
  | Omit<AdImportRequest, 'filter'>
  | Omit<AdImportByLoginSettings, 'filter'>
  | Omit<AdImportByLdapProfile, 'filter'> {
  // [18fe6ab] no connection field may be sent with the login settings' connection (422)
  if (f.source === 'login_settings') {
    const b = f.baseDn.trim();
    return { source: 'login_settings', ...(withBase && b ? { base_dn: b } : {}) };
  }
  // [1.11 stage G] the LDAP connection of the list: the profile only (no connection field, 422)
  if (f.source === 'ldap_profile') {
    const b = f.baseDn.trim();
    return {
      source: 'ldap_profile',
      credential: { profile_id: f.ldapProfileId! },
      ...(withBase && b ? { base_dn: b } : {}),
    };
  }
  const port = parsePort(f.port);
  const pin = normalisePin(f.pin);
  const base = f.baseDn.trim();
  const ca = f.caPem.trim();
  return {
    dc_host: f.dcHost.trim(),
    ...(typeof port === 'number' ? { port } : {}),
    tls: f.tls,
    credential:
      f.credKind === 'profile' ? { profile_id: f.profileId! } : { device_id: f.deviceId! },
    ...(password ? { password } : {}),
    ...(withBase && base ? { base_dn: base } : {}),
    verify_tls: f.verifyTls,
    ...(ca ? { ca_pem: ca } : {}),
    pinned_sha256: pin || null,
  };
}

export function adRequest(
  f: AdForm,
  password: string | null,
): AdImportRequest | AdImportByLoginSettings | AdImportByLdapProfile {
  const re = f.nameRegex.trim();
  return {
    ...adSource(f, password),
    filter: {
      server_os_only: f.serverOsOnly,
      skip_disabled: f.skipDisabled,
      stale_days: f.staleOn ? Number(f.staleDays.trim()) : null,
      name_regex: re || null,
    },
  };
}

/** The actions a preview row offers: none for an existing device; never `link` when ambiguous. */
export function adActions(it: AdImportItem): AdAction[] {
  if (it.proposed === 'existing') return [];
  if (it.match && !it.ambiguous) return ['link', 'create', 'skip'];
  return ['create', 'skip'];
}

/** The proposal, as the row's starting choice (null for an existing device). */
export function adDefaultChoice(it: AdImportItem): AdAction | null {
  if (it.proposed === 'existing') return null;
  const allowed = adActions(it);
  return allowed.includes(it.proposed) ? it.proposed : allowed[0];
}

/** Only the rows whose chosen action differs from the proposal, and only allowed actions. */
export function adOverrides(
  items: AdImportItem[],
  choices: Record<string, AdAction>,
): Record<string, AdAction> {
  const out: Record<string, AdAction> = {};
  for (const it of items) {
    const c = choices[it.guid];
    if (!c || !adActions(it).includes(c) || c === it.proposed) continue;
    out[it.guid] = c;
  }
  return out;
}

/** The chosen action of each row (the proposal unless changed). */
export function adChosen(it: AdImportItem, choices: Record<string, AdAction>): AdAction | null {
  const c = choices[it.guid];
  return c && adActions(it).includes(c) ? c : adDefaultChoice(it);
}

export function adImportBody(
  f: AdForm,
  password: string | null,
  groupId: number,
  templates: string[],
  items: AdImportItem[],
  choices: Record<string, AdAction>,
): AdImportApply {
  const overrides = adOverrides(items, choices);
  return {
    ...adRequest(f, password),
    group_id: groupId,
    templates: templates.slice(0, AD_IMPORT_TEMPLATES_MAX),
    ...(Object.keys(overrides).length ? { overrides } : {}),
  };
}

/**
 * `422 secret_required` naming `["body","password"]` (api.md § [infra-S3], 8ea4947): the credential's
 * stored password may not go to this DC. Another location is not this field: not asked for.
 */
export function adSecretRequired(e: unknown): boolean {
  if (!isApiError(e) || e.code !== 'secret_required') return false;
  return ((e.details ?? []) as { loc?: unknown }[]).some(
    (d) =>
      Array.isArray(d.loc) && d.loc.length === 2 && d.loc[0] === 'body' && d.loc[1] === 'password',
  );
}

/** `409 login_settings_unavailable`: its reason (`details[0].reason`), else null. */
export function adLoginSettingsUnavailable(e: unknown): string | null {
  if (!isApiError(e) || e.code !== 'login_settings_unavailable') return null;
  const d = (e.details ?? [])[0] as { reason?: string } | undefined;
  return d?.reason ?? 'not_configured';
}

/** `details[0]` of a `502 ldap_error`, else null. */
export function adLdapFailureOf(e: unknown): AdLdapFailure | null {
  if (!isApiError(e) || e.code !== 'ldap_error') return null;
  const d = (e.details ?? [])[0] as AdLdapFailure | undefined;
  return d ?? {};
}
