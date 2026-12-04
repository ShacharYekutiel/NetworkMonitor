// Test helper (Vitest only; never imported by the app): reproduces the stale-mutationFn race.
//
// useMutation hands a new options object (and so a new `mutationFn` closure) to its observer only in
// a passive effect, after the commit that already shows the new state. When that state was set
// outside a click (setState in a useEffect, or in another mutation's onSuccess), React runs those
// passive effects in a later Scheduler task: after each commit it yields for a paint. A click that
// lands in between sees the new values on the screen while the mutation still runs the previous
// render's closure and sends the previous (stale or empty) values.
//
// clickWhenReady hits that window deterministically: <RaceProbe> (a React Profiler around the
// tree under test) reports every commit, and the helper clicks `target()` in the microtask right
// after the first commit in which `ready()` holds, i.e. before that commit's passive effects ran.
// Nothing in React or TanStack Query is mocked: a click handler that sets state still makes React
// flush the pending effects first, as in a browser. Code that builds the request body in the
// handler (`mutate(body)`) does not depend on the window.
//
// The window exists when that commit is a default-priority one. React renders pending default
// updates together with any synchronous one (a query result arriving through
// useSyncExternalStore is synchronous) and then runs the effects at once, which hides the race. In
// the browser, unrelated responses arrive at independent times; tests delay them with
// `stubFetch(..., delayMs)` so they do not coincide with the commit under test.
import { Profiler, useLayoutEffect, useState, type ReactNode } from 'react';
import { act } from '@testing-library/react';
import { vi } from 'vitest';
import type { Call } from './v13';

const commitListeners = new Set<() => void>();

/** Wrap the tree under test; reports each commit to clickWhenReady. */
export function RaceProbe({ children }: { children: ReactNode }) {
  return (
    <Profiler id="race-probe" onRender={() => commitListeners.forEach((l) => queueMicrotask(l))}>
      {children}
    </Profiler>
  );
}

type ActGlobal = { IS_REACT_ACT_ENVIRONMENT?: boolean };

/**
 * Clicks `target()` right after the first commit that makes `ready()` true (before that commit's
 * passive effects). Rejects after `timeout` ms. The tree must be rendered inside <RaceProbe>.
 */
export async function clickWhenReady(
  ready: () => boolean,
  target: () => HTMLElement | null,
  { timeout = 4000 }: { timeout?: number } = {},
): Promise<void> {
  const g = globalThis as ActGlobal;
  const prevAct = g.IS_REACT_ACT_ENVIRONMENT;
  // the updates under test happen outside act(), as in the browser
  g.IS_REACT_ACT_ENVIRONMENT = false;
  let stop = () => {};
  try {
    await new Promise<void>((resolve, reject) => {
      const tryClick = () => {
        if (!ready()) return;
        const el = target();
        if (!el) return;
        stop();
        el.click();
        resolve();
      };
      const timer = setTimeout(() => {
        stop();
        reject(new Error('clickWhenReady: the screen never became ready'));
      }, timeout);
      commitListeners.add(tryClick);
      stop = () => {
        commitListeners.delete(tryClick);
        clearTimeout(timer);
      };
      tryClick();
    });
  } finally {
    stop();
    g.IS_REACT_ACT_ENVIRONMENT = prevAct;
  }
}

/** The value of an input / textarea / select (for `ready` predicates). */
export function valueOf(el: Element | null): string | undefined {
  return el && 'value' in el ? String((el as HTMLInputElement).value) : undefined;
}

export type DelayedRoute = (
  method: string,
  url: string,
  body: unknown,
) => { status: number; body?: unknown; delayMs?: number } | undefined;

/** Like v13 mockFetch, with an optional per-response delay. Returns the recorded calls. */
export function stubFetch(route: DelayedRoute): Call[] {
  const calls: Call[] = [];
  vi.stubGlobal(
    'fetch',
    vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = typeof input === 'string' ? input : input.toString();
      const method = (init?.method ?? 'GET').toUpperCase();
      const body = typeof init?.body === 'string' && init.body ? JSON.parse(init.body) : init?.body;
      calls.push({ method, url, body });
      const r = route(method, url, body) ?? {
        status: 404,
        body: { error: { code: 'not_found', message: 'nf', details: null } },
      };
      if (r.delayMs) await new Promise((res) => setTimeout(res, r.delayMs));
      return new Response(r.body === undefined ? null : JSON.stringify(r.body), {
        status: r.status,
        headers: { 'Content-Type': 'application/json' },
      });
    }),
  );
  return calls;
}

/**
 * A prop that changes from outside a click, as when a query refetches or another mutation's
 * onSuccess writes the cache: render `<Host render={(v) => ...} />`, then call `swap(next)` (from
 * outside act(), e.g. while clickWhenReady waits).
 */
export function swappable<T>(initial: T) {
  const holder: { set: ((v: T) => void) | null } = { set: null };
  function Host({ render }: { render: (v: T) => ReactNode }) {
    const [v, setV] = useState(initial);
    useLayoutEffect(() => {
      holder.set = setV;
    }, []);
    return <>{render(v)}</>;
  }
  const swap = (v: T) => {
    if (!holder.set) throw new Error('swappable: Host is not mounted');
    holder.set(v);
  };
  return { Host, swap };
}

/** Lets pending requests (session, providers) finish before the change under test. */
export const settle = (ms = 50) => act(() => new Promise<void>((r) => setTimeout(r, ms)));
