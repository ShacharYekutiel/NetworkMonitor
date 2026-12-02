// [grouping] group / device override form <-> API (the four keys, ranges, only changes sent).
import { describe, expect, it } from 'vitest';
import type { EffectiveAlertGrouping } from '../api/types';
import {
  GROUPING_INHERIT_ALL,
  groupingDecidedByOverride,
  groupingFormErrors,
  groupingFormFrom,
  groupingFormToInput,
  hasGroupingErrors,
  isGroupingOverridden,
} from './groupingOverride';

describe('[grouping] override form', () => {
  it('round-trips a stored override', () => {
    const f = groupingFormFrom({
      grouping: 'off',
      min_sensors: 2,
      window_s: 0,
      join_max_age_h: null,
    });
    expect(f).toEqual({ grouping: 'off', min_sensors: '2', window_s: '0', join_max_age_h: '' });
    expect(groupingFormFrom(null)).toEqual({
      grouping: 'inherit',
      min_sensors: '',
      window_s: '',
      join_max_age_h: '',
    });
  });

  it('validates each range; empty means inherit; 0 is allowed for W and A', () => {
    const ok = groupingFormErrors({
      grouping: 'on',
      min_sensors: '2',
      window_s: '0',
      join_max_age_h: '0',
    });
    expect(hasGroupingErrors(ok)).toBe(false);
    expect(
      groupingFormErrors({
        grouping: 'on',
        min_sensors: '1',
        window_s: '301',
        join_max_age_h: '721',
      }),
    ).toEqual({ min_sensors: true, window_s: true, join_max_age_h: true });
    expect(
      groupingFormErrors({
        grouping: 'on',
        min_sensors: '51',
        window_s: '-1',
        join_max_age_h: '1.5',
      }),
    ).toEqual({ min_sensors: true, window_s: true, join_max_age_h: true });
    expect(
      hasGroupingErrors(
        groupingFormErrors({
          grouping: 'inherit',
          min_sensors: ' ',
          window_s: '',
          join_max_age_h: '',
        }),
      ),
    ).toBe(false);
  });

  it('sends only the keys that changed (null = inherit)', () => {
    const stored = {
      grouping: 'off' as const,
      min_sensors: 2,
      window_s: null,
      join_max_age_h: null,
    };
    expect(groupingFormToInput(groupingFormFrom(stored), stored)).toBeUndefined();
    expect(
      groupingFormToInput(
        { grouping: 'inherit', min_sensors: '', window_s: '10', join_max_age_h: '' },
        stored,
      ),
    ).toEqual({ grouping: 'inherit', min_sensors: null, window_s: 10 });
    // a new device: everything inherit sends nothing
    expect(groupingFormToInput(groupingFormFrom(null), undefined)).toBeUndefined();
    expect(
      groupingFormToInput({ grouping: 'on', min_sensors: '', window_s: '', join_max_age_h: '0' }),
    ).toEqual({ grouping: 'on', join_max_age_h: 0 });
    // invalid → nothing (the form shows the error and the save button is disabled)
    expect(
      groupingFormToInput({ grouping: 'on', min_sensors: '99', window_s: '', join_max_age_h: '' }),
    ).toBeUndefined();
  });

  it('knows which keys an override decides', () => {
    expect(isGroupingOverridden(GROUPING_INHERIT_ALL)).toBe(false);
    expect(isGroupingOverridden({ ...GROUPING_INHERIT_ALL, window_s: 0 })).toBe(true);
    const g = { source: 'global' as const, source_id: null, source_name: null };
    const eff: EffectiveAlertGrouping = {
      grouping: { value: true, ...g },
      min_sensors: { value: 2, source: 'group', source_id: 4, source_name: 'Lab' },
      window_s: { value: 30, ...g },
      join_max_age_h: { value: 1, source: 'device', source_id: 9, source_name: 'core-sw' },
      too_few_sensors: false,
      effective: true,
    };
    expect(groupingDecidedByOverride(eff).map((d) => d.key)).toEqual([
      'min_sensors',
      'join_max_age_h',
    ]);
    expect(groupingDecidedByOverride(null)).toEqual([]);
  });
});
