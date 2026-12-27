// [1.11 stage C] Discovery rules (api.md § [1.11 stage C] Discovery rules): one API for the three kinds
// of discovery rule a template link can have (SNMP table rows, interfaces, instance sets). Every
// endpoint here is new and additive; the 1.10 keep-in-sync and instance-set routes stay as they are.
import { api } from './client';
import type { Status } from './types';

export type RuleKind = 'snmp_table' | 'snmp_interfaces' | 'instance_set';
export type L10n = { en: string; he: string };
export type MonitorChoice = 'auto' | 'on' | 'off' | 'ignored';
export type MissingPolicy = 'pause' | 'alert' | 'warning' | 'pause_after_days';

/** The fields `PATCH` may carry (each rule lists its own in `editable`). */
export type RulePatch = {
  auto_add?: 'off' | 'rules';
  rules?: unknown;
  exclude?: unknown;
  max_objects?: number | null;
  missing_policy?: MissingPolicy;
  missing_days?: number | null;
  sync_interval_s?: number | null;
  keep_days?: number;
};
export type EditableField = keyof RulePatch;

/** The 1.10 result object of the kind, or `{at, error}` (SNMP); instance sets: `last_sync_result`. */
export type SyncResult = {
  at?: string;
  added?: number | unknown[];
  missing?: number | unknown[];
  back?: number | unknown[];
  capped?: number | unknown[];
  present?: number;
  baseline?: boolean;
  error?: string;
  [k: string]: unknown;
};

export type Rule = {
  rule_id: number;
  link_id: number;
  schema: 1 | 2;
  device_id: number;
  template_id: string;
  template_name: L10n;
  kind: RuleKind;
  item_key: string;
  name: L10n;
  on: boolean;
  auto_add: 'off' | 'rules';
  rules: unknown;
  exclude: unknown;
  max_objects: number | null;
  missing_policy: MissingPolicy;
  missing_days: number | null;
  sync_interval_s: number | null;
  keep_days: number;
  last_sync_at: string | null;
  last_result: SyncResult | null;
  capped: boolean;
  legacy: 'template_sync' | 'instance_set' | null;
  set_id: number | null;
  editable: EditableField[];
  monitor_choices: MonitorChoice[];
  counts: { objects: number; present: number; gone: number; monitored: number; ignored: number };
};

export type AvailableRule = {
  link_id: number;
  template_id: string;
  template_name: L10n;
  kind: 'snmp_table' | 'snmp_interfaces';
  name: L10n;
};

export type DeviceRules = {
  device_id: number;
  rules: Rule[];
  hidden_rules: number;
  available: AvailableRule[];
};

export type DiscoveredObject = {
  id: number;
  key: unknown;
  label: string;
  attributes: Record<string, unknown> | null;
  present: boolean;
  first_seen: string | null;
  last_seen: string | null;
  missing_since: string | null;
  monitor: MonitorChoice;
  sensor_id: number | null;
  sensor_status: Status | null;
  sensor_enabled: boolean | null;
};

export type ObjectPage = { rule_id: number; items: DiscoveredObject[]; next_cursor: string | null };
export type ObjectState = 'all' | 'present' | 'gone';

/** Preview / run answers: the union of the kinds' shapes (api.md "Preview", "Run"). */
export type SyncAnswer = {
  rule_id?: number;
  kind?: RuleKind;
  first?: boolean;
  present?: number;
  new?: { name: string; key?: unknown }[];
  added?: { sensor_id: number; name: string }[] | number;
  capped?: { name: string; key?: unknown }[] | number;
  missing?: { sensor_id: number; name?: string }[] | number;
  back?: { sensor_id: number; name?: string }[] | number;
  baseline?: boolean;
  error?: string;
  failed_entries?: string[];
  partial_entries?: string[];
  truncated_tables?: string[];
  queued?: boolean;
  [k: string]: unknown;
};

export type DiscoverySetting = {
  key: string;
  value: number | null;
  default: number | null;
  min: number | null;
  max: number | null;
  reason: string | null;
  applies_to: RuleKind[];
};

export const qkRules = {
  device: (deviceId: number) => ['discovery-rules', 'device', deviceId] as const,
  objects: (ruleId: number, state: ObjectState, q: string) =>
    ['discovery-rules', 'objects', ruleId, state, q] as const,
  objectsOf: (ruleId: number) => ['discovery-rules', 'objects', ruleId] as const,
  settings: ['discovery-rules', 'settings'] as const,
};

export const rulesApi = {
  list: (deviceId: number) => api.get<DeviceRules>(`/devices/${deviceId}/discovery-rules`),
  create: (deviceId: number, link_id: number, kind: AvailableRule['kind']) =>
    api.post<Rule>(`/devices/${deviceId}/discovery-rules`, { link_id, kind }),
  get: (ruleId: number) => api.get<Rule>(`/discovery-rules/${ruleId}`),
  patch: (ruleId: number, body: RulePatch) =>
    api.patch<{ rule: Rule; result: SyncAnswer | null }>(`/discovery-rules/${ruleId}`, body),
  preview: (ruleId: number) => api.post<SyncAnswer>(`/discovery-rules/${ruleId}/preview`),
  run: (ruleId: number) => api.post<SyncAnswer>(`/discovery-rules/${ruleId}/run`),
  objects: (ruleId: number, state: ObjectState, q: string, cursor: string | null, limit = 100) =>
    api.get<ObjectPage>(`/discovery-rules/${ruleId}/objects`, {
      state,
      limit,
      ...(q ? { q } : {}),
      ...(cursor ? { cursor } : {}),
    }),
  monitor: (ruleId: number, objectId: number, monitor: MonitorChoice) =>
    api.post<DiscoveredObject>(`/discovery-rules/${ruleId}/objects/${objectId}/monitor`, {
      monitor,
    }),
  settings: () => api.get<{ items: DiscoverySetting[] }>('/settings/discovery-rules'),
};

/** Only the fields the rule lists in `editable` (anything else would be a `422`). */
export function editableOnly(rule: Pick<Rule, 'editable'>, body: RulePatch): RulePatch {
  const out: RulePatch = {};
  for (const k of rule.editable) if (k in body) (out as Record<string, unknown>)[k] = body[k];
  return out;
}

/** A count that the 1.10 results give either as a number or as a list. */
export function countOf(v: unknown): number {
  return Array.isArray(v) ? v.length : typeof v === 'number' ? v : 0;
}
