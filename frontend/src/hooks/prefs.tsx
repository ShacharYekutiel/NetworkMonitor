// [prefs] Per-account UI preferences (docs/api.md "[prefs]").
//
// The account (`user.preferences` of the auth context, from GET /api/auth/me) is the source of
// truth. A change shows at once (optimistic overlay), quick changes are coalesced into one
// PATCH /api/auth/me/preferences (one request in flight at a time, so they never race), the
// response becomes the new account state, and a failed request rolls the keys back with a toast.
// Other tabs and browsers converge when the window regains focus (GET /api/auth/me) or on their
// next PATCH response.
//
// [1.9] Owner decision 9: the request carries only what changed, as a JSON merge patch against
// the account value this window holds (`mergeDiff`): the changed keys, and of an object value
// only its changed fields (a removed field is null). The server merges it into the stored
// preferences, so another window's change to another key, or to another field of the same key
// (the sort vs the hidden columns of a list), is kept. A change that ends where the account
// already is sends nothing.
//
// Signed out (or without the provider, e.g. in a unit test) the hook keeps the value in memory,
// read from / written to its old localStorage key when it has one: the pre-login hint.
import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useRef,
  useState,
  type ReactNode,
} from 'react';
import { useTranslation } from 'react-i18next';
import { endpoints } from '../api/endpoints';
import type { User } from '../api/types';
import { useToast } from '../components/toast';
import { sameJson } from './serverForm';
import {
  asBool,
  claimAdoption,
  markAdopted,
  mayAdopt,
  PREF_DEBOUNCE_MS,
  readAdopted,
  readJson,
  removeLegacy,
  writeJson,
  type PrefKey,
} from '../lib/prefs';

type Overlay = Record<string, { v: unknown; seq: number }>;

const isPlain = (v: unknown): v is Record<string, unknown> =>
  typeof v === 'object' && v !== null && !Array.isArray(v);

/**
 * [1.9] The JSON merge patch (RFC 7386) that turns `base` into `next`, or undefined when they are
 * equal. Objects are compared field by field (recursively; a field missing from `next` is null);
 * anything else (a scalar, an array, an object replacing a non-object) is sent whole. `next`
 * null / undefined removes the key.
 */
export function mergeDiff(base: unknown, next: unknown): unknown {
  if (next === undefined || next === null)
    return base === undefined || base === null ? undefined : null;
  if (!isPlain(base) || !isPlain(next)) return sameJson(base, next) ? undefined : next;
  const out: Record<string, unknown> = {};
  for (const [k, v] of Object.entries(next)) {
    if (v === undefined) continue;
    const d = base[k] === undefined || base[k] === null ? v : mergeDiff(base[k], v);
    if (d !== undefined) out[k] = d;
  }
  for (const k of Object.keys(base))
    if (base[k] !== undefined && base[k] !== null && (next[k] === undefined || next[k] === null))
      out[k] = null;
  return Object.keys(out).length ? out : undefined;
}

type PrefsCtx = {
  userId: number | null;
  /** the account value with the not yet confirmed local changes on top (undefined = not set) */
  get: (key: string) => unknown;
  /**
   * null / undefined removes the key. `onSaved(ok)` is called once the request that carries this
   * change has answered (the adoption marks a key only after it reached the account).
   */
  set: (key: string, v: unknown, onSaved?: (ok: boolean) => void) => void;
};

const Ctx = createContext<PrefsCtx | null>(null);

const FOCUS_REFETCH_MS = 2000;
const NO_OVERLAY: Overlay = {};

export function PrefsProvider({
  user,
  setUser,
  children,
}: {
  user: User | null;
  setUser: (u: User) => void;
  children: ReactNode;
}) {
  const { t } = useTranslation();
  const toast = useToast();
  const userId = user?.id ?? null;
  // the overlay belongs to one account (`uid`); a stale one is ignored
  const [overlayState, setOverlay] = useState<{ uid: number | null; o: Overlay }>({
    uid: null,
    o: {},
  });
  const overlayRef = useRef<Overlay>({});
  const queue = useRef<Record<string, unknown>>({});
  const callbacks = useRef<((ok: boolean) => void)[]>([]);
  // at most one failure toast per page session (a failing server must not flood the screen)
  const failureShown = useRef(false);
  const inflight = useRef(false);
  const timer = useRef<ReturnType<typeof setTimeout> | undefined>(undefined);
  const seq = useRef(0);
  const uidRef = useRef(userId);
  const flushRef = useRef<(unloading?: boolean) => void>(() => undefined);
  // false once the provider is gone: a request settling later sends nothing back into React
  const mounted = useRef(true);
  // the account values this window holds: what a change is diffed against
  const prefsRef = useRef<Record<string, unknown> | undefined>(user?.preferences);
  prefsRef.current = user?.preferences;

  const putOverlay = (next: Overlay) => {
    overlayRef.current = next;
    setOverlay({ uid: uidRef.current, o: next });
  };

  // another account (or signed out): nothing pending carries over. Done while rendering, not in
  // an effect: the children's effects (the adoption) run before this provider's own effects.
  if (uidRef.current !== userId) {
    uidRef.current = userId;
    clearTimeout(timer.current);
    queue.current = {};
    callbacks.current = [];
    overlayRef.current = {};
  }

  const schedule = useCallback(() => {
    clearTimeout(timer.current);
    timer.current = setTimeout(() => flushRef.current(), PREF_DEBOUNCE_MS);
  }, []);

  /** `unloading`: the page goes away, send now even beside a request in flight */
  flushRef.current = (unloading = false) => {
    if (inflight.current && !unloading) return;
    const batch = queue.current;
    const keys = Object.keys(batch);
    if (!keys.length) return;
    queue.current = {};
    const done = callbacks.current;
    callbacks.current = [];
    const report = (ok: boolean) => done.forEach((cb) => cb(ok));
    // [1.9] only what differs from the account value this window holds
    const patch: Record<string, unknown> = {};
    for (const k of keys) {
      const d = mergeDiff(prefsRef.current?.[k], batch[k]);
      if (d !== undefined) patch[k] = d;
    }
    const sent = Object.fromEntries(keys.map((k) => [k, overlayRef.current[k]?.seq]));
    const uid = uidRef.current;
    // drop the overlay of the keys this request settled (unless changed again since)
    const settle = () => {
      const next = { ...overlayRef.current };
      for (const k of keys) if (next[k]?.seq === sent[k]) delete next[k];
      putOverlay(next);
    };
    if (!Object.keys(patch).length) {
      // every change ended where the account already is: nothing to send
      settle();
      report(true);
      return;
    }
    inflight.current = true;
    endpoints
      // keepalive: a change made just before a navigation / reload still reaches the account
      .patchMyPreferences(patch, { keepalive: true })
      .then((r) => {
        if (!mounted.current || uidRef.current !== uid) return;
        setUser(r.user);
        settle();
        report(true);
      })
      .catch(() => {
        if (!mounted.current || uidRef.current !== uid) return;
        settle(); // back to the account value
        report(false);
        if (failureShown.current) return;
        failureShown.current = true;
        toast.push('error', t('prefs.saveFailed'));
      })
      .finally(() => {
        inflight.current = false;
        if (mounted.current && Object.keys(queue.current).length) schedule();
      });
  };

  // the provider goes away (sign-out screen, app teardown): what is pending is still sent, never
  // dropped, but nothing that settles afterwards touches state
  useEffect(() => {
    mounted.current = true;
    return () => {
      mounted.current = false;
      clearTimeout(timer.current);
      flushRef.current(true);
    };
  }, []);

  // send what is pending when the page goes away (best effort)
  useEffect(() => {
    const now = () => {
      clearTimeout(timer.current);
      flushRef.current(true);
    };
    window.addEventListener('pagehide', now);
    return () => window.removeEventListener('pagehide', now);
  }, []);

  // converge with other tabs / browsers: re-read the account when this window comes back
  useEffect(() => {
    if (userId === null) return;
    let last = Date.now();
    const idle = () => !inflight.current && !Object.keys(queue.current).length;
    const onFocus = () => {
      if (document.visibilityState === 'hidden' || !idle()) return;
      if (Date.now() - last < FOCUS_REFETCH_MS) return;
      last = Date.now();
      endpoints
        .me()
        .then((r) => {
          if (uidRef.current === r.user.id && idle()) setUser(r.user);
        })
        .catch(() => undefined);
    };
    window.addEventListener('focus', onFocus);
    document.addEventListener('visibilitychange', onFocus);
    return () => {
      window.removeEventListener('focus', onFocus);
      document.removeEventListener('visibilitychange', onFocus);
    };
  }, [userId, setUser]);

  const prefs = user?.preferences;
  const overlay = overlayState.uid === userId ? overlayState.o : NO_OVERLAY;
  const value = useMemo<PrefsCtx>(
    () => ({
      userId,
      get: (key) => (key in overlay ? overlay[key].v : prefs?.[key]),
      set: (key, v, onSaved) => {
        if (uidRef.current === null) return;
        if (onSaved) callbacks.current.push(onSaved);
        const stored = v === undefined ? null : v;
        putOverlay({
          ...overlayRef.current,
          [key]: { v: stored === null ? undefined : stored, seq: ++seq.current },
        });
        queue.current = { ...queue.current, [key]: stored };
        schedule();
      },
    }),
    [userId, overlay, prefs, schedule],
  );
  return <Ctx.Provider value={value}>{children}</Ctx.Provider>;
}

/** True once the preferences of a signed-in account are in use. */
export function usePrefsSignedIn(): boolean {
  const c = useContext(Ctx);
  return c !== null && c.userId !== null;
}

export type PrefOptions<T> = {
  /** an account (or old localStorage) value that does not fit reads as not set */
  normalize: (v: unknown) => T | undefined;
  /** what is sent to the account; null removes the key (default: the value itself) */
  toStored?: (v: T) => unknown;
  /**
   * The value releases before account preferences kept in this browser. [1.7.0] Adopted at most
   * once per browser, into the first account that signs in after the upgrade (when that account
   * has none), then removed from the browser; no other account ever reads it. `perUser`: the
   * legacy value was already kept per user (only that user's own copy is read). Without the
   * provider (a standalone component) it is the value shown and `write` keeps it; signed out
   * inside the app nothing is written to the browser.
   */
  legacy?: { read: () => T | undefined; write?: (v: T) => void; perUser?: boolean };
};

/** One preference of the signed-in account (see the file comment). */
export function useAccountPref<T>(
  key: PrefKey,
  def: T,
  opts: PrefOptions<T>,
): [T, (v: T | ((prev: T) => T)) => void] {
  const ctx = useContext(Ctx);
  const userId = ctx?.userId ?? null;
  const signedIn = ctx !== null && userId !== null;
  const { normalize, legacy, toStored } = opts;

  // signed out: in memory, starting from the browser's value
  const [local, setLocal] = useState<T>(() => legacy?.read() ?? def);
  const optsRef = useRef(opts);
  optsRef.current = opts;
  const defRef = useRef(def);
  defRef.current = def;

  // signed out again (logout): back to what this browser holds now
  useEffect(() => {
    if (!signedIn) setLocal(optsRef.current.legacy?.read() ?? defRef.current);
  }, [signedIn]);

  // signed in: the old browser value, if this account may adopt it and has not yet
  const candidate = useMemo(
    () =>
      userId !== null &&
      legacy &&
      !readAdopted(userId).includes(key) &&
      (legacy.perUser || mayAdopt(userId))
        ? legacy.read()
        : undefined,
    // eslint-disable-next-line react-hooks/exhaustive-deps -- once per account and key
    [userId, key],
  );
  const raw = signedIn ? ctx.get(key) : undefined;
  const account = raw === undefined || raw === null ? undefined : normalize(raw);
  const value: T = signedIn ? (account ?? candidate ?? def) : local;

  const latest = useRef(value);
  latest.current = value;
  const accountRef = useRef(account);
  accountRef.current = account;
  const ctxRef = useRef(ctx);
  ctxRef.current = ctx;

  // the adoption: marked only once the account has the value (or needs none); a failed request
  // keeps showing the browser value, and the next page load offers it again
  useEffect(() => {
    if (!signedIn || !legacy) return;
    if (readAdopted(userId).includes(key)) {
      if (legacy.perUser || mayAdopt(userId)) removeLegacy(key, userId); // left by 1.6.0
      return;
    }
    // [1.7.0] another account owns this browser's old values: never read, never written
    if (!legacy.perUser && !claimAdoption(userId)) return;
    const adopted = () => {
      markAdopted(userId, key);
      removeLegacy(key, userId);
    };
    if (accountRef.current !== undefined || candidate === undefined) {
      adopted();
      return;
    }
    ctx.set(key, toStored ? toStored(candidate) : candidate, (ok) => {
      if (ok) adopted();
    });
    // eslint-disable-next-line react-hooks/exhaustive-deps -- once per account and key
  }, [signedIn, userId, key]);

  // stable per key (an effect that depends on the setter does not re-run on every change)
  const set = useCallback(
    (v: T | ((prev: T) => T)) => {
      const next = typeof v === 'function' ? (v as (p: T) => T)(latest.current) : v;
      latest.current = next;
      const c = ctxRef.current;
      const o = optsRef.current;
      if (signedIn && c) c.set(key, o.toStored ? o.toStored(next) : next);
      else {
        setLocal(next);
        // [1.7.0] only standalone (no provider): inside the app, a value chosen while signed
        // out must not become a "legacy" value that an account would adopt later
        if (!c) o.legacy?.write?.(next);
      }
    },
    [signedIn, key],
  );
  return [value, set];
}

const LOGS_LIVE_LEGACY = 'netmon.logs.live';

/** Live tail of the syslog / traps views (`logs.live`, shared by both). */
export function useLogsLive() {
  return useAccountPref<boolean>('logs.live', false, {
    normalize: asBool,
    legacy: {
      read: () => asBool(readJson(LOGS_LIVE_LEGACY)),
      write: (v) => writeJson(LOGS_LIVE_LEGACY, v),
    },
  });
}
