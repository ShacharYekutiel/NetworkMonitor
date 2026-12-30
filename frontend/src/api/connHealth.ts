// [idea-S4] Connection health (api.md "[idea-S4] Connection health"): GET /api/connection-health,
// feature `connection_health` (OFF by default). Read only; no secret in any field.
import { api } from './client';

export type Health = 'ok' | 'failing' | 'paused' | 'disabled' | 'unknown';
export const HEALTHS: Health[] = ['ok', 'failing', 'paused', 'disabled', 'unknown'];

export type ChAwsConnection = {
  id: number;
  name: string;
  auth_mode: string;
  region: string;
  health: Health;
  last_test: { ok: boolean; at: string | null; error_code: string | null } | null;
  certificate: {
    subject: string | null;
    not_after: string | null;
    days_left: number | null;
    expiring: boolean;
  } | null;
  password_expires_at: null;
};
export type ChAwsAccount = {
  id: number;
  account_id: string;
  name: string;
  health: Health;
  last_refresh: string | null;
  error_code: string | null;
  last_test: { ok: boolean; at: string | null } | null;
};
export type ChCredential = { kind: 'profile' | 'manual'; name: string | null } | null;
export type ChInfra = {
  device_id: number;
  device_name: string;
  host: string;
  source: string;
  health: Health;
  state: string;
  last_success_at: string | null;
  last_attempt_at: string | null;
  error_step: string | null;
  error_class: string | null;
  error: string | null;
  auth_failures: number;
  backoff_until: string | null;
  credential: ChCredential;
  password_expires_at: null;
};
export type ChPaused = {
  credential: { kind: 'profile' | 'manual'; name: string | null; profile_kind: string | null };
  paused_until: string | null;
  since: string | null;
  failed_targets: number;
};
/** [1.11 stage G] the credential in effect, by name only (never a value) */
export type ChCredentialOrigin = {
  kind: 'profile' | 'device' | 'group' | 'default' | 'none';
  name: string | null;
  group_name: string | null;
} | null;
/** [1.11 stage G] a device's SNMP connection, from its SNMP sensors' stored status */
export type ChSnmp = {
  device_id: number;
  device_name: string;
  host: string;
  health: Health;
  sensors: number;
  last_check_at: string | null;
  up_since: string | null;
  error: string | null;
  credential: ChCredentialOrigin;
};
/** [1.11 stage G] a device's SSH login of the configuration backup */
export type ChSsh = {
  device_id: number;
  device_name: string;
  host: string;
  health: Health;
  last_attempt_at: string | null;
  last_result: 'ok' | 'unchanged' | 'failed' | 'cancelled' | null;
  error_code: string | null;
  error: string | null;
  last_success_at: string | null;
  consecutive_failures: number;
  credential: ChCredentialOrigin;
};
export type ConnectionHealth = {
  generated_at: string;
  summary: Record<Health, number>;
  cloud_connections: ChAwsConnection[];
  cloud_accounts?: ChAwsAccount[];
  infra?: ChInfra[];
  paused_credentials?: ChPaused[];
  snmp?: ChSnmp[]; // [1.11 stage G]
  ssh?: ChSsh[]; // [1.11 stage G] while config_backup is ON
};

export const qkch = { all: ['connection-health'] as const };
export const connHealthApi = {
  get: () => api.get<ConnectionHealth>('/connection-health'),
};
