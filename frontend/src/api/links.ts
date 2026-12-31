// [1.11 stage B] "Sensor per service, one binding" (api.md § [1.11 stage B]): the device kind, the
// templates by kind, template links (both schemas), unlink with a preview + token, and "Add sensor"
// by kind with candidates read from the device. Every endpoint here is new and additive.
import { api } from './client';
import type { SensorInput } from './endpoints';
import type { Status } from './types';

export const DEVICE_KINDS = [
  'router',
  'switch',
  'access_point',
  'firewall',
  'printer',
  'nas',
  'server',
  'workstation',
  'hypervisor',
  'vm',
  'storage',
  'bmc',
  'service',
  'unknown',
] as const;
export type DeviceKindName = (typeof DEVICE_KINDS)[number];
export type KindSource = 'discovery' | 'infra' | 'manual';

export type DeviceKind = {
  device_id: number;
  kind: DeviceKindName;
  source: KindSource;
  /** what discovery last found (null: never identified) */
  detected: DeviceKindName | null;
  infra_kind: string | null;
  device_class: string | null;
  kinds: DeviceKindName[];
};

export type L10nName = { en: string; he: string } | string;

export const WHY_CODES = [
  'best_match',
  'kind',
  'vendor',
  'vendor_oid',
  'system_description',
  'open_ports',
  'snmp',
  'generic',
  'any_kind',
] as const;

export type TemplateChoice = {
  id: string;
  schema: 1 | 2;
  name: L10nName;
  description?: L10nName | null;
  vendor?: string | null;
  version?: string | number | null;
  source?: string | null;
  fits: boolean;
  recommended: boolean;
  why: string[];
  requires?: { snmp?: boolean; source?: string | null; feature?: string | null } | null;
  applies_to?: string[] | null;
  links: { link_id: number; instance_key: string | null; state: string }[];
  link: 'apply' | 'bind';
  params_required?: string[] | boolean | null;
};

export type TemplatesByKind = {
  device_id: number;
  kind: DeviceKindName;
  kind_source: KindSource;
  items: TemplateChoice[];
};

export type FromTemplate = 'linked' | 'overridden' | 'not_linked';

export type LinkSensor = {
  id: number;
  name: string;
  type: string;
  enabled: boolean;
  status: Status;
  item_key: string | null;
  from_template: FromTemplate;
  overridden: string[];
  thresholds_overridden: string[];
};

export type TemplateLink = {
  link_id: number;
  schema: 1 | 2;
  template_id: string;
  template_name: L10nName;
  template_available: boolean;
  template_version: string | number | null;
  latest_version: string | number | null;
  instance_key: string | null;
  state: string;
  feature: string | null;
  parent_link_id: number | null;
  /** [1.11 H7] a child link: still included by its parent (false: paused and kept); null: none */
  included?: boolean | null;
  sensors: LinkSensor[];
  counts: { sensors: number; linked: number; overridden: number; not_linked: number };
};

export type TemplateLinks = {
  device_id: number;
  items: TemplateLink[];
  standalone_sensors: number;
  hidden_links: number;
};

export type UnlinkChoice = 'keep' | 'pause' | 'remove';
export type UnlinkAction = 'standalone' | 'standalone_paused' | 'delete';

export type UnlinkPreview = {
  link_id: number;
  schema: 1 | 2;
  template_id: string;
  template_name: L10nName;
  device_id: number;
  device_name: string;
  choice: UnlinkChoice;
  sensors: { id: number; name: string; type: string; enabled: boolean; action: UnlinkAction }[];
  status_sensors: { id: number; name: string; type: string; enabled: boolean; action: 'delete' }[];
  counts: { standalone: number; standalone_paused: number; delete: number };
  history: 'kept' | 'kept_until_retention';
  keep_in_sync_turned_off: boolean;
  /** schema 2 (vCenter, ESXi, cluster templates): the devices the link created stay */
  devices_kept: boolean;
  /** [1.11 H7] the links of the templates it includes: unlinked with it (same choice) */
  child_links?: UnlinkChildLink[];
  token: string;
};

/** [1.11 H7] */
export type UnlinkChildLink = {
  link_id: number;
  schema: 1 | 2;
  template_id: string;
  template_name: L10nName;
  parent_link_id: number | null;
  sensors: UnlinkPreview['sensors'];
  status_sensors: UnlinkPreview['status_sensors'];
  counts: UnlinkPreview['counts'];
  keep_in_sync_turned_off: boolean;
  devices_kept: boolean;
};

export type UnlinkResult = {
  link_id: number;
  choice: UnlinkChoice;
  counts: UnlinkPreview['counts'];
};

export type CatalogType = {
  type: string;
  requires_snmp: boolean;
  passive: boolean;
  fits: boolean;
  discovery: 'snmp_interfaces' | 'snmp_storage' | null;
  exists: boolean;
};

export type CatalogSet = {
  set_id: number;
  link_id: number;
  template_id: string;
  set_key: string;
  name: L10nName;
  auto_add: string;
  last_sync_at: string | null;
};

export type SensorCatalog = {
  device_id: number;
  kind: DeviceKindName;
  types: CatalogType[];
  instance_sets: CatalogSet[];
};

export type CandidateSource = 'snmp_interfaces' | 'snmp_storage' | 'instance_set';

export type Candidate = {
  key: string;
  label: string;
  details: Record<string, unknown> | null;
  existing_sensor_id: number | null;
  create:
    | { via: 'sensor'; sensor: SensorInput }
    | { via: 'instance'; set_id: number; instance_id: number };
};

export type Candidates = {
  device_id: number;
  source: CandidateSource;
  type: string | null;
  set_id?: number;
  link_id?: number;
  items: Candidate[];
};

export type LinkRequest = {
  template_id: string;
  apply?: Record<string, unknown>;
  bind?: Record<string, unknown>;
};

export type LinkResponse<R = unknown> = {
  schema: 1 | 2;
  link_id: number | null;
  dry_run?: boolean;
  result: R;
};

export const qkLinks = {
  kind: (deviceId: number) => ['links', 'kind', deviceId] as const,
  templates: (deviceId: number, all: boolean) => ['links', 'templates', deviceId, all] as const,
  links: (deviceId: number) => ['links', 'links', deviceId] as const,
  preview: (linkId: number, choice: UnlinkChoice) => ['links', 'unlink', linkId, choice] as const,
  catalog: (deviceId: number) => ['links', 'catalog', deviceId] as const,
  candidates: (deviceId: number, source: CandidateSource, setId: number | null) =>
    ['links', 'candidates', deviceId, source, setId] as const,
};

export const linksApi = {
  kind: (deviceId: number) => api.get<DeviceKind>(`/devices/${deviceId}/kind`),
  setKind: (deviceId: number, kind: DeviceKindName | null) =>
    api.put<DeviceKind>(`/devices/${deviceId}/kind`, { kind }),
  templates: (deviceId: number, all: boolean) =>
    api.get<TemplatesByKind>(`/devices/${deviceId}/templates`, all ? { all: 'true' } : undefined),
  link: <R = unknown>(deviceId: number, body: LinkRequest) =>
    api.post<LinkResponse<R>>(`/devices/${deviceId}/template-links`, body),
  links: (deviceId: number) => api.get<TemplateLinks>(`/devices/${deviceId}/template-links`),
  unlinkPreview: (linkId: number, choice: UnlinkChoice) =>
    api.get<UnlinkPreview>(`/template-links/${linkId}/unlink`, { choice }),
  unlink: (linkId: number, choice: UnlinkChoice, token: string) =>
    api.post<UnlinkResult>(`/template-links/${linkId}/unlink`, { choice, token }),
  catalog: (deviceId: number) =>
    api.get<SensorCatalog>(`/devices/${deviceId}/sensor-catalog`, { all: 'true' }),
  candidates: (deviceId: number, source: CandidateSource, setId: number | null) =>
    api.get<Candidates>(`/devices/${deviceId}/sensor-catalog/candidates`, {
      source,
      ...(setId !== null ? { set_id: setId } : {}),
    }),
  /** the existing instance endpoint (api.md § instance monitor): `on` creates the sensor now */
  monitorInstance: (setId: number, instanceId: number) =>
    api.post<unknown>(`/infra/sets/${setId}/instances/${instanceId}/monitor`, { monitor: 'on' }),
};
