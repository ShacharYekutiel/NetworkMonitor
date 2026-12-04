// [dash-D1] The dashboard preferences of the account (data-model § [dash-D1] Preferences):
// `dashboard.home`, `dashboard.order` and the `dashvars.<id>` family. Always in the account
// (useAccountPref), never in browser storage (owner rule 5).
import { useCallback } from 'react';
import type { PrefKey } from '../lib/prefs';
import { useAuth } from './auth';
import { useAccountPref } from './prefs';

// The shared PrefKey union lists the network line's keys; the dashboard keys are cast here.
const HOME_KEY = 'dashboard.home' as PrefKey;
const ORDER_KEY = 'dashboard.order' as PrefKey;
const varsKey = (id: number) => `dashvars.${id}` as PrefKey;
export const DASHVARS_MAX_KEYS = 30;
const DASHVARS_RE = /^dashvars\.([1-9][0-9]{0,9})$/;

export type HomePref = 'overview' | number;

export function normalizeHome(v: unknown): HomePref | undefined {
  if (v === 'overview') return 'overview';
  return typeof v === 'number' && Number.isInteger(v) && v >= 1 ? v : undefined;
}

export function normalizeOrder(v: unknown): number[] | undefined {
  if (!Array.isArray(v)) return undefined;
  const out: number[] = [];
  for (const x of v)
    if (typeof x === 'number' && Number.isInteger(x) && x >= 1 && !out.includes(x)) out.push(x);
  return out.slice(0, 200);
}

export function normalizeVars(v: unknown): Record<string, number> | undefined {
  if (!v || typeof v !== 'object' || Array.isArray(v)) return undefined;
  const out: Record<string, number> = {};
  for (const [k, x] of Object.entries(v as Record<string, unknown>))
    if (/^[a-z][a-z0-9_]{0,15}$/.test(k) && typeof x === 'number' && Number.isInteger(x) && x >= 1)
      out[k] = x;
  return Object.keys(out).length ? Object.fromEntries(Object.entries(out).slice(0, 10)) : {};
}

/** `dashboard.home` ("overview" when absent). `null` removes the key. */
export function useHomePref(): [HomePref, (v: HomePref | null) => void] {
  const [v, set] = useAccountPref<HomePref | null>(HOME_KEY, 'overview', {
    normalize: normalizeHome,
  });
  return [v ?? 'overview', set];
}

/** `dashboard.order` (empty = by name). */
export function useOrderPref(): [number[], (v: number[]) => void] {
  return useAccountPref<number[]>(ORDER_KEY, [], { normalize: normalizeOrder });
}

/** Open order of this page session (most recent last): which `dashvars` key to give up at 30. */
const opened: number[] = [];
export function noteOpened(id: number): void {
  const i = opened.indexOf(id);
  if (i >= 0) opened.splice(i, 1);
  opened.push(id);
}

/**
 * The `dashvars.*` key to remove before adding one for `id`, or null when there is room. Keys of
 * dashboards not opened in this session go first (lowest id first), then the least recently
 * opened.
 */
export function varsKeyToEvict(prefs: Record<string, unknown>, id: number): string | null {
  const ids = Object.keys(prefs)
    .map((k) => DASHVARS_RE.exec(k))
    .filter((m): m is RegExpExecArray => !!m)
    .map((m) => Number(m[1]));
  if (ids.includes(id) || ids.length < DASHVARS_MAX_KEYS) return null;
  const rank = (x: number) => opened.indexOf(x);
  const victim = [...ids].sort((a, b) => rank(a) - rank(b) || a - b)[0];
  return `dashvars.${victim}`;
}

/** The viewer's variable choices of dashboard `id` (`dashvars.<id>`). */
export function useDashVars(
  id: number,
): [Record<string, number>, (key: string, value: number | null) => void] {
  const { user } = useAuth();
  const [vars, setVars] = useAccountPref<Record<string, number>>(
    varsKey(id),
    {},
    {
      normalize: normalizeVars,
      toStored: (v) => (Object.keys(v).length ? v : null),
    },
  );
  // at 30 keys, the key to remove before this one is added (data-model § Preferences)
  const victim = varsKeyToEvict(user?.preferences ?? {}, id);
  const [, removeVictim] = useAccountPref<null>((victim ?? 'dashvars.none') as PrefKey, null, {
    normalize: () => undefined,
    toStored: () => null,
  });
  const choose = useCallback(
    (key: string, value: number | null) => {
      if (victim) removeVictim(null);
      setVars((prev) => {
        const next = { ...prev };
        if (value === null) delete next[key];
        else next[key] = value;
        return next;
      });
    },
    [victim, removeVictim, setVars],
  );
  return [vars, choose];
}
