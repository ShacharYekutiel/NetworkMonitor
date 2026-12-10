// [help] Where each help text's `{{default}}` / `{{min}}` / `{{max}}` come from: the constants the forms
// themselves validate with (registered lazily, see lib/helpValues). Loaded once by main.tsx and by the
// test setup; help.test.ts resolves every placeholder of every `help.*` text through it.
// One block per area; an area's module may also register its own values (and be imported here).
import { registerHelpResolver, registerHelpValues } from './helpValues';

export { registerHelpResolver, registerHelpValues };
