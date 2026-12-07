// [infra-S1] VMware vCenter / ESXi: the types and endpoints the VM list uses (docs/api.md
// § [infra-S1] Types / Endpoints). Paths and fields as the contract; nothing invented.
import { api } from './client';
import type { L10n } from './dashboards';
import type { BindingSupport, CollectionState, VersionStatus } from './infra';

export const VSPHERE_CONDITIONS = [
  'power_off_unexpected',
  'snapshot_age',
  'tools_not_running',
  'heartbeat_lost',
  'guest_disk_full',
] as const;
export type VsphereCondition = (typeof VSPHERE_CONDITIONS)[number];

export const VM_POWER = ['on', 'off', 'suspended'] as const;
export type VmPower = (typeof VM_POWER)[number];

export type ObjectStatus = 'up' | 'warning' | 'down';
export const OBJECT_STATUSES: readonly ObjectStatus[] = ['up', 'warning', 'down'];

export type InfraObjectType =
  'vm' | 'host' | 'cluster' | 'datastore' | 'datacenter' | 'folder' | 'resource_pool';

export type ObjectCondition = {
  state: 'warning' | 'down';
  since: string;
  detail: string;
  detail_l10n: L10n | null;
};

export type InfraObject = {
  id: number;
  binding_id: number;
  source_device_id: number;
  source_name: string;
  type: InfraObjectType;
  ref: string;
  name: string;
  /** data-model § `infra_objects` "Attributes per type" */
  /** data-model § attributes per type; `tags` (and the internal `datastore_refs`) are arrays */
  attributes: Record<string, string | number | boolean | null | string[]>;
  host: { ref: string; name: string; device_id: number | null } | null;
  cluster: { ref: string; name: string } | null;
  /** VMs / hosts: resolved by the server; [] otherwise */
  datastores: { ref: string; name: string }[];
  conditions: Record<string, ObjectCondition>;
  status: ObjectStatus;
  device: { id: number; name: string } | null;
  first_seen: string;
  last_seen: string;
  deleted_at: string | null;
};

export type ObjectPage = {
  items: InfraObject[];
  total: number;
  capped: boolean;
  next_cursor: string | null;
  facets: {
    power: Record<string, number>;
    condition: Record<string, number>;
    promoted: number;
    /** [1.9] owner round §4: VMs vs templates, counted under every other filter (`type=vm`) */
    vm_kind?: Record<VmKind, number>;
  } | null;
  stale: boolean;
};

/** [1.9] owner round §4: `vm_kind` of `GET /api/infra/objects` (`type=vm`; default `vm`). */
export const VM_KINDS = ['vm', 'template', 'all'] as const;
export type VmKindQuery = (typeof VM_KINDS)[number];
export type VmKind = Exclude<VmKindQuery, 'all'>;

/** The `sort` values of `GET /api/infra/objects`. */
export const OBJECT_SORTS = [
  'name',
  'power',
  'host',
  'cluster',
  'guest_os',
  'ip',
  'cpu_mhz',
  'mem_mb_used',
  'snapshot_oldest_age_d',
  'snapshot_count',
  'status',
  'first_seen',
  'deleted_at',
] as const;
export type ObjectSort = (typeof OBJECT_SORTS)[number];
export type SortDir = 'asc' | 'desc';

/** Query of `GET /api/infra/objects` (api.md § [infra-S1] "the VM list"). */
export type ObjectQuery = {
  type?: 'vm' | 'host' | 'cluster' | 'datastore';
  binding_id?: number;
  source_device_id?: number;
  q?: string;
  /** comma list */
  power?: string;
  host?: string;
  cluster?: string;
  folder?: string;
  tag?: string;
  condition?: string;
  status?: ObjectStatus;
  promoted?: 'true' | 'false';
  /** removed in vCenter (default `hide`) */
  removed?: 'hide' | 'include' | 'only';
  /** [1.9] owner round §4: `type=vm` only; VMs (default), templates or both */
  vm_kind?: VmKindQuery;
  sort?: ObjectSort;
  dir?: SortDir;
  cursor?: string;
  limit?: number;
  facets?: 'true';
};

export type PrivilegeReport = {
  state: 'not_checked' | 'read_only' | 'excess' | 'unknown';
  /** [infra-S2] adds `ontap_role`, [infra-S3] `check_access`, [infra-S5] `sql_permissions` */
  method:
    | 'has_privilege_on_entities'
    | 'fetch_user_privileges'
    | 'ontap_role'
    | 'check_access'
    | 'sql_permissions'
    | 'exchange_rbac'
    | 'none'
    | null;
  excess: {
    privilege: string;
    entities: string[];
    more: number;
    /**
     * [infra] the entry in the viewer's language (WinRM, ONTAP, SQL Server entries; names stay
     * as they are); null for an entry that is a vendor identifier itself; absent on an older server
     */
    privilege_l10n?: L10n | null;
  }[];
  digest: string | null;
  checked_at: string | null;
  blocking: boolean;
  message_l10n: L10n;
  /** [infra-S2] information that never blocks (`[]` for vSphere; absent on an older server) */
  notes?: string[];
};

export type VsphereSource = {
  binding_id: number;
  device_id: number;
  device_name: string;
  api_type: 'VirtualCenter' | 'HostAgent' | null;
  version: string | null;
  build: string | null;
  version_status: VersionStatus | null;
  /** ESXi finding 5: as `Binding.support` (absent from an older server) */
  support?: BindingSupport | null;
  privileges: PrivilegeReport;
  risk: {
    accepted: boolean;
    accepted_at: string | null;
    accepted_by: string | null;
    digest: string | null;
    current: boolean;
  };
  hosts: {
    confirmed: boolean;
    group_id: number | null;
    group_name: string | null;
    auto_add: boolean;
    devices: number;
    not_added_limit: number;
    needs_decision: number;
    removed_with_device: number;
    cap: number;
  };
  counts: {
    /** VMs, templates excluded ([1.9] owner round §4) */
    vm: number;
    /** VM templates (`attributes.template`); optional for an older server */
    template?: number;
    host: number;
    cluster: number;
    datastore: number;
    removed_vm: number;
    removed_template?: number;
    promoted_vm: number;
  };
  promote_cap: number;
  stale: boolean;
  last_update_at: string | null;
  /** the (device, "vsphere") state, [infra-F0] shape; [infra-S1] adds the state `blocked`;
   *  null until the first collection (e.g. right after bind) */
  collection:
    (Omit<CollectionState, 'state'> & { state: CollectionState['state'] | 'blocked' }) | null;
};

export type PromoteRequest = {
  object_ids: number[];
  group_id: number;
  templates: string[];
  add_ping: boolean;
  link?: Record<string, number>;
  dry_run: boolean;
};
export type PromoteResult = {
  created: {
    object_id: number;
    device_id: number | null;
    name: string;
    templates: { id: string; ok: boolean; message: string | null }[];
    /** dry run only: a unique existing device to link instead (sent back in `link`) */
    match?: { device_id: number; device_name: string; by: 'name' | 'address' } | null;
    /** dry run only: several devices match, never linked automatically */
    ambiguous?: boolean;
  }[];
  linked: { object_id: number; device_id: number }[];
  skipped: {
    object_id: number;
    reason: 'already_device' | 'vm_template' | 'removed' | 'not_found' | 'not_promotable';
  }[];
  count_after: number;
  cap: number;
};

/** `POST /api/infra/objects/promote` takes 1–100 objects (api.md `PromoteRequest`). */
export const PROMOTE_MAX = 100;

export const qkVsphere = {
  all: ['infra', 'vsphere'] as const,
  sources: ['infra', 'vsphere', 'sources'] as const,
  objects: (q: ObjectQuery) => ['infra', 'vsphere', 'objects', q] as const,
};

export const vsphereApi = {
  sources: () => api.get<{ items: VsphereSource[] }>('/infra/vsphere'),
  objects: (q: ObjectQuery) => api.get<ObjectPage>('/infra/objects', q),
  object: (id: number) => api.get<InfraObject>(`/infra/objects/${id}`),
  promote: (body: PromoteRequest) => api.post<PromoteResult>('/infra/objects/promote', body),
};

// ---------------------------------------------------------------------------------------------
// S1-F5: the `vsphere` credential kind (data-model § [infra-S1] Credential kind `vsphere`) and its
// connection test (api.md § [infra-S1] Endpoints, `POST /api/connection-profiles[/{id}]/test`)
// ---------------------------------------------------------------------------------------------

/** The stored form as the API returns it: the password is always null, `password_set` says one is stored. */
export type VsphereCredentials = {
  username: string | null;
  password: null;
  password_set: boolean;
  port: number;
  verify_tls: boolean;
  ca_pem: string | null;
  pinned_sha256: string | null;
  credentials_unreadable?: boolean;
};
/** Request form: the password omitted / null keeps the stored one, "" clears it, a string replaces it. */
export type VsphereCredentialsInput = {
  username: string;
  password?: string | null;
  port?: number;
  verify_tls: boolean;
  ca_pem: string | null;
  pinned_sha256: string | null;
};

export type VsphereTestStep = {
  step: 'connect' | 'tls' | 'auth' | 'about' | 'privileges' | string;
  ok: boolean;
  detail: string;
  ms: number;
};
export type VsphereTestInput = ({ device_id: number } | { host: string }) & { port?: number };
export type VsphereAbout = {
  api_type: string;
  version: string;
  build: string;
  product: string;
};
export type VsphereTestResult = {
  ok: true;
  kind: 'vsphere';
  host: string;
  port: number;
  ms: number;
  steps: VsphereTestStep[];
  about: VsphereAbout | null;
  privileges: PrivilegeReport;
  certificate_sha256: string | null;
};
/** `details[0]` of a `502 vsphere_error`. */
export type VsphereTestFailure = {
  step?: string;
  steps?: VsphereTestStep[];
  certificate_sha256?: string | null;
  /** a694d2c: a known cause with its fix in both languages (e.g. NoPermission at Login, step
   * `auth`); null / absent otherwise (an older server) */
  message_l10n?: L10n | null;
};

export const vsphereCredApi = {
  /** a saved profile (unsaved edits merged over it, nothing stored) */
  testProfile: (id: number, body: VsphereTestInput & { credentials?: VsphereCredentialsInput }) =>
    api.post<VsphereTestResult>(`/connection-profiles/${id}/test`, body),
  /** credentials not saved anywhere */
  testCredentials: (body: VsphereTestInput & { credentials: VsphereCredentialsInput }) =>
    api.post<VsphereTestResult>('/connection-profiles/test', { kind: 'vsphere', ...body }),
};

// ---------------------------------------------------------------------------------------------
// S1-F2: the bind dialog's `vsphere` block (api.md § [infra-S1] `BindingPreview.vsphere`, apply body)
// ---------------------------------------------------------------------------------------------

export type ConditionParamDef = {
  key: string;
  type: 'integer' | 'boolean';
  min: number | null;
  max: number | null;
  unit: string | null;
  label: L10n;
};
export type ConditionInfo = {
  condition: VsphereCondition;
  name: L10n;
  enabled: boolean;
  params: Record<string, number | boolean>;
  param_defs: ConditionParamDef[];
  sensor_id: number | null;
  objects: { down: number; warning: number };
};
export type HostChoice = 'link' | 'create' | 'skip';
export type HostPreviewItem = {
  object_id: number;
  ref: string;
  name: string;
  cluster: string | null;
  connection: string | null;
  mgmt_ip: string | null;
  version: string | null;
  /** already a host device of this vCenter */
  device_id: number | null;
  /** unique match only */
  match: { device_id: number; device_name: string; by: 'name' | 'address' } | null;
  /** more than one device matches: never linked automatically */
  ambiguous: boolean;
  proposed: HostChoice | 'existing';
  over_cap: boolean;
};
export type HostPreview = {
  items: HostPreviewItem[];
  total: number;
  would_create: number;
  would_link: number;
  over_cap: number;
  cap: number;
};
export type VspherePreview = {
  about: VsphereAbout | null;
  privileges: PrivilegeReport;
  /** null for a standalone ESXi */
  hosts: HostPreview | null;
  conditions: ConditionInfo[];
  tags_available: boolean;
  /** `vm` excludes templates; `template` ([1.9] owner round §4) optional for an older server */
  inventory: { vm: number; template?: number; host: number; cluster: number; datastore: number };
};
/** The `vsphere` part of the bind apply body (`dry_run: false`). */
export type VsphereBindBody = {
  conditions?: Partial<Record<VsphereCondition, boolean>>;
  /** omitted / null = host devices not created now (confirm later) */
  hosts?: {
    group_id: number;
    auto_add?: boolean;
    overrides?: Record<string, HostChoice>;
  } | null;
  accept_risk_digest?: string;
};

// ---------------------------------------------------------------------------------------------
// S1-F3: the vCenter card (api.md § [infra-S1] Endpoints: sources, privileges, hosts, conditions,
// promotion rules)
// ---------------------------------------------------------------------------------------------

export type RuleMatch = {
  folder?: string[];
  tag?: string[];
  name_regex?: string;
  power?: VmPower[];
};
export type PromotionRule = {
  id: number;
  binding_id: number;
  name: string;
  enabled: boolean;
  match: RuleMatch;
  group_id: number | null;
  group_name: string | null;
  templates: string[];
  add_ping: boolean;
  sort_order: number;
  definition_digest: string;
  /** the stored definition was previewed */
  previewed: boolean;
  last_run_at: string | null;
  last_result: {
    matched: number;
    promoted: number;
    already: number;
    capped: number;
    errors: string[];
  } | null;
  created_at: string;
  updated_at: string;
};
export type RuleBody = {
  name: string;
  match: RuleMatch;
  group_id: number;
  templates: string[];
  add_ping: boolean;
  sort_order: number;
};
export type RulePreview = {
  /** the definition digest to send when enabling */
  digest: string;
  matched: number;
  already_devices: number;
  would_promote: number;
  over_cap: number;
  cap: number;
  claimed_by_earlier_rules: number;
  tags_available: boolean;
  sample: { object_id: number; name: string; folder_path: string | null; power: string }[];
};
export type HostsConfirmResult = {
  created: number;
  linked: number;
  skipped: number;
  over_cap: number;
  source: VsphereSource;
};

export const qkVcenter = {
  source: (b: number) => ['infra', 'vsphere', 'source', b] as const,
  hosts: (b: number) => ['infra', 'vsphere', 'hosts', b] as const,
  conditions: (b: number) => ['infra', 'vsphere', 'conditions', b] as const,
  rules: (b: number) => ['infra', 'vsphere', 'rules', b] as const,
};

const vs = (b: number) => `/infra/vsphere/${b}`;
export const vcenterApi = {
  source: (b: number) => api.get<VsphereSource>(vs(b)),
  checkPrivileges: (b: number) => api.post<VsphereSource>(`${vs(b)}/privileges/check`),
  acceptRisk: (b: number, digest: string) =>
    api.post<VsphereSource>(`${vs(b)}/privileges/accept`, { digest, confirm: 'accept_risk' }),
  withdrawRisk: (b: number) => api.del<VsphereSource>(`${vs(b)}/privileges/accept`),
  hostsPreview: (b: number) => api.get<HostPreview>(`${vs(b)}/hosts/preview`),
  hostsConfirm: (
    b: number,
    body: { group_id: number; auto_add: boolean; overrides?: Record<string, HostChoice> },
  ) => api.post<HostsConfirmResult>(`${vs(b)}/hosts/confirm`, body),
  conditions: (b: number) => api.get<{ items: ConditionInfo[] }>(`${vs(b)}/conditions`),
  putCondition: (
    b: number,
    c: VsphereCondition,
    body: { enabled?: boolean; params?: Record<string, number | boolean> },
  ) => api.put<ConditionInfo>(`${vs(b)}/conditions/${c}`, body),
  rules: (b: number) => api.get<{ items: PromotionRule[] }>(`${vs(b)}/promotion-rules`),
  createRule: (b: number, body: RuleBody) =>
    api.post<PromotionRule>(`${vs(b)}/promotion-rules`, body),
  previewDraft: (b: number, body: RuleBody) =>
    api.post<RulePreview>(`${vs(b)}/promotion-rules/preview`, body),
  previewRule: (b: number, id: number) =>
    api.post<RulePreview>(`${vs(b)}/promotion-rules/${id}/preview`),
  patchRule: (
    b: number,
    id: number,
    body: Partial<RuleBody> & { enabled?: boolean; preview_digest?: string },
  ) => api.patch<PromotionRule>(`${vs(b)}/promotion-rules/${id}`, body),
  deleteRule: (b: number, id: number) => api.del(`${vs(b)}/promotion-rules/${id}`),
};

// ---------------------------------------------------------------------------------------------
// S1-F4: `Device.infra_source` / `infra_warnings` and `TreeDevice.infra_warnings` (additive keys,
// present only when set; the shared types are not widened, as `deviceInfraKind`)
// ---------------------------------------------------------------------------------------------

export const INFRA_WARNINGS = [
  'excess_privileges_accepted',
  'excess_privileges',
  'privileges_unknown',
] as const;
export type InfraWarning = (typeof INFRA_WARNINGS)[number];

export type InfraSource = {
  binding_id: number;
  source_device_id: number;
  source_name: string;
  object_id: number;
  type: 'vm' | 'host';
  ref: string;
  exists: boolean;
  deleted_at: string | null;
};

export function infraWarningsOf(d: object | null | undefined): InfraWarning[] {
  const w = (d as { infra_warnings?: unknown } | null | undefined)?.infra_warnings;
  return Array.isArray(w)
    ? w.filter((x): x is InfraWarning => (INFRA_WARNINGS as readonly unknown[]).includes(x))
    : [];
}

export function infraSourceOf(d: object | null | undefined): InfraSource | null {
  const s = (d as { infra_source?: unknown } | null | undefined)?.infra_source;
  return s && typeof s === 'object' && typeof (s as InfraSource).object_id === 'number'
    ? (s as InfraSource)
    : null;
}
