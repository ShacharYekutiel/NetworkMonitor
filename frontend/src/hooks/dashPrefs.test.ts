// [dash-D1] The dashboard preferences: value shapes and the 30-key rule of `dashvars.*`.
import { describe, expect, it } from 'vitest';
import {
  DASHVARS_MAX_KEYS,
  noteOpened,
  normalizeHome,
  normalizeOrder,
  normalizeVars,
  varsKeyToEvict,
} from './dashPrefs';

describe('[dash-D1] dashboard preferences', () => {
  it('dashboard.home: "overview" or an id ≥ 1', () => {
    expect(normalizeHome('overview')).toBe('overview');
    expect(normalizeHome(4)).toBe(4);
    expect(normalizeHome(0)).toBeUndefined();
    expect(normalizeHome(1.5)).toBeUndefined();
    expect(normalizeHome('4')).toBeUndefined();
  });

  it('dashboard.order: distinct ids ≥ 1, at most 200', () => {
    expect(normalizeOrder([3, 3, 'x', 0, 2])).toEqual([3, 2]);
    expect(normalizeOrder('x')).toBeUndefined();
    expect(normalizeOrder(Array.from({ length: 250 }, (_, i) => i + 1))).toHaveLength(200);
  });

  it('dashvars.<id>: {key: id ≥ 1}, at most 10', () => {
    expect(normalizeVars({ dev: 7, Bad: 1, grp: 0, x: 'y' })).toEqual({ dev: 7 });
    expect(normalizeVars([1])).toBeUndefined();
    expect(normalizeVars(null)).toBeUndefined();
    const many = Object.fromEntries(Array.from({ length: 12 }, (_, i) => [`v${i}`, i + 1]));
    expect(Object.keys(normalizeVars(many)!)).toHaveLength(10);
  });

  it('at 30 keys one is given up before a new one: never opened first, then least recent', () => {
    const prefs: Record<string, unknown> = { theme: 'dark', 'dashvars.0x': {} };
    for (let i = 1; i <= DASHVARS_MAX_KEYS; i++) prefs[`dashvars.${i}`] = { v: 1 };
    expect(varsKeyToEvict(prefs, 5)).toBeNull(); // already has a key
    expect(varsKeyToEvict({ 'dashvars.1': {} }, 99)).toBeNull(); // room left
    expect(varsKeyToEvict(prefs, 99)).toBe('dashvars.1'); // none opened: lowest id
    for (let i = 1; i <= DASHVARS_MAX_KEYS; i++) noteOpened(i);
    noteOpened(1); // 1 is now the most recent; 2 the least
    expect(varsKeyToEvict(prefs, 99)).toBe('dashvars.2');
  });
});
