// [help] Where each help text's `{{default}}` / `{{min}}` / `{{max}}` come from: the constants the forms
// themselves validate with (registered lazily, see lib/helpValues). Loaded once by main.tsx and by the
// test setup; help.test.ts resolves every placeholder of every `help.*` text through it.
// One block per area; an area's module may also register its own values (and be imported here).
import { rangeValues, registerHelpResolver, registerHelpValues } from './helpValues';
import { GROUPING_RANGE } from './groupingOverride';
import { FRAME_ANCESTORS_MAX } from './security';
import { SETTING_RANGES, type SettingRange } from './settingsRanges';
import { OPS_SETTINGS } from '../components/settings/OperationsSettings';
import { IMPORTANT_PATTERN_MAX } from '../components/settings/NoiseSettings';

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
