// [ops] A frame that lands while a fetch of the same query is in flight: the fetch was answered
// from an older server state (it may have left before the change), so its late result must not
// replace what the frame said. Reproduces the flaky e2e 116 "two browsers" step: browser B's
// summary GET (unseen 1) resolved after the `operations.summary` frame (unseen 0), and the dot
// stayed up for good (no further frame comes).
import { afterEach, beforeEach, describe, expect, it } from 'vitest';
import { QueryClient, QueryObserver } from '@tanstack/react-query';
import {
  qkOps,
  type Operation,
  type OperationsPage,
  type OperationSummary,
} from '../api/operations';
import type { WsMessage } from '../api/types';
import { applyLiveMessage, InvalidationBatcher } from './liveCache';
import { resetOperationsLive, setOperationSummary } from './operationsCache';

const base: OperationSummary = {
  running: 0,
  queued: 0,
  unseen: 0,
  unseen_failed: 0,
  unseen_partial: 0,
};

function deferred<T>() {
  let resolve!: (v: T) => void;
  const promise = new Promise<T>((r) => (resolve = r));
  return { promise, resolve };
}

const flush = () => new Promise((r) => setTimeout(r, 0));

/** A query with one observer (as a mounted component): call 1 waits, later calls answer `fresh`. */
function observe<T>(qc: QueryClient, queryKey: readonly unknown[], fresh: () => T) {
  const first = deferred<T>();
  let calls = 0;
  const obs = new QueryObserver(qc, {
    queryKey,
    queryFn: () => (++calls === 1 ? first.promise : Promise.resolve(fresh())),
  });
  const off = obs.subscribe(() => undefined);
  return { first, off, calls: () => calls };
}

let qc: QueryClient;
let batch: InvalidationBatcher;
let offs: (() => void)[];
beforeEach(() => {
  qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  batch = new InvalidationBatcher(qc);
  resetOperationsLive(qc);
  offs = [];
});
afterEach(() => {
  offs.forEach((o) => o());
  batch.dispose();
  qc.clear();
});

describe('[ops] frames vs. an in-flight fetch', () => {
  it('operations.summary: a stale summary GET resolving after the frame does not overwrite it', async () => {
    const q = observe(qc, qkOps.summary, () => ({ ...base, unseen: 0 }));
    offs.push(q.off);
    await flush();
    expect(q.calls()).toBe(1); // the page-load GET is in flight
    const frame: WsMessage = {
      type: 'operations.summary',
      ts: '',
      data: { user_id: 1, summary: { ...base, unseen: 0 } },
    };
    applyLiveMessage(qc, frame, batch);
    // the GET was answered before the operation was marked seen
    q.first.resolve({ ...base, unseen: 1 });
    await flush();
    await flush();
    expect(qc.getQueryData<OperationSummary>(qkOps.summary)?.unseen).toBe(0);
    expect(qc.isFetching({ queryKey: qkOps.summary })).toBe(0);
  });

  it('a seen / dismiss response: a stale summary GET resolving after it does not overwrite it', async () => {
    const q = observe(qc, qkOps.summary, () => ({ ...base, unseen: 0 }));
    offs.push(q.off);
    await flush();
    setOperationSummary(qc, { ...base, unseen: 0 });
    q.first.resolve({ ...base, unseen: 1 });
    await flush();
    await flush();
    expect(qc.getQueryData<OperationSummary>(qkOps.summary)?.unseen).toBe(0);
  });

  it('operations.seen: a stale finished page resolving after the frame does not bring "unseen" back', async () => {
    const row = (seen: boolean): Operation =>
      ({
        id: 7,
        kind: 'discovery.scan',
        state: 'succeeded',
        finished_at: '2026-12-03T08:01:00Z',
        seen,
        dismissed: false,
      }) as Operation;
    const pg = (seen: boolean): OperationsPage => ({
      items: [row(seen)],
      total: 1,
      page: 1,
      page_size: 20,
      summary: base,
    });
    const q = observe(qc, qkOps.finished(1), () => pg(true));
    offs.push(q.off);
    await flush();
    applyLiveMessage(
      qc,
      {
        type: 'operations.seen',
        ts: '',
        data: { ids: [7], finished_before: null },
      } as WsMessage,
      batch,
    );
    q.first.resolve(pg(false));
    await flush();
    await flush();
    expect(qc.getQueryData<OperationsPage>(qkOps.finished(1))?.items[0].seen).toBe(true);
  });
});
