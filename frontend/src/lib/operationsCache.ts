// [ops] The four operations frames applied to the TanStack Query cache (architecture § 18.8 "Live
// cache"), called from lib/liveCache.ts `applyLiveMessage`. Also detects live finishes (an id that
// was queued / running and now has a terminal state, learned from a frame) for the toasts and the
// live announcement: finishes learned from a refetch (reconnect, resync, page load) never toast.
import type { QueryClient } from '@tanstack/react-query';
import {
  isActiveState,
  isTerminalState,
  qkOps,
  type Operation,
  type OperationsPage,
  type OperationState,
  type OperationSummary,
} from '../api/operations';
import type { Page, WsMessage } from '../api/types';
import { byFinishedDesc, byIdDesc } from './operations';

type Batch = { add: (key: readonly unknown[]) => void };

type OpsMessage = Extract<
  WsMessage,
  { type: 'operation.update' | 'operations.summary' | 'operation.removed' | 'operations.seen' }
>;

// --- live finishes ------------------------------------------------------------------------------

type FinishListener = (op: Operation) => void;
const finishListeners = new Set<FinishListener>();

/** Called for every operation that finished live (a frame moved it from queued/running). */
export function onOperationFinished(l: FinishListener): () => void {
  finishListeners.add(l);
  return () => finishListeners.delete(l);
}

/** The last active state a frame (or this browser's own start) told us, per operation id. */
const knownActive = new WeakMap<QueryClient, Map<number, OperationState>>();
/** Page load: an operation created after it that we never saw active still finished live. */
let sessionStart = Date.now();

function known(qc: QueryClient): Map<number, OperationState> {
  let m = knownActive.get(qc);
  if (!m) knownActive.set(qc, (m = new Map()));
  return m;
}

/** This browser started (or re-ran) it: its finish frame is a live finish. */
export function rememberActive(qc: QueryClient, op: Operation): void {
  if (isActiveState(op.state)) known(qc).set(op.id, op.state);
}

/** Tests: forget everything learned and restart the "page load" clock. */
export function resetOperationsLive(qc?: QueryClient, now = Date.now()): void {
  if (qc) knownActive.delete(qc);
  sessionStart = now;
}

/** Was this operation active before this frame (as far as this browser knows)? */
function wasActive(qc: QueryClient, op: Operation): boolean {
  const k = known(qc).get(op.id);
  if (k) return isActiveState(k);
  const detail = qc.getQueryData<Operation>(qkOps.detail(op.id));
  if (detail) return isActiveState(detail.state);
  if (qc.getQueryData<OperationsPage>(qkOps.active)?.items.some((x) => x.id === op.id)) return true;
  for (const [, page] of qc.getQueriesData<OperationsPage>({ queryKey: qkOps.finishedAll }))
    if (page?.items?.some((x) => x.id === op.id)) return false;
  // never seen: a short operation whose start frame was coalesced away; it finished live when it
  // was created while this page was open and finished just now (an older one is learned by a
  // refetch, not a frame; a later frame of an old row, e.g. its file expiring, is no finish)
  const created = Date.parse(op.created_at);
  const ended = op.finished_at ? Date.parse(op.finished_at) : NaN;
  return (
    !Number.isNaN(created) &&
    created >= sessionStart &&
    !Number.isNaN(ended) &&
    Math.abs(Date.now() - ended) <= RECENT_FINISH_MS
  );
}

/** A finish frame of an operation never seen running counts as live only this close to now. */
export const RECENT_FINISH_MS = 10 * 60_000;

// --- writes over an in-flight fetch ------------------------------------------------------------

/**
 * Applies `write` (a frame, or a seen / dismiss response) to the queries `filters` names. A fetch
 * of those queries already in flight was answered from an older server state (its request may
 * have left before the change), so its late result would silently undo the write, and no further
 * frame comes to correct it (e.g. the unseen dot of another browser stays up). Such a fetch is
 * cancelled first (its result is dropped) and the queries are refetched after the write.
 */
function writeOverFetch(
  qc: QueryClient,
  filters: { queryKey: readonly unknown[]; exact?: boolean },
  write: () => void,
): void {
  const inFlight = qc.isFetching(filters) > 0;
  if (inFlight) void qc.cancelQueries(filters);
  write();
  if (inFlight) void qc.invalidateQueries(filters);
}

/** Sets the caller's summary (badge, dot): the `operations.summary` frame and API responses. */
export function setOperationSummary(qc: QueryClient, summary: OperationSummary): void {
  writeOverFetch(qc, { queryKey: qkOps.summary, exact: true }, () =>
    qc.setQueryData<OperationSummary>(qkOps.summary, summary),
  );
}

// --- list patches -------------------------------------------------------------------------------

function upsert(page: OperationsPage, op: Operation, sort: (a: Operation, b: Operation) => number) {
  const has = page.items.some((x) => x.id === op.id);
  const items = has
    ? page.items.map((x) => (x.id === op.id ? op : x))
    : [...page.items, op].sort(sort);
  return { ...page, items, total: has ? page.total : page.total + 1 };
}

function remove(page: OperationsPage, pred: (op: Operation) => boolean): OperationsPage {
  const items = page.items.filter((x) => !pred(x));
  if (items.length === page.items.length) return page;
  return { ...page, items, total: Math.max(0, page.total - (page.items.length - items.length)) };
}

function patchFinishedPages(qc: QueryClient, fn: (page: OperationsPage) => OperationsPage) {
  qc.setQueriesData<OperationsPage>({ queryKey: qkOps.finishedAll }, (old) =>
    old && Array.isArray(old.items) ? fn(old) : old,
  );
}

function matchSelection(d: { ids: number[] | null; finished_before: string | null }) {
  const ids = d.ids ? new Set(d.ids) : null;
  const before = d.finished_before ? Date.parse(d.finished_before) : null;
  return (op: Operation) => {
    if (!op.finished_at || !isTerminalState(op.state)) return false;
    if (ids) return ids.has(op.id);
    if (before === null || Number.isNaN(before)) return false;
    return Date.parse(op.finished_at) <= before;
  };
}

function applyUpdate(qc: QueryClient, op: Operation, batch: Batch) {
  const before = qc.getQueryData<Operation>(qkOps.detail(op.id));
  const finishedLive = isTerminalState(op.state) && wasActive(qc, op);

  qc.setQueryData<Operation>(qkOps.detail(op.id), op);
  if (isActiveState(op.state)) {
    known(qc).set(op.id, op.state);
    qc.setQueryData<OperationsPage>(qkOps.active, (old) =>
      old && Array.isArray(old.items) ? upsert(old, op, byIdDesc) : old,
    );
    // a rerun can never make a finished row active again, but keep the lists consistent
    patchFinishedPages(qc, (p) => remove(p, (x) => x.id === op.id));
  } else {
    known(qc).delete(op.id);
    qc.setQueryData<OperationsPage>(qkOps.active, (old) =>
      old && Array.isArray(old.items) ? remove(old, (x) => x.id === op.id) : old,
    );
    // the first finished page gets it at the top; a later page only patches it in place
    for (const q of qc.getQueryCache().findAll({ queryKey: qkOps.finishedAll })) {
      const page = q.queryKey[3];
      qc.setQueryData<OperationsPage>(q.queryKey, (old) => {
        if (!old || !Array.isArray(old.items)) return old;
        if (op.dismissed) return remove(old, (x) => x.id === op.id);
        if (page === 1) return upsert(old, op, byFinishedDesc);
        return old.items.some((x) => x.id === op.id)
          ? { ...old, items: old.items.map((x) => (x.id === op.id ? op : x)) }
          : old;
      });
    }
  }
  // the history pages are filtered and paged on the server: a row they show is patched in place;
  // a new operation or a state change (it may enter or leave a filter) refetches them (batched)
  qc.setQueriesData<Page<Operation>>({ queryKey: qkOps.historyAll }, (old) =>
    old && Array.isArray(old.items) && old.items.some((x) => x.id === op.id)
      ? { ...old, items: old.items.map((x) => (x.id === op.id ? op : x)) }
      : old,
  );
  if (!before || before.state !== op.state || before.dismissed !== op.dismissed)
    batch.add(qkOps.historyAll);
  if (before && before.failures_stored !== op.failures_stored) batch.add(qkOps.failuresAll(op.id));
  // per-item results (template.apply, discovery.import): refetched on a state change (finish
  // included) and, while it runs, only when results_total moved (never on a plain progress frame);
  // the batcher coalesces a burst of such frames into one refetch
  if (
    !before ||
    before.state !== op.state ||
    (before.results_total ?? 0) !== (op.results_total ?? 0)
  )
    batch.add(qkOps.resultsAll(op.id));
  if (finishedLive) finishListeners.forEach((l) => l(op));
}

/** Applies one operations frame to the cache (lib/liveCache.ts delegates the four types here). */
export function applyOperationMessage(qc: QueryClient, msg: OpsMessage, batch: Batch): void {
  switch (msg.type) {
    case 'operation.update':
      applyUpdate(qc, msg.data.operation, batch);
      break;
    case 'operations.summary':
      setOperationSummary(qc, msg.data.summary);
      break;
    case 'operation.removed': {
      const match = matchSelection(msg.data);
      writeOverFetch(qc, { queryKey: qkOps.finishedAll }, () =>
        patchFinishedPages(qc, (p) => remove(p, match)),
      );
      for (const [key, op] of qc.getQueriesData<Operation>({ queryKey: ['operations', 'detail'] }))
        if (op && match(op))
          qc.setQueryData<Operation>(key, { ...op, dismissed: true, seen: true });
      // [R4] an operation the subsystem refused (discard(): the row is deleted) was running: it
      // leaves the active list and its detail goes, so no ghost "running" card stays
      if (msg.data.ids?.length) {
        const ids = new Set(msg.data.ids);
        qc.setQueryData<OperationsPage>(qkOps.active, (old) =>
          old && Array.isArray(old.items) ? remove(old, (x) => ids.has(x.id)) : old,
        );
        for (const id of ids) {
          known(qc).delete(id);
          const d = qc.getQueryData<Operation>(qkOps.detail(id));
          if (d && isActiveState(d.state))
            qc.removeQueries({ queryKey: qkOps.detail(id), exact: true });
        }
      }
      batch.add(qkOps.historyAll);
      break;
    }
    case 'operations.seen': {
      const match = matchSelection(msg.data);
      const see = (op: Operation) => (match(op) && !op.seen ? { ...op, seen: true } : op);
      writeOverFetch(qc, { queryKey: qkOps.finishedAll }, () =>
        patchFinishedPages(qc, (p) =>
          p.items.some((x) => match(x) && !x.seen) ? { ...p, items: p.items.map(see) } : p,
        ),
      );
      for (const [key, op] of qc.getQueriesData<Operation>({ queryKey: ['operations', 'detail'] }))
        if (op && match(op) && !op.seen) qc.setQueryData<Operation>(key, see(op));
      break;
    }
  }
}
