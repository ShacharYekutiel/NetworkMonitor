// [1.11 stage D] "Fewer toggles, only what the device needs" (api.md § [1.11 stage D]): the eight
// protections with their per-area exceptions, the Exchange management-cmdlets risk accepted on the
// device's PowerShell collection sensor, and what the device page shows (tabs, server cards by link,
// what the upgrade paused). Every endpoint here is new; no response carries a credential or a secret.
import { api } from './client';
import type { L10n } from './dashboards';

/** The 8 protections, in the contract's order (api.md § [1.11 stage D] "Protections (8)"). */
export const PROTECTION_KEYS = [
  'infra_user_sql_allowed',
  'templates_auto_upgrade',
  'infra_auth_backoff_enabled',
  'infra_unknown_on_collection_failure',
  'infra_maintenance_follows_host',
  'infra_block_excess_privileges',
  'infra_encrypted_transport_only',
  'infra_ntlm_allowed',
] as const;
export type ProtectionKey = (typeof PROTECTION_KEYS)[number];

/** The areas a merged protection covers (`areas`, `exceptions[].area`). */
export const PROTECTION_AREAS = [
  'vsphere',
  'storage',
  'winrm',
  'sql',
  'exchange_cmdlets',
  'exchange_psrp',
] as const;
export type ProtectionArea = (typeof PROTECTION_AREAS)[number];

export type ProtectionException = { area: string; from_key: string; since: string | null };
export type Protection = {
  key: string;
  value: boolean;
  default: boolean;
  merged_from: string[];
  areas: string[];
  exceptions: ProtectionException[];
};
export type Protections = { items: Protection[] };

export type RiskAcceptance = {
  sensor_id: number;
  risk: 'mgmt_cmdlets';
  applies: boolean;
  accepted: boolean;
  origin: 'upgrade' | 'user' | null;
  accepted_at: string | null;
  accepted_by: string | null;
};

export type DeviceTabFlags = {
  ports: boolean;
  logs: boolean;
  config: boolean;
  templates: boolean;
  discovery: boolean;
  views: boolean;
  winlogs: boolean;
};
export type ServerCardName = 'windows' | 'failover_cluster' | 'vmware' | 'ontap';
export type DeviceCard = {
  card: ServerCardName | string;
  link_id: number;
  template_id: string;
  state: 'active' | 'paused' | string;
  paused_reason: 'area_switch_removed' | null;
};
export type DeviceHold = {
  kind: 'binding' | 'sensor';
  id: number;
  reason: 'area_switch_removed';
  message_l10n: L10n | null;
  since: string | null;
};
export type DeviceSections = {
  device_id: number;
  tabs: DeviceTabFlags;
  cards: DeviceCard[];
  holds: DeviceHold[];
  risk_acceptances: (RiskAcceptance & { sensor_name: string })[];
};

export const qkStageD = {
  protections: ['infra', 'protections'] as const,
  risk: (sensorId: number) => ['sensors', 'risk-acceptance', sensorId] as const,
  sections: (deviceId: number) => ['devices', 'sections', deviceId] as const,
};

export const stageDApi = {
  protections: () => api.get<Protections>('/infra/protections'),
  endException: (key: string, area: string) =>
    api.del<Protections>(
      `/infra/protections/${encodeURIComponent(key)}/exceptions/${encodeURIComponent(area)}`,
    ),
  risk: (sensorId: number) => api.get<RiskAcceptance>(`/sensors/${sensorId}/risk-acceptance`),
  setRisk: (sensorId: number, accepted: boolean) =>
    api.put<RiskAcceptance>(
      `/sensors/${sensorId}/risk-acceptance`,
      accepted ? { accepted: true, confirm: 'accept_risk' } : { accepted: false },
    ),
  sections: (deviceId: number) => api.get<DeviceSections>(`/devices/${deviceId}/sections`),
};

/**
 * The device's PowerShell collection sensor (api.md: `{binding_id: null, query: "collector.status",
 * source: "psrp"}`): only such a sensor may carry the management-cmdlets risk, so only its page asks.
 */
export function isPsrpCollectionSensor(config: unknown): boolean {
  if (!config || typeof config !== 'object') return false;
  const c = config as Record<string, unknown>;
  return c.query === 'collector.status' && c.source === 'psrp';
}
