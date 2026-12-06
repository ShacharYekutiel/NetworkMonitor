import { useCallback, useState } from 'react';

// [1.9] A settings form seeded from server data (owner decision 8).
//
// `server` is the form's view of the server copy, built from the query data on every render
// (e.g. `formFrom(settings)`): a plain JSON-like object. The hook keeps three snapshots:
//
// - `values`: what the form shows (the user's edits);
// - `base`: the server values the form was filled from;
// - the last server values seen.
//
// When the server copy changes (another admin saved, a live update, a refetch on focus):
// - the form is not dirty (values == base) → it is refilled silently;
// - the form is dirty → the user's values are kept and `conflict` turns true (the form shows
//   <ServerChangeNotice>); `load()` takes the server copy and drops the edits.
//
// Saving sends only what the user changed: `diff(toBody)` builds the request body from the
// values and from the base the same way and keeps the top-level keys that differ, so a field
// that another admin changed meanwhile and this user never touched is not overwritten. After a
// successful save the form calls `reset(formFrom(response))`.

type Json = unknown;

const isPlain = (v: Json): v is Record<string, Json> =>
  typeof v === 'object' && v !== null && !Array.isArray(v);

/** Structural equality of JSON-like values (key order does not matter). */
export function sameJson(a: Json, b: Json): boolean {
  if (a === b) return true;
  if (Array.isArray(a) || Array.isArray(b)) {
    if (!Array.isArray(a) || !Array.isArray(b) || a.length !== b.length) return false;
    return a.every((x, i) => sameJson(x, b[i]));
  }
  if (isPlain(a) && isPlain(b)) {
    const ka = Object.keys(a).filter((k) => a[k] !== undefined);
    const kb = Object.keys(b).filter((k) => b[k] !== undefined);
    return ka.length === kb.length && ka.every((k) => sameJson(a[k], b[k]));
  }
  return false;
}

/**
 * The top-level keys of `next` whose value differs from `base` (deep comparison). A key listed
 * in `fieldMerged` holds an object the server merges field by field (`smtp` of PUT
 * /api/settings): only its changed fields are sent; any other changed object is sent whole.
 */
export function changedFields<B extends object>(
  next: B,
  base: B,
  fieldMerged: readonly (keyof B)[] = [],
): Partial<B> {
  const out: Partial<B> = {};
  const n = next as Record<string, Json>;
  const b = base as Record<string, Json>;
  for (const k of Object.keys(n)) {
    if (n[k] === undefined || sameJson(n[k], b[k])) continue;
    const nv = n[k];
    const bv = b[k];
    if (fieldMerged.includes(k as keyof B) && isPlain(nv) && isPlain(bv)) {
      (out as Record<string, Json>)[k] = changedFields(nv, bv);
    } else {
      (out as Record<string, Json>)[k] = nv;
    }
  }
  return out;
}

type State<T> = { values: T; base: T; seen: T; conflict: boolean };

export type ServerForm<T> = {
  /** what the form shows */
  values: T;
  /** the server values the form was filled from */
  base: T;
  /** replace / update the values (as a useState setter) */
  setValues: (v: T | ((prev: T) => T)) => void;
  /** one field as a useState-like pair */
  field: <K extends keyof T>(k: K) => [T[K], (v: T[K] | ((prev: T[K]) => T[K])) => void];
  /** the user changed something (values differ from the base) */
  dirty: boolean;
  /** the server copy changed while the form was dirty */
  conflict: boolean;
  /** take the server copy: drop the edits */
  load: () => void;
  /** fill the form from these values (after a save: the form values of the response) */
  reset: (values: T) => void;
  /** the request body with only what the user changed (see `changedFields`) */
  diff: <B extends object>(toBody: (v: T) => B, fieldMerged?: readonly (keyof B)[]) => Partial<B>;
};

export function useServerForm<T extends object>(server: T): ServerForm<T> {
  const [state, setState] = useState<State<T>>(() => ({
    values: server,
    base: server,
    seen: server,
    conflict: false,
  }));
  let st = state;
  // the server copy changed: adjusted while rendering (no flash of stale values)
  if (!sameJson(server, state.seen)) {
    const dirty = !sameJson(state.values, state.base);
    st =
      !dirty || sameJson(server, state.values)
        ? { values: server, base: server, seen: server, conflict: false }
        : { ...state, seen: server, conflict: true };
    setState(st);
  }

  const setValues = useCallback((v: T | ((prev: T) => T)) => {
    setState((s) => ({
      ...s,
      values: typeof v === 'function' ? (v as (p: T) => T)(s.values) : v,
    }));
  }, []);
  const field = <K extends keyof T>(k: K): [T[K], (v: T[K] | ((prev: T[K]) => T[K])) => void] => [
    st.values[k],
    (v) =>
      setState((s) => ({
        ...s,
        values: {
          ...s.values,
          [k]: typeof v === 'function' ? (v as (p: T[K]) => T[K])(s.values[k]) : v,
        },
      })),
  ];
  const load = useCallback(
    () => setState((s) => ({ values: s.seen, base: s.seen, seen: s.seen, conflict: false })),
    [],
  );
  const reset = useCallback(
    (values: T) => setState({ values, base: values, seen: values, conflict: false }),
    [],
  );
  return {
    values: st.values,
    base: st.base,
    setValues,
    field,
    dirty: !sameJson(st.values, st.base),
    conflict: st.conflict,
    load,
    reset,
    diff: (toBody, fieldMerged) => changedFields(toBody(st.values), toBody(st.base), fieldMerged),
  };
}
