// [prefs] Per-account UI preferences: the keys the frontend uses, and the per-browser
// one-time adoption of the values that releases before account preferences kept in localStorage.
//
// The server-side whitelist (types, caps) is backend/netmon/services/preferences.py; a new key
// needs an entry there. The hook and the provider are in hooks/prefs.tsx.

/** Every preference key the UI uses (the `table.<id>` family is built with `tablePrefKey`). */
export const PREF_KEYS = [
  'theme',
  'topology.neighbors',
  'topology.stale',
  'topology.traffic',
  'topology.group',
  'logs.live',
  'sensor.history_range',
  'menu.pinned',
  'menu.tab',
  'tree.expanded',
  'ports.columns',
  'assistant.chat_model',
] as const;
export type PrefKey = (typeof PREF_KEYS)[number] | `table.${string}`;

export const tablePrefKey = (tableId: string): PrefKey => `table.${tableId}`;

/** How long quick changes are coalesced into one PATCH. */
export const PREF_DEBOUNCE_MS = 300;

type Store = Pick<Storage, 'getItem' | 'setItem' | 'removeItem'>;

export function safeLocalStorage(): Store | null {
  try {
    return typeof localStorage === 'undefined' ? null : localStorage;
  } catch {
    return null;
  }
}

/** localStorage key of the keys this browser has already offered to the account of `userId`. */
export const adoptedKey = (userId: number) => `netmon.prefs.adopted.${userId}`;

export function readAdopted(userId: number, storage: Store | null = safeLocalStorage()): string[] {
  try {
    const v: unknown = JSON.parse(storage?.getItem(adoptedKey(userId)) ?? '[]');
    return Array.isArray(v) ? v.filter((x): x is string => typeof x === 'string') : [];
  } catch {
    return [];
  }
}

/**
 * Marks `key` as adopted for `userId` in this browser: from now on its old localStorage value is
 * never read again (signed in). Returns false when it already was marked (or storage is blocked
 * and nothing can be remembered: then nothing is adopted either, so nothing is adopted twice).
 */
export function markAdopted(
  userId: number,
  key: string,
  storage: Store | null = safeLocalStorage(),
): boolean {
  if (!storage) return false;
  const done = readAdopted(userId, storage);
  if (done.includes(key)) return false;
  try {
    storage.setItem(adoptedKey(userId), JSON.stringify([...done, key]));
    return true;
  } catch {
    return false;
  }
}

/** A JSON value from localStorage (undefined when absent or malformed). */
export function readJson(key: string, storage: Store | null = safeLocalStorage()): unknown {
  try {
    const raw = storage?.getItem(key);
    return raw === null || raw === undefined ? undefined : JSON.parse(raw);
  } catch {
    return undefined;
  }
}

export function writeJson(key: string, v: unknown, storage: Store | null = safeLocalStorage()) {
  try {
    storage?.setItem(key, JSON.stringify(v));
  } catch {
    /* storage blocked or full */
  }
}

// --- value normalizers (an account or legacy value that does not fit reads as "not set") ------

export const asBool = (v: unknown): boolean | undefined => (typeof v === 'boolean' ? v : undefined);

export const asId = (v: unknown): number | null | undefined =>
  v === null ? null : Number.isInteger(v) && (v as number) > 0 ? (v as number) : undefined;

export function asEnum<T extends string>(values: readonly T[]) {
  return (v: unknown): T | undefined =>
    typeof v === 'string' && (values as readonly string[]).includes(v) ? (v as T) : undefined;
}

const MODEL_ID = /^[A-Za-z0-9][A-Za-z0-9._:/@+-]{0,199}$/;
export const asModelId = (v: unknown): string | null | undefined =>
  v === null ? null : typeof v === 'string' && MODEL_ID.test(v) ? v : undefined;

const TREE_KEY = /^[gd][1-9][0-9]{0,9}$/;
export const MAX_TREE_ENTRIES = 500;

/** Open/closed tree nodes: valid entries only, the most recent MAX_TREE_ENTRIES. */
export function asTreeExpanded(v: unknown): Record<string, boolean> | undefined {
  if (!v || typeof v !== 'object' || Array.isArray(v)) return undefined;
  const entries = Object.entries(v as Record<string, unknown>).filter(
    (e): e is [string, boolean] => TREE_KEY.test(e[0]) && typeof e[1] === 'boolean',
  );
  return Object.fromEntries(entries.slice(-MAX_TREE_ENTRIES));
}
