// [grouping] Group / device override of the per-device alert grouping (api.md "[grouping] Types",
// data-model "[grouping] Overrides"): form state <-> API input, ranges, which levels decide.
// Same pattern (and the same shared helpers) as the 1.7.0 event-noise override.
import type {
  AlertGroupingOverride,
  EffectiveAlertGrouping,
  NoiseMode,
  NoiseResolved,
} from '../api/types';
import { overrideChanges, parseOverrideInt } from './inherited';

export const GROUPING_KEYS = ['grouping', 'min_sensors', 'window_s', 'join_max_age_h'] as const;
export type GroupingKey = (typeof GROUPING_KEYS)[number];
export type GroupingValueKey = Exclude<GroupingKey, 'grouping'>;

/** Ranges of the values (settings keys and overrides alike). */
export const GROUPING_RANGE: Record<GroupingValueKey, { min: number; max: number }> = {
  min_sensors: { min: 2, max: 50 },
  window_s: { min: 0, max: 300 },
  join_max_age_h: { min: 0, max: 720 },
};

export const GROUPING_INHERIT_ALL: AlertGroupingOverride = {
  grouping: 'inherit',
  min_sensors: null,
  window_s: null,
  join_max_age_h: null,
};

/** Form state of the editor: values as typed ('' = inherit). */
export type GroupingForm = {
  grouping: NoiseMode;
  min_sensors: string;
  window_s: string;
  join_max_age_h: string;
};

export function groupingFormFrom(ov?: AlertGroupingOverride | null): GroupingForm {
  const o = ov ?? GROUPING_INHERIT_ALL;
  const s = (v: number | null) => (v === null || v === undefined ? '' : String(v));
  return {
    grouping: o.grouping ?? 'inherit',
    min_sensors: s(o.min_sensors),
    window_s: s(o.window_s),
    join_max_age_h: s(o.join_max_age_h),
  };
}

export type GroupingFormErrors = Record<GroupingValueKey, boolean>;

export function groupingFormErrors(f: GroupingForm): GroupingFormErrors {
  const bad = (k: GroupingValueKey) =>
    parseOverrideInt(f[k], GROUPING_RANGE[k].min, GROUPING_RANGE[k].max) === 'invalid';
  return {
    min_sensors: bad('min_sensors'),
    window_s: bad('window_s'),
    join_max_age_h: bad('join_max_age_h'),
  };
}

export function hasGroupingErrors(e: GroupingFormErrors): boolean {
  return e.min_sensors || e.window_s || e.join_max_age_h;
}

/** The complete override of a valid form (null if a value is invalid). */
export function groupingFormValue(f: GroupingForm): AlertGroupingOverride | null {
  const out: AlertGroupingOverride = { ...GROUPING_INHERIT_ALL, grouping: f.grouping };
  for (const k of ['min_sensors', 'window_s', 'join_max_age_h'] as const) {
    const v = parseOverrideInt(f[k], GROUPING_RANGE[k].min, GROUPING_RANGE[k].max);
    if (v === 'invalid') return null;
    out[k] = v;
  }
  return out;
}

/**
 * The request body's `alert_grouping`: only the keys that differ from what is stored
 * (`undefined`: nothing to send, or the form is invalid — check `groupingFormErrors` first).
 */
export function groupingFormToInput(
  f: GroupingForm,
  stored?: AlertGroupingOverride | null,
): Partial<AlertGroupingOverride> | undefined {
  const v = groupingFormValue(f);
  if (!v) return undefined;
  return overrideChanges(v, stored ?? GROUPING_INHERIT_ALL, GROUPING_KEYS);
}

export function isGroupingOverridden(ov?: AlertGroupingOverride | null): boolean {
  if (!ov) return false;
  return GROUPING_KEYS.some((k) => ov[k] !== GROUPING_INHERIT_ALL[k]);
}

/** The keys some level (not the global settings) decides, in display order. */
export function groupingDecidedByOverride(
  eff?: EffectiveAlertGrouping | null,
): Array<{ key: GroupingKey; resolved: NoiseResolved<boolean | number> }> {
  if (!eff) return [];
  return GROUPING_KEYS.filter((k) => eff[k].source !== 'global').map((k) => ({
    key: k,
    resolved: eff[k] as NoiseResolved<boolean | number>,
  }));
}
