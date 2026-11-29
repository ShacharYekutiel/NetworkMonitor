// [prefs] pure helpers: adoption marker, value normalizers, table / port-column values.
import { describe, expect, it } from 'vitest';
import {
  ADOPTION_OWNER_KEY,
  adoptedKey,
  adoptionOwner,
  claimAdoption,
  clearSignedInCache,
  legacyStorageKeys,
  mayAdopt,
  PREF_KEYS,
  removeLegacy,
  THEME_HINT_KEY,
  asEnum,
  asId,
  asModelId,
  asTreeExpanded,
  markAdopted,
  MAX_TREE_ENTRIES,
  readAdopted,
} from './prefs';
import { isEmptyLayout, normalizeLayout } from './tableLayout';
import {
  asPortColumns,
  COLUMNS_KEY,
  COLUMNS_KNOWN_KEY,
  DEFAULT_COLUMNS,
  legacyPortColumns,
  PORT_COLUMNS,
  resolveColumns,
  storePortColumns,
} from './ports';

function memStore() {
  const m = new Map<string, string>();
  return {
    getItem: (k: string) => m.get(k) ?? null,
    setItem: (k: string, v: string) => void m.set(k, v),
    removeItem: (k: string) => void m.delete(k),
  };
}

describe('[prefs] adoption marker', () => {
  it('marks a key once per user', () => {
    const s = memStore();
    expect(markAdopted(7, 'theme', s)).toBe(true);
    expect(markAdopted(7, 'theme', s)).toBe(false);
    expect(markAdopted(8, 'theme', s)).toBe(true);
    expect(readAdopted(7, s)).toEqual(['theme']);
    s.setItem(adoptedKey(9), '{broken');
    expect(readAdopted(9, s)).toEqual([]);
    // no storage: nothing can be remembered, so nothing is adopted
    expect(markAdopted(7, 'x', null)).toBe(false);
  });
});

describe('[prefs] normalizers', () => {
  it('ids, enums and model ids', () => {
    expect(asId(3)).toBe(3);
    expect(asId(null)).toBeNull();
    expect(asId(0)).toBeUndefined();
    expect(asId('3')).toBeUndefined();
    expect(asId(1.5)).toBeUndefined();
    expect(asEnum(['a', 'b'])('b')).toBe('b');
    expect(asEnum(['a', 'b'])('c')).toBeUndefined();
    expect(asModelId('us.anthropic.claude-x:0')).toBe('us.anthropic.claude-x:0');
    expect(asModelId('a b')).toBeUndefined();
  });

  it('tree: valid entries only, the most recent ones up to the cap', () => {
    expect(asTreeExpanded({ g1: false, d2: true, x3: true, g4: 1 })).toEqual({
      g1: false,
      d2: true,
    });
    expect(asTreeExpanded([])).toBeUndefined();
    const many = Object.fromEntries(
      Array.from({ length: MAX_TREE_ENTRIES + 10 }, (_, i) => [`d${i + 1}`, true]),
    );
    const capped = asTreeExpanded(many)!;
    expect(Object.keys(capped)).toHaveLength(MAX_TREE_ENTRIES);
    expect(capped.d1).toBeUndefined();
    expect(capped[`d${MAX_TREE_ENTRIES + 10}`]).toBe(true);
  });

  it('table layout: ids and widths the account accepts', () => {
    expect(
      normalizeLayout({
        order: ['name', 'bad id', 3, 'status'],
        widths: { name: 10, status: 9000, 'x y': 100, time: 120.4 },
      }),
    ).toEqual({ order: ['name', 'status'], widths: { name: 24, status: 4000, time: 120 } });
    expect(isEmptyLayout(normalizeLayout('x'))).toBe(true);
  });

  it('port columns: stored shape, new defaults added once, earlier per-browser keys', () => {
    expect(asPortColumns({ shown: ['vlan', 'nope'], known: PORT_COLUMNS })).toEqual({
      shown: ['vlan'],
      known: PORT_COLUMNS,
    });
    expect(asPortColumns(['vlan'])).toBeUndefined();
    expect(resolveColumns(undefined)).toEqual(DEFAULT_COLUMNS);
    expect(resolveColumns(storePortColumns(['vlan']))).toEqual(['vlan']);
    // saved before 'connIp' existed: the new default column shows once
    expect(resolveColumns({ shown: ['vlan'], known: ['vlan', 'status'] })).toContain('connIp');
    const s = memStore();
    expect(legacyPortColumns(s)).toBeUndefined();
    s.setItem(COLUMNS_KEY, JSON.stringify(['status', 'vlan']));
    s.setItem(COLUMNS_KNOWN_KEY, JSON.stringify(PORT_COLUMNS));
    expect(legacyPortColumns(s)).toEqual({ shown: ['status', 'vlan'], known: PORT_COLUMNS });
  });
});

describe('[1.7.0] one adoption per browser', () => {
  function listStore(init: Record<string, string> = {}) {
    const m = new Map(Object.entries(init));
    return {
      getItem: (k: string) => m.get(k) ?? null,
      setItem: (k: string, v: string) => void m.set(k, v),
      removeItem: (k: string) => void m.delete(k),
      get length() {
        return m.size;
      },
      key: (i: number) => [...m.keys()][i] ?? null,
      has: (k: string) => m.has(k),
    };
  }

  it('the first account claims; nobody else may adopt', () => {
    const s = listStore();
    expect(adoptionOwner(s)).toBeNull();
    expect(mayAdopt(5, s)).toBe(true);
    expect(claimAdoption(5, s)).toBe(true);
    expect(claimAdoption(5, s)).toBe(true);
    expect(claimAdoption(6, s)).toBe(false);
    expect(mayAdopt(6, s)).toBe(false);
    expect(s.getItem(ADOPTION_OWNER_KEY)).toBe('{"user":5}');
    expect(claimAdoption(5, null)).toBe(false);
  });

  it('a 1.6.0 browser (per-user markers): the lowest marked user is the owner', () => {
    const s = listStore({ [adoptedKey(9)]: '[]', [adoptedKey(4)]: '["theme"]', other: 'x' });
    expect(adoptionOwner(s)).toBe(4);
    expect(mayAdopt(9, s)).toBe(false);
    expect(s.getItem(ADOPTION_OWNER_KEY)).toBe('{"user":4}');
  });

  it('legacy keys of every preference, removed after the adoption', () => {
    expect(legacyStorageKeys('theme', 1)).toEqual(['netmon.theme']);
    expect(legacyStorageKeys('table.ports', 1)).toEqual(['netmon.table.ports']);
    expect(legacyStorageKeys('topology.stale', 1)).toEqual(['netmon.topology.stale']);
    expect(legacyStorageKeys('ports.columns', 1)).toEqual([
      'netmon.ports.columns',
      'netmon.ports.columns.known',
    ]);
    expect(legacyStorageKeys('assistant.chat_model', 3)).toEqual(['nm.assistant.chatModel.3']);
    for (const k of PREF_KEYS) expect(legacyStorageKeys(k, 1).length, k).toBeGreaterThan(0);
    const s = listStore({ 'netmon.ports.columns': '[]', 'netmon.ports.columns.known': '[]' });
    removeLegacy('ports.columns', 1, s);
    expect(s.length).toBe(0);
  });

  it('signed out: the theme hint and the legacy theme are cleared', () => {
    const s = listStore({ [THEME_HINT_KEY]: 'light', 'netmon.theme': 'dark', keep: '1' });
    clearSignedInCache(s);
    expect(s.has(THEME_HINT_KEY)).toBe(false);
    expect(s.has('netmon.theme')).toBe(false);
    expect(s.has('keep')).toBe(true);
  });
});
