// [infra-S1] Unit codes from the server (condition `param_defs[].unit`, template `params[].unit`)
// shown in the viewer's language: known word units (days, seconds, bytes, …) are translated; symbols
// and unknown codes (%, KB/s, MHz, …) are shown as they come.
import type { InfraT } from '../../i18n/infra';

export const KNOWN_UNITS = [
  'days',
  'hours',
  'minutes',
  's',
  'seconds',
  'ms',
  'bytes',
  'B',
  'count',
  'percent',
] as const;

export function unitText(ti: InfraT, unit: string): string {
  return (KNOWN_UNITS as readonly string[]).includes(unit) ? ti(`s1.unit.${unit}`) : unit;
}

/** True when the unit is a translated word (its text direction follows the page). */
export const isWordUnit = (unit: string) => (KNOWN_UNITS as readonly string[]).includes(unit);
