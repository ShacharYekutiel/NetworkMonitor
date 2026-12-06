import { api, buildUrl } from './client';
import { setNamedValueMaps } from '../lib/valueMaps';
import type { BrowserSession } from './types';
import type { Severity } from './severity';
import type { BackupMode, SshCredentialsInput } from './types3';
import type { ExistingAction, ExistingProblemsPreview, ExistingProblemsResult } from './types';
import type {
  ApiToken,
  AuditEntry,
  CursorPage,
  EventCondition,
  EventRule,
  EventRuleInput,
  EventRuleKind,
  IngestStatus,
  LdapSettingsInput,
  LdapTestResult,
  LdapUserTestResult,
  PublicSettings,
  RuleTestResult,
  SiemTarget,
  SyslogCleanupJob,
  SyslogCleanupPreview,
  SyslogFilter,
  SyslogFilterInput,
  SyslogMessage,
  SyslogStats,
  TopTalkers,
  TimelineItem,
  TimelineKind,
  Trap,
  TrapStats,
  UnknownSource,
  TeamsChannelConfigInput,
  WebhookChannelConfigInput,
  DependencyBulkItem,
  DependencyInput,
  DependencySuggestions,
  DeviceIdentity,
  LayoutPosition,
  MaintenanceActive,
  MaintenanceWindow,
  MaintenanceWindowInput,
  Occurrence,
  TopologyGraph,
  TopologyLink,
  TopologyLinkInput,
  TopologyRefresh,
  AlertRule,
  AlertRuleScope,
  ScopePreview,
  ApplyTemplateResult,
  ApplyTemplateRequest,
  ApplyInterfacesResponse,
  ReplaceCandidatesResponse,
  SensorImpact,
  DeviceTemplate,
  DeviceTemplatesResponse,
  DevicePorts,
  DiscoveryProfile,
  InventoryMode,
  MacSearchResult,
  PortDetail,
  PortKind,
  TemplateLibraryStatus,
  DiscoveryResult,
  DiscoveryScan,
  ImportRequest,
  ImportResponse,
  ScanInheritance,
  ScanOptionsInput,
  SnmpStorage,
  TelegramChannelConfigInput,
  ChannelThresholdInput,
  CheckResult,
  Dashboard,
  Device,
  Group,
  History,
  HistoryRange,
  Language,
  NmEvent,
  NoisySensorsResponse,
  EventNoiseOverride,
  AlertGroupingOverride,
  DeviceIncident,
  HoldReason,
  NotificationChannel,
  Page,
  Port,
  Role,
  Sensor,
  SensorType,
  SensorTypeDef,
  Settings,
  SettingsInput,
  SnmpCredentialsInput,
  SnmpInterface,
  TestResult,
  Tree,
  TreeMoveInput,
  TreeMovePreview,
  TreeMoveResult,
  User,
} from './types';

export const qk = {
  setupStatus: ['setupStatus'] as const,
  publicSettings: ['publicSettings'] as const,
  me: ['me'] as const,
  sessions: ['auth-sessions'] as const,
  tree: ['tree'] as const,
  dashboard: ['dashboard'] as const,
  sensorTypes: ['sensorTypes'] as const,
  group: (id: number) => ['group', id] as const,
  groups: (params?: object) => ['groups', params ?? {}] as const,
  device: (id: number) => ['device', id] as const,
  devices: (params?: object) => ['devices', params ?? {}] as const,
  sensor: (id: number) => ['sensor', id] as const,
  sensors: (params?: object) => ['sensors', params ?? {}] as const,
  history: (id: number, range: HistoryRange) => ['history', id, range] as const,
  /** [grouping] */
  deviceIncidents: (params?: object) => ['device-incidents', params ?? {}] as const,
  deviceIncident: (id: number) => ['device-incident', id] as const,
  events: (params?: object) => ['events', params ?? {}] as const,
  snmpInterfaces: (deviceId: number) => ['snmpInterfaces', deviceId] as const,
  channels: ['notificationChannels'] as const,
  alertRules: (params?: object) => ['alertRules', params ?? {}] as const,
  existingProblems: (ruleId: number) => ['alertRules', 'existing', ruleId] as const,
  existingProblemsDraft: (body: object) => ['existingProblemsDraft', body] as const,
  /** [1.8.0] */
  scopePreview: (scope: object) => ['alertRules', 'scopePreview', scope] as const,
  settings: ['settings'] as const,
  users: ['users'] as const,
  // [2a]
  snmpStorage: (deviceId: number) => ['snmpStorage', deviceId] as const,
  deviceTemplates: ['deviceTemplates'] as const,
  discoveryProfiles: ['discoveryProfiles'] as const,
  discoveryScans: (params?: object) => ['discoveryScans', params ?? {}] as const,
  discoveryScan: (id: number) => ['discoveryScan', id] as const,
  /** All results of a scan (unfiltered; filters are applied client-side so WS rows merge in). */
  discoveryResults: (scanId: number) => ['discoveryResults', scanId] as const,
  /** [profiles] keyed by the results count too: new results (WS) need a verdict */
  scanInheritance: (scanId: number, groupId: number | null, n: number) =>
    ['scanInheritance', scanId, groupId, n] as const,
  // [2b-1]
  maintenanceWindows: (params?: object) => ['maintenanceWindows', params ?? {}] as const,
  maintenanceWindow: (id: number) => ['maintenanceWindow', id] as const,
  occurrences: (id: number, days: number) => ['occurrences', id, days] as const,
  maintenanceActive: ['maintenanceActive'] as const,
  topology: (params?: object) => ['topology', params ?? {}] as const,
  topologyLinks: (params?: object) => ['topologyLinks', params ?? {}] as const,
  dependencySuggestions: (root?: number | null) => ['dependencySuggestions', root ?? null] as const,
  // [2b-2]
  devicePorts: (deviceId: number) => ['device-ports', deviceId] as const,
  /** [1.3] */
  applyInterfaces: (deviceId: number, templateId: string) =>
    ['apply-interfaces', deviceId, templateId] as const,
  /** [template-switch] */
  applyReplaces: (deviceId: number, templateId: string) =>
    ['apply-replaces', deviceId, templateId] as const,
  portDetail: (deviceId: number, ifIndex: number, includeUplinkMacs = false) =>
    ['port-detail', deviceId, ifIndex, includeUplinkMacs] as const,
  macSearch: (q: MacSearchQuery) => ['mac-search', q] as const,
  // [2b-3]
  ingestStatus: ['ingest-status'] as const,
  unknownSources: (days: number) => ['unknown-sources', days] as const,
  eventRules: (kind?: EventRuleKind) => ['event-rules', kind ?? 'all'] as const,
  syslogFilters: ['syslog-filters'] as const, // [syslog-protection]
  topTalkers: (hours: number) => ['syslog-top-talkers', hours] as const,
  conditions: (sensorId: number) => ['conditions', sensorId] as const,
  tokens: (all: boolean) => ['tokens', all] as const,
  audit: (q: object) => ['audit', q] as const,
};

/** [2b-2] exactly one of q / ip */
export type MacSearchQuery = { q: string } | { ip: string };

export type GroupInput = {
  name?: string;
  parent_id?: number | null;
  description?: string;
  snmp_credentials?: SnmpCredentialsInput | null;
  sort_order?: number;
  /** [2b-1] */
  dependency?: DependencyInput;
  /** [3] null = inherit */
  ssh_credentials?: SshCredentialsInput | null;
  /** [if-noise] omitted keys are unchanged */
  event_noise?: Partial<EventNoiseOverride>;
  /** [profiles] see api.md § Groups and devices (mode table) */
  snmp_profile_id?: number | null;
  ssh_profile_id?: number | null;
  /** [grouping] omitted keys are unchanged; a value null = inherit */
  alert_grouping?: Partial<AlertGroupingOverride>;
};

export type DeviceInput = {
  group_id?: number;
  name?: string;
  host?: string;
  description?: string;
  enabled?: boolean;
  snmp_credentials?: SnmpCredentialsInput | null;
  sort_order?: number;
  auto_sensors?: SensorType[];
  /** [2b-1] */
  dependency?: DependencyInput;
  /** [2b-2] */
  port_inventory?: InventoryMode;
  arp_collect?: InventoryMode;
  /** [2b-3] */
  source_addresses?: string[];
  /** [3] */
  ssh_credentials?: SshCredentialsInput | null;
  config_backup?: BackupMode;
  config_backup_driver?: string | null;
  newdev_excluded_ports?: number[];
  /** [if-noise] omitted keys are unchanged */
  event_noise?: Partial<EventNoiseOverride>;
  /** [profiles] */
  snmp_profile_id?: number | null;
  ssh_profile_id?: number | null;
  /** [grouping] omitted keys are unchanged; a value null = inherit */
  alert_grouping?: Partial<AlertGroupingOverride>;
};

export type SensorInput = {
  device_id?: number;
  name?: string;
  type?: SensorType;
  config?: Record<string, unknown>;
  interval_s?: number;
  enabled?: boolean;
  sort_order?: number;
  channels?: ChannelThresholdInput[];
  /** [1.3] */
  impact?: SensorImpact;
  /** [severity] overrides (null clears) */
  severity_down?: Severity | null;
  severity_warning?: Severity | null;
  /** [if-noise] omitted keys are unchanged */
  event_noise?: Partial<EventNoiseOverride>;
};

export type EventQuery = {
  sensor_id?: number;
  device_id?: number;
  group_id?: number;
  kind?: string;
  status?: string;
  since?: string;
  until?: string;
  /** [2b-1] */
  in_maintenance?: boolean;
  /** [severity] csv of levels */
  severity?: string;
  /** [severity] time (default) | severity */
  sort?: 'time' | 'severity';
  /** [if-noise] hide (default) | include | only: debounced / flapping changes */
  noise?: 'hide' | 'include' | 'only';
  /** [grouping] */
  incident_id?: number;
  hold_reason?: HoldReason;
  page?: number;
  page_size?: number;
};

export type UserInput = {
  username?: string;
  password?: string;
  email?: string | null;
  role?: Role;
  language?: Language;
  is_active?: boolean;
  /** [1.8.1] with `password` (admin reset): also revoke the user's API tokens (default true) */
  revoke_api_tokens?: boolean;
};

export type ChannelInput = Partial<Pick<NotificationChannel, 'name' | 'type' | 'enabled'>> & {
  config?:
    | NotificationChannel['config']
    | TelegramChannelConfigInput
    | TeamsChannelConfigInput
    | WebhookChannelConfigInput;
};

/** [2b-3] shared filters of /api/syslog and /api/syslog/stats */
export type SyslogQuery = {
  device_id?: number;
  group_id?: number;
  unknown?: boolean;
  source_ip?: string;
  severity_max?: number;
  facility?: number[];
  program?: string[];
  hostname?: string;
  rule_id?: number;
  q?: string;
  since?: string;
  until?: string;
};
/** [2b-3] shared filters of /api/traps and /api/traps/stats */
export type TrapQuery = {
  device_id?: number;
  group_id?: number;
  unknown?: boolean;
  source_ip?: string;
  trap_oid?: string;
  rule_id?: number;
  q?: string;
  since?: string;
  until?: string;
};
export type CursorQuery = { cursor?: string | null; limit?: number };
export type AuditQuery = {
  since?: string;
  until?: string;
  actor?: string;
  actor_user_id?: number;
  action?: string;
  entity_type?: string;
  entity_id?: number;
  device_id?: number;
  ip?: string;
  page?: number;
  page_size?: number;
};
export type TimelineQuery = {
  kinds?: TimelineKind[];
  since?: string;
  until?: string;
  cursor?: string | null;
  limit?: number;
};

export type DiscoveryProfileInput = {
  name?: string;
  targets?: string[];
  group_id?: number;
  options?: ScanOptionsInput;
  schedule_enabled?: boolean;
  schedule_every_hours?: number;
  notify_new_hosts?: boolean;
  notify_channel_ids?: number[];
};

export type ScanRequest = { targets: string[]; group_id: number; options?: ScanOptionsInput };

export type ResultsQuery = {
  only_new?: boolean;
  hide_existing?: boolean;
  device_class?: string;
  q?: string;
  page?: number;
  page_size?: number;
};

const RESULTS_PAGE = 1000;

/** Fetches every result page of a scan (≤ 4096 hosts, so at most a few pages). */
async function allResults(scanId: number, q: ResultsQuery = {}): Promise<DiscoveryResult[]> {
  const out: DiscoveryResult[] = [];
  for (let page = 1; page <= 10; page++) {
    const r = await api.get<Page<DiscoveryResult>>(`/discovery/scans/${scanId}/results`, {
      ...q,
      page,
      page_size: RESULTS_PAGE,
    });
    out.push(...r.items);
    if (out.length >= r.total || r.items.length < RESULTS_PAGE) break;
  }
  return out;
}
export type AlertRuleInput = Partial<
  Pick<
    AlertRule,
    | 'name'
    | 'sensor_id'
    | 'on_statuses'
    | 'delay_s'
    | 'enabled'
    | 'channel_ids'
    | 'escalation_after_s'
    | 'escalation_channel_ids'
    | 'repeat_every_s'
    | 'ai_note'
    | 'severities'
    | 'grouping_mode'
    | 'scope'
  >
>;

/** [grouping] GET /api/device-incidents */
export type DeviceIncidentQuery = {
  state?: 'active' | 'closed' | 'all';
  device_id?: number;
  group_id?: number;
  page?: number;
  page_size?: number;
};

export type MaintenanceQuery = {
  scope?: string;
  group_id?: number;
  device_id?: number;
  active?: boolean;
  include_past?: boolean;
};

export type TopologyQuery = { group_id?: number; include_stale?: boolean };

export const endpoints = {
  // setup / auth
  setupStatus: () =>
    api.get<{ setup_required: boolean; setup_token_required?: boolean }>(
      '/setup/status',
      undefined,
      { skipAuthRedirect: true },
    ),
  setup: (body: {
    username: string;
    password: string;
    email: string | null;
    language: Language;
    /** [2b-1] optional IANA zone (the browser's) */
    timezone?: string;
    /** [1.8.1] the one-time setup token (while setup_token_required) */
    setup_token?: string | null;
  }) => api.post<{ user: User }>('/setup', body, { skipAuthRedirect: true }),
  publicSettings: () =>
    api.get<PublicSettings>('/settings/public', undefined, {
      skipAuthRedirect: true,
    }),
  me: () => api.get<{ user: User }>('/auth/me', undefined, { skipAuthRedirect: true }),
  updateMe: (
    body: {
      email?: string | null;
      language?: Language;
      /** [prefs] merged key by key; null removes a key */
      preferences?: Record<string, unknown>;
    },
    opts?: { keepalive?: boolean },
  ) => api.patch<{ user: User }>('/auth/me', body, opts),
  /**
   * [1.9] the caller's preferences as a JSON merge patch (RFC 7386): an object value merges
   * into the stored object field by field, null removes a key / field (owner decision 9)
   */
  patchMyPreferences: (preferences: Record<string, unknown>, opts?: { keepalive?: boolean }) =>
    api.patch<{ user: User }>('/auth/me/preferences', { preferences }, opts),
  login: (username: string, password: string) =>
    api.post<{ user: User }>('/auth/login', { username, password }, { skipAuthRedirect: true }),
  /** [1.4.1] ends this session server-side; `everywhere` ends every session of the user */
  logout: (everywhere = false, revoke_api_tokens = true) =>
    api.post<void>(
      '/auth/logout',
      // [1.8.1] with `everywhere`, the API tokens end too unless revoke_api_tokens is false
      everywhere ? { everywhere: true, revoke_api_tokens } : undefined,
      { skipAuthRedirect: true },
    ),
  /** [premium] the caller's signed-in browsers */
  sessions: () => api.get<{ items: BrowserSession[] }>('/auth/sessions'),
  /** [premium] ends one of them (the current one = a logout; the server clears the cookie) */
  endSession: (id: string) => api.del(`/auth/sessions/${encodeURIComponent(id)}`),
  /** [1.8.1] revoke_api_tokens (default true): the new password ends the API tokens too */
  changePassword: (current_password: string, new_password: string, revoke_api_tokens = true) =>
    api.post<void>('/auth/change-password', { current_password, new_password, revoke_api_tokens }),

  // users
  users: () => api.get<Page<User>>('/users', { page_size: 1000 }),
  createUser: (body: UserInput) => api.post<User>('/users', body),
  updateUser: (id: number, body: UserInput) => api.patch<User>(`/users/${id}`, body),
  deleteUser: (id: number) => api.del(`/users/${id}`),

  // tree / dashboard
  tree: () => api.get<Tree>('/tree'),
  dashboard: () => api.get<Dashboard>('/dashboard'),
  /** [security] runtime details need a signed-in user; public `/health` is only `{status}`. */
  health: () => api.get<import('./types').Health>('/health/details'),

  // groups
  groups: (params?: { parent_id?: number | 'root' }) =>
    api.get<Page<Group>>('/groups', { page_size: 1000, ...params }),
  group: (id: number) => api.get<Group>(`/groups/${id}`),
  createGroup: (body: GroupInput) => api.post<Group>('/groups', body),
  updateGroup: (id: number, body: GroupInput) => api.patch<Group>(`/groups/${id}`, body),
  deleteGroup: (id: number) => api.del(`/groups/${id}`),
  /** [tree-move] all-or-nothing move of devices and groups (docs/api.md § Moving devices and groups) */
  treeMove: (body: TreeMoveInput) => api.post<TreeMoveResult>('/tree/move', body),
  /** [tree-move] dry run: same checks, plus what changes for the devices it touches */
  treeMovePreview: (body: TreeMoveInput) => api.post<TreeMovePreview>('/tree/move/preview', body),

  // devices
  devices: (params?: { group_id?: number; status?: string; q?: string }) =>
    api.get<Page<Device>>('/devices', { page_size: 1000, ...params }),
  device: (id: number) => api.get<Device>(`/devices/${id}`),
  createDevice: (body: DeviceInput) => api.post<Device>('/devices', body),
  updateDevice: (id: number, body: DeviceInput) => api.patch<Device>(`/devices/${id}`, body),
  deleteDevice: (id: number) => api.del(`/devices/${id}`),
  snmpInterfaces: (id: number) =>
    api.get<{ items: SnmpInterface[] }>(`/devices/${id}/snmp/interfaces`),

  // sensors
  sensorTypes: () =>
    api
      .get<{
        items: SensorTypeDef[];
        value_maps?: Record<string, import('./types').NamedValueMap>;
      }>('/sensor-types')
      .then((d) => {
        setNamedValueMaps(d.value_maps); // [1.3.1]
        return d;
      }),
  sensors: (params?: {
    device_id?: number;
    group_id?: number;
    status?: string;
    type?: string;
    q?: string;
    acknowledged?: boolean;
    /** [severity] csv of levels (current problem severity) */
    severity?: string;
    sort?: 'default' | 'severity';
    /** [existing] sensors the rule matches now */
    alert_rule_id?: number;
  }) => api.get<Page<Sensor>>('/sensors', { page_size: 1000, ...params }),
  sensor: (id: number) => api.get<Sensor>(`/sensors/${id}`),
  createSensor: (body: SensorInput) => api.post<Sensor>('/sensors', body),
  updateSensor: (id: number, body: SensorInput) => api.patch<Sensor>(`/sensors/${id}`, body),
  deleteSensor: (id: number) => api.del(`/sensors/${id}`),
  runSensor: (id: number) => api.post<CheckResult>(`/sensors/${id}/run`),
  testSensor: (body: { device_id: number; type: SensorType; config: Record<string, unknown> }) =>
    api.post<CheckResult>('/sensors/test', body),
  history: (id: number, range: HistoryRange) =>
    api.get<History>(`/sensors/${id}/history`, { range }),

  // events
  events: (q: EventQuery) => api.get<Page<NmEvent>>('/events', q),
  /** [if-noise] sensors with the most status changes */
  bulkEventNoise: (sensor_ids: number[], event_noise: Partial<EventNoiseOverride>) =>
    api.post<{ updated: number }>('/sensors/bulk-event-noise', { sensor_ids, event_noise }),
  noisySensors: (hours: number) =>
    api.get<NoisySensorsResponse>('/events/noisy-sensors', { hours, limit: 20 }),
  /** [if-noise] true / false = the user's choice, null = back to the criteria */
  setPortImportance: (deviceId: number, ifIndex: number, important: boolean | null) =>
    api.put<Port>(`/devices/${deviceId}/ports/${ifIndex}/importance`, { important }),

  // notifications
  channels: () => api.get<Page<NotificationChannel>>('/notification-channels', { page_size: 1000 }),
  createChannel: (body: ChannelInput) =>
    api.post<NotificationChannel>('/notification-channels', body),
  updateChannel: (id: number, body: ChannelInput) =>
    api.patch<NotificationChannel>(`/notification-channels/${id}`, body),
  deleteChannel: (id: number) => api.del(`/notification-channels/${id}`),
  testChannel: (id: number) => api.post<TestResult>(`/notification-channels/${id}/test`),
  alertRules: (params?: { sensor_id?: number | 'global' }) =>
    api.get<Page<AlertRule>>('/alert-rules', { page_size: 1000, ...params }),
  createAlertRule: (body: AlertRuleInput) => api.post<AlertRule>('/alert-rules', body),
  updateAlertRule: (id: number, body: AlertRuleInput) =>
    api.patch<AlertRule>(`/alert-rules/${id}`, body),
  deleteAlertRule: (id: number) => api.del(`/alert-rules/${id}`),
  /** [1.8.0] how many sensors a scope matches, and the first matches */
  alertRuleScopePreview: (scope: AlertRuleScope) =>
    api.post<ScopePreview>('/alert-rules/scope-preview', { scope }),
  // [existing] existing problems on rule create / enable
  /** [scope] `rule_id`: the stored rule being edited (its live notifications count as handled) */
  existingProblemsDraft: (body: AlertRuleInput & { rule_id?: number }, page_size = 20) =>
    api.post<ExistingProblemsPreview>('/alert-rules/existing-problems/preview', body, {
      query: { page_size },
    }),
  existingProblems: (ruleId: number, page_size = 20) =>
    api.get<ExistingProblemsPreview>(`/alert-rules/${ruleId}/existing-problems`, { page_size }),
  existingProblemsAction: (
    ruleId: number,
    body: {
      request_id: string;
      action: ExistingAction;
      confirm_flood?: boolean;
      expected_messages?: number | null;
    },
  ) => api.post<ExistingProblemsResult>(`/alert-rules/${ruleId}/existing-problems`, body),

  // [2a] snmp storage, device templates
  snmpStorage: (id: number) => api.get<{ items: SnmpStorage[] }>(`/devices/${id}/snmp/storage`),
  deviceTemplates: () => api.get<DeviceTemplatesResponse>('/device-templates'),
  /** [2b-2] admin */
  reloadTemplates: () => api.post<TemplateLibraryStatus>('/device-templates/reload'),
  deviceTemplate: (id: string) =>
    api.get<DeviceTemplate>(`/device-templates/${encodeURIComponent(id)}`),
  applyTemplate: (
    deviceId: number,
    template_id: string,
    opts?: Omit<ApplyTemplateRequest, 'template_id'>,
  ) =>
    api.post<ApplyTemplateResult>(`/devices/${deviceId}/apply-template`, { template_id, ...opts }),
  /** [1.3] interfaces an snmp_interfaces entry would cover, with importance */
  applyTemplateInterfaces: (deviceId: number, template_id: string, refresh = true) =>
    api.get<ApplyInterfacesResponse>(
      `/devices/${deviceId}/apply-template/interfaces`,
      refresh ? { template_id } : { template_id, refresh: false },
    ),
  /** [template-switch] the device's sensors this template replaces */
  applyTemplateReplaces: (deviceId: number, template_id: string) =>
    api.get<ReplaceCandidatesResponse>(`/devices/${deviceId}/apply-template/replaces`, {
      template_id,
    }),
  /** [1.3] */
  bulkSensorImpact: (sensor_ids: number[], impact: SensorImpact) =>
    api.post<{ updated: number }>('/sensors/bulk-impact', { sensor_ids, impact }),
  bulkDeleteSensors: (sensor_ids: number[]) =>
    api.post<{ deleted: number }>('/sensors/bulk-delete', { sensor_ids }),

  // [2a] discovery
  discoveryProfiles: () =>
    api.get<Page<DiscoveryProfile>>('/discovery/profiles', { page_size: 1000 }),
  discoveryProfile: (id: number) => api.get<DiscoveryProfile>(`/discovery/profiles/${id}`),
  createDiscoveryProfile: (body: DiscoveryProfileInput) =>
    api.post<DiscoveryProfile>('/discovery/profiles', body),
  updateDiscoveryProfile: (id: number, body: DiscoveryProfileInput) =>
    api.patch<DiscoveryProfile>(`/discovery/profiles/${id}`, body),
  deleteDiscoveryProfile: (id: number) => api.del(`/discovery/profiles/${id}`),
  runDiscoveryProfile: (id: number) => api.post<DiscoveryScan>(`/discovery/profiles/${id}/run`),
  startScan: (body: ScanRequest) => api.post<DiscoveryScan>('/discovery/scans', body),
  discoveryScans: (params?: { profile_id?: number; page?: number; page_size?: number }) =>
    api.get<Page<DiscoveryScan>>('/discovery/scans', { page_size: 100, ...params }),
  discoveryScan: (id: number) => api.get<DiscoveryScan>(`/discovery/scans/${id}`),
  cancelScan: (id: number) => api.post<DiscoveryScan>(`/discovery/scans/${id}/cancel`),
  deleteScan: (id: number) => api.del(`/discovery/scans/${id}`),
  discoveryResults: allResults,
  importResults: (scanId: number, body: ImportRequest) =>
    api.post<ImportResponse>(`/discovery/scans/${scanId}/import`, body),
  /** [profiles] per result: does the import group's inheritance give the working credential? */
  scanInheritance: (scanId: number, groupId: number) =>
    api.get<ScanInheritance>(`/discovery/scans/${scanId}/inheritance`, { group_id: groupId }),

  // settings
  settings: () => api.get<Settings>('/settings'),
  updateSettings: (body: SettingsInput) => api.put<Settings>('/settings', body),
  testSmtp: (to: string) => api.post<TestResult>('/settings/smtp/test', { to }),

  // [2b-1] dependencies
  bulkDependencies: (items: DependencyBulkItem[]) =>
    api.post<{ updated: number[] }>('/devices/dependencies', { items }),
  identifyDevice: (id: number) => api.post<DeviceIdentity>(`/devices/${id}/identify`),

  // [grouping] device incidents
  deviceIncidents: (q: DeviceIncidentQuery = {}) =>
    api.get<Page<DeviceIncident>>('/device-incidents', q),
  deviceIncident: (id: number) => api.get<DeviceIncident>(`/device-incidents/${id}`),
  acknowledgeDeviceIncident: (id: number, comment: string) =>
    api.post<DeviceIncident>(`/device-incidents/${id}/acknowledge`, comment ? { comment } : {}),
  unacknowledgeDeviceIncident: (id: number) =>
    api.del<DeviceIncident>(`/device-incidents/${id}/acknowledge`),
  // [2b-1] acknowledge
  acknowledge: (id: number, comment: string) =>
    api.post<Sensor>(`/sensors/${id}/acknowledge`, comment ? { comment } : {}),
  unacknowledge: (id: number) => api.del<Sensor>(`/sensors/${id}/acknowledge`),

  // [2b-1] maintenance windows
  maintenanceWindows: (q: MaintenanceQuery = {}) =>
    api.get<Page<MaintenanceWindow>>('/maintenance-windows', { page_size: 1000, ...q }),
  maintenanceWindow: (id: number) => api.get<MaintenanceWindow>(`/maintenance-windows/${id}`),
  createMaintenanceWindow: (body: MaintenanceWindowInput) =>
    api.post<MaintenanceWindow>('/maintenance-windows', body),
  updateMaintenanceWindow: (id: number, body: MaintenanceWindowInput) =>
    api.patch<MaintenanceWindow>(`/maintenance-windows/${id}`, body),
  deleteMaintenanceWindow: (id: number) => api.del(`/maintenance-windows/${id}`),
  occurrences: (id: number, days = 14) =>
    api.get<{ items: Occurrence[] }>(`/maintenance-windows/${id}/occurrences`, { days }),
  maintenanceActive: () => api.get<MaintenanceActive>('/maintenance/active'),

  // [2b-1] topology
  topology: (q: TopologyQuery = {}) => api.get<TopologyGraph>('/topology', q),
  refreshTopology: () => api.post<TopologyRefresh>('/topology/refresh'),
  topologyLinks: (q: { device_id?: number; source?: string; stale?: boolean } = {}) =>
    api.get<Page<TopologyLink>>('/topology/links', { page_size: 1000, ...q }),
  createTopologyLink: (body: TopologyLinkInput) => api.post<TopologyLink>('/topology/links', body),
  updateTopologyLink: (id: number, body: Partial<TopologyLinkInput>) =>
    api.patch<TopologyLink>(`/topology/links/${id}`, body),
  deleteTopologyLink: (id: number) => api.del(`/topology/links/${id}`),
  deleteStaleLinks: () => api.del<{ deleted: number }>('/topology/links', { stale: true }),
  saveLayout: (positions: LayoutPosition[]) => api.put<void>('/topology/layout', { positions }),
  resetLayout: () => api.del('/topology/layout'),
  // [2b-2] ports and MAC/IP search
  /** [1.3] CSV download of the device's ports table */
  devicePortsCsvUrl: (id: number) => buildUrl(`/devices/${id}/ports.csv`),
  devicePorts: (id: number, kinds?: PortKind[]) =>
    api.get<DevicePorts>(`/devices/${id}/ports`, kinds?.length ? { kind: kinds } : undefined),
  portDetail: (id: number, ifIndex: number, includeUplinkMacs = false) =>
    api.get<PortDetail>(
      `/devices/${id}/ports/${ifIndex}`,
      includeUplinkMacs ? { include_uplink_macs: true } : undefined,
    ),
  refreshPorts: (id: number) =>
    api.post<{ device_id: number; queued: boolean }>(`/devices/${id}/ports/refresh`),
  searchMac: (q: MacSearchQuery) => api.get<MacSearchResult>('/search/mac', q),

  dependencySuggestions: (root_device_id?: number | null) =>
    api.get<DependencySuggestions>(
      '/topology/dependency-suggestions',
      root_device_id ? { root_device_id } : undefined,
    ),

  // [2b-3] traps, syslog, ingest
  syslog: (q: SyslogQuery & CursorQuery) => api.get<CursorPage<SyslogMessage>>('/syslog', q),
  syslogMessage: (id: number) => api.get<SyslogMessage>(`/syslog/${id}`),
  syslogStats: (q: SyslogQuery) => api.get<SyslogStats>('/syslog/stats', q),
  traps: (q: TrapQuery & CursorQuery) => api.get<CursorPage<Trap>>('/traps', q),
  trap: (id: number) => api.get<Trap>(`/traps/${id}`),
  trapStats: (q: TrapQuery) => api.get<TrapStats>('/traps/stats', q),
  ingestStatus: () => api.get<IngestStatus>('/ingest/status'),
  unknownSources: (days = 7) =>
    api.get<{ items: UnknownSource[] }>('/ingest/unknown-sources', { days }),
  assignSource: (source_ip: string, device_id: number) =>
    api.post<{ device_id: number; source_addresses: string[]; reassigning: boolean }>(
      '/ingest/unknown-sources/assign',
      { source_ip, device_id },
    ),
  testForwarder: (body: { target_id: string } | { target: SiemTarget }) =>
    api.post<{ ok: boolean; message: string }>('/ingest/forwarders/test', body),

  // [syslog-protection] filter rules, cleanup of stored rows, top talkers
  syslogFilters: () =>
    api.get<{ items: SyslogFilter[]; cleanup: SyslogCleanupJob | null }>('/syslog-filters'),
  createSyslogFilter: (body: SyslogFilterInput) => api.post<SyslogFilter>('/syslog-filters', body),
  updateSyslogFilter: (id: number, body: SyslogFilterInput) =>
    api.patch<SyslogFilter>(`/syslog-filters/${id}`, body),
  deleteSyslogFilter: (id: number) => api.del(`/syslog-filters/${id}`),
  orderSyslogFilters: (ids: number[]) =>
    api.put<{ items: SyslogFilter[] }>('/syslog-filters/order', { ids }),
  syslogCleanupPreview: (id: number) =>
    api.post<SyslogCleanupPreview>(`/syslog-filters/${id}/cleanup-preview`),
  syslogCleanup: (id: number, until: string, expected: number) =>
    api.post<SyslogCleanupJob>(`/syslog-filters/${id}/cleanup`, { until, expected }),
  syslogCleanupStatus: () =>
    api.get<{ cleanup: SyslogCleanupJob | null }>('/syslog-filters/cleanup'),
  topTalkers: (hours = 24) => api.get<TopTalkers>('/syslog/top-talkers', { hours }),

  // [2b-3] event rules and event sensors
  eventRules: (kind?: EventRuleKind) =>
    api.get<{ items: EventRule[] }>('/event-rules', kind ? { kind } : undefined),
  eventRule: (id: number) => api.get<EventRule>(`/event-rules/${id}`),
  createEventRule: (body: EventRuleInput) => api.post<EventRule>('/event-rules', body),
  updateEventRule: (id: number, body: EventRuleInput) =>
    api.patch<EventRule>(`/event-rules/${id}`, body),
  deleteEventRule: (id: number) => api.del(`/event-rules/${id}`),
  resetEventRule: (id: number) => api.post<EventRule>(`/event-rules/${id}/reset`),
  testEventRule: (rule: EventRuleInput, hours = 24) =>
    api.post<RuleTestResult>('/event-rules/test', { rule, hours }),
  conditions: (sensorId: number) =>
    api.get<{ items: EventCondition[] }>(`/sensors/${sensorId}/conditions`),
  clearConditions: (sensorId: number) => api.post<Sensor>(`/sensors/${sensorId}/clear`),

  // [2b-3] Active Directory
  ldapTest: (ldap?: LdapSettingsInput) =>
    api.post<LdapTestResult>('/ldap/test', ldap ? { ldap } : {}),
  ldapTestUser: (username: string, password: string, ldap?: LdapSettingsInput) =>
    api.post<LdapUserTestResult>(
      '/ldap/test-user',
      ldap
        ? { username, password, ldap }
        : {
            username,
            password,
          },
    ),

  // [2b-3] audit, timeline, tokens
  audit: (q: AuditQuery) => api.get<Page<AuditEntry>>('/audit', q),
  auditExportUrl: (q: AuditQuery) => {
    const rest: AuditQuery = { ...q };
    delete rest.page;
    delete rest.page_size;
    return buildUrl('/audit/export.csv', rest);
  },
  timeline: (deviceId: number, q: TimelineQuery) =>
    api.get<CursorPage<TimelineItem>>(`/devices/${deviceId}/timeline`, q),
  tokens: (all = false) =>
    api.get<{ items: ApiToken[] }>('/tokens', all ? { all: true } : undefined),
  createToken: (body: { name: string; role: Role; expires_days: number }) =>
    api.post<{ token: string; item: ApiToken }>('/tokens', body),
  revokeToken: (id: number) => api.del(`/tokens/${id}`),
};
