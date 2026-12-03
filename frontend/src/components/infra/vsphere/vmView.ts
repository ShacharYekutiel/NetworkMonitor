// [infra-S1] The VM list's state: filters, sort and hidden columns; the account preference
// `infra.vms.view` (data-model § [infra-S1] Preferences) and the query of `GET /api/infra/objects`.
// Pure, so every filter → query mapping and the preference round trip are unit-tested.
import {
  OBJECT_SORTS,
  OBJECT_STATUSES,
  VM_POWER,
  VSPHERE_CONDITIONS,
  type InfraObject,
  type ObjectQuery,
  type ObjectSort,
  type ObjectStatus,
  type SortDir,
  type VmPower,
  type VsphereCondition,
} from '../../../api/infraVsphere';
import type { PrefKey } from '../../../lib/prefs';

// a template literal: the i18n static-key test reads quoted 'infra.…' strings as translation keys
export const VMS_VIEW_PREF = `infra.vms.view` as PrefKey;
/** `table.<id>`: column order and widths (useColumnLayout). */
export const VMS_TABLE_ID = 'infra-vms';

export type IncludeRemoved = 'no' | 'yes' | 'only';
export type ConditionFilter = 'any' | VsphereCondition;

export type VmFilters = {
  /** a vCenter / standalone ESXi binding id */
  source: number | null;
  power: VmPower[];
  host: string | null;
  cluster: string | null;
  /** path prefix */
  folder: string;
  /** exact tag name */
  tag: string;
  condition: ConditionFilter | null;
  status: ObjectStatus | null;
  promoted: boolean | null;
  include_removed: IncludeRemoved;
};

export const EMPTY_FILTERS: VmFilters = {
  source: null,
  power: [],
  host: null,
  cluster: null,
  folder: '',
  tag: '',
  condition: null,
  status: null,
  promoted: null,
  include_removed: 'no',
};

export type VmSort = { field: ObjectSort; dir: SortDir };
export const DEFAULT_SORT: VmSort = { field: 'name', dir: 'asc' };

/** What `infra.vms.view` keeps: the filters the contract lists, the sort, the hidden columns. */
export type VmView = {
  filters: Pick<VmFilters, 'source' | 'power' | 'condition' | 'promoted'> & {
    include_removed: boolean;
  };
  sort: VmSort;
  hidden: string[];
};

/** Columns of the VM list (design § 6.2). `select` / `device` are fixed at the edges. */
export const VM_COLUMNS = [
  'status',
  'name',
  'power',
  'conditions',
  'host',
  'cluster',
  'source',
  'guest_os',
  'ip',
  'cpu',
  'mem',
  'tools',
  'snapshots',
  'datastores',
  'folder',
  'tags',
  'first_seen',
  'deleted_at',
] as const;
export type VmColumn = (typeof VM_COLUMNS)[number];
/** Shown only when the user turns them on. */
export const DEFAULT_HIDDEN: VmColumn[] = ['source', 'folder', 'tags', 'first_seen', 'deleted_at'];
/** Always shown (the row would not say what it is otherwise). */
export const REQUIRED_COLUMNS: VmColumn[] = ['name'];

/** The server sort field of a column (columns without one are not sortable). */
export const COLUMN_SORT: Partial<Record<VmColumn, ObjectSort>> = {
  status: 'status',
  name: 'name',
  power: 'power',
  host: 'host',
  cluster: 'cluster',
  guest_os: 'guest_os',
  ip: 'ip',
  cpu: 'cpu_mhz',
  mem: 'mem_mb_used',
  snapshots: 'snapshot_oldest_age_d',
  first_seen: 'first_seen',
  deleted_at: 'deleted_at',
};

export const DEFAULT_VIEW: VmView = {
  filters: { source: null, power: [], condition: null, promoted: null, include_removed: false },
  sort: DEFAULT_SORT,
  hidden: DEFAULT_HIDDEN,
};

const isObj = (v: unknown): v is Record<string, unknown> =>
  !!v && typeof v === 'object' && !Array.isArray(v);

/** The account value → a view; anything unknown or malformed falls back to the default part. */
export function normalizeView(raw: unknown): VmView | undefined {
  if (!isObj(raw)) return undefined;
  const f = isObj(raw.filters) ? raw.filters : {};
  const source =
    typeof f.source === 'number' && Number.isInteger(f.source) && f.source > 0 ? f.source : null;
  const power = Array.isArray(f.power)
    ? VM_POWER.filter((p) => (f.power as unknown[]).includes(p))
    : [];
  const condition =
    f.condition === 'any' || (VSPHERE_CONDITIONS as readonly unknown[]).includes(f.condition)
      ? (f.condition as ConditionFilter)
      : null;
  const promoted = typeof f.promoted === 'boolean' ? f.promoted : null;
  const include_removed = f.include_removed === true;
  const s = isObj(raw.sort) ? raw.sort : {};
  const sort: VmSort =
    (OBJECT_SORTS as readonly unknown[]).includes(s.field) && (s.dir === 'asc' || s.dir === 'desc')
      ? { field: s.field as ObjectSort, dir: s.dir }
      : DEFAULT_SORT;
  const hidden = Array.isArray(raw.hidden)
    ? VM_COLUMNS.filter(
        (c) => (raw.hidden as unknown[]).includes(c) && !REQUIRED_COLUMNS.includes(c),
      )
    : DEFAULT_HIDDEN;
  return { filters: { source, power, condition, promoted, include_removed }, sort, hidden };
}

/** A view → the stored value (only what differs from the default; null removes the key). */
export function storedView(v: VmView): Record<string, unknown> | null {
  const filters: Record<string, unknown> = {};
  if (v.filters.source !== null) filters.source = v.filters.source;
  if (v.filters.power.length) filters.power = v.filters.power;
  if (v.filters.condition !== null) filters.condition = v.filters.condition;
  if (v.filters.promoted !== null) filters.promoted = v.filters.promoted;
  if (v.filters.include_removed) filters.include_removed = true;
  const out: Record<string, unknown> = {};
  if (Object.keys(filters).length) out.filters = filters;
  if (v.sort.field !== DEFAULT_SORT.field || v.sort.dir !== DEFAULT_SORT.dir)
    out.sort = { field: v.sort.field, dir: v.sort.dir };
  const sameHidden =
    v.hidden.length === DEFAULT_HIDDEN.length &&
    v.hidden.every((c) => DEFAULT_HIDDEN.includes(c as VmColumn));
  if (!sameHidden) out.hidden = v.hidden;
  return Object.keys(out).length ? out : null;
}

/** The filters the view keeps, applied over the page's full filter set. */
export function filtersFromView(v: VmView): VmFilters {
  return {
    ...EMPTY_FILTERS,
    source: v.filters.source,
    power: v.filters.power,
    condition: v.filters.condition,
    promoted: v.filters.promoted,
    include_removed: v.filters.include_removed ? 'yes' : 'no',
  };
}

/** The part of the page's filters the view keeps ("only removed" is kept as "include removed"). */
export function viewFilters(f: VmFilters): VmView['filters'] {
  return {
    source: f.source,
    power: f.power,
    condition: f.condition,
    promoted: f.promoted,
    include_removed: f.include_removed !== 'no',
  };
}

/** Filters given in the address (`?source=7&host=host-12…`, a link from a vCenter or host page). */
export function filtersFromSearch(params: URLSearchParams, base: VmFilters): VmFilters {
  const out = { ...base };
  const id = Number(params.get('source'));
  if (Number.isInteger(id) && id > 0) out.source = id;
  const host = params.get('host');
  if (host) out.host = host;
  const cluster = params.get('cluster');
  if (cluster) out.cluster = cluster;
  const cond = params.get('condition');
  if (cond === 'any' || (VSPHERE_CONDITIONS as readonly string[]).includes(cond ?? ''))
    out.condition = cond as ConditionFilter;
  const status = params.get('status');
  if ((OBJECT_STATUSES as readonly string[]).includes(status ?? ''))
    out.status = status as ObjectStatus;
  const removed = params.get('include_removed');
  if (removed === 'true') out.include_removed = 'yes';
  if (removed === 'only') out.include_removed = 'only';
  return out;
}

export const hasFilters = (f: VmFilters, q: string) =>
  q.trim() !== '' ||
  f.source !== null ||
  f.power.length > 0 ||
  f.host !== null ||
  f.cluster !== null ||
  f.folder.trim() !== '' ||
  f.tag.trim() !== '' ||
  f.condition !== null ||
  f.status !== null ||
  f.promoted !== null ||
  f.include_removed !== 'no';

/** Page size of the list (the contract allows 25–500). */
export const VM_PAGE_SIZE = 200;

/** Filters, search and sort → the query of `GET /api/infra/objects` (without cursor / facets). */
export function buildObjectQuery(f: VmFilters, q: string, sort: VmSort): ObjectQuery {
  const out: ObjectQuery = { type: 'vm' };
  if (f.source !== null) out.binding_id = f.source;
  const text = q.trim();
  if (text) out.q = text;
  if (f.power.length) out.power = VM_POWER.filter((p) => f.power.includes(p)).join(',');
  if (f.host) out.host = f.host;
  if (f.cluster) out.cluster = f.cluster;
  if (f.folder.trim()) out.folder = f.folder.trim();
  if (f.tag.trim()) out.tag = f.tag.trim();
  if (f.condition) out.condition = f.condition;
  if (f.status) out.status = f.status;
  if (f.promoted !== null) out.promoted = f.promoted ? 'true' : 'false';
  if (f.include_removed === 'yes') out.include_removed = 'true';
  if (f.include_removed === 'only') out.include_removed = 'only';
  out.sort = sort.field;
  out.dir = sort.dir;
  out.limit = VM_PAGE_SIZE;
  return out;
}

/** A header click: the same column flips the direction, another one starts ascending. */
export function nextSort(cur: VmSort, field: ObjectSort): VmSort {
  if (cur.field === field) return { field, dir: cur.dir === 'asc' ? 'desc' : 'asc' };
  return { field, dir: 'asc' };
}

// ---------------------------------------------------------------- row facts

const attr = (o: InfraObject, k: string) => o.attributes[k];
const num = (v: unknown): number | null => (typeof v === 'number' && Number.isFinite(v) ? v : null);
const str = (v: unknown): string | null => (typeof v === 'string' && v !== '' ? v : null);

export const vmPower = (o: InfraObject): VmPower | null => {
  const p = attr(o, 'power');
  return (VM_POWER as readonly unknown[]).includes(p) ? (p as VmPower) : null;
};
export const vmIsTemplate = (o: InfraObject) => attr(o, 'template') === true;
export const vmRemoved = (o: InfraObject) => o.deleted_at !== null;

/** Promote is offered for a current, not yet promoted VM that is not a vSphere template. */
export function promotable(o: InfraObject): boolean {
  return o.type === 'vm' && !o.device && !vmRemoved(o) && !vmIsTemplate(o);
}

export const vmText = {
  guestOs: (o: InfraObject) => str(attr(o, 'guest_os')),
  ip: (o: InfraObject) => str(attr(o, 'ip')),
  folder: (o: InfraObject) => str(attr(o, 'folder_path')),
  tags: (o: InfraObject) => {
    const v = attr(o, 'tags');
    return typeof v === 'string' && v
      ? v
          .split(',')
          .map((x) => x.trim())
          .filter(Boolean)
      : [];
  },
  /** datastore refs (the contract gives refs only, no names) */
  datastores: (o: InfraObject) => {
    const v = str(attr(o, 'datastore_refs'));
    return v ? v.split(',').filter(Boolean) : [];
  },
  tools: (o: InfraObject) => str(attr(o, 'tools')),
  heartbeat: (o: InfraObject) => str(attr(o, 'heartbeat')),
  cpuMhz: (o: InfraObject) => num(attr(o, 'cpu_mhz')),
  cpuCount: (o: InfraObject) => num(attr(o, 'cpu_count')),
  memUsed: (o: InfraObject) => num(attr(o, 'mem_mb_used')),
  memTotal: (o: InfraObject) => num(attr(o, 'mem_mb')),
  snapCount: (o: InfraObject) => num(attr(o, 'snapshot_count')),
  snapAge: (o: InfraObject) => num(attr(o, 'snapshot_oldest_age_d')),
};

/** Conditions of a row, worst first (down before warning), then by the shipped order. */
export function rowConditions(o: InfraObject) {
  const order = (c: string) => {
    const i = (VSPHERE_CONDITIONS as readonly string[]).indexOf(c);
    return i < 0 ? VSPHERE_CONDITIONS.length : i;
  };
  return Object.entries(o.conditions)
    .map(([id, c]) => ({ id, ...c }))
    .sort(
      (a, b) =>
        (a.state === 'down' ? 0 : 1) - (b.state === 'down' ? 0 : 1) || order(a.id) - order(b.id),
    );
}
