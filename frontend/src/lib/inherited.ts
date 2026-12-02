// The inherit / own value / off overrides of a sensor / device / group (1.7.0 event noise, 1.8.0
// alert grouping): the form helpers both editors share. The server resolves the levels
// (`netmon.services.inherited.resolve`); the UI only edits one level and shows what applies.
import type { NoiseResolved } from '../api/types';

export type OverrideLevel = 'sensor' | 'device' | 'group';

/** A value typed in an override field: '' = inherit (null), else an integer in [min, max]. */
export function parseOverrideInt(v: string, min: number, max: number): number | null | 'invalid' {
  const s = v.trim();
  if (s === '') return null;
  if (!/^\d+$/.test(s)) return 'invalid';
  const n = Number(s);
  return n >= min && n <= max ? n : 'invalid';
}

/** The keys of `value` that differ from `stored` (undefined: nothing changed). */
export function overrideChanges<T extends Record<string, unknown>>(
  value: T,
  stored: T,
  keys: readonly (keyof T)[],
): Partial<T> | undefined {
  const out: Partial<T> = {};
  for (const k of keys) if (value[k] !== stored[k]) out[k] = value[k];
  return Object.keys(out).length ? out : undefined;
}

/** True when this level (the item being edited) is the one that decides the value. */
export function decidedHere(
  r: NoiseResolved<unknown> | undefined,
  level: OverrideLevel,
  selfId?: number,
): boolean {
  return !!r && r.source === level && (selfId === undefined || r.source_id === selfId);
}
