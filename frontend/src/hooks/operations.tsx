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
  type OperationsPage,
} from '../api/operations';
import { asBool, asEnum } from '../lib/prefs';
import { EXPORTS_MODES, TOAST_PREFS, type ExportsMode, type ToastPref } from '../lib/operations';
import { onOperationFinished, rememberActive, setOperationSummary } from '../lib/operationsCache';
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
 *
 * `ownScreen` (a dialog that shows the operation itself): the start is an own-screen start
 * (`beginOwnStart`): finish frames arriving while it is in flight wait for it, and the returned
 * id is held as an own screen (`holdOwnScreen`) from the moment the response arrives until the
 * dialog's progress body registers it (`useOwnScreen`), `releaseOwn()` (the dialog closed) or
 * the hook unmounts. So a finish frame that beats the response, or the dialog's first render,
 * never toasts over the open dialog (backlog-1.9.1 § 5).
 */
export function useStartOperation({ ownScreen = false }: { ownScreen?: boolean } = {}) {
  const qc = useQueryClient();
  const requestId = useRef<string | null>(null);
  const held = useRef(new Map<number, () => void>());
  const m = useMutation({
    mutationFn: async (input: StartInput) => {
      if (!requestId.current) requestId.current = newRequestId();
      const body = {
        kind: input.kind,
        params: input.params,
        request_id: input.request_id ?? requestId.current,
      };
      if (!ownScreen) return opsApi.start(body);
      const settle = beginOwnStart();
      try {
        const r = await opsApi.start(body);
        // before the start settles: a held finish frame of this id is then decided as own
        const id = r.operation.id;
        if (!held.current.has(id)) held.current.set(id, holdOwnScreen(id));
        return r;
      } finally {
        settle();
      }
    },
    onSuccess: (r) => {
      primeOperation(qc, r.operation);
      void qc.invalidateQueries({ queryKey: qkOps.summary });
    },
  });
  const releaseOwn = useCallback(() => {
    held.current.forEach((release) => release());
    held.current.clear();
  }, []);
  useEffect(() => releaseOwn, [releaseOwn]);
  const { reset } = m;
  const resetAll = useCallback(() => {
    requestId.current = null;
    reset();
  }, [reset]);
  return { ...m, reset: resetAll, releaseOwn };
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
      setOperationSummary(qc, r.summary);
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
    onSuccess: (r) => setOperationSummary(qc, r.summary),
  });
}

// --- own screens (dialogs) ----------------------------------------------------------------------

const ownDialogs = new Map<number, number>();
/** Ids held by a dialog between its start response and its progress body's registration. */
const ownHolds = new Map<number, number>();
const holdReleases = new Map<number, Array<() => void>>();
/** Own-screen starts (`POST /api/operations` of a dialog) still in flight. */
let ownStarts = 0;
/** Finish decisions waiting for those starts (a frame may beat the start's HTTP response). */
let heldDecisions: Array<() => void> = [];
let heldTimer: ReturnType<typeof setTimeout> | null = null;
/** A decision never waits longer than this, even if a start hangs. */
export const OWN_START_HOLD_MAX_MS = 10_000;
/** A hold whose dialog never registered the id ends after this. */
export const OWN_HOLD_MAX_MS = 10_000;

function bump(m: Map<number, number>, id: number, by: 1 | -1): void {
  const n = (m.get(id) ?? 0) + by;
  if (n > 0) m.set(id, n);
  else m.delete(id);
}

function flushHeldDecisions(): void {
  if (heldTimer) clearTimeout(heldTimer);
  heldTimer = null;
  const list = heldDecisions;
  heldDecisions = [];
  list.forEach((f) => f());
}

/** Is the dialog that started this operation open (useOwnScreen, or held since its start)? */
export function isOwnScreenDialog(id: number): boolean {
  return (ownDialogs.get(id) ?? 0) > 0 || (ownHolds.get(id) ?? 0) > 0;
}

/**
 * An own-screen start begins (before its POST is sent). Returns `settle`, called once when the
 * POST answered (after the id is held) or failed: the decisions held meanwhile are then made.
 */
export function beginOwnStart(): () => void {
  ownStarts += 1;
  let done = false;
  return () => {
    if (done) return;
    done = true;
    ownStarts -= 1;
    if (ownStarts === 0) flushHeldDecisions();
  };
}

/**
 * Runs `decide` now, or — while an own-screen start is in flight — once every such start settled
 * (at most OWN_START_HOLD_MAX_MS later): the finish may be of the operation that start creates.
 */
export function afterOwnStarts(decide: () => void): void {
  if (ownStarts === 0) {
    decide();
    return;
  }
  heldDecisions.push(decide);
  if (!heldTimer) heldTimer = setTimeout(flushHeldDecisions, OWN_START_HOLD_MAX_MS);
}

/**
 * Holds `id` as an own screen until the returned release is called, the dialog's progress body
 * registers it (useOwnScreen), or OWN_HOLD_MAX_MS passed.
 */
export function holdOwnScreen(id: number): () => void {
  bump(ownHolds, id, 1);
  let done = false;
  const release = () => {
    if (done) return;
    done = true;
    clearTimeout(timer);
    bump(ownHolds, id, -1);
    const rest = (holdReleases.get(id) ?? []).filter((r) => r !== release);
    if (rest.length) holdReleases.set(id, rest);
    else holdReleases.delete(id);
  };
  const timer = setTimeout(release, OWN_HOLD_MAX_MS);
  holdReleases.set(id, [...(holdReleases.get(id) ?? []), release]);
  return release;
}

/**
 * Registers the mounted dialog (or screen) as the operation's own screen: its completion toast is
 * not shown (unless `operations.toast_own_screen`), and the finish is marked seen, because the
 * dialog shows the result itself. Pass null / undefined while there is no operation yet.
 * The registration takes over the start's hold (holdOwnScreen) of the same id.
 */
export function useOwnScreen(id: number | null | undefined): void {
  useEffect(() => {
    if (typeof id !== 'number') return;
    bump(ownDialogs, id, 1);
    [...(holdReleases.get(id) ?? [])].forEach((release) => release());
    return () => bump(ownDialogs, id, -1);
  }, [id]);
}

/** Tests only. */
export function resetOwnScreens(): void {
  ownDialogs.clear();
  ownHolds.clear();
  holdReleases.clear();
  ownStarts = 0;
  if (heldTimer) clearTimeout(heldTimer);
  heldTimer = null;
  heldDecisions = [];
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
