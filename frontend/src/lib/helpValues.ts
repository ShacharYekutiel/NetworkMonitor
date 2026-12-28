// [help] The values a help text's placeholders take: `{{default}}`, `{{min}}`, `{{max}}` (and `{{unit}}`
// where needed). A catalog never holds such a number: it comes from the same constant the form itself
// validates with, so the help can never drift from the form. Never a field's current value, never a secret.
//
// Two ways to provide values: an exact key in a registry (`registerHelpValues`), or a resolver for a whole
// prefix (`registerHelpResolver`, e.g. one entry per settings key of a table of ranges). Both are read
// lazily (a thunk), so a registry entry may point at a constant of a module that itself renders HelpTips.
// HelpTip merges its own `values` prop over what the registry gives.
//
// help.test.ts resolves every `{{…}}` of every `help.*` text in both languages through `helpValues`.

export type HelpValues = Record<string, string | number>;

const EXACT = new Map<string, () => HelpValues>();
const RESOLVERS: { prefix: string; resolve: (key: string) => HelpValues | undefined }[] = [];

/** Values for exact help keys: `{ 'help.<area>.<field>': () => ({ default: X, min: A, max: B }) }`. */
export function registerHelpValues(entries: Record<string, () => HelpValues>): void {
  for (const [k, v] of Object.entries(entries)) EXACT.set(k, v);
}

/** Values for every help key under `prefix` (the resolver returns undefined for a key it does not know). */
export function registerHelpResolver(
  prefix: string,
  resolve: (key: string) => HelpValues | undefined,
): void {
  RESOLVERS.push({ prefix, resolve });
}

/** The registered values of a help key ({} when none). */
export function helpValues(key: string): HelpValues {
  const exact = EXACT.get(key);
  if (exact) return exact();
  for (const r of RESOLVERS) {
    if (!key.startsWith(r.prefix)) continue;
    const v = r.resolve(key);
    if (v) return v;
  }
  return {};
}

/** A range definition as most forms keep it: the placeholders `{{default}}`, `{{min}}`, `{{max}}`. */
export function rangeValues(d: { min: number; max: number; def?: number }): HelpValues {
  return d.def === undefined
    ? { min: d.min, max: d.max }
    : { min: d.min, max: d.max, default: d.def };
}
