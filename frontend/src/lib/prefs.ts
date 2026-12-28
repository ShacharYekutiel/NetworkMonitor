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
/** [1.8.0] Keys born in the account (no value was ever kept in the browser, nothing to adopt). */
export const ACCOUNT_ONLY_PREF_KEYS = [
  'notification_log.view',
  'notifications.tab',
  'report.button', // [1.8.1] the floating report button is shown (true)
  // [ops] My operations (api.md § [ops] Account preferences)
  'operations.toast', // "all" | "failures" | "off" (default "all")
  'operations.toast_own_screen', // also toast on the operation's own screen (default false)
  'exports.mode', // "direct" | "background": the export buttons' preselected choice
  'operations.scheduled', // [ops-sched] also record and show scheduled runs I configured
  'flows_cloud', // [1.10.0] Flows page, cloud scope: {scope, action, group, breakdown_by}
  'update.dismissed', // [1.10.0] the release version whose "new version" banner was dismissed
  'flows_saved_filters', // [1.10.0 search] saved named filters of the Flows search: [{name, expr}]
] as const;
export type PrefKey =
  (typeof PREF_KEYS)[number] | (typeof ACCOUNT_ONLY_PREF_KEYS)[number] | `table.${string}`;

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

// --- [1.7.0] one adoption per browser ----------------------------------------------------------
//
// The values a browser stored before account preferences existed ("legacy" keys) belong to whoever
// used that browser then. They are offered to ONE account only: the first that signs in after the
// upgrade ("owner", remembered under ADOPTION_OWNER_KEY). Each key is removed from the browser once
// the owner's account has a value for it (adopted, or already set). No other account ever reads
// them, and no value cached while signed in (the theme paint hint) is a legacy key.

/** The account that adopts this browser's legacy values: `{"user": <id>}`. */
export const ADOPTION_OWNER_KEY = 'netmon.prefs.adoption';
const ADOPTED_PREFIX = 'netmon.prefs.adopted.';

type ListStore = Store & { readonly length?: number; key?: (i: number) => string | null };

/**
 * The adoption owner of this browser, or null when no account signed in since the upgrade.
 * Browsers of release 1.6.0 kept a per-user marker (`netmon.prefs.adopted.<id>`) instead: the
 * adoption already happened there, so the (lowest) user with a marker is the owner.
 */
export function adoptionOwner(storage: ListStore | null = safeLocalStorage()): number | null {
  if (!storage) return null;
  try {
    const v: unknown = JSON.parse(storage.getItem(ADOPTION_OWNER_KEY) ?? 'null');
    const id = (v as { user?: unknown } | null)?.user;
    if (Number.isInteger(id)) return id as number;
    const ids: number[] = [];
    for (let i = 0; i < (storage.length ?? 0); i++) {
      const k = storage.key?.(i);
      if (k?.startsWith(ADOPTED_PREFIX)) {
        const n = Number(k.slice(ADOPTED_PREFIX.length));
        if (Number.isInteger(n) && n > 0) ids.push(n);
      }
    }
    if (!ids.length) return null;
    const owner = Math.min(...ids);
    storage.setItem(ADOPTION_OWNER_KEY, JSON.stringify({ user: owner }));
    return owner;
  } catch {
    return null;
  }
}

/** May `userId` read this browser's legacy values (owner, or nobody claimed them yet)? */
export function mayAdopt(userId: number, storage: ListStore | null = safeLocalStorage()): boolean {
  const owner = adoptionOwner(storage);
  return owner === null || owner === userId;
}

/**
 * Claims the legacy values for `userId` when nobody did yet. True when `userId` is the owner.
 * Without storage nothing can be remembered, so nothing is adopted.
 */
export function claimAdoption(
  userId: number,
  storage: ListStore | null = safeLocalStorage(),
): boolean {
  if (!storage) return false;
  const owner = adoptionOwner(storage);
  if (owner !== null) return owner === userId;
  try {
    storage.setItem(ADOPTION_OWNER_KEY, JSON.stringify({ user: userId }));
    return true;
  } catch {
    return false;
  }
}

/** The theme as releases before account preferences stored it (a legacy key). */
export const LEGACY_THEME_KEY = 'netmon.theme';
/**
 * [1.7.0] The last theme shown, kept only to paint the first frame (index.html) before
 * /api/auth/me answers. Never adopted into an account; removed at logout.
 */
export const THEME_HINT_KEY = 'netmon.theme.hint';

/** The localStorage keys that held `key` before account preferences (removed once adopted). */
export function legacyStorageKeys(key: string, userId: number): string[] {
  if (key.startsWith('table.')) return [`netmon.${key}`];
  if (key.startsWith('topology.')) return [`netmon.${key}`];
  switch (key) {
    case 'theme':
      return [LEGACY_THEME_KEY];
    case 'logs.live':
      return ['netmon.logs.live'];
    case 'sensor.history_range':
      return ['netmon.historyRange'];
    case 'menu.pinned':
      return ['netmon.menu.pinned'];
    case 'menu.tab':
      return ['netmon.menu.tab'];
    case 'tree.expanded':
      return ['netmon.treeExpanded'];
    case 'ports.columns':
      return ['netmon.ports.columns', 'netmon.ports.columns.known'];
    case 'assistant.chat_model':
      return [`nm.assistant.chatModel.${userId}`];
    default:
      return [];
  }
}

export function removeLegacy(
  key: string,
  userId: number,
  storage: Store | null = safeLocalStorage(),
) {
  for (const k of legacyStorageKeys(key, userId))
    try {
      storage?.removeItem(k);
    } catch {
      /* storage blocked */
    }
}

/**
 * [1.7.0] Signed out (logout or an expired session): the values this browser cached for the
 * account that was signed in go, so the login page (and the next account) start from the
 * system defaults. Today that is the theme: the paint hint and its legacy key.
 */
export function clearSignedInCache(storage: Store | null = safeLocalStorage()) {
  for (const k of [THEME_HINT_KEY, LEGACY_THEME_KEY])
    try {
      storage?.removeItem(k);
    } catch {
      /* storage blocked */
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
