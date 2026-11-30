// [1.8.0] Alert-rule scope helpers: the legacy one-sensor rule, the input sent, the local matching
// (same rule as the server) and the summary in both languages.
import { afterEach, describe, expect, it } from 'vitest';
import i18n from '../i18n';
import type { AlertRuleScope, SensorType, TreeGroup } from '../api/types';
import {
  ALL_SCOPE,
  countMatches,
  flattenSensors,
  joinList,
  matchesQuery,
  scopeFromRule,
  scopeHasNoChoice,
  scopeSummary,
  scopeToInput,
  typesInTree,
  type ScopeNames,
} from './ruleScope';

afterEach(async () => {
  await i18n.changeLanguage('en');
});

const sensor = (id: number, name: string, type: SensorType) => ({
  id,
  name,
  type,
  enabled: true,
  status: 'up' as const,
  status_message: '',
  primary_channel: 'value',
  primary_value: null,
  primary_unit: '',
  last_check_at: null,
  acknowledged: false,
});
const device = (id: number, name: string, sensors: ReturnType<typeof sensor>[]) => ({
  id,
  name,
  host: `10.0.0.${id}`,
  enabled: true,
  status: 'up' as const,
  status_counts: {} as never,
  in_maintenance: false,
  parent_device_id: null,
  sensors,
});
const group = (
  id: number,
  name: string,
  devices: ReturnType<typeof device>[],
  children: TreeGroup[] = [],
  parent_id: number | null = null,
): TreeGroup => ({
  id,
  name,
  parent_id,
  status: 'up',
  status_counts: {} as never,
  children,
  devices,
});

// Network: Switches (1) > Access (2); Routers (3)
const tree: TreeGroup[] = [
  group(
    1,
    'Switches',
    [device(10, 'sw-core', [sensor(100, 'Ping', 'ping'), sensor(101, 'Backup', 'config_backup')])],
    [
      group(
        2,
        'Access',
        [
          device(11, 'sw-a1', [
            sensor(110, 'Ping', 'ping'),
            sensor(111, 'Backup', 'config_backup'),
          ]),
        ],
        [],
        1,
      ),
    ],
  ),
  group(3, 'Routers', [
    device(12, 'rt1', [sensor(120, 'Ping', 'ping'), sensor(121, 'Backup', 'config_backup')]),
  ]),
];
const all = flattenSensors(tree);
const sel = (p: Partial<AlertRuleScope>): AlertRuleScope => ({
  ...ALL_SCOPE,
  mode: 'selected',
  ...p,
});
const ids = (s: AlertRuleScope) =>
  all
    .filter((x) => countMatches(s, [x]) === 1)
    .map((x) => x.sensor.id)
    .sort();

describe('scopeFromRule', () => {
  it('a legacy one-sensor rule opens as Selected with that sensor', () => {
    expect(scopeFromRule({ sensor_id: 7 })).toEqual(sel({ sensor_ids: [7] }));
  });
  it('a legacy global rule opens as All', () => {
    expect(scopeFromRule({ sensor_id: null })).toEqual(ALL_SCOPE);
  });
  it('the scope wins over the legacy field', () => {
    const scope = sel({ sensor_types: ['ping'], group_ids: [1] });
    expect(scopeFromRule({ sensor_id: null, scope })).toEqual(scope);
  });
});

describe('scopeToInput', () => {
  it('drops the lists of an "all" scope', () => {
    expect(scopeToInput({ ...sel({ group_ids: [1] }), mode: 'all' })).toEqual(ALL_SCOPE);
  });
  it('sorts and de-duplicates', () => {
    expect(scopeToInput(sel({ sensor_ids: [5, 2, 5], group_ids: [3, 1] }))).toEqual(
      sel({ sensor_ids: [2, 5], group_ids: [1, 3] }),
    );
  });
});

describe('matching (the server rule)', () => {
  it('all matches everything', () => {
    expect(countMatches(ALL_SCOPE, all)).toBe(6);
  });
  it('selected with nothing matches nothing', () => {
    expect(scopeHasNoChoice(sel({}))).toBe(true);
    expect(countMatches(sel({}), all)).toBe(0);
  });
  it('a type alone applies everywhere', () => {
    expect(ids(sel({ sensor_types: ['config_backup'] }))).toEqual([101, 111, 121]);
  });
  it('a group includes its nested groups', () => {
    expect(ids(sel({ group_ids: [1] }))).toEqual([100, 101, 110, 111]);
  });
  it('types narrow groups and devices', () => {
    expect(ids(sel({ sensor_types: ['ping'], group_ids: [2], device_ids: [12] }))).toEqual([
      110, 120,
    ]);
  });
  it('specific sensors are always added', () => {
    expect(ids(sel({ sensor_types: ['ping'], group_ids: [2], sensor_ids: [121] }))).toEqual([
      110, 121,
    ]);
  });
});

describe('typesInTree', () => {
  it('lists the present types in the given order with counts', () => {
    expect(typesInTree(all, ['config_backup', 'http', 'ping'])).toEqual([
      { type: 'config_backup', count: 3 },
      { type: 'ping', count: 3 },
    ]);
  });
});

describe('search and lists', () => {
  it('every word must appear', () => {
    expect(matchesQuery('sw back', 'sw-core / Backup')).toBe(true);
    expect(matchesQuery('rt back', 'sw-core / Backup')).toBe(false);
    expect(matchesQuery('  ', 'x')).toBe(true);
  });
  it('joins with the last separator', () => {
    expect(joinList(['a'], ' or ')).toBe('a');
    expect(joinList(['a', 'b', 'c'], ' or ')).toBe('a, b or c');
  });
});

const names: ScopeNames = {
  group: (id) => ({ 1: 'Switches', 2: 'Access', 3: 'Routers' })[id],
  device: (id) => ({ 10: 'sw-core', 12: 'rt1' })[id],
  sensor: (id) => (id === 121 ? 'rt1 / Backup' : undefined),
};

describe('scopeSummary', () => {
  const s = (scope: AlertRuleScope) => scopeSummary(i18n.t, scope, names);
  it('English', () => {
    expect(s(ALL_SCOPE)).toBe('All sensors');
    expect(s(sel({}))).toBe('No sensors chosen');
    expect(s(sel({ sensor_types: ['config_backup'], group_ids: [1] }))).toBe(
      'Configuration backup sensors in Switches',
    );
    expect(s(sel({ sensor_types: ['ping', 'http'] }))).toBe('Ping or HTTP(S) sensors');
    expect(s(sel({ group_ids: [1, 3], device_ids: [12] }))).toBe(
      'All sensors in Switches, Routers or rt1',
    );
    expect(s(sel({ sensor_ids: [121] }))).toBe('rt1 / Backup');
    expect(s(sel({ sensor_ids: [121, 5] }))).toBe('2 specific sensors');
    expect(s(sel({ sensor_types: ['ping'], sensor_ids: [121] }))).toBe(
      'Ping sensors, plus rt1 / Backup',
    );
    expect(s(sel({ group_ids: [1, 2, 3], device_ids: [10] }))).toBe(
      'All sensors in Switches, Access, Routers or 1 more',
    );
  });
  it('Hebrew', async () => {
    await i18n.changeLanguage('he');
    expect(s(ALL_SCOPE)).toBe('כל החיישנים');
    expect(s(sel({ sensor_types: ['config_backup'], group_ids: [1] }))).toBe(
      'חיישני גיבוי תצורה תחת Switches',
    );
    expect(s(sel({ sensor_ids: [121, 5] }))).toBe('2 חיישנים מסוימים');
  });
});
