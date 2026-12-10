// [dash-D1] [teams-T] The infrastructure line's toggles (api.md § [dash-D1] "Turning the toggles on"):
// their own list, never added to the network line's FEATURE_NAMES (whose rows, order and strings
// stay as they are). Each is `feature_<name>_enabled` in GET / PUT /api/settings and `features.<name>`
// in GET /api/settings/public. Later slices append their `infra_*` toggles here.
export const INFRA_FEATURE_NAMES = [
  'dashboards',
  'user_teams',
  // [infra-F0] the five area toggles (design § 9.1; registered by F0-04b)
  'infra_servers',
  'infra_virtualization',
  'infra_storage',
  'infra_hardware',
  'infra_applications',
  // [infra-S6] option B: the Exchange management cmdlets (each organisation also opts in on its card)
  'infra_mgmt_cmdlets',
  // [1.10] AWS inventory and the cloud map (read-only towards AWS; docs/dev/aws-inventory-1.10.md)
  'aws_inventory',
  // [idea-S4] the connection health page (read only)
  'connection_health',
] as const;
export type InfraFeatureName = (typeof INFRA_FEATURE_NAMES)[number];

/** [infra-S6] a toggle that needs another one ON (shown nested under it, disabled and OFF without it). */
export const INFRA_FEATURE_PARENT: Partial<Record<InfraFeatureName, InfraFeatureName>> = {
  infra_mgmt_cmdlets: 'infra_applications',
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
