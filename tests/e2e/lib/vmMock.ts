// [infra-S1] INTERIM MOCK LAYER — the VM list API before the backend exists (S1-05 / S1-07b / S1-09).
//
// ┌──────────────────────────────────────────────────────────────────────────────────────────────────┐
// │ REMOVE IN S1-Q2: specs switch to the real backend + vcsim (tests/sim/vcsim) and drop             │
// │ `installVmApiMock`. Everything in this file is a stand-in, written from the CURRENT contract:     │
// │ docs/api.md § [infra-S1] (`InfraObject`, `ObjectPage`, `VsphereSource`, "GET /api/infra/objects", │
// │ typeahead), as of d11c21b. The `infra.vms.view` preference is the REAL server's (S1-07b, 757eafa). │
// └──────────────────────────────────────────────────────────────────────────────────────────────────┘
//
// What it intercepts (browser requests only; `page.request` / Api helpers still reach the real server):
//   GET  /api/infra/vsphere            → { items: VsphereSource[] }
//   GET  /api/infra/objects            → ObjectPage, filtered / sorted / paged / faceted / capped per the contract
//                                        (also the host / cluster typeahead), 422 on an out-of-range limit
// Every objects query is recorded (`mock.queries`) so specs can assert the request the UI built.
import type { Page, Route } from '@playwright/test';

export type L10n = { en: string; he: string };
export type InfraObject = {
  id: number;
  binding_id: number;
  source_device_id: number;
  source_name: string;
  type: 'vm' | 'host' | 'cluster' | 'datastore';
  ref: string;
  name: string;
  attributes: Record<string, string | number | boolean | null | string[]>;
  host: { ref: string; name: string; device_id: number | null } | null;
  cluster: { ref: string; name: string } | null;
  datastores: { ref: string; name: string }[];
  conditions: Record<string, { state: 'warning' | 'down'; since: string; detail: string; detail_l10n: L10n }>;
  status: 'up' | 'warning' | 'down';
  device: { id: number; name: string } | null;
  first_seen: string;
  last_seen: string;
  deleted_at: string | null;
};
export type Source = { binding_id: number; device_id: number; device_name: string };

export type MockOptions = {
  /** `infra_view_max_rows` stand-in: `total` is capped here (`capped: true`) */
  cap?: number;
  stale?: boolean;
  /** every infra endpoint answers 409 feature_disabled (as the server with the toggle OFF) */
  featureOff?: boolean;
  /** `infra_object_picker_max` stand-in (setting default 50) */
  pickerMax?: number;
};

export type VmApiMock = {
  /** URLSearchParams of every GET /api/infra/objects, in order */
  queries: URLSearchParams[];
  /** the VM-list queries only (type=vm) */
  vmQueries: () => URLSearchParams[];
  lastVmQuery: () => URLSearchParams;
  /** values the mock refused with 422 (should stay empty) */
  refused: string[];
  set: (o: Partial<MockOptions>) => void;
};

// ------------------------------------------------------------------------------------------- inventory
const SINCE = '2026-12-03T08:00:00Z';
const cond = (state: 'warning' | 'down', detail: string) => ({ state, since: SINCE, detail, detail_l10n: { en: detail, he: detail } });

export const SOURCES: Source[] = [
  { binding_id: 901, device_id: 9010, device_name: 'qa-vc-a' },
  { binding_id: 902, device_id: 9020, device_name: 'qa-vc-b' },
];
const HOSTS = {
  'host-11': { name: 'esx-a1', binding: 901, cluster: 'domain-c7' },
  'host-12': { name: 'esx-a2', binding: 901, cluster: 'domain-c7' },
  'host-21': { name: 'esx-b1', binding: 902, cluster: 'domain-c8' },
} as const;
const CLUSTERS = { 'domain-c7': { name: 'Cluster-A', binding: 901 }, 'domain-c8': { name: 'Cluster-B', binding: 902 } } as const;

type VmSpec = {
  name: string;
  src: 901 | 902;
  host?: keyof typeof HOSTS;
  power: 'on' | 'off' | 'suspended';
  folder?: string;
  tags?: string[];
  conds?: InfraObject['conditions'];
  removed?: string;
  template?: boolean;
  device?: { id: number; name: string };
  extra?: Record<string, string | number | boolean | null>;
};

/** The QA inventory: two vCenters, three hosts, 12 VMs (3 removed, 1 template, 1 promoted). */
export const VM_SPECS: VmSpec[] = [
  { name: 'web-01', src: 901, host: 'host-11', power: 'on', folder: 'Prod/Web', tags: ['prod', 'web'], extra: { ip: '10.20.0.11', guest_os: 'Ubuntu Linux (64-bit)' } },
  { name: 'web-02', src: 901, host: 'host-12', power: 'on', folder: 'Prod/Web', tags: ['prod', 'web'], conds: { tools_not_running: cond('warning', 'VMware Tools not running') }, extra: { ip: '10.20.0.12' } },
  { name: 'db-01', src: 901, host: 'host-11', power: 'on', folder: 'Prod/DB', tags: ['prod', 'db'], conds: { snapshot_age: cond('warning', 'oldest snapshot 40 days'), guest_disk_full: cond('down', 'disk / 97 %') }, extra: { snapshot_count: 3, snapshot_oldest_age_d: 40 } },
  { name: 'db-02', src: 901, host: 'host-12', power: 'off', folder: 'Prod/DB', tags: ['prod', 'db'], conds: { power_off_unexpected: cond('down', 'power-off source unknown') } },
  { name: 'lab-01', src: 901, host: 'host-11', power: 'suspended', folder: 'Lab', tags: ['lab'] },
  { name: 'tmpl-ubuntu', src: 901, host: 'host-12', power: 'off', folder: 'Templates', template: true },
  { name: 'app-01', src: 901, host: 'host-11', power: 'on', folder: 'Prod/App', device: { id: 999_001, name: 'app-01' } },
  { name: 'old-01', src: 901, host: 'host-11', power: 'off', folder: 'Prod/Web', removed: '2026-12-02T10:00:00Z' },
  { name: 'old-02', src: 901, power: 'off', folder: 'Lab', removed: '2026-12-01T09:00:00Z' },
  { name: 'b-web-01', src: 902, host: 'host-21', power: 'on', folder: 'Prod/Web', tags: ['web'] },
  { name: 'שרת-קבצים', src: 902, host: 'host-21', power: 'on', folder: 'Prod/Files', extra: { ip: '10.30.0.5' } },
  { name: 'b-old-01', src: 902, host: 'host-21', power: 'off', removed: '2026-12-02T12:00:00Z' },
];

function vmOf(s: VmSpec, id: number): InfraObject {
  const src = SOURCES.find((x) => x.binding_id === s.src)!;
  const h = s.host ? HOSTS[s.host] : null;
  const c = h ? CLUSTERS[h.cluster] : null;
  const conds = s.conds ?? {};
  const states = Object.values(conds).map((x) => x.state);
  return {
    id,
    binding_id: s.src,
    source_device_id: src.device_id,
    source_name: src.device_name,
    type: 'vm',
    ref: `vm-${id}`,
    name: s.name,
    attributes: {
      power: s.power,
      host_ref: s.host ?? null,
      cluster_ref: h?.cluster ?? null,
      folder_path: s.folder ?? null,
      guest_os: 'Other Linux (64-bit)',
      ip: null,
      tools: 'running',
      cpu_mhz: 100 + id,
      cpu_count: 2,
      mem_mb_used: 512 + id,
      mem_mb: 4096,
      snapshot_count: 0,
      snapshot_oldest_age_d: null,
      template: !!s.template,
      tags: s.tags ?? [],
      ...s.extra,
    },
    host: s.host && h ? { ref: s.host, name: h.name, device_id: null } : null,
    cluster: h && c ? { ref: h.cluster, name: c.name } : null,
    datastores: [{ ref: `datastore-${s.src}`, name: s.src === 901 ? 'ds-a-ssd' : 'ds-b-nfs' }],
    conditions: conds,
    status: states.includes('down') ? 'down' : states.includes('warning') ? 'warning' : 'up',
    device: s.device ?? null,
    first_seen: '2026-12-01T00:00:00Z',
    last_seen: '2026-12-03T08:00:00Z',
    deleted_at: s.removed ?? null,
  };
}

function others(): InfraObject[] {
  let id = 5000;
  const base = (binding: number) => SOURCES.find((x) => x.binding_id === binding)!;
  const mk = (type: 'host' | 'cluster', ref: string, name: string, binding: number): InfraObject => ({
    id: id++,
    binding_id: binding,
    source_device_id: base(binding).device_id,
    source_name: base(binding).device_name,
    type,
    ref,
    name,
    attributes: {},
    host: null,
    cluster: null,
    datastores: [],
    conditions: {},
    status: 'up',
    device: null,
    first_seen: '2026-12-01T00:00:00Z',
    last_seen: '2026-12-03T08:00:00Z',
    deleted_at: null,
  });
  return [
    ...Object.entries(HOSTS).map(([ref, h]) => mk('host', ref, h.name, h.binding)),
    ...Object.entries(CLUSTERS).map(([ref, c]) => mk('cluster', ref, c.name, c.binding)),
  ];
}

/** The QA inventory, or `bulk` generated VMs (vm-00001 …) on the first vCenter for paging tests. */
export function inventory(bulk = 0): InfraObject[] {
  const vms = bulk
    ? Array.from({ length: bulk }, (_, i) => vmOf({ name: `vm-${String(i + 1).padStart(5, '0')}`, src: 901, host: 'host-11', power: i % 7 ? 'on' : 'off' }, 100 + i))
    : VM_SPECS.map((s, i) => vmOf(s, 100 + i));
  return [...vms, ...others()];
}

/** Names of the non-removed VMs of the QA inventory matching `pred` (in the default name order). */
export function names(pred: (s: VmSpec) => boolean = () => true): string[] {
  // the mock's order for sort=name: lower(name) by code point (as PostgreSQL's "C" collation would)
  return VM_SPECS.filter(pred).map((s) => s.name).sort((a, b) => (a.toLowerCase() < b.toLowerCase() ? -1 : 1));
}

// ------------------------------------------------------------------------------------------- query
const SORTS: Record<string, (o: InfraObject) => string | number | null> = {
  name: (o) => o.name.toLowerCase(),
  power: (o) => o.attributes.power as string,
  host: (o) => o.host?.name.toLowerCase() ?? null,
  cluster: (o) => o.cluster?.name.toLowerCase() ?? null,
  guest_os: (o) => (o.attributes.guest_os as string | null) ?? null,
  ip: (o) => (o.attributes.ip as string | null) ?? null,
  cpu_mhz: (o) => o.attributes.cpu_mhz as number,
  mem_mb_used: (o) => o.attributes.mem_mb_used as number,
  snapshot_oldest_age_d: (o) => (o.attributes.snapshot_oldest_age_d as number | null) ?? null,
  snapshot_count: (o) => o.attributes.snapshot_count as number,
  status: (o) => ({ up: 0, warning: 1, down: 2 })[o.status],
  first_seen: (o) => o.first_seen,
  deleted_at: (o) => o.deleted_at,
};
const PARAMS = new Set(['type', 'binding_id', 'source_device_id', 'q', 'power', 'host', 'cluster', 'folder', 'tag', 'condition', 'status', 'promoted', 'removed', 'sort', 'dir', 'cursor', 'limit', 'facets']);

type Filter = (o: InfraObject) => boolean;

function filtersOf(p: URLSearchParams, type: string): Record<string, Filter> {
  const f: Record<string, Filter> = {};
  f.type = (o) => o.type === type;
  if (p.get('binding_id')) f.binding = (o) => o.binding_id === Number(p.get('binding_id'));
  if (p.get('source_device_id')) f.sdev = (o) => o.source_device_id === Number(p.get('source_device_id'));
  const q = p.get('q')?.toLowerCase();
  if (q)
    f.q =
      type === 'vm'
        ? (o) => [o.name, o.attributes.ip, o.attributes.hostname, o.attributes.guest_os].some((v) => typeof v === 'string' && v.toLowerCase().includes(q))
        : (o) => o.name.toLowerCase().includes(q);
  if (p.get('power')) {
    const ps = p.get('power')!.split(',');
    f.power = (o) => ps.includes(o.attributes.power as string);
  }
  if (p.get('host')) f.host = (o) => o.host?.ref === p.get('host');
  if (p.get('cluster')) f.cluster = (o) => o.cluster?.ref === p.get('cluster');
  if (p.get('folder')) f.folder = (o) => String(o.attributes.folder_path ?? '').startsWith(p.get('folder')!);
  if (p.get('tag')) f.tag = (o) => ((o.attributes.tags as string[]) ?? []).includes(p.get('tag')!);
  const c = p.get('condition');
  if (c) f.condition = (o) => (c === 'any' ? Object.keys(o.conditions).length > 0 : c in o.conditions);
  if (p.get('status')) f.status = (o) => o.status === p.get('status');
  if (p.get('promoted')) f.promoted = (o) => (o.device !== null) === (p.get('promoted') === 'true');
  const removed = p.get('removed') ?? 'hide';
  f.removed = removed === 'include' ? () => true : removed === 'only' ? (o) => o.deleted_at !== null : (o) => o.deleted_at === null;
  return f;
}

function answerObjects(all: InfraObject[], p: URLSearchParams, opts: MockOptions): { status: number; body: unknown } {
  const bad = (msg: string) => ({ status: 422, body: { error: { code: 'validation_error', message: msg, details: [] } } });
  for (const k of p.keys()) if (!PARAMS.has(k)) return bad(`unknown query parameter ${k}`);
  const type = p.get('type') ?? 'vm';
  if (!['vm', 'host', 'cluster', 'datastore'].includes(type)) return bad('type');
  const limit = Number(p.get('limit') ?? (type === 'vm' ? 100 : 10));
  const [lo, hi] = type === 'vm' ? [25, 500] : [1, opts.pickerMax ?? 50];
  if (!Number.isInteger(limit) || limit < lo || limit > hi) return bad(`limit ${limit} outside ${lo}–${hi}`);
  const removed = p.get('removed');
  if (removed && !['hide', 'include', 'only'].includes(removed)) return bad('removed');
  const sort = p.get('sort') ?? 'name';
  if (!(sort in SORTS)) return bad('sort');
  const dir = p.get('dir') ?? 'asc';
  if (!['asc', 'desc'].includes(dir)) return bad('dir');
  const fs = filtersOf(p, type);
  const match = (o: InfraObject, skip?: string) => Object.entries(fs).every(([k, f]) => k === skip || f(o));
  let rows = all.filter((o) => match(o));
  const key = SORTS[sort];
  const sign = dir === 'desc' ? -1 : 1;
  rows.sort((a, b) => {
    const x = key(a);
    const y = key(b);
    if (x !== y) {
      if (x === null) return 1;
      if (y === null) return -1;
      return (x < y ? -1 : 1) * sign;
    }
    const [na, nb] = [a.name.toLowerCase(), b.name.toLowerCase()];
    return na !== nb ? (na < nb ? -1 : 1) : a.id - b.id;
  });
  // the typeahead: prefix matches first, then other substring matches
  const q = p.get('q')?.toLowerCase();
  if (q && type !== 'vm') rows = [...rows.filter((o) => o.name.toLowerCase().startsWith(q)), ...rows.filter((o) => !o.name.toLowerCase().startsWith(q))];
  const start = Number(p.get('cursor') ?? 0) || 0;
  const items = rows.slice(start, start + limit);
  const next = start + limit < rows.length ? String(start + limit) : null;
  const cap = opts.cap ?? Infinity;
  const facets =
    p.get('facets') === 'true' && type === 'vm'
      ? {
          power: Object.fromEntries(['on', 'off', 'suspended'].map((v) => [v, all.filter((o) => match(o, 'power') && o.attributes.power === v).length])),
          condition: Object.fromEntries(
            ['power_off_unexpected', 'snapshot_age', 'tools_not_running', 'heartbeat_lost', 'guest_disk_full'].map((c) => [c, all.filter((o) => match(o, 'condition') && c in o.conditions).length]),
          ),
          promoted: all.filter((o) => match(o, 'promoted') && o.device !== null).length,
        }
      : null;
  return {
    status: 200,
    body: { items, total: Math.min(rows.length, cap), capped: rows.length > cap, next_cursor: next, facets, stale: !!opts.stale },
  };
}

// ------------------------------------------------------------------------------------------- install
export async function installVmApiMock(page: Page, all: InfraObject[] = inventory(), opts: MockOptions = {}): Promise<VmApiMock> {
  const o: MockOptions = { ...opts };
  const queries: URLSearchParams[] = [];
  const refused: string[] = [];
  const off = (route: Route) => route.fulfill({ status: 409, json: { error: { code: 'feature_disabled', message: 'feature disabled', details: [{ feature: 'infra_virtualization' }] } } });

  await page.route(
    (u) => u.pathname === '/api/infra/vsphere',
    async (route) => {
      if (o.featureOff) return off(route);
      // only the fields the VM list reads; the full VsphereSource comes with S1-09 / S1-14
      await route.fulfill({ json: { items: SOURCES.map((s) => ({ ...s, api_type: 'VirtualCenter', version: '8.0.3', stale: !!o.stale })) } });
    },
  );
  await page.route(
    (u) => u.pathname === '/api/infra/objects',
    async (route) => {
      const p = new URL(route.request().url()).searchParams;
      queries.push(p);
      if (o.featureOff) return off(route);
      const r = answerObjects(all, p, o);
      if (r.status !== 200) refused.push(`objects ${p}: ${JSON.stringify(r.body)}`);
      await route.fulfill({ status: r.status, json: r.body });
    },
  );
  const vmQueries = () => queries.filter((q) => (q.get('type') ?? 'vm') === 'vm');
  return {
    queries,
    vmQueries,
    lastVmQuery: () => vmQueries()[vmQueries().length - 1],
    refused,
    set: (x) => Object.assign(o, x),
  };
}
