// [ops] lib/operationsCache.ts through applyLiveMessage: lists, detail, summary, removed, seen,
// history invalidation and the live-finish detection (never for a refetch or a duplicate frame).
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { QueryClient } from '@tanstack/react-query';
import { qkOps, type Operation, type OperationKind, type OperationsPage } from '../api/operations';
import type { WsMessage } from '../api/types';
import { applyLiveMessage, InvalidationBatcher } from './liveCache';
import { onOperationFinished, rememberActive, resetOperationsLive } from './operationsCache';

const summary = { running: 0, queued: 0, unseen: 0, unseen_failed: 0, unseen_partial: 0 };

function op(
  id: number,
  extra: Partial<Operation> = {},
  kind: OperationKind = 'sensors.bulk_delete',
): Operation {
  return {
    id,
    kind,
    origin: 'user',
    params: { sensors: 10 },
    target: null,
    state: 'running',
    progress: { done: 0, total: 10, unit: 'sensors' },
    counters: {},
    failures_total: 0,
    warnings: [],
    warnings_total: 0,
    failures_stored: 0,
    results_total: 0,
    results_stored: 0,
    error_code: null,
    error: null,
    result: null,
    file: null,
    cancellable: true,
    cancel_requested: false,
    rerun: false,
    created_at: '2026-12-03T08:00:00Z',
    started_at: '2026-12-03T08:00:00Z',
    updated_at: '2026-12-03T08:00:00Z',
    finished_at: null,
    seen: false,
    dismissed: false,
    ...extra,
  };
}
const done = (id: number, extra: Partial<Operation> = {}) =>
  op(id, { state: 'succeeded', finished_at: '2026-12-03T08:01:00Z', ...extra });
const page = (items: Operation[]): OperationsPage => ({
  items,
  total: items.length,
  page: 1,
  page_size: 20,
  summary,
});
const upd = (o: Operation): WsMessage => ({
  type: 'operation.update',
  ts: '',
  data: { id: o.id, operation: o },
});

let qc: QueryClient;
let batch: InvalidationBatcher;
let finished: Operation[];
let off: () => void;
beforeEach(() => {
  qc = new QueryClient();
  batch = new InvalidationBatcher(qc);
  // "page load" long before the operations of the fixtures were created
  resetOperationsLive(qc, Date.parse('2026-12-03T09:00:00Z'));
  finished = [];
  off?.();
  off = onOperationFinished((o) => finished.push(o));
});

describe('[ops] operations cache', () => {
  it('a new running operation enters the active list and the detail', () => {
    qc.setQueryData(qkOps.active, page([op(3)]));
    applyLiveMessage(qc, upd(op(5)), batch);
    expect(qc.getQueryData<OperationsPage>(qkOps.active)!.items.map((x) => x.id)).toEqual([5, 3]);
    expect(qc.getQueryData<OperationsPage>(qkOps.active)!.total).toBe(2);
    expect(qc.getQueryData<Operation>(qkOps.detail(5))!.state).toBe('running');
    expect(finished).toEqual([]);
  });

  it('a finish moves it to the first finished page (top), patches later pages, and fires once', () => {
    qc.setQueryData(qkOps.active, page([op(5), op(3)]));
    qc.setQueryData(qkOps.finished(1), page([done(2, { finished_at: '2026-12-03T07:00:00Z' })]));
    qc.setQueryData(qkOps.finished(2), page([done(1, { finished_at: '2026-12-03T06:00:00Z' })]));
    applyLiveMessage(qc, upd(done(5)), batch);
    expect(qc.getQueryData<OperationsPage>(qkOps.active)!.items.map((x) => x.id)).toEqual([3]);
    expect(qc.getQueryData<OperationsPage>(qkOps.finished(1))!.items.map((x) => x.id)).toEqual([
      5, 2,
    ]);
    expect(qc.getQueryData<OperationsPage>(qkOps.finished(2))!.items.map((x) => x.id)).toEqual([1]);
    expect(finished.map((x) => x.id)).toEqual([5]);
    // the same terminal frame again (coalesced resend): no second finish
    applyLiveMessage(qc, upd(done(5)), batch);
    expect(finished).toHaveLength(1);
    expect(qc.getQueryData<OperationsPage>(qkOps.finished(1))!.items).toHaveLength(2);
  });

  it('progress frames patch history rows in place; a state change refetches the history', () => {
    const spy = vi.spyOn(batch, 'add');
    qc.setQueryData(qkOps.history({}), { ...page([op(5)]) });
    applyLiveMessage(qc, upd(op(5)), batch); // first frame we see: refetch once
    spy.mockClear();
    applyLiveMessage(qc, upd(op(5, { progress: { done: 4, total: 10, unit: 'sensors' } })), batch);
    expect(spy).not.toHaveBeenCalledWith(qkOps.historyAll);
    expect(qc.getQueryData<OperationsPage>(qkOps.history({}))!.items[0].progress.done).toBe(4);
    applyLiveMessage(qc, upd(done(5)), batch);
    expect(spy).toHaveBeenCalledWith(qkOps.historyAll);
  });

  it('results: refetched on a state change and a results_total change, not on progress', () => {
    const spy = vi.spyOn(batch, 'add');
    const results = qkOps.resultsAll(5);
    applyLiveMessage(qc, upd(op(5)), batch); // first frame seen
    expect(spy).toHaveBeenCalledWith(results);
    spy.mockClear();
    applyLiveMessage(qc, upd(op(5, { progress: { done: 4, total: 10, unit: 'sensors' } })), batch);
    expect(spy).not.toHaveBeenCalledWith(results);
    applyLiveMessage(qc, upd(op(5, { results_total: 3, results_stored: 3 })), batch);
    expect(spy).toHaveBeenCalledWith(results);
    spy.mockClear();
    applyLiveMessage(
      qc,
      upd(
        op(5, {
          results_total: 3,
          results_stored: 3,
          progress: { done: 6, total: 10, unit: 'sensors' },
        }),
      ),
      batch,
    );
    expect(spy).not.toHaveBeenCalledWith(results);
    applyLiveMessage(qc, upd(done(5, { results_total: 3, results_stored: 3 })), batch);
    expect(spy).toHaveBeenCalledWith(results);
  });

  it('a finish learned without ever seeing it run does not fire for an old operation', () => {
    applyLiveMessage(qc, upd(done(7)), batch);
    expect(finished).toEqual([]);
  });

  it('a finish of an operation created after the page loaded fires even if its start was coalesced', () => {
    const now = Date.now();
    resetOperationsLive(qc, now - 60_000);
    const iso = (t: number) => new Date(t).toISOString();
    applyLiveMessage(
      qc,
      upd(done(7, { created_at: iso(now - 30_000), finished_at: iso(now) })),
      batch,
    );
    expect(finished.map((x) => x.id)).toEqual([7]);
    // a later frame of an old row (finished long ago) is no finish
    applyLiveMessage(
      qc,
      upd(done(6, { created_at: iso(now - 30_000), finished_at: iso(now - 3_600_000) })),
      batch,
    );
    expect(finished.map((x) => x.id)).toEqual([7]);
  });

  it('this browser started it: the finish fires', () => {
    rememberActive(qc, op(8));
    applyLiveMessage(qc, upd(done(8)), batch);
    expect(finished.map((x) => x.id)).toEqual([8]);
  });

  it('a finished row already in the finished list is not a live finish', () => {
    qc.setQueryData(qkOps.finished(1), page([done(9)]));
    applyLiveMessage(qc, upd(done(9, { seen: true })), batch);
    expect(finished).toEqual([]);
  });

  it('a dismissed update leaves the finished pages', () => {
    qc.setQueryData(qkOps.finished(1), page([done(9), done(8)]));
    applyLiveMessage(qc, upd(done(9, { dismissed: true })), batch);
    expect(qc.getQueryData<OperationsPage>(qkOps.finished(1))!.items.map((x) => x.id)).toEqual([8]);
  });

  it('operations.summary sets the summary', () => {
    applyLiveMessage(
      qc,
      {
        type: 'operations.summary',
        ts: '',
        data: { user_id: 1, summary: { ...summary, running: 3 } },
      },
      batch,
    );
    expect(qc.getQueryData(qkOps.summary)).toEqual({ ...summary, running: 3 });
  });

  it('operation.removed drops ids, or everything finished up to finished_before', () => {
    qc.setQueryData(
      qkOps.finished(1),
      page([
        done(3, { finished_at: '2026-12-03T08:03:00Z' }),
        done(2, { finished_at: '2026-12-03T08:02:00Z' }),
        done(1, { finished_at: '2026-12-03T08:01:00Z' }),
      ]),
    );
    qc.setQueryData(qkOps.detail(1), done(1, { finished_at: '2026-12-03T08:01:00Z' }));
    applyLiveMessage(
      qc,
      { type: 'operation.removed', ts: '', data: { ids: [3], finished_before: null } },
      batch,
    );
    expect(qc.getQueryData<OperationsPage>(qkOps.finished(1))!.items.map((x) => x.id)).toEqual([
      2, 1,
    ]);
    applyLiveMessage(
      qc,
      {
        type: 'operation.removed',
        ts: '',
        data: { ids: null, finished_before: '2026-12-03T08:01:30Z' },
      },
      batch,
    );
    const p = qc.getQueryData<OperationsPage>(qkOps.finished(1))!;
    expect(p.items.map((x) => x.id)).toEqual([2]);
    expect(p.total).toBe(1);
    expect(qc.getQueryData<Operation>(qkOps.detail(1))!.dismissed).toBe(true);
  });

  it('[R4] operation.removed of a discarded running operation leaves the active list and the detail', () => {
    qc.setQueryData(qkOps.active, page([op(5), op(3)]));
    applyLiveMessage(qc, upd(op(5)), batch);
    expect(qc.getQueryData<Operation>(qkOps.detail(5))).toBeTruthy();
    applyLiveMessage(
      qc,
      { type: 'operation.removed', ts: '', data: { ids: [5], finished_before: null } },
      batch,
    );
    const a = qc.getQueryData<OperationsPage>(qkOps.active)!;
    expect(a.items.map((x) => x.id)).toEqual([3]);
    expect(a.total).toBe(1);
    expect(qc.getQueryData(qkOps.detail(5))).toBeUndefined();
    // a later finish frame for it is no live finish (it was forgotten)
    applyLiveMessage(qc, upd(done(5)), batch);
    expect(finished).toEqual([]);
  });

  it('operations.seen marks rows seen (never running ones)', () => {
    qc.setQueryData(qkOps.finished(1), page([done(2), done(1)]));
    qc.setQueryData(qkOps.active, page([op(4)]));
    applyLiveMessage(
      qc,
      {
        type: 'operations.seen',
        ts: '',
        data: { ids: null, finished_before: '2026-12-03T08:05:00Z' },
      },
      batch,
    );
    expect(qc.getQueryData<OperationsPage>(qkOps.finished(1))!.items.every((x) => x.seen)).toBe(
      true,
    );
    expect(qc.getQueryData<OperationsPage>(qkOps.active)!.items[0].seen).toBe(false);
  });
});
