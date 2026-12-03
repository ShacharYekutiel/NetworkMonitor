// [ops] My operations: queries, mutations, the own-screen registry and the account preferences.
// Query keys and endpoints: api/operations.ts; live updates: lib/operationsCache.ts.
import { useCallback, useEffect, useRef } from 'react';
import {
  useMutation,
  useQueries,
  useQuery,
  useQueryClient,
  type QueryClient,
} from '@tanstack/react-query';
import {
  FINISHED_PAGE_SIZE,
  isTerminalState,
  newRequestId,
  opsApi,
  qkOps,
  type Operation,
  type OperationSelection,
  type OperationStart,
  type OperationSummary,
  type OperationsPage,
} from '../api/operations';
import { asBool, asEnum } from '../lib/prefs';
import { EXPORTS_MODES, TOAST_PREFS, type ExportsMode, type ToastPref } from '../lib/operations';
import { onOperationFinished, rememberActive } from '../lib/operationsCache';
import { useAuth } from './auth';
import { useAccountPref } from './prefs';

// --- queries ------------------------------------------------------------------------------------

/** The caller's counts (badge, dot). Live through `operations.summary`. */
export function useOperationSummary(enabled = true) {
  const { state } = useAuth();
  return useQuery({
    queryKey: qkOps.summary,
    queryFn: opsApi.summary,
    enabled: enabled && state === 'authenticated',
  });
}

/** Queued + running, newest first (one page of up to ACTIVE_PAGE_SIZE). */
export function useActiveOperations(enabled = true) {
  return useQuery({
    queryKey: qkOps.active,
    queryFn: () => opsApi.list('active', 1),
    enabled,
  });
}

/**
 * The panel's finished list: pages 1..`pages` of FINISHED_PAGE_SIZE ("Show more" adds one).
 * Each page is its own query (`['operations','list','finished', page]`), so frames patch them.
 */
export function useFinishedOperations(pages: number, enabled = true) {
  const results = useQueries({
    queries: Array.from({ length: Math.max(1, pages) }, (_, i) => ({
      queryKey: qkOps.finished(i + 1),
      queryFn: () => opsApi.list('finished', i + 1, FINISHED_PAGE_SIZE),
      enabled,
    })),
  });
  const seen = new Set<number>();
  const items: Operation[] = [];
  for (const r of results)
    for (const op of (r.data as OperationsPage | undefined)?.items ?? [])
      if (!seen.has(op.id)) {
        seen.add(op.id);
        items.push(op);
      }
  const first = results[0];
  const last = results[results.length - 1];
  const total = (first?.data as OperationsPage | undefined)?.total ?? 0;
  return {
    items,
    total,
    isPending: !!first?.isPending,
    isError: results.some((r) => r.isError),
    error: results.find((r) => r.isError)?.error ?? null,
    isFetchingMore: results.length > 1 && !!last?.isPending,
    hasMore: items.length < total && !last?.isPending,
    refetch: () => results.forEach((r) => void r.refetch()),
  };
}

/** One operation (`null`: nothing). Live through `operation.update`. */
export function useOperation(id: number | null | undefined) {
  return useQuery({
    queryKey: qkOps.detail(id ?? 0),
    queryFn: () => opsApi.get(id as number),
    enabled: typeof id === 'number' && id > 0,
  });
}

/** One page of an operation's stored failures. */
export function useOperationFailures(id: number | null | undefined, page = 1, pageSize = 100) {
  return useQuery({
    queryKey: qkOps.failures(id ?? 0, page),
    queryFn: () => opsApi.failures(id as number, page, pageSize),
    enabled: typeof id === 'number' && id > 0,
  });
}

/** `GET /api/operations/limits` (any role). */
export function useOperationLimits(enabled = true) {
  return useQuery({ queryKey: qkOps.limits, queryFn: opsApi.limits, enabled });
}

// --- mutations ----------------------------------------------------------------------------------

/** Puts an operation the server returned into the cache (detail, active list) at once. */
export function primeOperation(qc: QueryClient, op: Operation): void {
  rememberActive(qc, op);
  // a frame may already have brought a newer state: keep the newer one
  qc.setQueryData<Operation>(qkOps.detail(op.id), (old) =>
    old && Date.parse(old.updated_at) > Date.parse(op.updated_at) ? old : op,
  );
  if (!isTerminalState(op.state))
    qc.setQueryData<OperationsPage>(qkOps.active, (old) =>
      old && !old.items.some((x) => x.id === op.id)
        ? { ...old, items: [op, ...old.items].sort((a, b) => b.id - a.id), total: old.total + 1 }
        : old,
    );
}

/** What `useStartOperation().mutate` takes: the kind and its input; the request_id is kept. */
export type StartInput = Omit<OperationStart, 'request_id'> & { request_id?: string };

/**
 * `POST /api/operations`. Keeps one `request_id` per confirm: a retry of the same confirm (mutate
 * again after an error) reuses it, so the server answers the operation it already started
 * (`replayed: true`) instead of starting a second one. `reset()` (a new confirm) makes a new one.
 * A `request_id` in the input wins (the caller manages it).
 */
export function useStartOperation() {
  const qc = useQueryClient();
  const requestId = useRef<string | null>(null);
  const m = useMutation({
    mutationFn: (input: StartInput) => {
      if (!requestId.current) requestId.current = newRequestId();
      return opsApi.start({
        kind: input.kind,
        params: input.params,
        request_id: input.request_id ?? requestId.current,
      });
    },
    onSuccess: (r) => {
      primeOperation(qc, r.operation);
      void qc.invalidateQueries({ queryKey: qkOps.summary });
    },
  });
  const { reset } = m;
  const resetAll = useCallback(() => {
    requestId.current = null;
    reset();
  }, [reset]);
  return { ...m, reset: resetAll };
}

export function useCancelOperation() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (id: number) => opsApi.cancel(id),
    onSuccess: (op) => qc.setQueryData<Operation>(qkOps.detail(op.id), op),
  });
}

export function useRerunOperation() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (id: number) => opsApi.rerun(id),
    onSuccess: (r) => {
      primeOperation(qc, r.operation);
      void qc.invalidateQueries({ queryKey: qkOps.summary });
    },
  });
}

function removeFromFinished(qc: QueryClient, sel: OperationSelection) {
  const ids = 'ids' in sel ? new Set(sel.ids) : null;
  const before = 'finished_before' in sel ? Date.parse(sel.finished_before) : NaN;
  qc.setQueriesData<OperationsPage>({ queryKey: qkOps.finishedAll }, (old) => {
    if (!old || !Array.isArray(old.items)) return old;
    const items = old.items.filter((x) =>
      ids ? !ids.has(x.id) : !(x.finished_at && Date.parse(x.finished_at) <= before),
    );
    return items.length === old.items.length
      ? old
      : { ...old, items, total: Math.max(0, old.total - (old.items.length - items.length)) };
  });
}

/** Dismiss (×) or "Clear finished": removed from the panel at once, kept in the history. */
export function useDismissOperations() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (sel: OperationSelection) => opsApi.dismiss(sel),
    onMutate: (sel) => removeFromFinished(qc, sel),
    onSuccess: (r) => {
      qc.setQueryData<OperationSummary>(qkOps.summary, r.summary);
      void qc.invalidateQueries({ queryKey: qkOps.historyAll });
    },
    // the panel shows the server's list again
    onError: () => void qc.invalidateQueries({ queryKey: qkOps.finishedAll }),
  });
}

/** Mark finished operations seen (opening the panel, "Show more", an own screen). */
export function useMarkSeen() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (sel: OperationSelection) => opsApi.seen(sel),
    onSuccess: (r) => qc.setQueryData<OperationSummary>(qkOps.summary, r.summary),
  });
}

// --- own screens (dialogs) ----------------------------------------------------------------------

const ownDialogs = new Map<number, number>();

/** Is the dialog that started this operation open (useOwnScreen)? */
export function isOwnScreenDialog(id: number): boolean {
  return (ownDialogs.get(id) ?? 0) > 0;
}

/**
 * Registers the mounted dialog (or screen) as the operation's own screen: its completion toast is
 * not shown (unless `operations.toast_own_screen`), and the finish is marked seen, because the
 * dialog shows the result itself. Pass null / undefined while there is no operation yet.
 */
export function useOwnScreen(id: number | null | undefined): void {
  useEffect(() => {
    if (typeof id !== 'number') return;
    ownDialogs.set(id, (ownDialogs.get(id) ?? 0) + 1);
    return () => {
      const n = (ownDialogs.get(id) ?? 1) - 1;
      if (n > 0) ownDialogs.set(id, n);
      else ownDialogs.delete(id);
    };
  }, [id]);
}

/** Tests only. */
export function resetOwnScreens(): void {
  ownDialogs.clear();
}

/** Calls `handler` for every operation that finishes live (frames, not refetches). */
export function useOperationFinished(handler: (op: Operation) => void): void {
  const ref = useRef(handler);
  ref.current = handler;
  useEffect(() => onOperationFinished((op) => ref.current(op)), []);
}

// --- announcements (the button's aria-live region) -----------------------------------------------

type AnnounceListener = (text: string) => void;
const announceListeners = new Set<AnnounceListener>();

/** Queue a text for the polite live region of the top-bar button (merged, ≤ 1 per 2 s). */
export function announceOperation(text: string): void {
  announceListeners.forEach((l) => l(text));
}

export function onOperationAnnounce(l: AnnounceListener): () => void {
  announceListeners.add(l);
  return () => announceListeners.delete(l);
}

// --- account preferences ([prefs]) ---------------------------------------------------------------

const asToastPref = asEnum<ToastPref>(TOAST_PREFS);
const asExportsMode = asEnum<ExportsMode>(EXPORTS_MODES);

/** `operations.toast`: every completion (default) / only problems / off. */
export function useOperationsToastPref() {
  return useAccountPref<ToastPref>('operations.toast', 'all', {
    normalize: asToastPref,
    toStored: (v) => (v === 'all' ? null : v),
  });
}

/** `operations.toast_own_screen`: also toast while the own screen is open (default false). */
export function useOperationsToastOwnScreenPref() {
  return useAccountPref<boolean>('operations.toast_own_screen', false, {
    normalize: asBool,
    toStored: (v) => (v ? true : null),
  });
}

/** `exports.mode`: the export buttons' preselected choice (default "direct"). */
export function useExportsModePref() {
  return useAccountPref<ExportsMode>('exports.mode', 'direct', {
    normalize: asExportsMode,
    toStored: (v) => (v === 'direct' ? null : v),
  });
}

/** [ops-sched] `operations.scheduled`: also record and show scheduled runs I configured. */
export function useOperationsScheduledPref() {
  return useAccountPref<boolean>('operations.scheduled', false, {
    normalize: asBool,
    toStored: (v) => (v ? true : null),
  });
}
