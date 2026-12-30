// [dash-D1] [teams-T] The infrastructure line's toggles (api.md § [dash-D1] "Turning the toggles on"):
// their own list, never added to the network line's FEATURE_NAMES (whose rows, order and strings
// stay as they are). Each is `feature_<name>_enabled` in GET / PUT /api/settings and `features.<name>`
// in GET /api/settings/public. Later slices append their `infra_*` toggles here.
export const INFRA_FEATURE_NAMES = [
  'dashboards',
  'user_teams',
  // [1.11 stage D] the five area toggles of [infra-F0] and the management-cmdlets toggle of
  // [infra-S6] are removed (api.md § [1.11 stage D] "What is removed"); H6: `dashboards` and
  // `user_teams` stay two toggles
  // [1.10] AWS inventory and the cloud map (read-only towards AWS; docs/dev/aws-inventory-1.10.md)
  'cloud_inventory',
  // [1.11 stage E] server and hardware collectors: one parent switch, one nested switch per
  // collector (docs/design-1.11.md §13.4, owner question E-Q1); each collects only while both are ON
  'server_collectors',
  'hyperv',
  'linux_ssh',
  'redfish',
  'ipmi',
] as const;
export type InfraFeatureName = (typeof INFRA_FEATURE_NAMES)[number];

/** [infra-S6] a toggle that needs another one ON (shown nested under it, disabled and OFF without it). */
export const INFRA_FEATURE_PARENT: Partial<Record<InfraFeatureName, InfraFeatureName>> = {
  hyperv: 'server_collectors',
  linux_ssh: 'server_collectors',
  redfish: 'server_collectors',
  ipmi: 'server_collectors',
};

/** The anchor of the Settings › Features section (the feature-off page links to it). */
export const INFRA_FEATURES_ANCHOR = 'infra-features';

export function infraSettingKey(name: InfraFeatureName): string {
  return `feature_${name}_enabled`;
}

/** Current values from the admin settings object (absent = OFF, as on an older server). */
export function infraFeaturesFromSettings(s: object): Record<InfraFeatureName, boolean> {
  const r = s as Record<string, unknown>;
  const own = Object.fromEntries(
    INFRA_FEATURE_NAMES.map((n) => [n, r[infraSettingKey(n)] === true]),
  ) as Record<InfraFeatureName, boolean>;
  // a dependent toggle reads OFF while the one it needs is OFF
  for (const [n, parent] of Object.entries(INFRA_FEATURE_PARENT))
    if (!own[parent as InfraFeatureName]) own[n as InfraFeatureName] = false;
  return own;
}
