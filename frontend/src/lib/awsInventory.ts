// [1.10] AWS inventory: the account form (values, client-side checks, request bodies), the
// per-account status summary and the global `cloud_inventory_*` limits (docs/api.md /api/cloud/*).
import type { ApiErrorDetail, AwsAccessMode, AwsAuthMode } from '../api/types';
import type {
  CloudAccount,
  CloudAccountIn,
  CloudAccountStatus,
  CloudStatusAccount,
} from '../api/typesAwsInventory';
import { accessErrors, type AccessErrors } from './aws';

export const ACCOUNT_ID_RE = /^\d{12}$/;
/** an AWS region code (eu-west-1, us-gov-west-1, ap-southeast-4) */
export const REGION_RE = /^[a-z]{2}(-[a-z]+)+-\d{1,2}$/;

export type AccountForm = {
  account_id: string;
  name: string;
  /** '' = the default connection */
  connection_id: string;
  mode: AwsAccessMode;
  role_arn: string;
  /** a new ExternalId ('' = keep the stored one, or none) */
  external_id: string;
  /** clear the stored ExternalId */
  clear_external_id: boolean;
  /** comma / space / line separated */
  regions: string;
  all_regions: boolean;
  enabled: boolean;
};

export type AccountField = 'account_id' | 'name' | 'regions' | 'connection_id' | 'access';
export type AccountErrors = Partial<Record<'account_id' | 'name' | 'regions', string>> & {
  access?: AccessErrors;
};

export function splitRegions(v: string): string[] {
  const out: string[] = [];
  for (const x of v.split(/[\s,;]+/)) {
    const r = x.trim();
    if (r && !out.includes(r)) out.push(r);
  }
  return out;
}

export function accountFormFrom(a: CloudAccount | null): AccountForm {
  return {
    account_id: a?.account_id ?? '',
    name: a?.name ?? '',
    connection_id: a?.connection_id == null ? '' : String(a.connection_id),
    mode: a?.access.mode ?? 'direct',
    role_arn: a?.access.role_arn ?? '',
    external_id: '',
    clear_external_id: false,
    regions: (a?.regions ?? []).join(', '),
    all_regions: a?.all_regions ?? false,
    enabled: a?.enabled ?? true,
  };
}

/** Client-side checks (keys under `awsInventory.err`); the server validates exactly. */
export function accountErrors(f: AccountForm, authMode: AwsAuthMode | null): AccountErrors {
  const e: AccountErrors = {};
  if (!ACCOUNT_ID_RE.test(f.account_id.trim())) e.account_id = 'accountId';
  const name = f.name.trim();
  if (!name || name.length > 128) e.name = 'name';
  const regions = splitRegions(f.regions);
  if (!f.all_regions) {
    if (!regions.length) e.regions = 'regionsRequired';
    else if (regions.some((r) => !REGION_RE.test(r))) e.regions = 'region';
  }
  const acc = accessErrors(
    {
      mode: f.mode,
      role_arn: f.mode === 'direct' ? null : f.role_arn.trim(),
      external_id: f.mode === 'assume_role' && f.external_id.trim() ? f.external_id.trim() : null,
    },
    authMode,
  );
  if (Object.keys(acc).length) e.access = acc;
  return e;
}

/**
 * The request body. The ExternalId is write-only: on create it is sent when typed (else null);
 * on update it is omitted (keep the stored one) unless a new one is typed or *clear* is ticked
 * (null), or the account no longer assumes a role while one is stored (null).
 */
export function accountInput(f: AccountForm, current: CloudAccount | null): CloudAccountIn {
  const ext = f.mode === 'assume_role' ? f.external_id.trim() : '';
  const access: CloudAccountIn['access'] = {
    mode: f.mode,
    role_arn: f.mode === 'direct' ? null : f.role_arn.trim() || null,
  };
  if (!current) access.external_id = ext || null;
  else if (ext && !f.clear_external_id) access.external_id = ext;
  else if (f.clear_external_id) access.external_id = null;
  else if (f.mode !== 'assume_role' && current.access.external_id_set) access.external_id = null;
  const body: CloudAccountIn = {
    account_id: f.account_id.trim(),
    name: f.name.trim(),
    connection_id: f.connection_id ? Number(f.connection_id) : null,
    access,
    regions: splitRegions(f.regions),
    all_regions: f.all_regions,
    enabled: f.enabled,
  };
  if (!current) body.device_id = null;
  return body;
}

/** The form field a 422 detail points at (`loc: ["body", "regions", 0]` → regions). */
export function detailField(d: ApiErrorDetail): string | null {
  const loc = (d.loc ?? []).filter((x) => x !== 'body');
  const first = loc[0];
  if (typeof first !== 'string') return d.field ?? null;
  if (first === 'access') {
    const sub = loc[1];
    return sub === 'role_arn' || sub === 'external_id' || sub === 'mode' ? sub : 'access';
  }
  return first;
}

/** 422 details grouped per form field (messages as the server wrote them). */
export function fieldErrors(details: ApiErrorDetail[] | null | undefined): Record<string, string> {
  const out: Record<string, string> = {};
  for (const d of details ?? []) {
    const k = detailField(d);
    if (!k) continue;
    const msg = d.msg ?? '';
    out[k] = out[k] ? `${out[k]} · ${msg}` : msg;
  }
  return out;
}

export type AccountHealth = 'ok' | 'errors' | 'never' | 'running' | 'queued' | 'disabled';

export type RegionProblem = { region: string; errors: [string, string][]; truncated: string[] };

/** Regions of a status with errors or truncated listings (codes only, never messages). */
export function regionProblems(st: CloudAccountStatus | null | undefined): RegionProblem[] {
  const out: RegionProblem[] = [];
  for (const [region, r] of Object.entries(st?.regions ?? {}).sort(([a], [b]) =>
    a.localeCompare(b),
  )) {
    const errors = Object.entries(r.errors ?? {}).map(
      ([k, v]) => [k, String(v)] as [string, string],
    );
    const truncated = r.truncated ?? [];
    if (errors.length || truncated.length || r.ok === false)
      out.push({ region, errors, truncated });
  }
  return out;
}

export function accountHealth(
  a: CloudAccount,
  live: CloudStatusAccount | undefined,
): AccountHealth {
  if (live?.running) return 'running';
  if (live?.queued) return 'queued';
  const st = live?.status ?? a.status;
  const errorsNow = !!st?.error || regionProblems(st).some((p) => p.errors.length > 0);
  if (errorsNow) return 'errors';
  if (!a.enabled) return 'disabled';
  if (!(live?.last_refresh ?? st?.last_refresh)) return 'never';
  return 'ok';
}

/** Account-level error codes with an explanation of their own (`awsInventory.accountError.*`). */
export const ACCOUNT_ERROR_CODES = [
  'account_mismatch',
  'aws_connection_unconfigured',
  'network',
  'timeout',
] as const;

export function accountErrorKey(code: string): string {
  return (ACCOUNT_ERROR_CODES as readonly string[]).includes(code) ? code : 'other';
}

// --- global limits (Settings keys, GET / PUT /api/settings)

export type InventoryLimitDef = { key: string; min: number; max: number; def: number };

export const INVENTORY_LIMITS: InventoryLimitDef[] = [
  { key: 'cloud_inventory_interval_min', min: 5, max: 1440, def: 15 },
  { key: 'cloud_change_retention_days', min: 7, max: 3650, def: 180 },
  { key: 'cloud_deleted_keep_days', min: 1, max: 3650, def: 30 },
  { key: 'cloud_inventory_max_pages', min: 0, max: 1000000, def: 200 },
  { key: 'cloud_inventory_concurrency', min: 1, max: 64, def: 4 },
  { key: 'cloud_inventory_max_row_kb', min: 0, max: 65536, def: 256 },
  { key: 'cloud_inventory_max_page_mb', min: 0, max: 4096, def: 64 },
];
/** limits where 0 means "no limit" */
export const ZERO_UNLIMITED = new Set([
  'cloud_inventory_max_pages',
  'cloud_inventory_max_row_kb',
  'cloud_inventory_max_page_mb',
]);

export const TAG_KEYS_MAX = 50;
export const TAG_KEY_RE = /^[\p{L}\p{N} _.:/=+\-@]{1,128}$/u;

/** One tag key per line; blank lines dropped, duplicates kept once. */
export function splitTagKeys(v: string): string[] {
  const out: string[] = [];
  for (const line of v.split(/\r?\n/)) {
    const k = line.trim();
    if (k && !out.includes(k)) out.push(k);
  }
  return out;
}

export function tagKeysError(keys: string[]): 'tagKey' | 'tagKeysMax' | null {
  if (keys.length > TAG_KEYS_MAX) return 'tagKeysMax';
  return keys.every((k) => TAG_KEY_RE.test(k)) ? null : 'tagKey';
}
