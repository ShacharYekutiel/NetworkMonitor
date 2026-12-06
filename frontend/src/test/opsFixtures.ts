// [ops] Test fixtures for operations (Vitest only; never imported by the app).
import type { Operation, OperationKind, OperationResultItem } from '../api/operations';

export function mkOp(id: number, kind: OperationKind, extra: Partial<Operation> = {}): Operation {
  return {
    id,
    kind,
    origin: 'user',
    params: {},
    target: null,
    state: 'succeeded',
    progress: { done: 3, total: 3, unit: 'sensors' },
    counters: {},
    failures_total: 0,
    failures_stored: 0,
    results_total: 0,
    results_stored: 0,
    warnings: [],
    warnings_total: 0,
    error_code: null,
    error: null,
    result: null,
    file: null,
    cancellable: false,
    cancel_requested: false,
    rerun: false,
    created_at: '2026-12-03T08:00:00Z',
    started_at: '2026-12-03T08:00:00Z',
    updated_at: '2026-12-03T08:00:05Z',
    finished_at:
      extra.state === 'running' || extra.state === 'queued' ? null : '2026-12-03T08:00:05Z',
    seen: false,
    dismissed: false,
    ...extra,
  };
}

/**
 * Routes of the operations API for a dialog test: `POST /api/operations` answers `op` (202),
 * `GET /api/operations/{id}` answers it too, seen / summary answer empty values.
 */
export function opsRoutes(op: Operation, results: OperationResultItem[] = []) {
  return (method: string, url: string): { status: number; body?: unknown } | undefined => {
    if (method === 'GET' && url.startsWith(`/api/operations/${op.id}/results`))
      return {
        status: 200,
        body: { items: results, total: results.length, page: 1, page_size: 500 },
      };
    if (method === 'POST' && url === '/api/operations')
      return { status: 202, body: { operation: op, replayed: false } };
    if (method === 'GET' && url === `/api/operations/${op.id}`) return { status: 200, body: op };
    if (method === 'POST' && url === '/api/operations/seen')
      return { status: 200, body: { summary: emptySummary } };
    if (method === 'GET' && url.startsWith('/api/operations/summary'))
      return { status: 200, body: emptySummary };
    return undefined;
  };
}

export const emptySummary = {
  running: 0,
  queued: 0,
  unseen: 0,
  unseen_failed: 0,
  unseen_partial: 0,
};

/** A result item (api.md § [ops] Item results). */
export function mkItem(
  seq: number,
  outcome: string,
  item: OperationResultItem['item'],
  extra: Partial<OperationResultItem> = {},
): OperationResultItem {
  return { seq, outcome, item, code: null, message: null, detail: {}, ...extra };
}
