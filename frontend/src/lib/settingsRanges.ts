// [help] Ranges and defaults of the plain system settings the network / ops forms edit, in one place:
// the forms take min / max from here and the (i) help texts take `{{default}}` / `{{min}}` / `{{max}}`
// from here (lib/helpRegistry). settingsRanges.test.ts compares every entry with the backend (the
// `Field(ge=…, le=…)` of the PUT /api/settings schema and the code default), so none can drift.
// `zeroOff`: 0 is also allowed and means "off" (the schema's ge is 0; `min` is the lowest value
// that is not "off").

export type SettingRange = { min: number; max: number; def: number; zeroOff?: boolean };

export const SETTING_RANGES = {
  // Settings → General
  retention_days: { min: 1, max: 3650, def: 90 },
  event_retention_days: { min: 1, max: 3650, def: 365 },
  default_interval_s: { min: 10, max: 86400, def: 60 },
  topology_refresh_min: { min: 5, max: 1440, def: 30, zeroOff: true },
  // Settings → General → Ports
  port_inventory_min: { min: 5, max: 1440, def: 10, zeroOff: true },
  uplink_mac_threshold: { min: 1, max: 1000, def: 5 },
  port_mac_retention_days: { min: 1, max: 365, def: 30 },
  // Settings → General → Sensor event noise
  sensor_event_debounce_polls: { min: 1, max: 10, def: 1 },
  sensor_event_debounce_min_s: { min: 0, max: 3600, def: 0 },
  flap_threshold: { min: 3, max: 50, def: 5 },
  flap_window_min: { min: 1, max: 120, def: 10 },
  flap_quiet_min: { min: 1, max: 1440, def: 15 },
  // Settings → Alerts → Alert grouping
  alert_grouping_min_sensors: { min: 2, max: 50, def: 3 },
  alert_grouping_window_s: { min: 0, max: 300, def: 30 },
  alert_grouping_join_max_age_h: { min: 0, max: 720, def: 24 },
  // Settings → Backups
  config_backup_window_min: { min: 0, max: 720, def: 60 },
  config_backup_concurrency: { min: 1, max: 16, def: 4 },
  config_backup_timeout_s: { min: 30, max: 600, def: 120 },
  config_backup_max_versions: { min: 2, max: 1000, def: 100 },
  config_backup_min_versions: { min: 1, max: 100, def: 10 },
  config_backup_retention_days: { min: 7, max: 3650, def: 365 },
  config_backup_fail_threshold: { min: 1, max: 10, def: 1 },
  config_change_clear_min: { min: 5, max: 10080, def: 60 },
  // Settings → General → Security
  session_max_age_h: { min: 1, max: 720, def: 168 },
  login_ip_max_failures: { min: 0, max: 10000, def: 20 },
  login_user_slowdown_after: { min: 0, max: 1000, def: 5 },
  // Settings → General → New versions ([1.10.0] owner item 8)
  update_check_interval_h: { min: 24, max: 720, def: 24 },
} satisfies Record<string, SettingRange>;

export type RangedSetting = keyof typeof SETTING_RANGES;

/** min / max props of a number input for a setting (0 allowed when it means "off"). */
export function rangeProps(key: RangedSetting): { min: number; max: number } {
  const r: SettingRange = SETTING_RANGES[key];
  return { min: r.zeroOff ? 0 : r.min, max: r.max };
}
