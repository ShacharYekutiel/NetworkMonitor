// [help] Where each help text's `{{default}}` / `{{min}}` / `{{max}}` come from: the constants the forms
// themselves validate with (registered lazily, see lib/helpValues). Loaded once by main.tsx and by the
// test setup; help.test.ts resolves every placeholder of every `help.*` text through it.
// One block per area; an area's module may also register its own values (and be imported here).
import { rangeValues, registerHelpResolver, registerHelpValues } from './helpValues';
import { RA_SESSION } from './aws';
import { SNMP_RANGES } from './snmp';
import { MW_DURATION_MIN } from './maintenance';
import { ALERT_RANGES } from './alertRanges';
import { SOURCE_ADDRESSES_MAX } from '../components/EntityForms';
import { allFlowLogLimits, SOURCE_LIMITS } from './flowLogs';
import { INVENTORY_LIMITS, TAG_KEYS_MAX } from './awsInventory';
import { GROUPING_RANGE } from './groupingOverride';
import { FRAME_ANCESTORS_MAX } from './security';
import { SETTING_RANGES, type SettingRange } from './settingsRanges';
import { OPS_SETTINGS } from '../components/settings/OperationsSettings';
import { IMPORTANT_PATTERN_MAX } from '../components/settings/NoiseSettings';
import { E_LIMITS } from '../components/infra/settings/InfraLimits';

export { registerHelpResolver, registerHelpValues };

// --- System settings with a range (Settings → General, Ports, Sensor event noise): help.settings.<key>
registerHelpResolver('help.settings.', (key) => {
  const r = (SETTING_RANGES as Record<string, SettingRange>)[key.slice('help.settings.'.length)];
  return r ? rangeValues(r) : undefined;
});
registerHelpValues({
  'help.settings.important_port_description_pattern': () => ({ max: IMPORTANT_PATTERN_MAX }),
  'help.settings.frame_ancestors': () => ({ max: FRAME_ANCESTORS_MAX }),
});

// --- [1.11 stage E] Settings → Features → infrastructure limits: help.infraLimits.<key> from E_LIMITS
registerHelpResolver('help.infraLimits.', (key) => {
  const l = E_LIMITS.find((x) => x.key === key.slice('help.infraLimits.'.length));
  return l && l.min !== null && l.max !== null
    ? rangeValues({ min: l.min, max: l.max, ...(l.def !== null ? { def: l.def } : {}) })
    : undefined;
});

// --- Settings → Operations: help.opsSettings.<key> from OPS_SETTINGS (= backend SETTINGS_RANGES)
registerHelpResolver('help.opsSettings.', (key) => {
  const k = key.slice('help.opsSettings.'.length);
  const d = Object.values(OPS_SETTINGS)
    .flat()
    .find((x) => x.key === k);
  return d ? rangeValues(d) : undefined;
});

// --- Alert grouping overrides of groups / devices: help.groupingOverride.<key> from GROUPING_RANGE
registerHelpResolver('help.groupingOverride.', (key) => {
  const r = (GROUPING_RANGE as Record<string, { min: number; max: number }>)[
    key.slice('help.groupingOverride.'.length)
  ];
  return r ? rangeValues(r) : undefined;
});

// --- Settings → AWS
registerHelpValues({ 'help.aws.raSession': () => rangeValues(RA_SESSION) });
registerHelpResolver('help.awsFlowSource.', (key) => {
  const r = (SOURCE_LIMITS as Record<string, { min: number; max: number; def: number }>)[
    key.slice('help.awsFlowSource.'.length)
  ];
  return r ? rangeValues(r) : undefined;
});
registerHelpResolver('help.awsFlowLimits.', (key) => {
  const d = allFlowLogLimits().find((x) => x.key === key.slice('help.awsFlowLimits.'.length));
  return d ? rangeValues(d) : undefined;
});

// --- Groups and devices
registerHelpValues({
  'help.device.sourceAddresses': () => ({ max: SOURCE_ADDRESSES_MAX }),
  'help.snmp.port': () => rangeValues(SNMP_RANGES.port),
  'help.snmp.timeout_s': () => rangeValues(SNMP_RANGES.timeout_s),
  'help.snmp.retries': () => rangeValues(SNMP_RANGES.retries),
  // an override inherits by default: the range only
  'help.noiseOverride.polls': () => {
    const { min, max } = SETTING_RANGES.sensor_event_debounce_polls;
    return { min, max };
  },
  'help.noiseOverride.minS': () => ({ max: SETTING_RANGES.sensor_event_debounce_min_s.max }),
});

// --- Maintenance windows
registerHelpValues({ 'help.maintenance.durationMin': () => rangeValues(MW_DURATION_MIN) });

// --- Notification channels and alert rules
registerHelpValues({
  'help.channel.timeout': () => rangeValues(ALERT_RANGES.webhook_timeout_s),
  'help.alertRule.delay': () => rangeValues(ALERT_RANGES.delay_s),
  'help.alertRule.escalationAfter': () => rangeValues(ALERT_RANGES.escalation_after_min),
  'help.alertRule.repeat': () => rangeValues(ALERT_RANGES.repeat_every_min),
});

// --- Sensors (the interval has the range of default_interval_s: backend interval_s ge / le)
registerHelpValues({
  'help.sensor.intervalNew': () => {
    const { min, max } = SETTING_RANGES.default_interval_s;
    return { min, max };
  },
  'help.sensor.interval': () => {
    const { min, max } = SETTING_RANGES.default_interval_s;
    return { min, max };
  },
});

// --- Settings → AWS → AWS inventory (the limits of INVENTORY_LIMITS, the tag keys' TAG_KEYS_MAX)
registerHelpValues({ 'help.awsInventory.cloud_inventory_tag_keys': () => ({ max: TAG_KEYS_MAX }) });
registerHelpResolver('help.awsInventory.', (key) => {
  const d = INVENTORY_LIMITS.find((x) => x.key === key.slice('help.awsInventory.'.length));
  return d ? rangeValues(d) : undefined;
});
