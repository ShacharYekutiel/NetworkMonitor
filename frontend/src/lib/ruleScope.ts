// [1.8.0] Alert-rule scope: one rule over a chosen set of sensors (api.md § alert rules, scope).
// Pure helpers: the form value, the legacy one-sensor rule, local matching (the save check while
// the preview loads) and the readable summary.
import type { TFunction } from 'i18next';
import type {
  AlertRule,
  AlertRuleScope,
  SensorType,
  TreeDevice,
  TreeGroup,
  TreeSensor,
} from '../api/types';

export const ALL_SCOPE: AlertRuleScope = {
  mode: 'all',
  sensor_ids: [],
  sensor_types: [],
  group_ids: [],
  device_ids: [],
};

export const emptySelected = (): AlertRuleScope => ({ ...ALL_SCOPE, mode: 'selected' });

/** The form value of a rule: its scope, or (an older server / the legacy field) one sensor. */
export function scopeFromRule(
  rule: Pick<AlertRule, 'sensor_id'> & { scope?: AlertRuleScope | null },
): AlertRuleScope {
  const s = rule.scope;
  if (s && (s.mode === 'all' || s.mode === 'selected'))
    return {
      mode: s.mode,
      sensor_ids: [...(s.sensor_ids ?? [])],
      sensor_types: [...(s.sensor_types ?? [])],
      group_ids: [...(s.group_ids ?? [])],
      device_ids: [...(s.device_ids ?? [])],
    };
  if (rule.sensor_id != null) return { ...emptySelected(), sensor_ids: [rule.sensor_id] };
  return { ...ALL_SCOPE };
}

/** What is sent: `all` carries no lists; ids sorted and unique. */
export function scopeToInput(s: AlertRuleScope): AlertRuleScope {
  if (s.mode === 'all') return { ...ALL_SCOPE };
  const u = <T extends number | string>(a: T[]) =>
    [...new Set(a)].sort((x, y) => (x < y ? -1 : x > y ? 1 : 0));
  return {
    mode: 'selected',
    sensor_ids: u(s.sensor_ids),
    sensor_types: u(s.sensor_types),
    group_ids: u(s.group_ids),
    device_ids: u(s.device_ids),
  };
}

/** A selected scope with nothing chosen (matches nothing, whatever the tree holds). */
export function scopeHasNoChoice(s: AlertRuleScope): boolean {
  return (
    s.mode === 'selected' &&
    !s.sensor_ids.length &&
    !s.sensor_types.length &&
    !s.group_ids.length &&
    !s.device_ids.length
  );
}

export type FlatSensor = { sensor: TreeSensor; device: TreeDevice; groupIds: number[] };

/** Every sensor of the tree with its device and the chain of groups above it (root first). */
export function flattenSensors(groups: TreeGroup[], chain: number[] = []): FlatSensor[] {
  const out: FlatSensor[] = [];
  for (const g of groups) {
    const ids = [...chain, g.id];
    for (const d of g.devices)
      for (const s of d.sensors) out.push({ sensor: s, device: d, groupIds: ids });
    out.push(...flattenSensors(g.children, ids));
  }
  return out;
}

/** The server's matching rule, on the tree (for the save check before the preview answers). */
export function scopeMatches(s: AlertRuleScope, x: FlatSensor): boolean {
  if (s.mode === 'all') return true;
  if (s.sensor_ids.includes(x.sensor.id)) return true;
  const types = s.sensor_types;
  const where = s.group_ids.length > 0 || s.device_ids.length > 0;
  if (!types.length && !where) return false;
  if (types.length && !types.includes(x.sensor.type)) return false;
  if (!where) return true;
  return s.device_ids.includes(x.device.id) || x.groupIds.some((g) => s.group_ids.includes(g));
}

export function countMatches(s: AlertRuleScope, all: FlatSensor[]): number {
  let n = 0;
  for (const x of all) if (scopeMatches(s, x)) n++;
  return n;
}

/** The sensor types present in the tree (in the given order), with how many sensors each has. */
export function typesInTree(
  all: FlatSensor[],
  order: readonly SensorType[],
): { type: SensorType; count: number }[] {
  const m = new Map<SensorType, number>();
  for (const x of all) m.set(x.sensor.type, (m.get(x.sensor.type) ?? 0) + 1);
  const known = order.filter((t) => m.has(t));
  const extra = [...m.keys()].filter((t) => !order.includes(t)).sort();
  return [...known, ...extra].map((type) => ({ type, count: m.get(type) ?? 0 }));
}

/** Case-insensitive search: every word of the query appears in one of the texts. */
export function matchesQuery(query: string, ...texts: string[]): boolean {
  const words = query.trim().toLowerCase().split(/\s+/).filter(Boolean);
  if (!words.length) return true;
  const hay = texts.join(' ').toLowerCase();
  return words.every((w) => hay.includes(w));
}

/** "a, b or c": commas, then `last` (the UI language's " or " / " and ") before the last item. */
export function joinList(items: string[], last: string): string {
  if (items.length < 2) return items.join('');
  return `${items.slice(0, -1).join(', ')}${last}${items[items.length - 1]}`;
}

export type ScopeNames = {
  group: (id: number) => string | undefined;
  device: (id: number) => string | undefined;
  /** "device / sensor" */
  sensor: (id: number) => string | undefined;
};

/**
 * The readable scope: "All sensors", "Configuration backup sensors in Switches", "Ping sensors in
 * Core, plus 3 specific sensors", "sw1 / Config backup". The count is added by the caller.
 */
export function scopeSummary(t: TFunction, s: AlertRuleScope, n: ScopeNames): string {
  if (s.mode === 'all') return t('ruleScope.summary.all');
  if (scopeHasNoChoice(s)) return t('ruleScope.summary.nothing');
  const typeNames = s.sensor_types.map((x) => t(`sensorType.${x}`));
  const or = t('ruleScope.summary.or');
  const types =
    typeNames.length > 3
      ? joinList(
          [
            ...typeNames.slice(0, 2),
            t('ruleScope.summary.moreTypes', { count: typeNames.length - 2 }),
          ],
          or,
        )
      : joinList(typeNames, or);
  // groups then devices, at most 3 names, then "N more" (unknown ids still count)
  const whereIds = s.group_ids.length + s.device_ids.length;
  const whereNames = [...s.group_ids.map(n.group), ...s.device_ids.map(n.device)].filter(
    (x): x is string => !!x,
  );
  const whereParts = whereNames.slice(0, 3);
  if (whereIds > whereParts.length)
    whereParts.push(t('ruleScope.summary.more', { count: whereIds - whereParts.length }));
  const where = joinList(whereParts, or);
  let filter: string | null = null;
  if (typeNames.length && whereParts.length)
    filter = t('ruleScope.summary.typesIn', { types, where });
  else if (typeNames.length) filter = t('ruleScope.summary.types', { types });
  else if (whereParts.length) filter = t('ruleScope.summary.allIn', { where });
  let specific: string | null = null;
  if (s.sensor_ids.length === 1)
    specific = n.sensor(s.sensor_ids[0]) ?? t('ruleScope.summary.specific', { count: 1 });
  else if (s.sensor_ids.length > 1)
    specific = t('ruleScope.summary.specific', { count: s.sensor_ids.length });
  if (filter && specific) return t('ruleScope.summary.plus', { filter, specific });
  return filter ?? specific ?? t('ruleScope.summary.nothing');
}
