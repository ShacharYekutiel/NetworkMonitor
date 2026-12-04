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
  type AdImportRequest,
  type AdLdapFailure,
  type AdTls,
} from '../../../api/infraServers';
import { normalisePin, parsePort, PIN_RE } from '../credentials/httpApiForm';

export type AdForm = {
  dcHost: string;
  tls: AdTls;
  port: string;
  credKind: 'profile' | 'device';
  profileId: number | null;
  deviceId: number | null;
  verifyTls: boolean;
  pin: string;
  baseDn: string;
  serverOsOnly: boolean;
  skipDisabled: boolean;
  staleOn: boolean;
  staleDays: string;
  nameRegex: string;
};

/** The contract's filter defaults: OS contains "Server", skip disabled, stale after 90 days. */
export const AD_FORM_DEFAULT: AdForm = {
  dcHost: '',
  tls: 'ldaps',
  port: '',
  credKind: 'profile',
  profileId: null,
  deviceId: null,
  verifyTls: true,
  pin: '',
  baseDn: '',
  serverOsOnly: true,
  skipDisabled: true,
  staleOn: true,
  staleDays: '90',
  nameRegex: '',
};
export const AD_STALE_DAYS_MAX = 36_500;
export const AD_NAME_REGEX_MAX = 256;

export type AdSourceError = 'dcHost' | 'port' | 'credential' | 'pinRequired' | 'pinFormat';
export type AdScopeError = 'baseDn' | 'staleDays' | 'nameRegex';

/** What blocks reading the directory (the source step). */
export function adSourceErrors(f: AdForm): AdSourceError[] {
  const e: AdSourceError[] = [];
  const host = f.dcHost.trim();
  if (!host || /\s/.test(host) || host.length > 255) e.push('dcHost');
  if (parsePort(f.port) === 'invalid') e.push('port');
  if (f.credKind === 'profile' ? f.profileId === null : f.deviceId === null) e.push('credential');
  const pin = normalisePin(f.pin);
  if (pin && !PIN_RE.test(pin)) e.push('pinFormat');
  else if (!f.verifyTls && !pin) e.push('pinRequired');
  return e;
}

/** What blocks the preview (the scope step). */
export function adScopeErrors(f: AdForm): AdScopeError[] {
  const e: AdScopeError[] = [];
  if (!f.baseDn.trim()) e.push('baseDn');
  if (f.staleOn) {
    const n = Number(f.staleDays.trim());
    if (!f.staleDays.trim() || !Number.isInteger(n) || n < 1 || n > AD_STALE_DAYS_MAX)
      e.push('staleDays');
  }
  if (f.nameRegex.length > AD_NAME_REGEX_MAX) e.push('nameRegex');
  return e;
}

/** The connection part shared by the three calls (no filter). */
export function adSource(f: AdForm, password: string | null): Omit<AdImportRequest, 'filter'> {
  const port = parsePort(f.port);
  const pin = normalisePin(f.pin);
  return {
    dc_host: f.dcHost.trim(),
    ...(typeof port === 'number' ? { port } : {}),
    tls: f.tls,
    credential:
      f.credKind === 'profile' ? { profile_id: f.profileId! } : { device_id: f.deviceId! },
    ...(password ? { password } : {}),
    base_dn: f.baseDn.trim(),
    verify_tls: f.verifyTls,
    pinned_sha256: pin || null,
  };
}

export function adRequest(f: AdForm, password: string | null): AdImportRequest {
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

/** `422 secret_required`: the credential's stored password may not go to this DC. */
export function adSecretRequired(e: unknown): boolean {
  return isApiError(e) && e.code === 'secret_required';
}

/** `details[0]` of a `502 ldap_error`, else null. */
export function adLdapFailureOf(e: unknown): AdLdapFailure | null {
  if (!isApiError(e) || e.code !== 'ldap_error') return null;
  const d = (e.details ?? [])[0] as AdLdapFailure | undefined;
  return d ?? {};
}
