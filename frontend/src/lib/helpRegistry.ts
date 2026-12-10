// [help] Where each help text's `{{default}}` / `{{min}}` / `{{max}}` come from: the constants the forms
// themselves validate with (registered lazily, see lib/helpValues). Loaded once by main.tsx and by the
// test setup; help.test.ts resolves every placeholder of every `help.*` text through it.
// One block per area; an area's module may also register its own values (and be imported here).
import { rangeValues, registerHelpResolver, registerHelpValues } from './helpValues';
import { FRAME_ANCESTORS_MAX } from './security';
import { SETTING_RANGES, type SettingRange } from './settingsRanges';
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
