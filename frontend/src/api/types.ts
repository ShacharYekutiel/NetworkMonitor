// Hand-written mirror of docs/api.md. Field names are exact.
import type { MessageCode } from '../lib/statusMessages';
import type { NotificationLogCreated } from './notificationLog';
import type { Operation, OperationSummary } from './operations';
import type { Severity, SeverityCounts } from './severity';
import type {
  BackupMode,
  BackupStatus,
  ConfigVersion,
  FlowExporter,
  KnownMac,
  ReportRun,
  Settings3,
  SshCredentials,
  SshCredentialsInput,
} from './types3';
export * from './types3';
export * from './types3b';
export * from './types4';
export * from './typesFlowLogs';
import type { AssistantMessage, AssistantState, Incident, Settings3b, SnmpWalk } from './types3b';

export type Status = 'up' | 'warning' | 'down' | 'paused' | 'unknown' | 'unreachable'; // [2b-1] unreachable
export type ChannelStatus = 'up' | 'warning' | 'down' | 'unknown';
export type Role = 'admin' | 'viewer';
export type Language = 'en' | 'he';

export type StatusCounts = {
  up: number;
  warning: number;
  down: number;
  paused: number;
  unknown: number;
  /** [2b-1] */
  unreachable: number;
  total: number;
};

export type Page<T> = { items: T[]; total: number; page: number; page_size: number };

export type ApiErrorDetail = {
  loc?: (string | number)[];
  msg?: string;
  field?: string;
  /** [2a] scan_running */
  scan_id?: number;
  /** [2a] too_many_hosts */
  count?: number;
  max?: number;
  /** [2b-1] dependency_cycle: the cycle path, e.g. [3, 7, 3] */
  device_ids?: number[];
  /** [tree-move] group_cycle / conflict of POST /api/tree/move: the group concerned */
  group_id?: number;
  /** [2b-1] topology_refresh_running */
  refresh_id?: number;
  /** [2b-2] ports_disabled */
  port_inventory?: string;
  arp_collect?: string;
  effective_class?: string;
  /** [2b-2] ports_refresh_running */
  device_id?: number;
  /** [2b-3] feature_disabled */
  feature?: string;
  /** [profiles] profile_in_use: direct references */
  groups?: number;
  devices?: number;
  discovery_profiles?: number;
  /** [profiles] profile_kind_mismatch */
  expected?: string;
  actual?: string;
  /** [3] config backup not eligible (`no_credentials`, …) */
  reason?: string;
  /** [3] ssh_error */
  error?: string;
  step?: string;
};
export type ApiErrorEnvelope = {
  error: { code: string; message: string; details: ApiErrorDetail[] | null };
};

/** [premium] A signed-in browser of the current user (GET /api/auth/sessions). */
export type BrowserSession = {
  /** opaque public id */
  id: string;
  created_at: string;
  last_seen_at: string | null;
  ip: string | null;
  user_agent: string | null;
  current: boolean;
};

export type User = {
  id: number;
  username: string;
  email: string | null;
  role: Role;
  language: Language;
  is_active: boolean;
  last_login_at: string | null;
  created_at: string;
  /** [2b-3] (absent on older servers → local) */
  source?: UserSource;
  display_name?: string | null;
  ldap_synced_at?: string | null;
  /** [prefs] UI preferences of the account (keys: lib/prefs.ts; absent on older servers) */
  preferences?: Preferences;
  /**
   * [1.10.0] owner item 8: present (true) only on the signed-in admin's own user while the
   * new-version check is ON; the shell asks for GET /api/update-check only then
   */
  update_check?: boolean;
};
/** [prefs] partial object; a key set to null in a PATCH removes it */
export type Preferences = Record<string, unknown>;
/** [2b-3] */
export type UserSource = 'local' | 'ldap' | 'oidc'; // [3] oidc

export type SnmpVersion = 'v1' | 'v2c' | 'v3';
export type SnmpSecurityLevel = 'noAuthNoPriv' | 'authNoPriv' | 'authPriv';
export type SnmpAuthProtocol = 'MD5' | 'SHA' | 'SHA224' | 'SHA256' | 'SHA384' | 'SHA512';
export type SnmpPrivProtocol = 'DES' | 'AES128' | 'AES192' | 'AES256';

export type SnmpCredentials = {
  version: SnmpVersion;
  port: number;
  timeout_s: number;
  retries: number;
  community: null; // write-only (see Secret fields)
  community_set: boolean;
  v3_username: string | null;
  v3_security_level: SnmpSecurityLevel | null;
  v3_auth_protocol: SnmpAuthProtocol | null;
  v3_auth_key: null;
  v3_auth_key_set: boolean;
  v3_priv_protocol: SnmpPrivProtocol | null;
  v3_priv_key: null;
  v3_priv_key_set: boolean;
  /** [1.4.2] a stored secret cannot be decrypted (another secret.key) */
  credentials_unreadable?: boolean;
};

/** Request form of SNMP credentials: secrets may be strings; *_set keys are not sent. */
export type SnmpCredentialsInput = Partial<
  Omit<
    SnmpCredentials,
    | 'community'
    | 'v3_auth_key'
    | 'v3_priv_key'
    | 'community_set'
    | 'v3_auth_key_set'
    | 'v3_priv_key_set'
  >
> & { community?: string | null; v3_auth_key?: string | null; v3_priv_key?: string | null };

/** [if-noise] per-sensor / device / group override of a protection: inherit = the next level decides */
export type NoiseMode = 'inherit' | 'on' | 'off';
export const NOISE_MODES: NoiseMode[] = ['inherit', 'on', 'off'];
/** [if-noise] `event_noise` of a sensor / device / group (values: null = inherit) */
export type EventNoiseOverride = {
  debounce: NoiseMode;
  flap: NoiseMode;
  debounce_polls: number | null;
  debounce_min_s: number | null;
};
export type NoiseSource = 'sensor' | 'device' | 'group' | 'global';
export type NoiseResolved<T> = {
  value: T;
  source: NoiseSource;
  source_id: number | null;
  source_name: string | null;
};
/** [if-noise] what applies, and which level decided */
export type EffectiveEventNoise = {
  debounce: NoiseResolved<boolean>;
  flap: NoiseResolved<boolean>;
  debounce_polls: NoiseResolved<number>;
  debounce_min_s: NoiseResolved<number>;
};

// ---------------------------------------------------------------------------
// [grouping] Per-device alert grouping and pending notifications (release 1.8.0, api.md
// "[grouping]")

/** [grouping] identical to [if-noise] `NoiseResolved` (one type; grouping never uses "sensor") */
export type Resolved<T> = NoiseResolved<T>;
/** [grouping] `alert_grouping` of a group / device: "inherit" / null = the next level decides */
export type AlertGroupingOverride = {
  grouping: NoiseMode;
  min_sensors: number | null;
  window_s: number | null;
  join_max_age_h: number | null;
};
export type EffectiveAlertGrouping = {
  grouping: Resolved<boolean>;
  min_sensors: Resolved<number>;
  window_s: Resolved<number>;
  join_max_age_h: Resolved<number>;
  /** devices only: fewer enabled, non-paused sensors than N */
  too_few_sensors: boolean;
  effective: boolean;
};
export type GroupingMode = 'wait' | 'immediate';
export const GROUPING_MODES: GroupingMode[] = ['wait', 'immediate'];
export type DeviceIncidentState =
  'open' | 'growing' | 'notified' | 'partially_recovered' | 'recovered' | 'released';
export const DEVICE_INCIDENT_STATES: DeviceIncidentState[] = [
  'open',
  'growing',
  'notified',
  'partially_recovered',
  'recovered',
  'released',
];
export type DeviceIncidentKind = 'probably_down' | 'multiple_problems';
export type DeviceIncidentCloseReason =
  'recovered' | 'below_threshold' | 'maintenance' | 'no_members' | 'grouping_off';
export type DeviceIncidentRef = {
  id: number;
  state: DeviceIncidentState;
  kind: DeviceIncidentKind | null;
  member_count: number;
  failing_count: number;
};
export type DeviceIncidentRole = 'held' | 'immediate' | 'grouped' | 'joined' | 'released' | 'left';
export type DeviceIncidentMember = {
  sensor_id: number;
  sensor_name: string;
  sensor_type: string;
  exists: boolean;
  role: DeviceIncidentRole;
  status: Status | null;
  problem_status: 'down' | 'warning';
  joined_at: string;
  problem_since: string;
  event_id: number | null;
  recovered_at: string | null;
  handed_over_to: number | null;
  incident_channel_ids: number[];
  acknowledged: boolean;
  acked_via_incident: boolean;
  severity: Severity | null;
};
export type DeviceIncident = {
  id: number;
  device_id: number;
  device_name: string;
  group_id: number;
  group_name: string;
  state: DeviceIncidentState;
  active: boolean;
  accepting: boolean;
  joins_until: string | null;
  kind: DeviceIncidentKind | null;
  close_reason: DeviceIncidentCloseReason | null;
  min_sensors: number;
  window_s: number;
  join_max_age_h: number;
  opened_at: string;
  decide_at: string | null;
  notified_at: string | null;
  update_sent_at: string | null;
  partial_sent_at: string | null;
  closed_at: string | null;
  problem_since: string;
  member_count: number;
  failing_count: number;
  recovered_count: number;
  acknowledgement: { by: string | null; at: string; comment: string } | null;
  severity: Severity | null;
  notified_channel_ids: number[];
  /** detail endpoint only */
  members?: DeviceIncidentMember[];
  /** detail endpoint only: events with this incident_id, newest first */
  messages?: NmEvent[];
};
export type HoldReason =
  'rule_delay' | 'dependency' | 'grouping_window' | 'maintenance' | 'flapping' | 'backup_run'; // [backup-report] held until its backup run ends
export const HOLD_REASONS: HoldReason[] = [
  'rule_delay',
  'dependency',
  'grouping_window',
  'maintenance',
  'flapping',
  'backup_run',
];
export type PendingNotification = {
  reason: HoldReason;
  since: string;
  /** end of this hold; null = unknown */
  until: string | null;
  /** false for flapping (earliest possible end) */
  until_exact: boolean;
  next: 'send' | 'grouping_window' | 'join_incident';
  /** estimate of the message time; null for join_incident / unknown */
  expected_send_at: string | null;
  rules: { id: number; name: string }[];
  incident_id: number | null;
  maintenance_window: { id: number; name: string } | null;
};
/** GET /api/sensors/{id} `pending_notifications`: one per held rule row */
export type RulePendingNotification = PendingNotification & { rule_id: number; rule_name: string };

export type Group = {
  id: number;
  parent_id: number | null;
  name: string;
  description: string;
  snmp_credentials: SnmpCredentials | null;
  sort_order: number;
  status: Status;
  status_counts: StatusCounts;
  /** [2b-1] `inherit` at a root group means none. */
  dependency: Dependency;
  /** [3] */
  ssh_credentials?: SshCredentials | null;
  /** [if-noise] */
  event_noise?: EventNoiseOverride;
  effective_event_noise?: EffectiveEventNoise | null;
  /** [grouping] */
  alert_grouping?: AlertGroupingOverride;
  effective_alert_grouping?: EffectiveAlertGrouping | null;
  created_at: string;
  updated_at: string;
  /** [infra-S7] NL-V 5: on a PATCH response (a move); absent elsewhere */
  warnings?: MoveWarning[];
} & NodeCredentialRefs;

export type Device = {
  id: number;
  group_id: number;
  name: string;
  host: string;
  description: string;
  enabled: boolean;
  snmp_credentials: SnmpCredentials | null;
  effective_snmp_source: 'device' | 'group' | 'default';
  effective_snmp_group_id: number | null;
  sort_order: number;
  status: Status;
  status_counts: StatusCounts;
  /** [2b-1] */
  dependency: Dependency;
  effective_dependency: EffectiveDependency | null;
  in_maintenance: boolean;
  maintenance: MaintenanceRef | null;
  identity: DeviceIdentity | null;
  /** [2b-2] */
  port_inventory: InventoryMode;
  arp_collect: InventoryMode;
  ports_effective: boolean;
  arp_effective: boolean;
  effective_class: DeviceClass;
  /** [2b-3] additional sender IPs (≤ 16) */
  source_addresses?: string[];
  /** [2b-3] read-only */
  source_address_conflicts?: { address: string; device_id: number; device_name: string }[];
  /** [2b-3] read-only */
  event_sensor_optout?: EventSensorType[];
  /** [3] config backup */
  ssh_credentials?: SshCredentials | null;
  effective_ssh_source?: 'device' | 'group' | 'none';
  effective_ssh_group_id?: number | null;
  config_backup?: BackupMode;
  config_backup_driver?: string | null;
  /** [3] new-device alerts: ifIndexes excluded from detection */
  newdev_excluded_ports?: number[];
  /** [if-noise] */
  event_noise?: EventNoiseOverride;
  effective_event_noise?: EffectiveEventNoise | null;
  /** [grouping] */
  alert_grouping?: AlertGroupingOverride;
  effective_alert_grouping?: EffectiveAlertGrouping | null;
  /** [grouping] the accepting incident, else the newest active one */
  active_device_incident?: DeviceIncidentRef | null;
  created_at: string;
  updated_at: string;
  /** [infra-S7] NL-V 5: on a PATCH response (a move); absent elsewhere */
  warnings?: MoveWarning[];
} & NodeCredentialRefs;

// ---------------------------------------------------------------------------
// [profiles] Connection profiles (api.md § Connection profiles)

export type CredentialKind = 'snmp' | 'ssh';
export const CREDENTIAL_KINDS: CredentialKind[] = ['snmp', 'ssh'];
export type CredentialMode = 'inherit' | 'profile' | 'manual';
export const CREDENTIAL_MODES: CredentialMode[] = ['inherit', 'profile', 'manual'];

/** Where the effective value of one kind comes from. */
export type CredentialOrigin = {
  /** self = this group/device decides itself; default = built-in SNMP default; none = no SSH */
  source: 'self' | 'group' | 'default' | 'none';
  group_id: number | null;
  group_name: string | null;
  mode: 'profile' | 'manual' | null;
  profile_id: number | null;
  profile_name: string | null;
};

/** Keys every Group and Device carries since 1.6.0. */
export type NodeCredentialRefs = {
  snmp_mode: CredentialMode;
  snmp_profile_id: number | null;
  snmp_profile_name: string | null;
  ssh_mode: CredentialMode;
  ssh_profile_id: number | null;
  ssh_profile_name: string | null;
  effective_snmp: CredentialOrigin;
  effective_ssh: CredentialOrigin;
  /** Q2: `true` only in mode `profile` when earlier manual data is kept dormant */
  snmp_has_saved_manual: boolean;
  ssh_has_saved_manual: boolean;
};

export type ProfileUsageCounts = {
  groups: number;
  devices: number;
  discovery_profiles: number;
  /** devices whose effective credentials come from it (direct or inherited) */
  devices_effective: number;
};

type ConnectionProfileBase = {
  id: number;
  name: string;
  description: string;
  usage: ProfileUsageCounts;
  created_at: string;
  updated_at: string;
  /** [idea-S9] present only when the profile signs in with a shared account (winrm/ldap/psrp/db) */
  account_id?: number;
};
export type ConnectionProfile =
  | (ConnectionProfileBase & { kind: 'snmp'; credentials: SnmpCredentials })
  | (ConnectionProfileBase & { kind: 'ssh'; credentials: SshCredentials });

export type ProfileUsage = {
  groups: { id: number; name: string; path: string[] }[];
  devices: { id: number; name: string; host: string; group_id: number; group_name: string }[];
  discovery_profiles: { id: number; name: string }[];
  devices_effective: number;
  truncated: boolean;
};

export type ProfileTestStep = {
  step: 'connect' | 'host_key' | 'auth' | 'prompt' | 'setup';
  ok: boolean;
  detail: string;
  ms: number;
};
export type ProfileTestResult =
  | {
      ok: true;
      kind: 'snmp';
      host: string;
      ms: number;
      version: SnmpVersion;
      sys_name: string | null;
      sys_descr: string | null;
      sys_object_id: string | null;
    }
  | {
      ok: true;
      kind: 'ssh';
      host: string;
      ms: number;
      steps: ProfileTestStep[];
      driver: string | null;
    };

/** [2b-2] */
export type InventoryMode = 'auto' | 'on' | 'off';
export const INVENTORY_MODES: InventoryMode[] = ['auto', 'on', 'off'];

export type SensorType =
  | 'ping'
  | 'snmp_system'
  | 'snmp_cpu'
  | 'snmp_memory'
  | 'snmp_interface'
  | 'http'
  | 'tcp_port'
  | 'dns'
  | 'snmp_custom' // [2a]
  | 'snmp_disk' // [2a]
  | 'snmp_walk_count' // [2b-2]
  | 'trap' // [2b-3] passive event sensors
  | 'syslog'
  | 'port_flap'
  | 'config_backup' // [3]
  | 'new_mac';
/** [2b-3] */
export type EventSensorType = 'trap' | 'syslog' | 'port_flap';
export const EVENT_SENSOR_TYPES: EventSensorType[] = ['trap', 'syslog', 'port_flap'];

export const SENSOR_TYPES: SensorType[] = [
  'ping',
  'snmp_system',
  'snmp_cpu',
  'snmp_memory',
  'snmp_interface',
  'http',
  'tcp_port',
  'dns',
  'snmp_custom',
  'snmp_disk',
  'snmp_walk_count',
  'trap',
  'syslog',
  'port_flap',
  'config_backup',
  'new_mac',
];

export type Channel = {
  key: string;
  unit: string;
  warning_min: number | null;
  warning_max: number | null;
  down_min: number | null;
  down_max: number | null;
  last_value: number | null;
  status: ChannelStatus;
};

export type ChannelThresholdInput = {
  key: string;
  warning_min?: number | null;
  warning_max?: number | null;
  down_min?: number | null;
  down_max?: number | null;
};

export type Sensor = {
  id: number;
  device_id: number;
  device_name: string;
  group_id: number;
  name: string;
  type: SensorType;
  config: Record<string, unknown>;
  interval_s: number;
  enabled: boolean;
  status: Status;
  status_message: string;
  /** ONTAP 9.12.1P5 round, finding 8: en / he of an infra sensor's message (null otherwise) */
  status_message_l10n?: L10n | null;
  /** [1.11 F] the stable code of a system message (api.md § [1.11 F] "Message codes") */
  status_message_code?: MessageCode | null;
  /** [1.10.0] owner item 3: GET /api/sensors/{id} only, while the message is a connection
   * failure (absent otherwise) */
  status_cause?: string;
  status_hints?: NetHint[];
  last_check_at: string | null;
  /**
   * [1.10.0] ש7: present (true) only while the sensor has not been checked within
   * `sensor_stuck_intervals` of its intervals; the status is unchanged (api.md § Poll robustness)
   */
  stuck?: true;
  /** [1.10.0] ש7: when it became stuck (present with `stuck`) */
  stuck_since?: string;
  /**
   * [1.10.0] ש7: GET /api/sensors/{id} only — the most recent check result that could not be
   * saved (the database was busy), present while newer than the last successful check
   */
  last_write_failed_at?: string;
  last_status_change_at: string | null;
  primary_channel: string;
  channels: Channel[];
  sort_order: number;
  /** [2b-1] */
  acknowledgement: Acknowledgement | null;
  in_maintenance: boolean;
  /** [1.3] how the sensor's status rolls up into the device status (absent on older servers = critical) */
  impact?: SensorImpact;
  /** [severity] the current problem's severity (null: no problem, or the feature is OFF) */
  severity?: Severity | null;
  /** [severity] overrides (null: the event rule / mapping decides) */
  severity_down?: Severity | null;
  severity_warning?: Severity | null;
  /** [if-noise] own overrides; the effective values (null where the server does not resolve them) */
  event_noise?: EventNoiseOverride;
  effective_event_noise?: EffectiveEventNoise | null;
  /** [grouping] the active device incident the sensor is a listed member of */
  device_incident_id?: number | null;
  /** [grouping] the held problem notification (earliest expected send) */
  pending_notification?: PendingNotification | null;
  /** [grouping] GET /api/sensors/{id} only: every held rule row */
  pending_notifications?: RulePendingNotification[];
  created_at: string;
  updated_at: string;
};

/** [1.3] critical: the device follows the sensor; warning: at most warning; none: ignored. */
export type SensorImpact = 'critical' | 'warning' | 'none';
export const SENSOR_IMPACTS: SensorImpact[] = ['critical', 'warning', 'none'];

export type EventKind =
  | 'status_change'
  | 'notification'
  | 'system'
  | 'discovery'
  | 'acknowledge' // [2b-1]
  | 'maintenance' // [2b-1]
  | 'notification_sent' // [2b-3]
  | 'port_change' // [2b-3]
  | 'config_change' // [3]
  | 'new_device'
  | 'sensor_flapping' // [if-noise] one row per flapping episode of a polled sensor
  | 'alert_grouped' // [grouping] absorbed into a device incident (no separate message)
  | 'notification_held' // [grouping] a problem notification is held (why, until when)
  | 'infra_vendor_event'; // [infra-S2] an event read from a storage array (EMS); offered as a filter only while `infra_storage` is ON
export const EVENT_KINDS: EventKind[] = [
  'status_change',
  'notification',
  'system',
  'discovery',
  'acknowledge',
  'maintenance',
  'notification_sent',
  'port_change',
  'config_change',
  'new_device',
  'sensor_flapping',
  'alert_grouped',
  'notification_held',
];

/** [if-noise] null = shown in the event log; the others are hidden by default */
export type EventNoise = 'pending' | 'debounced' | 'flapping';

export type NmEvent = {
  id: number;
  time: string;
  kind: EventKind;
  sensor_id: number | null;
  device_id: number | null;
  group_id: number | null;
  sensor_name: string | null;
  device_name: string | null;
  old_status: Status | null;
  new_status: Status | null;
  message: string;
  /**
   * [infra] the message in both languages where the server can say it so (today
   * `infra_attr_change`); null for every other event; absent on an older server
   */
  message_l10n?: L10n | null;
  /** [1.11 F] the stable code of a system text (absent for any other message) */
  message_code?: MessageCode | null;
  /** [2b-1] */
  in_maintenance: boolean;
  /** [severity] stored when written (null while the feature was OFF, and for most kinds) */
  severity?: Severity | null;
  /** [if-noise] why a status change is hidden from the log by default (null = shown) */
  noise?: EventNoise | null;
  /** [if-noise] sensor_flapping rows: changes in the episode, last change, when it settled */
  flap_count?: number | null;
  flap_last?: string | null;
  flap_end?: string | null;
  /** [grouping] alert_grouped, notification_held (window), incident messages and acks */
  incident_id?: number | null;
  /** [grouping] notification_held only */
  hold_reason?: HoldReason | null;
  hold_until?: string | null;
  cause_event_id?: number | null;
};

/** [if-noise] GET /api/events/noisy-sensors */
export type NoisySensor = {
  sensor_id: number;
  sensor_name: string;
  sensor_type: string;
  status: Status;
  device_id: number;
  device_name: string;
  changes: number;
  shown: number;
  hidden: number;
  last_change: string | null;
  flapping: boolean;
  /** [if-noise] the sensor's own overrides and what applies */
  event_noise?: EventNoiseOverride;
  effective_event_noise?: EffectiveEventNoise | null;
};
export type NoisySensorsResponse = { hours: number; total_changes: number; items: NoisySensor[] };

/** [if-noise] which port properties make a port important (settings important_port_criteria) */
export type ImportantCriterion = 'uplink' | 'lag' | 'trunk' | 'irf' | 'critical_sensor';
export const IMPORTANT_CRITERIA: ImportantCriterion[] = [
  'uplink',
  'lag',
  'trunk',
  'irf',
  'critical_sensor',
];

/**
 * [1.10.0] owner item 3: the plain cause of a connection failure (backend `util.netcause`) and
 * its "What to check" hints (the AWS hint shape: `{code, text, values}`; texts `net.cause.*` /
 * `net.hint.*`). Additive: absent on an older server.
 */
export type NetHint = { code: string; text: string; values: Record<string, string> };
export type NetCauseFields = { cause?: string | null; hints?: NetHint[] };

export type CheckResult = {
  ok: boolean;
  status: Status;
  message: string;
  duration_ms: number;
  checked_at: string;
  channels: { key: string; unit: string; value: number | null; status: ChannelStatus }[];
} & NetCauseFields;

/** GET /api/health/details (signed-in users / API tokens only). */
export type Health = {
  status: 'ok' | 'degraded';
  version: string;
  database: 'ok' | 'error';
  timescale: boolean;
  poller: 'running' | 'stopped';
  sensors_scheduled: number;
  uptime_s: number;
  /** [2b-3] */
  trgm?: boolean;
  ingest?: {
    trap: ReceiverState;
    syslog_udp: ReceiverState;
    syslog_tcp: ReceiverState;
    /** [3] */
    netflow?: ReceiverState;
    ipfix?: ReceiverState;
    sflow?: ReceiverState;
  };
  /** [3] */
  flows_rollup?: 'cagg' | 'table' | null;
  kerberos?: 'ready' | 'unavailable' | 'disabled' | 'error';
  /** [3b] */
  assistant?: AssistantState;
};

// Tree
export type TreeSensor = {
  id: number;
  name: string;
  type: SensorType;
  enabled: boolean;
  status: Status;
  status_message: string;
  status_message_l10n?: L10n | null; // finding 8 (infra sensors)
  status_message_code?: MessageCode | null; // [1.11 F]
  primary_channel: string;
  primary_value: number | null;
  primary_unit: string;
  last_check_at: string | null;
  /** [2b-1] */
  acknowledged: boolean;
  /** [grouping] */
  pending_notification?: PendingNotification | null;
};
export type TreeDevice = {
  id: number;
  name: string;
  host: string;
  enabled: boolean;
  status: Status;
  status_counts: StatusCounts;
  /** [2b-1] */
  in_maintenance: boolean;
  /** [2b-1] effective parent device */
  parent_device_id: number | null;
  sensors: TreeSensor[];
  /** [grouping] the device's accepting (else newest active) device incident */
  incident?: DeviceIncidentRef | null;
};
export type TreeGroup = {
  id: number;
  name: string;
  parent_id: number | null;
  status: Status;
  status_counts: StatusCounts;
  children: TreeGroup[];
  devices: TreeDevice[];
};
export type Tree = { groups: TreeGroup[] };
/** [tree-move] POST /api/tree/move */
export type TreeMoveInput = {
  device_ids: number[];
  group_ids: number[];
  /** null = the top level (groups only) */
  target_group_id: number | null;
};
/** [tree-move] POST /api/tree/move/preview: one side of an effect */
export type TreeMoveSide = {
  /** snmp: device | group | default; ssh: device | group | none; dependency: device | group | none */
  source: string;
  group_id: number | null;
  group_name: string | null;
  /** [profiles] snmp / ssh: the deciding node's profile (null when manual, default or none) */
  profile_id?: number | null;
  profile_name?: string | null;
  /** dependency only: the effective parent device */
  device_id?: number | null;
  device_name?: string | null;
};
export type TreeMoveEffect = {
  setting: 'snmp' | 'ssh' | 'dependency';
  before: TreeMoveSide;
  after: TreeMoveSide;
  devices: { id: number; name: string; snmp_sensors?: number }[];
};
export type TreeMovePreview = TreeMoveResult & {
  devices_affected: number;
  effects: TreeMoveEffect[];
};
export type TreeMoveResult = {
  target_group_id: number | null;
  moved: { device_ids: number[]; group_ids: number[] };
  skipped: { device_ids: number[]; group_ids: number[] };
  /** [infra-S7] NL-V 5 (always sent by the move; optional for older servers) */
  warnings?: MoveWarning[];
};

/** [infra-S7] NL-V 5: a moved device whose vhost check will not send its HTTP credential's login. */
export type MoveWarning = { code: 'vhost_credential_not_sent'; device_id: number; device: string };

// Sensor type definitions
export type ConfigFieldType =
  | 'int'
  | 'str'
  | 'bool'
  | 'enum'
  | 'int_list'
  | 'str_nullable'
  | 'int_nullable'
  | 'headers'
  | 'float' // [2a]
  | 'value_map'; // [2b-1]

export type ConfigField = {
  key: string;
  type: ConfigFieldType;
  required: boolean;
  default: unknown;
  min: number | null;
  max: number | null;
  options: string[] | null;
};

export type ChannelDef = {
  key: string;
  unit: string;
  warning_min: number | null;
  warning_max: number | null;
  down_min: number | null;
  down_max: number | null;
};

/** [1.3.1] a named enum value map (GET /api/sensor-types `value_maps`); texts per language */
export type NamedValueMap = {
  title: { en: string; he: string };
  codes: {
    value: string;
    status: 'up' | 'warning' | 'down';
    mib: string;
    text: { en: string; he: string };
  }[];
  /** text of a code the table does not know; `{code}` = the value */
  unknown: { en: string; he: string };
};

export type SensorTypeDef = {
  type: SensorType;
  requires_snmp: boolean;
  primary_channel: string;
  config_fields: ConfigField[];
  channels: ChannelDef[];
  /** [2b-3] event sensors: not polled, no run/test */
  passive?: boolean;
};

export type SnmpInterface = {
  if_index: number;
  name: string;
  descr: string;
  alias: string;
  type: number;
  speed_bps: number | null;
  admin_status: string;
  oper_status: string;
  mac: string | null;
  existing_sensor_id: number | null;
};

export type HistoryRange = '1h' | '24h' | '7d' | '30d';
export type HistoryPoint = { t: string; avg: number; min: number; max: number };
export type History = {
  sensor_id: number;
  from: string;
  to: string;
  bucket_s: number;
  channels: { key: string; unit: string; points: HistoryPoint[] }[];
};

export type Dashboard = {
  sensor_counts: StatusCounts;
  device_counts: StatusCounts;
  group_count: number;
  recent_events: NmEvent[];
  /** down/warning, not acknowledged (the first 20 only: use problem_count for the number) */
  problem_sensors: Sensor[];
  /** [1.8.1] exact number of down/warning sensors not acknowledged; older servers omit it */
  problem_count?: number;
  /** [2b-1] */
  acknowledged_sensors: Sensor[];
  acknowledged_count: number;
  unreachable_devices: UnreachableDevice[];
  maintenance: { active_window_ids: number[]; device_count: number };
  /** [severity] all current problems (acknowledged included); null while the feature is OFF */
  severity_counts?: SeverityCounts | null;
  severity_counts_unacknowledged?: SeverityCounts | null;
};

/** [2b-1] */
export type UnreachableDevice = {
  id: number;
  name: string;
  host: string;
  parent_device_id: number | null;
  parent_device_name: string | null;
};

export type EmailChannelConfig = {
  to: string[];
  /** [3] */ ack_link?: boolean;
  /** [3b] */ ai_note_email?: boolean;
};
/** [1.8.1] url and header values are write-only (responses: url null, url_set, url_host, names) */
export type WebhookChannelConfig = {
  url: null;
  url_set: boolean;
  url_host: string | null;
  /** header names; the values are never returned */
  headers: Record<string, null>;
  headers_set: boolean;
  verify_tls: boolean;
  timeout_s: number;
};
/** omitted / null url keeps the stored one; a null header value keeps that header's value */
export type WebhookChannelConfigInput = {
  url?: string | null;
  headers?: Record<string, string | null> | null;
  verify_tls?: boolean;
  timeout_s?: number;
};
/** [2a] */
export type TelegramChannelConfig = {
  bot_token: null;
  bot_token_set: boolean;
  chat_id: string;
  parse_mode: 'HTML' | null;
  disable_notification: boolean;
  /** [3] chat ack */
  ack_buttons?: boolean;
  ack_link?: boolean;
  /** [3b] /ask (feature ai_chat_ask) */
  ai_ask?: boolean;
};
/** Request form: bot_token is a real string (or omitted/null = keep). */
export type TelegramChannelConfigInput = {
  bot_token?: string | null;
  chat_id: string;
  parse_mode: 'HTML' | null;
  disable_notification: boolean;
  ack_buttons?: boolean;
  ack_link?: boolean;
  ai_ask?: boolean;
};
/** [2b-3] url is a write-only secret */
export type TeamsChannelConfig = {
  url: null;
  url_set: boolean;
  url_host: string | null;
  legacy: boolean;
  /** [3] */
  ack_link?: boolean;
};
export type TeamsChannelConfigInput = { url?: string | null; ack_link?: boolean };
export type NotificationType = 'email' | 'webhook' | 'telegram' | 'teams';
export const NOTIFICATION_TYPES: NotificationType[] = ['email', 'webhook', 'telegram', 'teams'];
export type NotificationChannel = {
  id: number;
  name: string;
  type: NotificationType;
  enabled: boolean;
  config: EmailChannelConfig | WebhookChannelConfig | TelegramChannelConfig | TeamsChannelConfig;
  created_at: string;
  updated_at: string;
  /** [notif-log] from the send log (absent on older servers) */
  last_sent_at?: string | null;
  last_failed_at?: string | null;
  last_error?: string | null;
};

/**
 * [1.8.0] Which sensors an alert rule covers. `all`: every sensor. `selected`: a sensor in
 * `sensor_ids`, or one that passes the filters: (no types, or its type listed) AND (no groups and
 * no devices, or under one of the groups at any depth, or on one of the devices); the filters
 * count only when at least one of types / groups / devices is set. Selected with everything empty
 * matches nothing.
 */
export type AlertRuleScopeMode = 'all' | 'selected';
export type AlertRuleScope = {
  mode: AlertRuleScopeMode;
  sensor_ids: number[];
  sensor_types: SensorType[];
  group_ids: number[];
  device_ids: number[];
};
/** [1.8.0] One sensor of a scope preview. */
export type ScopePreviewSensor = {
  sensor_id: number;
  sensor_name: string;
  sensor_type: SensorType;
  status: Status;
  device_id: number;
  device_name: string;
  group_id: number;
  group_name: string;
};
/** [1.8.0] POST /api/alert-rules/scope-preview */
export type ScopePreview = {
  matched_sensor_count: number;
  /** mode selected with every list empty */
  scope_empty: boolean;
  /** the first `limit` matches (default 50), by device name, sensor name */
  sensors: ScopePreviewSensor[];
  /** matched_sensor_count > sensors.length */
  truncated: boolean;
};

export type AlertRule = {
  id: number;
  name: string;
  /** [1.8.0] legacy: set only when the scope is exactly one sensor (else null) */
  sensor_id: number | null;
  sensor_name: string | null;
  /** [1.8.0] always sent by a 1.8.0 server (optional: a rule draft or an older server derive it
   * from sensor_id) */
  scope?: AlertRuleScope;
  /** [1.8.0] how many sensors the scope matches now */
  matched_sensor_count?: number;
  /** [1.8.0] mode selected with every list empty (its sensors / devices / groups were deleted) */
  scope_empty?: boolean;
  on_statuses: ('down' | 'warning' | 'up')[];
  delay_s: number;
  enabled: boolean;
  channel_ids: number[];
  /** [2b-1] */
  escalation_after_s: number | null;
  escalation_channel_ids: number[];
  repeat_every_s: number | null;
  /** [3b] AI note after the problem notification (feature ai_alert_notes) */
  ai_note?: boolean;
  /** [severity] the severities the rule applies to, in level order; [] = all */
  severities?: Severity[];
  /** [grouping] null = the global alert_grouping_mode */
  grouping_mode?: GroupingMode | null;
  created_at: string;
  updated_at: string;
};

/** [existing] existing problems when a rule is created or enabled (api.md § [existing]) */
export type ExistingAction = 'summary' | 'notify';
export type ExistingProblemsChannelEstimate = {
  channel_id: number;
  name: string;
  type: NotificationType;
  messages: number;
  incident_messages: number;
  individual_messages: number;
  silent_joins: number;
  already_notified: number;
};
export type ExistingProblemsDevice = {
  device_id: number;
  device_name: string;
  host: string;
  group_id: number;
  group_name: string;
  sensor_count: number;
  down: number;
  warning: number;
  grouped: boolean;
};
export type ExistingProblemsResult = {
  id: number;
  request_id: string;
  rule_id: number | null;
  rule_name: string;
  action: ExistingAction;
  state: 'running' | 'done';
  replayed: boolean;
  created_at: string | null;
  finished_at: string | null;
  actor: string;
  sensor_count: number;
  device_count: number;
  summary: {
    channels: { channel_id: number; name: string; type: NotificationType; ok: boolean }[];
  } | null;
  notify: {
    rows_created: number;
    messages: number;
    channels: ExistingProblemsChannelEstimate[];
    acknowledged: number;
    in_maintenance: number;
    flapping: number;
  } | null;
};
export type ExistingProblemsPreview = {
  rule_id: number | null;
  sensor_count: number;
  device_count: number;
  by_status: { down: number; warning: number };
  acknowledged: number;
  in_maintenance: number;
  flapping: number;
  already_handled: number;
  devices: Page<ExistingProblemsDevice>;
  flood_threshold: number;
  summary: {
    messages: number;
    channels: ExistingProblemsChannelEstimate[];
    listed_devices: number;
  };
  notify: {
    messages: number;
    max_per_channel: number;
    needs_flood_confirmation: boolean;
    channels: ExistingProblemsChannelEstimate[];
    incidents: number;
    individual_sensors: number;
    escalation: {
      after_s: number;
      messages: number;
      channels: ExistingProblemsChannelEstimate[];
    } | null;
    repeat_every_s: number | null;
  };
  last_action: ExistingProblemsResult | null;
};

export type SmtpSecurity = 'none' | 'starttls' | 'ssl';
export type SmtpSettings = {
  host: string;
  port: number;
  security: SmtpSecurity;
  username: string | null;
  password: null;
  password_set: boolean;
  from_address: string;
  from_name: string;
};
export type Settings = {
  smtp: SmtpSettings;
  retention_days: number;
  event_retention_days: number;
  default_interval_s: number;
  default_language: Language;
  public_base_url: string | null;
  /** [2b-1] IANA zone */
  timezone: string;
  /** [2b-1] 0 (off) or 5–1440 */
  topology_refresh_min: number;
  /** [2b-2] 0 (off) or 5–1440 */
  port_inventory_min: number;
  /** [2b-2] 1–1000 */
  uplink_mac_threshold: number;
  /** [2b-2] 1–365 */
  port_mac_retention_days: number;
  /** [2b-2] */
  reverse_dns: boolean;
  /** [1.4.1] webhook / Teams / HTTP-sensor targets on this server (loopback) are allowed */
  egress_allow_loopback?: boolean;
  /**
   * [1.8.1] set when the upgrade (migration 0028) turned
   * egress_allow_loopback on because these targets are on this server; null / absent otherwise,
   * and cleared once an admin saves egress_allow_loopback. Read-only.
   */
  egress_allow_loopback_auto?: EgressLoopbackAuto | null;
  /** [1.4.1] absolute lifetime of a login session, hours (1–720; AD / OIDC: at most 12) */
  session_max_age_h?: number;
  /** [1.4.1] failed logins per client address in 5 minutes, all user names; 0 = off */
  login_ip_max_failures?: number;
  /** [1.8.1] failed logins per user name (any address) in 15 min before the slowdown; 0 = off */
  login_user_slowdown_after?: number;
  /** [1.4.1] origins that may embed the app in a frame, besides the app itself */
  frame_ancestors?: string[];
  /** [ws-burst] frames waiting for one socket before the server sends `resync` (100–100000) */
  ws_queue_max_frames?: number;
  /** [ws-burst] a send without progress for this long closes the socket, s (5–600) */
  ws_send_timeout_s?: number;
  /** [1.10.0] ש7 poll robustness (api.md § [1.10.0] Poll robustness; protections ON) */
  poll_write_timeouts_enabled?: boolean;
  /** a check's database write waits at most this long for a lock, ms (100–600 000) */
  poll_write_lock_timeout_ms?: number;
  /** longest one statement of a check's write, s (1–3600) */
  poll_write_statement_timeout_s?: number;
  poll_stuck_watch_enabled?: boolean;
  /** time beyond a check's timeout before its run counts as not finishing, s (0–86 400) */
  poll_stuck_margin_s?: number;
  /** a sensor not checked for this many intervals shows as stuck; 0 = off (0, 2–1000) */
  sensor_stuck_intervals?: number;
  /** [1.10.0] at most one "could not be saved" event per sensor per this many s (60–86 400) */
  poll_write_failure_event_every_s?: number;
  /** [1.10.0] assistant flow tools: rows per answer; a larger `limit` is cut (1–1000, 25) */
  assistant_flow_rows_max?: number;
  /** [1.10.0] flow_requests_replies windows per list (1–1000, 25) */
  assistant_flow_windows_max?: number;
  /** [1.10.0] flow_filter_check errors listed (1–100, 10) */
  assistant_flow_filter_errors_max?: number;
  /** [1.10.0] flow_filter_check candidates per ambiguous name (1–100, 10) */
  assistant_flow_candidates_max?: number;
  /** [1.10.0] flow_filter_check values / labels / ids per term or name (1–1000, 20) */
  assistant_flow_resolved_items_max?: number;
  /** [1.10.0] a Roles Anywhere certificate is "expiring" this many days before its end (1–365, 30) */
  aws_cert_expiring_days?: number;
  /** [1.10.0] AWS: connect timeout, s (1–120, 10) */
  aws_http_connect_timeout_s?: number;
  /** [1.10.0] AWS: one non-streamed request, s (5–900, 90) */
  aws_http_timeout_s?: number;
  /** [1.10.0] AWS: first part of a streamed answer, s (5–900, 60) */
  aws_stream_first_event_timeout_s?: number;
  /** [1.10.0] AWS: silence inside a stream / S3 download, s (5–900, 30) */
  aws_stream_idle_timeout_s?: number;
  /** [1.10.0] instance / container credential endpoint, s (1–30, 2) */
  aws_metadata_timeout_s?: number;
  /** [if-noise] sensor event debounce (ON by default) */
  sensor_event_debounce_enabled?: boolean;
  /** [if-noise] 1–10: a change back within (polls + ½) intervals leaves no event row */
  sensor_event_debounce_polls?: number;
  /** [if-noise] 0–3600 s: minimum hold time */
  sensor_event_debounce_min_s?: number;
  /** [if-noise] flapping sensors' changes collapse into one row (ON by default) */
  sensor_event_flap_enabled?: boolean;
  /** [if-noise] what makes a port important */
  important_port_criteria?: ImportantCriterion[];
  /** [if-noise] RE2 pattern on the port description (ifAlias); "" = off */
  important_port_description_pattern?: string;
  /** [grouping] per-device alert grouping (ON by default) */
  alert_grouping_enabled?: boolean;
  /** [grouping] N: 2–50 */
  alert_grouping_min_sensors?: number;
  /** [grouping] W: 0–300 s (0 = no wait) */
  alert_grouping_window_s?: number;
  /** [grouping] A: 0–720 h (0 = no limit) */
  alert_grouping_join_max_age_h?: number;
  /** [grouping] mode of rules without their own grouping_mode */
  alert_grouping_mode?: GroupingMode;
  /** [grouping] write notification_held events (ON by default) */
  alert_hold_events_enabled?: boolean;
  /** [1.10.0] owner item 8: check for a new version (OFF by default: no request while OFF) */
  update_check_enabled?: boolean;
  /** [1.10.0] hours between two checks (24–720, default 24) */
  update_check_interval_h?: number;
  /** [1.10.0] where the latest release is read (https; default the public repository) */
  update_check_url?: string;
  /** [1.10.0] characters of the release notes kept for the banner (500–100 000, 4000) */
  update_check_notes_max_chars?: number;
  /** [1.10.0] one check, s (5–300, 20) */
  update_check_timeout_s?: number;
  /** [1.10.0] connecting to the release server, s (1–120, 10) */
  update_check_connect_timeout_s?: number;
} & Partial<Settings2b3> &
  Partial<Settings3> &
  Partial<Settings3b>;
export type SettingsInput = Partial<
  Omit<Settings, 'smtp' | 'trap_communities' | 'trap_v3_users' | 'ldap' | 'trap_communities_count'>
> & {
  smtp?: Partial<Omit<SmtpSettings, 'password' | 'password_set'>> & { password?: string | null };
  /** [2b-3] omitted/null keep, a list (also []) replaces */
  trap_communities?: string[] | null;
  trap_v3_users?: TrapV3UserInput[];
  ldap?: LdapSettingsInput;
};

export type TestResult = { ok: boolean; message: string };

// WebSocket
export type WsMessage =
  | { type: 'hello'; ts: string; data: { user: User; version: string; timescale: boolean } }
  | {
      type: 'sensor.update';
      ts: string;
      data: {
        id: number;
        device_id: number;
        status: Status;
        status_message: string;
        status_message_l10n?: L10n | null; // finding 8 (infra sensors)
        status_message_code?: MessageCode | null; // [1.11 F]
        last_check_at: string | null;
        status_changed: boolean;
        channels: { key: string; value: number | null; status: ChannelStatus }[];
        /** [2b-1] */
        acknowledged?: boolean;
      };
    }
  | { type: 'event.created'; ts: string; data: NmEvent }
  /** [if-noise] a sensor_flapping row's count / end changed */
  | { type: 'event.updated'; ts: string; data: NmEvent }
  /** [severity] an active problem re-classified (mapping / override / impact / feature ON) */
  | {
      type: 'sensor.severity';
      ts: string;
      data: { id: number; device_id: number; severity: Severity | null };
    }
  | {
      type: 'device.status';
      ts: string;
      data: { id: number; status: Status; status_counts: StatusCounts };
    }
  | {
      type: 'group.status';
      ts: string;
      data: { id: number; status: Status; status_counts: StatusCounts };
    }
  | {
      type: 'config.changed';
      ts: string;
      data: {
        entity:
          | 'group'
          | 'device'
          | 'sensor'
          | 'alert_rule'
          | 'notification_channel'
          | 'discovery_profile'
          | 'maintenance_window' // [2b-1]
          | 'topology_link' // [2b-1]
          | 'event_rule' // [2b-3]
          | 'api_token' // [2b-3]
          | 'report' // [3]
          | 'kiosk_screen'
          | 'flow_exporter'
          | 'mac_allowlist'
          | 'config_backup'
          | 'connection_profile'; // [profiles]
        id: number;
        action: 'created' | 'updated' | 'deleted';
      };
    }
  | { type: 'discovery.progress'; ts: string; data: DiscoveryProgress }
  | { type: 'discovery.result'; ts: string; data: { scan_id: number; result: DiscoveryResult } }
  | { type: 'discovery.finished'; ts: string; data: DiscoveryFinished }
  | {
      type: 'sensor.ack';
      ts: string;
      data: { id: number; device_id: number; acknowledgement: Acknowledgement | null };
    }
  | {
      type: 'maintenance.changed';
      ts: string;
      data: {
        active_window_ids: number[];
        entered_device_ids: number[];
        left_device_ids: number[];
      };
    }
  | {
      type: 'topology.updated';
      ts: string;
      data: { reason: 'refresh' | 'link' | 'layout'; refresh_id: number | null };
    }
  | { type: 'topology.refresh'; ts: string; data: { refresh: TopologyRefresh } }
  | {
      type: 'ports.updated';
      ts: string;
      data: {
        device_id: number;
        ok: boolean;
        collected_at: string;
        /** [2b-2] the device collects ARP (absent on older servers) */
        arp_source?: boolean;
      };
    }
  | {
      type: 'templates.reloaded';
      ts: string;
      data: { loaded_at: string; count: number; error_count: number };
    }
  | { type: 'pong'; ts: string; data: Record<string, never> }
  // [ws-burst] frames were dropped for this socket: refetch everything shown
  | { type: 'resync'; ts: string; data: { reason: 'overflow'; dropped: number } }
  // [2b-3]
  | { type: 'subscribed'; ts: string; data: { topics: string[] } }
  | { type: 'syslog.batch'; ts: string; data: { items: SyslogMessage[]; skipped: number } }
  | {
      type: 'syslog.repeats';
      ts: string;
      data: { items: { id: number; repeat_count: number; last_seen: string }[] };
    }
  | { type: 'trap.batch'; ts: string; data: { items: Trap[]; skipped: number } }
  | { type: 'features.changed'; ts: string; data: { features: Features } }
  | { type: 'ingest.receiver'; ts: string; data: { receiver: ReceiverStatus } }
  // [3]
  | { type: 'config_backup.update'; ts: string; data: { device_id: number; status: BackupStatus } }
  | {
      type: 'config_backup.changed';
      ts: string;
      data: { device_id: number; version: ConfigVersion };
    }
  | { type: 'flows.exporter'; ts: string; data: { exporter: FlowExporter } }
  | {
      type: 'new_device.detected';
      ts: string;
      data: { items: KnownMac[]; summary_count: number };
    }
  | { type: 'report.run'; ts: string; data: { run: ReportRun } }
  | {
      type: 'chat_ack.poller';
      ts: string;
      data: { bot_username: string; state: 'polling' | 'error'; last_error: string | null };
    }
  // [3b]
  | {
      type: 'assistant.message';
      ts: string;
      data: { conversation_id: number; message_id: number; status: AssistantMessage['status'] };
    }
  | {
      type: 'assistant.state';
      ts: string;
      data: { state: AssistantState; error_code: string | null };
    }
  | { type: 'incident.update'; ts: string; data: { incident: Incident } }
  | { type: 'digest.ready'; ts: string; data: { day: string; status: string } }
  | { type: 'walk.update'; ts: string; data: { walk: SnmpWalk } }
  // [grouping]
  | { type: 'device_incident.updated'; ts: string; data: DeviceIncident }
  // [notif-log] send log rows were written (admins only)
  | { type: 'notification_log.created'; ts: string; data: NotificationLogCreated }
  | {
      type: 'sensor.pending';
      ts: string;
      data: { id: number; device_id: number; pending_notification: PendingNotification | null };
    }
  // [ops] My operations: sent only to the owner's sockets (api.md § [ops] WebSocket)
  | { type: 'operation.update'; ts: string; data: { id: number; operation: Operation } }
  | { type: 'operations.summary'; ts: string; data: { user_id: number; summary: OperationSummary } }
  | {
      type: 'operation.removed';
      ts: string;
      data: { ids: number[] | null; finished_before: string | null };
    }
  | {
      type: 'operations.seen';
      ts: string;
      data: { ids: number[] | null; finished_before: string | null };
    };

// ---------------------------------------------------------------------------
// [2a] Discovery, device templates, snmp storage

export type DeviceClass =
  'router' | 'switch' | 'access_point' | 'printer' | 'nas' | 'server' | 'workstation' | 'unknown';
export const DEVICE_CLASSES: DeviceClass[] = [
  'router',
  'switch',
  'access_point',
  'printer',
  'nas',
  'server',
  'workstation',
  'unknown',
];
export type ScanStatus = 'running' | 'completed' | 'cancelled' | 'failed';
export type L10n = { en: string; he: string };

export type ExtraV3Out = {
  v3_username: string;
  v3_security_level: SnmpSecurityLevel;
  v3_auth_protocol: SnmpAuthProtocol | null;
  v3_auth_key: null;
  v3_auth_key_set: boolean;
  v3_priv_protocol: SnmpPrivProtocol | null;
  v3_priv_key: null;
  v3_priv_key_set: boolean;
};

export type ScanOptions = {
  ping: boolean;
  ping_timeout_ms: number;
  snmp: boolean;
  snmp_port: number | null;
  snmp_timeout_s: number;
  extra_communities: null; // write-only list
  extra_communities_count: number;
  extra_v3: ExtraV3Out[];
  extra_v3_count: number;
  tcp: boolean;
  tcp_ports: number[];
  tcp_timeout_ms: number;
  dns: boolean;
  /** [2b-1] default true */
  fingerprint: boolean;
  /** [2b-1] 500–5000, default 2000 */
  fingerprint_timeout_ms: number;
  /** [profiles] SNMP connection profiles to try, in order (0–8) */
  snmp_profile_ids: number[];
  /** [profiles] opt-in SSH login check: SSH connection profiles (0–3), in order */
  ssh_profile_ids: number[];
  /** write-only (always null in responses) */
  ssh_credentials: null;
  ssh_credentials_set: boolean;
  ssh_username: string | null;
};

/** Request form: every key optional; secrets are real values. */
export type ExtraV3Input = {
  v3_username: string;
  v3_security_level: SnmpSecurityLevel;
  v3_auth_protocol: SnmpAuthProtocol | null;
  v3_auth_key: string | null;
  v3_priv_protocol: SnmpPrivProtocol | null;
  v3_priv_key: string | null;
};
export type ScanOptionsInput = Partial<{
  ping: boolean;
  ping_timeout_ms: number;
  snmp: boolean;
  snmp_port: number | null;
  snmp_timeout_s: number;
  extra_communities: string[] | null;
  extra_v3: ExtraV3Input[] | null;
  tcp: boolean;
  tcp_ports: number[];
  tcp_timeout_ms: number;
  dns: boolean;
  fingerprint: boolean;
  fingerprint_timeout_ms: number;
  /** [profiles] */
  snmp_profile_ids: number[];
  ssh_profile_ids: number[];
  /** omitted = keep / none; null = remove; object replaces (secret rules of [3]) */
  ssh_credentials: SshCredentialsInput | null;
}>;

export type DiscoveryProfile = {
  id: number;
  name: string;
  targets: string[];
  group_id: number;
  options: ScanOptions;
  schedule_enabled: boolean;
  schedule_every_hours: number;
  notify_new_hosts: boolean;
  notify_channel_ids: number[];
  last_run_at: string | null;
  next_run_at: string | null;
  last_scan_id: number | null;
  created_at: string;
  updated_at: string;
};

export type DiscoveryScan = {
  id: number;
  profile_id: number | null;
  profile_name: string | null;
  trigger: 'manual' | 'scheduled';
  status: ScanStatus;
  group_id: number | null;
  targets: string[];
  options: ScanOptions;
  total_hosts: number;
  scanned_hosts: number;
  found_hosts: number;
  new_hosts: number;
  error: string | null;
  created_by: string | null;
  started_at: string;
  finished_at: string | null;
};

export type DiscoveryResult = {
  id: number;
  scan_id: number;
  ip: string;
  hostname: string | null;
  mac: string | null;
  ping_ok: boolean;
  ping_rtt_ms: number | null;
  snmp_ok: boolean;
  snmp_version: SnmpVersion | null;
  /** [profiles] 'profile' = a profile of snmp_profile_ids answered */
  snmp_credential: 'group' | 'extra' | 'profile' | null;
  /** [profiles] the profile of the credential that answered (also for 'group'); current name */
  snmp_profile_id?: number | null;
  snmp_profile_name?: string | null;
  /** [profiles] opt-in SSH login check */
  ssh_attempted?: boolean;
  ssh_ok?: boolean;
  ssh_credential?: 'profile' | 'typed' | null;
  ssh_profile_id?: number | null;
  ssh_profile_name?: string | null;
  sys_name: string | null;
  sys_descr: string | null;
  sys_object_id: string | null;
  open_ports: number[];
  device_class: DeviceClass;
  vendor: string | null;
  suggested_template: string;
  existing_device_id: number | null;
  is_new: boolean;
  imported_device_id: number | null;
  /** [2b-1] */
  fingerprint: Fingerprint | null;
  model: string | null;
  classified_by: ClassifiedBy;
  confidence: Confidence;
};

export type DiscoveryProgress = {
  scan_id: number;
  status: ScanStatus;
  total_hosts: number;
  scanned_hosts: number;
  found_hosts: number;
  new_hosts: number;
};
export type DiscoveryFinished = DiscoveryProgress & { error: string | null };

export type ChannelOverride = {
  key: string;
  warning_min?: number | null;
  warning_max?: number | null;
  down_min?: number | null;
  down_max?: number | null;
};

export type TemplateEntry =
  | {
      kind: 'sensor';
      type: SensorType;
      name: L10n;
      config: Record<string, unknown>;
      channels: ChannelOverride[];
      interval_s: number | null;
      probe: boolean;
      /** [2b-2] */
      when?: TemplateFilter[];
      confidence?: Confidence | null;
      notes?: string;
    }
  | {
      kind: 'snmp_interfaces';
      oper_up_only: boolean;
      exclude_if_types: number[];
      include_name_regex: string | null;
      exclude_name_regex: string | null;
      max: number;
      channels: ChannelOverride[];
      /** [2b-2] */
      confidence?: Confidence | null;
      notes?: string;
    }
  | {
      kind: 'snmp_table';
      walk_oid: string;
      label_oid: string | null;
      label2_oid: string | null;
      percent_of_column: string | null;
      name: L10n;
      config: Record<string, unknown>;
      channels: ChannelOverride[];
      max: number;
      /** [2b-1] */
      skip_zero?: boolean;
      filters?: TemplateFilter[];
      interval_s?: number | null;
      /** [2b-2] */
      confidence?: Confidence | null;
      notes?: string;
    };

/** [2b-2] */
export type TemplateFilter = { oid: string; in: number[] | null; not_in: number[] | null };

export type TemplateMatchRule = {
  device_classes: DeviceClass[] | null;
  vendors: string[] | null;
  requires_snmp: boolean;
  any_open_ports: number[] | null;
  /** [2b-1] sysObjectID enterprise numbers (null = any) */
  enterprises?: number[] | null;
  /** [2b-2] */
  sys_object_id_prefixes?: string[] | null;
  sys_descr_regex?: string | null;
};
/** [2b-2] api.md name */
export type TemplateRule = TemplateMatchRule;

export type DeviceTemplate = {
  id: string;
  name: L10n;
  description: L10n;
  requires_snmp: boolean;
  priority: number;
  match: TemplateMatchRule[];
  entries: TemplateEntry[];
  /** [2b-2] (optional only so 2b-1 servers still render) */
  version?: number;
  verified?: boolean;
  verified_note?: string;
  vendor?: string | null;
  source?: TemplateSource;
  overrides_builtin?: boolean;
  file?: string;
  /** [template-switch] generic sensor types this template replaces (snmp_cpu, snmp_memory, …) */
  replaces?: SensorType[];
  /** [infra-F0] absent on a schema-1 template (a schema-2 list item is `ServiceTemplateListItem`) */
  schema?: 1;
  /** [1.11 H7] the templates it includes (present only when it includes some) */
  include?: string[];
  /** [1.11 H7] the whole tree it includes, depth-first */
  includes?: TemplateInclude[];
};

/** [1.11 H7] one template of a parent's include tree */
export type TemplateInclude = {
  id: string;
  name: L10n;
  /** the template that includes it */
  parent: string;
  depth: number;
  schema: 1 | 2;
};

/** [2b-2] */
export type TemplateSource = 'builtin' | 'user';
export type TemplateLoadError = {
  source: TemplateSource;
  file: string;
  template_id: string | null;
  path: string;
  message: string;
  /** [1.11 H7] the same message in both languages (include problems) */
  message_l10n?: L10n;
};
export type TemplateLibraryStatus = {
  loaded_at: string;
  builtin_count: number;
  user_count: number;
  /** ids of built-ins replaced by user files, sorted */
  overridden: string[];
  /** admins only, else "" */
  user_dir: string;
  /** admins only, else [] */
  errors: TemplateLoadError[];
};
/**
 * [infra-F0] A schema-2 (service) item of GET /api/device-templates: exactly `ServiceTemplateListItem`
 * (api.md) — a summary with NO `entries`, `match`, `priority` or `requires_snmp`. Listed only while its
 * `requires.feature` is ON. The infra keys are typed in api/infra.ts `ServiceTemplateInfo`.
 */
export type ServiceTemplateListItem = Pick<
  DeviceTemplate,
  | 'id'
  | 'name'
  | 'description'
  | 'version'
  | 'verified'
  | 'verified_note'
  | 'vendor'
  | 'source'
  | 'overrides_builtin'
  | 'file'
  | 'include'
  | 'includes'
> & { schema: 2 };
/** One item of GET /api/device-templates: a schema-1 template, or (infra areas ON) a service summary. */
export type DeviceTemplateListItem = DeviceTemplate | ServiceTemplateListItem;
/** A schema-1 template (the only kind "Apply template" can use; a service template is bound). */
export function isSchema1Template(t: DeviceTemplateListItem): t is DeviceTemplate {
  return (t as { schema?: unknown }).schema !== 2;
}
export type DeviceTemplatesResponse = {
  items: DeviceTemplateListItem[];
  library?: TemplateLibraryStatus;
};

export type SkipReason =
  'exists' | 'probe_failed' | 'snmp_error' | 'max_reached' | 'no_rows' | 'not_applicable'; // [2b-2]
/** [2b-2] api.md name */
export type TemplateSkipReason = SkipReason;
export const SKIP_REASONS: SkipReason[] = [
  'exists',
  'probe_failed',
  'snmp_error',
  'max_reached',
  'no_rows',
  'not_applicable',
];
export type SkippedSensor = { name: string; type: SensorType; reason: SkipReason; message: string };

/** [1.11 H7] one included template of an apply */
export type ApplyIncludeResult = {
  template_id: string;
  parent_template_id: string;
  link_id: number | null;
  /** child: linked under its parent; own: already linked on its own (kept as it is) */
  linked: 'root' | 'child' | 'own' | 'none';
  created: number;
  skipped: number;
};
export type ApplyTemplateResult = {
  device_id: number;
  template_id: string;
  /** [1.11 H7] `template_id`: the template of the tree that made it (a parent's apply) */
  created: { sensor_id: number; name: string; type: SensorType; template_id?: string }[];
  skipped: SkippedSensor[];
  /** [1.11 H7] the included templates (a parent's apply only) */
  includes?: ApplyIncludeResult[];
  /** [1.3] interface sensors removed (remove_unselected_interfaces) */
  removed?: { sensor_id: number; name: string }[];
  /** [template-switch] sensors this template replaces, deleted (remove_sensor_ids) */
  replaced?: { sensor_id: number; name: string; type: SensorType }[];
};

/** [1.3] which interfaces an `snmp_interfaces` entry creates sensors for */
export type ApplyInterfacesMode = 'important' | 'none' | 'all';
export type ApplyTemplateRequest = {
  template_id: string;
  interfaces?: ApplyInterfacesMode | number[];
  remove_unselected_interfaces?: boolean;
  /** [template-switch] ids from GET …/apply-template/replaces */
  remove_sensor_ids?: number[];
};
/** [template-switch] GET /api/devices/{id}/apply-template/replaces */
export type ReplaceReason = 'replaced' | 'other_template';
export type ReplaceCandidate = {
  sensor_id: number;
  name: string;
  type: SensorType;
  status: Status;
  status_message: string;
  status_message_code?: MessageCode | null; // [1.11 F]
  reason: ReplaceReason;
  from_template: string | null;
  failing: boolean;
};
export type ReplaceCandidatesResponse = { items: ReplaceCandidate[] };
/** [1.3.1] irf: an IRF physical port of a Comware IRF stack */
export type ApplyInterfaceReason = 'uplink' | 'lag' | 'trunk' | 'irf' | 'description' | 'marked';
export const APPLY_INTERFACE_REASONS: ApplyInterfaceReason[] = ['uplink', 'lag', 'trunk'];
export type ApplyInterface = {
  if_index: number;
  name: string;
  alias: string;
  oper_status: IfStatus | string;
  speed_bps: number | null;
  kind: PortKind | string;
  important: boolean;
  reasons: ApplyInterfaceReason[];
  has_sensor: boolean;
  sensor_id: number | null;
  /** [if-noise] from the port inventory; null / absent without it */
  mode?: 'access' | 'trunk' | null;
  pvid?: number | null;
  untagged_vlans?: number[] | null;
  tagged_vlans?: number[] | null;
  has_neighbor?: boolean | null;
};
export type ApplyInterfacesResponse = { items: ApplyInterface[]; inventory: 'ok' | 'missing' };

export type ImportItem = {
  result_id: number;
  template_id: string;
  name?: string | null;
  /** [profiles] true = store what answered; omitted / null / false = inherit from the group (1.6.0) */
  save_snmp?: boolean | null;
  /** [profiles] true = store the SSH login that worked; omitted / null / false = inherit */
  save_ssh?: boolean | null;
};
/** [profiles] GET /discovery/scans/{id}/inheritance: does inheriting from the group give the
 * credential that worked? (server-side comparison, never a secret) */
export type InheritVerdict = 'same' | 'differs' | null;
export type ScanInheritance = {
  group_id: number;
  snmp_origin: CredentialOrigin;
  ssh_origin: CredentialOrigin;
  items: { result_id: number; snmp: InheritVerdict; ssh: InheritVerdict }[];
};
export type ImportRequest = { group_id?: number | null; items: ImportItem[] };
export type ImportErrorCode = 'not_found' | 'device_exists' | 'internal_error';
export type ImportResponse = {
  created: {
    result_id: number;
    device_id: number;
    device_name: string;
    template_id: string;
    sensors_created: number;
    sensors_skipped: SkippedSensor[];
    /** [profiles] null when SNMP did not answer */
    snmp_mode?: CredentialMode | null;
    snmp_profile_id?: number | null;
    ssh_mode?: CredentialMode | null;
    ssh_profile_id?: number | null;
  }[];
  errors: { result_id: number; code: ImportErrorCode; message: string; device_id: number | null }[];
  /** [infra-S7] NL-V 5 (always sent; [] today: new devices have no binding yet) */
  warnings?: MoveWarning[];
};

export type StorageType =
  'ram' | 'virtual_memory' | 'fixed_disk' | 'removable_disk' | 'network_disk' | 'flash' | 'other';
export type SnmpStorage = {
  index: number;
  descr: string;
  type: StorageType;
  size_bytes: number | null;
  used_bytes: number | null;
  existing_sensor_id: number | null;
};

// ---------------------------------------------------------------------------
// [2b-1] Dependencies, maintenance, acknowledge, fingerprinting, topology

export type Acknowledgement = {
  /** username snapshot */
  by: string | null;
  at: string;
  comment: string;
  status: 'down' | 'warning';
};

/** [infra-S1] `infra`: each VM follows its current host (offered while infra_virtualization is ON) */
export type DependencyMode = 'inherit' | 'none' | 'device' | 'infra';
export const DEPENDENCY_MODES: DependencyMode[] = ['inherit', 'none', 'device'];
export type Dependency = {
  mode: DependencyMode;
  device_id: number | null;
  device_name: string | null;
  sensor_id: number | null;
  sensor_name: string | null;
};
/** Request form of a dependency. */
export type DependencyInput = {
  mode: DependencyMode;
  device_id: number | null;
  sensor_id: number | null;
};
export type EffectiveDependency = {
  device_id: number;
  device_name: string;
  /** the resolved dependency sensor (null = whole device) */
  sensor_id: number | null;
  sensor_name: string | null;
  /** [infra-S1] `infra`: the VM's current host */
  source: 'device' | 'group' | 'infra';
  /** set when source = group */
  group_id: number | null;
  parent_down: boolean;
};
export type MaintenanceRef = { window_id: number; name: string; ends_at: string };

export type Confidence = 'high' | 'medium' | 'low';
export const CONFIDENCES: Confidence[] = ['high', 'medium', 'low'];
export type ClassifiedBy = 'snmp' | 'fingerprint' | 'ports' | 'none';
export const CLASSIFIED_BY: ClassifiedBy[] = ['snmp', 'fingerprint', 'ports', 'none'];

export type FingerprintHttp = {
  port: number;
  scheme: 'http' | 'https';
  status: number | null;
  title: string | null;
  server: string | null;
  realm: string | null;
  markers: string[];
  redirects: number;
  error: string | null;
};
export type Fingerprint = {
  http: FingerprintHttp[];
  ssh: { port: number; banner: string | null } | null;
  telnet: { port: number; banner: string | null } | null;
};
export type DeviceIdentity = {
  device_class: DeviceClass;
  vendor: string | null;
  model: string | null;
  confidence: Confidence;
  classified_by: ClassifiedBy;
  suggested_template: string;
  snmp_ok: boolean;
  sys_object_id: string | null;
  sys_descr: string | null;
  open_ports: number[];
  fingerprint: Fingerprint | null;
  identified_at: string;
};

export type MaintenanceScope = 'global' | 'group' | 'device';
export const MAINTENANCE_SCOPES: MaintenanceScope[] = ['global', 'group', 'device'];
export type MaintenanceKind = 'once' | 'weekly';
export type MaintenanceWindow = {
  id: number;
  name: string;
  enabled: boolean;
  scope: MaintenanceScope;
  group_id: number | null;
  group_name: string | null;
  device_id: number | null;
  device_name: string | null;
  kind: MaintenanceKind;
  /** once */
  starts_at: string | null;
  ends_at: string | null;
  /** weekly: ISO 1=Mon..7=Sun */
  weekdays: number[] | null;
  /** weekly: "HH:MM" local (settings.timezone) */
  start_time: string | null;
  /** weekly */
  duration_min: number | null;
  /** settings.timezone, informational */
  timezone: string;
  comment: string;
  active_now: boolean;
  /** current occurrence if active, else next; null = none left */
  occurrence_start: string | null;
  occurrence_end: string | null;
  created_by: string | null;
  created_at: string;
  updated_at: string;
};
export type MaintenanceWindowInput = {
  name?: string;
  enabled?: boolean;
  scope?: MaintenanceScope;
  group_id?: number | null;
  device_id?: number | null;
  kind?: MaintenanceKind;
  starts_at?: string | null;
  ends_at?: string | null;
  weekdays?: number[] | null;
  start_time?: string | null;
  duration_min?: number | null;
  comment?: string;
};
export type Occurrence = { start: string; end: string };
export type MaintenanceActive = {
  now: string;
  windows: MaintenanceWindow[];
  /** devices currently covered */
  device_ids: number[];
};

export type TopologyDeviceNode = {
  key: string;
  kind: 'device';
  device_id: number;
  name: string;
  host: string;
  group_id: number;
  status: Status;
  in_maintenance: boolean;
  /** from identity */
  device_class: DeviceClass | null;
  x: number | null;
  y: number | null;
  in_filter: boolean;
};
export type TopologyNeighborNode = {
  key: string;
  kind: 'neighbor';
  neighbor_id: number;
  /** sys_name, else chassis id */
  name: string;
  chassis_id: string;
  mgmt_address: string | null;
  sys_descr: string | null;
  x: number | null;
  y: number | null;
  in_filter: true;
};
export type TopologyNode = TopologyDeviceNode | TopologyNeighborNode;
export type LinkEnd = {
  node: string;
  device_id: number | null;
  neighbor_id: number | null;
  if_index: number | null;
  port: string;
  /** snmp_interface sensor of that device with this if_index */
  sensor_id: number | null;
  sensor_status: Status | null;
  /** last oper_status channel value (1 = up) */
  oper_status: number | null;
  in_bps: number | null;
  out_bps: number | null;
  in_util_pct: number | null;
  out_util_pct: number | null;
};
export type LinkSource = 'lldp' | 'cdp' | 'manual';
export const LINK_SOURCES: LinkSource[] = ['lldp', 'cdp', 'manual'];
export type TopologyLink = {
  id: number;
  source: LinkSource;
  a: LinkEnd;
  b: LinkEnd;
  stale: boolean;
  missed_refreshes: number;
  first_seen: string;
  last_seen: string;
};
export type TopologyRefreshStatus = 'running' | 'completed' | 'failed';
export type TopologyRefresh = {
  id: number;
  trigger: 'manual' | 'scheduled';
  status: TopologyRefreshStatus;
  started_at: string;
  finished_at: string | null;
  devices_total: number;
  devices_ok: number;
  devices_failed: number;
  links_found: number;
  error: string | null;
};
export type TopologyGraph = {
  nodes: TopologyNode[];
  links: TopologyLink[];
  last_refresh: TopologyRefresh | null;
  refresh_running: boolean;
};
export type TopologyLinkInput = {
  a_device_id: number;
  a_if_index: number | null;
  a_port?: string;
  b_device_id: number | null;
  b_neighbor_id: number | null;
  b_if_index: number | null;
  b_port?: string;
};
export type LayoutPosition = { node: string; x: number; y: number };
export type DependencySuggestion = {
  device_id: number;
  device_name: string;
  suggested_parent_id: number | null;
  suggested_parent_name: string | null;
  current: Dependency;
  effective_parent_id: number | null;
  hops: number;
};
export type DependencySuggestions = {
  root_device_id: number | null;
  items: DependencySuggestion[];
};
export type DependencyBulkItem = { device_id: number; dependency: DependencyInput };

// ---------------------------------------------------------------------------
// [2b-2] Switch ports view, MAC/IP search

export type PortKind = 'physical' | 'lag' | 'vlan' | 'mgmt' | 'other';
export const PORT_KINDS: PortKind[] = ['physical', 'lag', 'vlan', 'mgmt', 'other'];
export type PortState = 'up' | 'down' | 'admin_down' | 'absent';
export const PORT_STATES: PortState[] = ['up', 'down', 'admin_down', 'absent'];
/**
 * [premium] The device type behind a port (docs/api.md "Premium UI additions"); null = no link
 * or nothing learned. Servers before premium sent "none" | "client" | "ap" | "switch":
 * lib/ports.ts portDeviceKind() maps those too.
 */
export type ConnectedKind =
  'computer' | 'phone' | 'ap' | 'printer' | 'camera' | 'server' | 'switch' | 'router' | 'unknown';
export const CONNECTED_KINDS: ConnectedKind[] = [
  'computer',
  'phone',
  'ap',
  'printer',
  'camera',
  'server',
  'switch',
  'router',
  'unknown',
];
export type LegacyConnectedKind = 'none' | 'client';
export type ConnectedKindSource = 'lldp' | 'cdp' | 'oui' | 'manual';
export type IfStatus =
  'up' | 'down' | 'testing' | 'unknown' | 'dormant' | 'notPresent' | 'lowerLayerDown';
export const IF_STATUSES: IfStatus[] = [
  'up',
  'down',
  'testing',
  'unknown',
  'dormant',
  'notPresent',
  'lowerLayerDown',
];
export type SourceState = 'ok' | 'empty' | 'error' | 'skipped' | 'unmapped';
export const SOURCE_STATES: SourceState[] = ['ok', 'empty', 'error', 'skipped', 'unmapped'];
export type PoeDetection =
  'disabled' | 'searching' | 'delivering' | 'fault' | 'test' | 'other_fault';
export const POE_DETECTIONS: PoeDetection[] = [
  'disabled',
  'searching',
  'delivering',
  'fault',
  'test',
  'other_fault',
];
export type AlertReason = 'sensor' | 'errors' | 'poe_fault';
export const ALERT_REASONS: AlertReason[] = ['sensor', 'errors', 'poe_fault'];

export type PortPoe = {
  admin_enabled: boolean | null;
  detection: PoeDetection | null;
  /** 0–4 */
  power_class: number | null;
  /** null on every device in 2b-2 (no vendor column yet) */
  power_w: number | null;
};

export type PortMac = {
  /** "aa:bb:cc:dd:ee:ff" */
  mac: string;
  vlan: number | null;
  vendor: string | null;
  locally_administered: boolean;
  /** newest (may be a last-known, non-present one; then ips = []) */
  ip: string | null;
  ips: string[];
  /** reverse DNS of ip */
  hostname: string | null;
  /** a monitored device whose host equals ip */
  device_id: number | null;
  device_name: string | null;
  first_seen: string;
  last_seen: string;
  /** [2b-3] learned on the port's LAG */
  via_lag?: boolean;
};

export type PortNeighbor = {
  link_id: number;
  source: 'lldp' | 'cdp' | 'manual';
  kind: 'device' | 'neighbor';
  device_id: number | null;
  neighbor_id: number | null;
  /** device name, else neighbour sys_name, else chassis id */
  name: string;
  /** the remote port text */
  port: string;
  device_class: DeviceClass | null;
  status: Status | null;
  mgmt_address: string | null;
};

export type Port = {
  if_index: number;
  name: string;
  descr: string;
  alias: string;
  kind: PortKind;
  if_type: number | null;
  admin_status: IfStatus;
  oper_status: IfStatus;
  state: PortState;
  alert: boolean;
  alert_reasons: AlertReason[];
  speed_bps: number | null;
  duplex: 'full' | 'half' | 'unknown' | null;
  mac: string | null;
  last_change_at: string | null;
  pvid: number | null;
  mode: 'access' | 'trunk' | null;
  untagged_vlans: number[];
  tagged_vlans: number[];
  /** null = no PoE row for this port */
  poe: PortPoe | null;
  in_bps: number | null;
  out_bps: number | null;
  in_errors_delta: number | null;
  out_errors_delta: number | null;
  is_uplink: boolean;
  uplink_reason: 'neighbor' | 'mac_count' | null;
  connected_kind: ConnectedKind | LegacyConnectedKind | null;
  /** [premium] what the kind was derived from (absent on older servers) */
  connected_kind_source?: ConnectedKindSource | null;
  /** [premium] the stored manual choice ("manual" marker, chooser preselection) */
  connected_kind_override?: ConnectedKind | null;
  trunk: boolean;
  /** primary neighbour */
  neighbor: PortNeighbor | null;
  mac_count: number;
  /** null for uplinks */
  first_mac: PortMac | null;
  /** all present MACs; [] for uplinks (count only) */
  macs: PortMac[];
  sensor_id: number | null;
  sensor_status: Status | null;
  collected_at: string;
  /** [2b-3] LAG membership (null/[]/false while the `lag` feature is off) */
  lag?: { if_index: number; name: string; attached: boolean | null } | null;
  lag_members?: number[];
  vlans_from_lag?: boolean;
  /** [1.3.1] IRF port (1/2) of an IRF physical port, else null */
  irf_port?: number | null;
  /** [1.3] connected end devices (first = the most likely one) */
  connected?: { count: number; first: PortConnectedHost | null };
  /** [1.3] LLDP/CDP neighbour name and management address (null = none) */
  neighbor_name?: string | null;
  neighbor_mgmt_address?: string | null;
  /** [1.3] the port counts as important (link-down alerts, template defaults) and why */
  important?: boolean;
  important_reasons?: ApplyInterfaceReason[];
  /** [if-noise] the user's explicit choice (null = the criteria; absent on older servers) */
  importance_override?: boolean | null;
};

/** [1.3] */
export type PortConnectedHost = {
  mac: string;
  ip: string | null;
  hostname: string | null;
  vendor: string | null;
  device_id: number | null;
  device_name: string | null;
};

export type PortDetail = Port & {
  /** all non-stale neighbours of the port */
  neighbors: PortNeighbor[];
  /** true when is_uplink and include_uplink_macs was not set */
  macs_hidden: boolean;
  /** the full linked sensor (channels with last values) */
  sensor: Sensor | null;
};

export type HealthCategory = 'cpu' | 'memory' | 'temperature' | 'poe' | 'psu' | 'fan';
export const HEALTH_CATEGORIES: HealthCategory[] = [
  'cpu',
  'memory',
  'temperature',
  'poe',
  'psu',
  'fan',
];
export type HealthItem = {
  category: HealthCategory;
  status: Status;
  value: number | null;
  unit: string;
  text: string;
  sensor_ids: number[];
  primary_sensor_id: number;
};

export type PortInventoryStatus = {
  last_run_at: string | null;
  last_ok_at: string | null;
  duration_ms: number | null;
  error: string | null;
  running: boolean;
  next_run_at: string | null;
  sources: {
    if_xtable: SourceState;
    duplex: SourceState;
    bridge: SourceState;
    vlans: SourceState;
    fdb: SourceState;
    poe: SourceState;
    arp: SourceState;
    /** [2b-3] */
    lag?: SourceState;
    /** [1.3.1] IRF physical ports (HH3C-STACK-MIB) */
    irf?: SourceState;
  };
  /** [2b-3] */
  lag_mib?: 'ieee8023' | 'if_stack' | 'both' | null;
  fdb_mib: 'q_bridge' | 'bridge' | null;
  vlan_mib: 'static' | 'current' | null;
  ports: number;
  macs: number;
  arp_entries: number;
  /** devices currently collecting ARP (global; 0 → no IPs anywhere) */
  arp_sources: number;
};

export type DevicePorts = {
  device_id: number;
  ports_effective: boolean;
  arp_effective: boolean;
  port_inventory: InventoryMode;
  arp_collect: InventoryMode;
  effective_class: DeviceClass;
  status: PortInventoryStatus;
  settings: { interval_min: number; uplink_mac_threshold: number };
  health: HealthItem[];
  ports: Port[];
  /** [1.11] settings kept for ports absent from the inventory now (they follow the port back by name) */
  remembered?: RememberedPort[];
};

/** [1.11] What is kept for a port not seen since an earlier inventory run. */
export type RememberedPort = {
  name: string;
  /** the ifIndex they are kept at; null = applied to no port until it is back */
  if_index: number | null;
  last_seen: string | null;
  connected_kind: string | null;
  important: boolean | null;
  links: number;
  conditions: number;
};

export type MacLocation = {
  mac: string;
  vendor: string | null;
  locally_administered: boolean;
  ip: string | null;
  ips: string[];
  hostname: string | null;
  device_id: number;
  device_name: string;
  device_host: string;
  if_index: number;
  port: string;
  port_alias: string;
  vlan: number | null;
  is_uplink: boolean;
  present: boolean;
  first_seen: string;
  last_seen: string;
  /** the most likely access port of this MAC (≤ 1 per MAC) */
  best: boolean;
  /** [2b-3] member port names when `port` is a LAG */
  lag_members?: string[];
};
export type ArpHit = {
  ip: string;
  mac: string;
  hostname: string | null;
  source_device_id: number;
  source_device_name: string;
  present: boolean;
  first_seen: string;
  last_seen: string;
};
export type MacSearchResult = {
  query: { mac: string | null; mac_prefix: string | null; ip: string | null };
  /** ≤ 200 */
  items: MacLocation[];
  /** ≤ 50 */
  arp: ArpHit[];
};

// ---------------------------------------------------------------------------
// [2b-3] Feature toggles, traps, syslog, event rules, ingest, LDAP, audit, timeline, tokens

export type FeatureName =
  | 'traps'
  | 'syslog'
  | 'event_alerts'
  | 'lag'
  | 'ldap'
  | 'audit'
  | 'timeline'
  | 'flapping'
  | 'siem_forwarding'
  // [3]
  | 'config_backup'
  | 'flows'
  | 'new_device_alerts'
  | 'sso_kerberos'
  | 'sso_oidc'
  | 'reports'
  | 'noc'
  | 'chat_ack'
  // [3b]
  | 'assistant'
  | 'ai_explain_alert'
  | 'ai_correlation'
  | 'ai_alert_notes'
  | 'ai_config_diff'
  | 'ai_syslog_digest'
  | 'ai_rule_drafts'
  | 'ai_template_drafts'
  | 'ai_knowledge'
  | 'ai_chat_ask'
  | 'ai_report_summary'
  // [severity]
  | 'alert_severity'
  // [1.10.0] VPC Flow Logs (network line)
  | 'cloud_traffic';
export const FEATURE_NAMES: FeatureName[] = [
  'traps',
  'syslog',
  'event_alerts',
  'flapping',
  'siem_forwarding',
  'lag',
  'ldap',
  'audit',
  'timeline',
  'config_backup',
  'flows',
  'new_device_alerts',
  'sso_kerberos',
  'sso_oidc',
  'reports',
  'noc',
  'chat_ack',
  // [3b]
  'assistant',
  'ai_explain_alert',
  'ai_correlation',
  'ai_alert_notes',
  'ai_config_diff',
  'ai_syslog_digest',
  'ai_rule_drafts',
  'ai_template_drafts',
  'ai_knowledge',
  'ai_chat_ask',
  'ai_report_summary',
  // [severity]
  'alert_severity',
  // [1.10.0]
  'cloud_traffic',
];
export type Features = Record<FeatureName, boolean>;

export type PublicSettings = {
  default_language: Language;
  timezone?: string;
  /** [2b-3] */
  features?: Partial<Features>;
  ldap?: { domain: string; netbios_domain: string } | null;
  /** [3] null while the feature is OFF */
  sso?: {
    kerberos: { auto_login: boolean } | null;
    oidc: { button_label: string } | null;
  };
  /** [1.10.0 search, on-prem] present (true) only while the on-prem flow search is ON */
  flows_device_search?: boolean;
  /** [1.10.0 search, exposure] present (true) only while the Internet exposure view is ON */
  flows_exposure?: boolean;
};

export type ReceiverState = 'listening' | 'disabled' | 'error';

/** Cursor page (traps, syslog, timeline). */
export type CursorPage<T> = { items: T[]; next_cursor: string | null; limit: number };

export type TrapVarbind = {
  oid: string;
  name: string | null;
  type: string;
  value: string;
  display: string;
};
export type TrapVersion = 'v1' | 'v2c' | 'v3';
export type Trap = {
  id: number;
  time: string;
  source_ip: string;
  agent_addr: string | null;
  device_id: number | null;
  device_name: string | null;
  version: TrapVersion;
  pdu: 'trap' | 'inform';
  security_name: string | null;
  trap_oid: string;
  trap_name: string | null;
  uptime_ticks: number | null;
  summary: string;
  varbinds: TrapVarbind[];
  matched_rule_ids: number[];
};
export type TopSource = {
  device_id: number | null;
  device_name: string | null;
  source_ip: string;
  count: number;
};
export type TrapStats = {
  since: string;
  until: string;
  bucket_s: number;
  buckets: { t: string; count: number }[];
  total: number;
  top_sources: TopSource[];
  top_traps: { trap_oid: string; trap_name: string | null; count: number }[];
};

export type SyslogMessage = {
  id: number;
  time: string;
  device_time: string | null;
  source_ip: string;
  device_id: number | null;
  device_name: string | null;
  transport: 'udp' | 'tcp';
  format: 'rfc5424' | 'rfc3164' | 'raw';
  facility: number;
  severity: number;
  hostname: string;
  program: string;
  pid: string;
  msgid: string;
  structured_data: string | null;
  message: string;
  truncated: boolean;
  matched_rule_ids: number[];
  /** [syslog-protection] identical messages folded into this row (`time` = first seen) */
  repeat_count: number;
  last_seen: string | null;
};
export type SyslogStats = {
  since: string;
  until: string;
  bucket_s: number;
  /** counts: 8 entries, index = severity */
  buckets: { t: string; counts: number[] }[];
  /** messages (a deduplicated row counts its repeats) */
  total: number;
  /** [syslog-protection] stored rows */
  rows: number;
  by_severity: number[];
  top_sources: TopSource[];
  top_programs: { program: string; count: number }[];
};

export type IngestReceiverKind = 'trap' | 'syslog_udp' | 'syslog_tcp';
export type ReceiverStatus = {
  kind: IngestReceiverKind;
  port: number;
  enabled: boolean;
  state: ReceiverState;
  error: string | null;
  since: string | null;
};
export const DROP_REASONS = [
  'rate_limited',
  'queue_full',
  'too_large',
  'parse_error',
  'ignored_source',
  'unknown_source',
  'bad_community',
  'v3_auth',
  'unsupported',
  'db_error',
  // [syslog-protection] not stored on purpose
  'filter_rule',
  'source_rate_limit',
] as const;
export type DropReason = (typeof DROP_REASONS)[number];
export type IngestCounters = {
  received: number;
  stored: number;
  forwarded: number;
  /** [syslog-protection] folded into an earlier identical row / removed by "keep newest N" */
  deduplicated: number;
  pruned: number;
  dropped: Record<DropReason, number>;
};
/** [syslog-protection] per-source suppression counters (since counters_since) */
export type ProtectionSource = {
  source_ip: string;
  filter_rule: number;
  deduplicated: number;
  source_rate_limit: number;
  pruned: number;
  total: number;
};
export type SyslogProtectionStatus = {
  dedup_enabled: boolean;
  dedup_window_s: number;
  rate_limit_enabled: boolean;
  rate_limit_per_min: number;
  filter_rules: number;
  rule_hits: Record<string, number>;
  top_sources: ProtectionSource[];
  dedup_entries: number;
  rate_sources: number;
};
export type SyslogFilterAction = 'drop' | 'keep';
export type SyslogFilter = {
  id: number;
  name: string;
  enabled: boolean;
  position: number;
  sources: string[];
  device_ids: number[];
  devices: { id: number; name: string }[];
  program: string;
  program_match: 'exact' | 'prefix';
  msgid: string;
  severity_min: number | null;
  message_contains: string;
  action: SyslogFilterAction;
  keep_n: number;
  hits: number;
  last_hit_at: string | null;
  hits_since: string;
  created_at: string;
  updated_at: string;
};
export type SyslogFilterInput = Partial<
  Pick<
    SyslogFilter,
    | 'name'
    | 'enabled'
    | 'sources'
    | 'device_ids'
    | 'program'
    | 'program_match'
    | 'msgid'
    | 'severity_min'
    | 'message_contains'
    | 'action'
    | 'keep_n'
  >
>;
export type SyslogCleanupJob = {
  rule_id: number;
  rule_name: string;
  action: SyslogFilterAction;
  keep_n: number;
  state: 'running' | 'done' | 'failed' | 'cancelled';
  expected: number;
  deleted: number;
  until: string;
  started_at: string;
  finished_at: string | null;
  error: string | null;
};
export type SyslogCleanupPreview = {
  rule_id: number;
  action: SyslogFilterAction;
  keep_n: number;
  count: number;
  until: string;
  running: boolean;
};
export type TopTalker = {
  source_ip: string;
  device_id: number | null;
  device_name: string | null;
  program: string;
  severity: number;
  rows: number;
  messages: number;
  last_seen: string | null;
};
export type TopTalkers = {
  since: string;
  hours: number;
  total_rows: number;
  total_messages: number;
  items: TopTalker[];
};
export type ForwarderState = 'connected' | 'connecting' | 'idle' | 'error' | 'disabled';
export type ForwarderStatus = {
  id: string;
  name: string;
  state: ForwarderState;
  sent: number;
  dropped: number;
  errors: number;
  queue: number;
  last_error: string | null;
};
export type IngestStatus = {
  receivers: ReceiverStatus[];
  counters_since: string;
  counters: { trap: IngestCounters; syslog: IngestCounters };
  rate_per_min: { trap: number; syslog: number };
  queue: { trap: number; syslog: number; capacity: number };
  tcp_connections: number;
  nat_suspected: boolean;
  nat_address: string | null;
  v3_failures: {
    time: string;
    source_ip: string;
    engine_id: string;
    username: string;
    reason: string;
  }[];
  forwarders: ForwarderStatus[];
  trgm: boolean;
  timescale: boolean;
  syslog_protection: SyslogProtectionStatus;
  /** [1.8.1] the unknown-source policy and the senders it drops (optional: older servers) */
  unknown_sources?: IngestUnknownSources;
};
/** [1.8.1] dropped_senders / _24h as of the last flush (<= 10 s old); pending: noted since then */
export type IngestUnknownSources = {
  policy: 'store' | 'drop';
  dropped_senders: number;
  dropped_senders_24h: number;
  pending: number;
  max_senders: number;
  evicted: number;
};
export type UnknownSource = {
  source_ip: string;
  /** STORED messages without a device in the window */
  syslog_count: number;
  trap_count: number;
  /** [1.8.1] over stored and dropped messages */
  first_seen?: string;
  last_seen: string;
  last_hostname: string;
  ignored: boolean;
  /** [1.8.1] policy "drop": messages of this sender were dropped (sender recorded, never the content) */
  dropped?: boolean;
  dropped_syslog_count?: number;
  dropped_trap_count?: number;
};

export type EventRuleKind = 'trap' | 'syslog';
export type EventRuleAction = 'warning' | 'down' | 'ignore' | 'config_backup'; // [3] config_backup
export const EVENT_RULE_ACTIONS: EventRuleAction[] = ['warning', 'down', 'ignore', 'config_backup'];
/** [3] actions without key/clear fields (they never raise a condition) */
export function isPassiveAction(a: EventRuleAction): boolean {
  return a === 'ignore' || a === 'config_backup';
}
export type RuleScope = 'global' | 'group' | 'device';
export type VarbindOp = 'eq' | 'ne' | 'contains' | 'regex' | 'exists' | 'absent';
export const VARBIND_OPS: VarbindOp[] = ['eq', 'ne', 'contains', 'regex', 'exists', 'absent'];
export type TrapMatch = {
  trap_oids: string[];
  varbinds: { oid: string; op: VarbindOp; value: string | null }[];
  ports: 'any' | 'important';
};
export type SyslogMatch = {
  severity_max: number | null;
  facilities: number[];
  programs: string[];
  text: string | null;
  text_regex: boolean;
};
export type EventRule = {
  id: number;
  name: string;
  kind: EventRuleKind;
  enabled: boolean;
  builtin: string | null;
  priority: number;
  scope: RuleScope;
  group_id: number | null;
  device_id: number | null;
  scope_name: string | null;
  match: TrapMatch | SyslogMatch;
  action: EventRuleAction;
  key_varbind_oid: string | null;
  key_regex: string | null;
  clear_match: TrapMatch | SyslogMatch | null;
  clear_after_min: number | null;
  active_conditions: number;
  last_matched_at: string | null;
  /** [severity] only for action warning / down */
  severity?: Severity | null;
  created_at: string;
  updated_at: string;
};
export type EventRuleInput = {
  name?: string;
  kind?: EventRuleKind;
  enabled?: boolean;
  priority?: number;
  scope?: RuleScope;
  group_id?: number | null;
  device_id?: number | null;
  match?: TrapMatch | SyslogMatch;
  action?: EventRuleAction;
  key_varbind_oid?: string | null;
  key_regex?: string | null;
  clear_match?: TrapMatch | SyslogMatch | null;
  clear_after_min?: number | null;
  /** [severity] */
  severity?: Severity | null;
};
export type RuleTestItem = {
  kind: EventRuleKind;
  id: number;
  time: string;
  device_name: string | null;
  text: string;
  result: 'raise' | 'clear' | 'ignore';
  key: string;
};
export type RuleTestResult = {
  scanned: number;
  matched: number;
  cleared: number;
  items: RuleTestItem[];
};

export type EventCondition = {
  id: number;
  source:
    | 'rule'
    | 'flap'
    | 'backup_failed'
    | 'host_key'
    | 'config_changed'
    | 'new_mac' // [3]
    | 'lag_degraded'; // [1.3]
  rule_id: number | null;
  rule_name: string | null;
  key: string;
  status: 'warning' | 'down';
  first_at: string;
  last_at: string;
  count: number;
  message: string;
  last_kind: EventRuleKind | null;
  last_ref_id: number | null;
  expires_at: string | null;
};

export type SiemProtocol = 'udp' | 'tcp' | 'tls';
export type SiemTarget = {
  /** server-generated; absent on a new entry */
  id?: string;
  name: string;
  enabled: boolean;
  host: string;
  port: number;
  protocol: SiemProtocol;
  tls_verify: boolean;
  kinds: EventRuleKind[];
  min_severity: number;
  sources: string[];
  include_unknown: boolean;
};

export type TrapV3User = {
  username: string;
  security_level: SnmpSecurityLevel;
  auth_protocol: SnmpAuthProtocol | null;
  auth_key: null;
  auth_key_set: boolean;
  priv_protocol: SnmpPrivProtocol | null;
  priv_key: null;
  priv_key_set: boolean;
};
export type TrapV3UserInput = {
  username: string;
  security_level: SnmpSecurityLevel;
  auth_protocol: SnmpAuthProtocol | null;
  /** null/omitted keep (same username), "" clears, a string replaces */
  auth_key?: string | null;
  priv_protocol: SnmpPrivProtocol | null;
  priv_key?: string | null;
};

export type LdapSecurity = 'ldaps' | 'starttls';
export type LdapSettings = {
  servers: string[];
  security: LdapSecurity;
  tls_verify: boolean;
  domain: string;
  netbios_domain: string;
  base_dn: string;
  bind_dn: string;
  bind_password: null;
  bind_password_set: boolean;
  bind_password_unreadable: boolean;
  admin_group_dn: string;
  viewer_group_dn: string;
  timeout_s: number;
};
export type LdapSettingsInput = Partial<
  Omit<LdapSettings, 'bind_password' | 'bind_password_set' | 'bind_password_unreadable'>
> & { bind_password?: string | null };

export type Settings2b3 = {
  feature_traps_enabled: boolean;
  feature_syslog_enabled: boolean;
  feature_event_alerts_enabled: boolean;
  feature_lag_enabled: boolean;
  feature_ldap_enabled: boolean;
  feature_audit_enabled: boolean;
  feature_timeline_enabled: boolean;
  feature_flapping_enabled: boolean;
  feature_siem_forwarding_enabled: boolean;
  trap_retention_days: number;
  syslog_retention_days: number;
  audit_retention_days: number;
  trap_community_check: 'any' | 'known';
  trap_communities: null;
  trap_communities_count: number;
  trap_v3_users: TrapV3User[];
  ingest_unknown_sources: 'store' | 'drop';
  /** [1.8.1] dropped senders recorded at most (0–10000, default 1000; 0 = record none) */
  ingest_dropped_sources_max?: number;
  ingest_ignored_sources: string[];
  /** [1.2.1] repetitive traps: keep the newest `trap_collapse_keep` per source and OID */
  trap_collapse_enabled: boolean;
  trap_collapse_oids: string[];
  trap_collapse_keep: number;
  /** [syslog-protection] ON by default */
  syslog_dedup_enabled: boolean;
  syslog_dedup_window_s: number;
  syslog_rate_limit_enabled: boolean;
  syslog_rate_limit_per_min: number;
  flap_threshold: number;
  flap_window_min: number;
  flap_quiet_min: number;
  /** [2b-3] owner decision: link-down/up and flapping alerts for important ports only, or all */
  event_linkdown_scope: 'important' | 'all';
  /** [1.3] trunk = a port with at least this many tagged VLANs (1–100, default 2) */
  trunk_min_tagged_vlans?: number;
  /** [1.3] link-down/flapping alerts also for every trunk port (default true) */
  event_linkdown_include_trunks?: boolean;
  siem_targets: SiemTarget[];
  ldap: LdapSettings;
};

export type LdapServerResult = {
  server: string;
  ok: boolean;
  security: LdapSecurity;
  latency_ms: number | null;
  tls: { subject: string; issuer: string; not_after: string; verified: boolean } | null;
  active_directory: boolean;
  error: string | null;
} & NetCauseFields;
export type LdapTestResult = {
  ok: boolean;
  discovered_via_dns: boolean;
  servers: LdapServerResult[];
  service_bind: { ok: boolean; error: string | null };
  base_dn: { ok: boolean; error: string | null };
  admin_group: { dn: string; found: boolean } | null;
  viewer_group: { dn: string; found: boolean } | null;
  message: string;
} & NetCauseFields;
export type LdapStep =
  'connect' | 'service_bind' | 'search_user' | 'account_state' | 'user_bind' | 'groups';
export const LDAP_STEPS: LdapStep[] = [
  'connect',
  'service_bind',
  'search_user',
  'account_state',
  'user_bind',
  'groups',
];
export type LdapUserTestResult = {
  ok: boolean;
  steps: ({
    step: LdapStep;
    ok: boolean;
    detail: string;
    server: string | null;
  } & NetCauseFields)[];
  user: {
    dn: string;
    sam_account_name: string;
    user_principal_name: string | null;
    display_name: string | null;
    mail: string | null;
    disabled: boolean;
    locked: boolean;
  } | null;
  role: Role | null;
  reason: string | null;
} & NetCauseFields;
export const LOGIN_FAILURE_REASONS = [
  'bad_password',
  'unknown_user',
  'inactive',
  'empty_password',
  'not_in_group',
  'account_disabled',
  'account_locked',
  'account_expired',
  'password_expired',
  'password_must_change',
  'not_permitted',
  'ambiguous_user',
  'ldap_disabled',
  'directory_unavailable',
  'rate_limited',
  'token_invalid',
] as const;

export type ActorType = 'user' | 'token' | 'system' | 'anonymous';
export type AuditEntry = {
  id: number;
  time: string;
  actor_type: ActorType;
  actor_user_id: number | null;
  actor_name: string;
  token_id: number | null;
  ip: string | null;
  action: string;
  entity_type: string | null;
  entity_id: number | null;
  entity_name: string | null;
  device_id: number | null;
  source: 'local' | 'ldap' | 'token' | null;
  reason: string | null;
  changes: Record<string, [unknown, unknown]>;
};

export type TimelineKind =
  | 'status'
  | 'notification'
  | 'ack'
  | 'maintenance'
  | 'trap'
  | 'syslog'
  | 'port'
  | 'audit'
  | 'config' // [3]
  | 'new_mac';
export const TIMELINE_KINDS: TimelineKind[] = [
  'status',
  'notification',
  'ack',
  'maintenance',
  'trap',
  'syslog',
  'port',
  'audit',
  'config',
  'new_mac',
];
export type TimelineItem = {
  kind: TimelineKind;
  id: number;
  time: string;
  title: string;
  status: Status | null;
  old_status: Status | null;
  severity: number | null;
  sensor_id: number | null;
  sensor_name: string | null;
  message: string;
  /** [1.11 F] the stable code of a system text (absent otherwise) */
  message_code?: MessageCode;
  ref: { type: 'event' | 'trap' | 'syslog' | 'audit'; id: number };
  actor: string | null;
};

export type ApiTokenState = 'active' | 'expired' | 'revoked';
export type ApiToken = {
  id: number;
  name: string;
  prefix: string;
  role: Role;
  user_id: number;
  username: string;
  created_at: string;
  expires_at: string;
  last_used_at: string | null;
  last_used_ip: string | null;
  revoked_at: string | null;
  state: ApiTokenState;
};

/** [1.8.1] see Settings.egress_allow_loopback_auto */
export type EgressLoopbackAuto = {
  /** when the upgrade turned the setting on (ISO) */
  at: string;
  /** the targets found on this server */
  targets: { kind: 'smtp' | 'ldap' | 'siem'; host: string }[];
};
