// [1.11 F] The upgrade report (api.md `GET /api/upgrade-report`, design-1.11 §3.7): what the
// upgrade to 1.11 did. Admin only, read-only; names and ids only (no configuration value, no secret).
import { api } from './client';

type Part<T> = { count: number; items: T[] };
type DeviceRef = { device_id: number; device_name: string };

export type UpgradeLink = DeviceRef & {
  link_id: number;
  schema: number;
  template_id: string;
  sensors: number;
};
export type UpgradeStandalone = DeviceRef & {
  sensor_id: number;
  name: string;
  schema: number;
  /** no_identity | template_missing | template_conflict | duplicate_item | detached | link_missing */
  reason: string;
};
export type UpgradePausedLink = DeviceRef & {
  link_id: number;
  template_id: string;
  /** `paused` or `feature_off:<area>` */
  reason: string;
};
export type UpgradeNotMapped = DeviceRef & { template_id: string; reason: string };
export type UpgradeAmbiguousKind = DeviceRef & {
  infra_kind: string | null;
  device_class: string | null;
};
export type UpgradeAreaHold = DeviceRef & {
  kind: 'link' | 'sensor';
  link_id?: number;
  sensor_id?: number;
  sensor_name?: string;
  template_id?: string;
  area?: string;
};
export type UpgradeReport = {
  version: string;
  created_at: string;
  event_id: number | null;
  links_created: Part<UpgradeLink> & { device_templates: number; service_templates: number };
  standalone: Part<UpgradeStandalone>;
  paused_links: Part<UpgradePausedLink>;
  protection_exceptions: Part<{ key: string; area: string; from_key: string }>;
  discovery: { rules: number; objects: number; sync_not_mapped: Part<UpgradeNotMapped> };
  device_kinds: { ambiguous: Part<UpgradeAmbiguousKind> };
  area_holds: Part<UpgradeAreaHold>;
  cmdlets_accepted: Part<{ device_id: number; sensor_id: number }>;
};

export const upgradeReport = () => api.get<UpgradeReport>('/api/upgrade-report');
export const qkUpgradeReport = ['upgrade-report'] as const;

/** The upgrade's own event codes (backend services/status_codes.py `EVENT_TEXTS`) that send an
 * admin somewhere: the report page, or the protections on Settings › Features. The area-hold
 * events already name their device. */
export const UPGRADE_EVENT_LINKS: Record<string, { to: string; label: string }> = {
  upgrade_links: { to: '/upgrade-report', label: 'upgradeReport.open' },
  upgrade_kinds: { to: '/upgrade-report', label: 'upgradeReport.open' },
  upgrade_protections: {
    to: '/settings?tab=features#infra-protections',
    label: 'upgradeReport.openProtections',
  },
};
