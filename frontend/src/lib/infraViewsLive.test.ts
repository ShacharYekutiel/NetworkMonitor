// ontap-views: a device's Views tab follows its instance sensors (`sensor.update`) — one debounced
// refetch of its open view tables per burst; other devices' tables and closed tables are not fetched.
import { afterEach, describe, expect, it, vi } from 'vitest';
import { QueryClient, QueryObserver } from '@tanstack/react-query';
import type { WsMessage } from '../api/types';
import {
  applyLiveMessage,
  cancelViewRefetch,
  deviceViewKeys,
  InvalidationBatcher,
  VIEW_REFETCH_MS,
} from './liveCache';

const update = (deviceId: number, id = 100, status = 'up'): WsMessage =>
  ({
    type: 'sensor.update',
    ts: '2026-12-07T10:00:00Z',
    data: {
      id,
      device_id: deviceId,
      status,
      status_message: '',
      last_check_at: '2026-12-07T10:00:00Z',
      status_changed: true,
      channels: [],
    },
  }) as WsMessage;

const page = (deviceId: number) => ({ rows: [{ instance_id: 1, device_id: deviceId }] });

async function setup() {
  vi.useFakeTimers();
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  // device 5 has binding 11 (the Views tab's binding list is cached); device 6 has binding 12
  qc.setQueryData(['infra', 'bindings', 5], { items: [{ id: 11 }] });
  qc.setQueryData(['infra', 'bindings', 6], { items: [{ id: 12 }] });
  const vols = vi.fn(async () => page(5));
  const empty = vi.fn(async () => ({ rows: [] })); // binding 11, a page with no rows yet
  const other = vi.fn(async () => page(6));
  const closed = vi.fn(async () => page(5));
  const obs = [
    new QueryObserver(qc, {
      queryKey: ['infra', 'view', 11, 'volumes', { limit: 25 }],
      queryFn: vols,
    }),
    new QueryObserver(qc, {
      queryKey: ['infra', 'view', 11, 'luns', { limit: 25 }],
      queryFn: empty,
    }),
    new QueryObserver(qc, {
      queryKey: ['infra', 'view', 12, 'volumes', { limit: 25 }],
      queryFn: other,
    }),
  ];
  const offs = obs.map((o) => o.subscribe(() => undefined));
  // a closed table of device 5 (no observer): only marked stale
  await qc.fetchQuery({ queryKey: ['infra', 'view', 11, 'disks', { limit: 25 }], queryFn: closed });
  await vi.advanceTimersByTimeAsync(0);
  for (const f of [vols, empty, other, closed]) f.mockClear();
  const batch = new InvalidationBatcher(qc, 0);
  return { qc, batch, vols, empty, other, closed, off: () => offs.forEach((f) => f()) };
}

describe('ontap-views: view tables follow sensor.update', () => {
  afterEach(() => vi.useRealTimers());

  it('deviceViewKeys: by the cached binding list, else by the rows of a page', () => {
    const qc = new QueryClient();
    qc.setQueryData(['infra', 'bindings', 5], { items: [{ id: 11 }] });
    qc.setQueryData(['infra', 'view', 11, 'a', {}], { rows: [] });
    qc.setQueryData(['infra', 'view', 13, 'b', {}], page(5)); // no binding list: the rows say
    qc.setQueryData(['infra', 'view', 14, 'c', {}], page(6));
    const keys = deviceViewKeys(qc, new Set([5])).map((k) => k[3]);
    expect(keys.sort()).toEqual(['a', 'b']);
  });

  it('a burst of first evaluations (40 frames) → one refetch per open table of that device', async () => {
    const { qc, batch, vols, empty, other, closed, off } = await setup();
    for (let i = 0; i < 40; i++) {
      applyLiveMessage(qc, update(5, 100 + i), batch);
      await vi.advanceTimersByTimeAsync(25); // the writer's batches within one second
    }
    expect(vols).not.toHaveBeenCalled();
    await vi.advanceTimersByTimeAsync(VIEW_REFETCH_MS);
    expect(vols).toHaveBeenCalledTimes(1);
    expect(empty).toHaveBeenCalledTimes(1);
    expect(other).not.toHaveBeenCalled(); // another device
    expect(closed).not.toHaveBeenCalled(); // closed: stale only
    expect(qc.getQueryState(['infra', 'view', 11, 'disks', { limit: 25 }])?.isInvalidated).toBe(
      true,
    );
    // nothing more pending; a later frame starts a new window
    await vi.advanceTimersByTimeAsync(VIEW_REFETCH_MS * 3);
    expect(vols).toHaveBeenCalledTimes(1);
    applyLiveMessage(qc, update(6), batch);
    await vi.advanceTimersByTimeAsync(VIEW_REFETCH_MS);
    expect(other).toHaveBeenCalledTimes(1);
    expect(vols).toHaveBeenCalledTimes(1);
    off();
    batch.dispose();
    cancelViewRefetch(qc);
  });

  it('a device without views: no fetch; cancelViewRefetch drops a pending refetch', async () => {
    const { qc, batch, vols, other, off } = await setup();
    applyLiveMessage(qc, update(99), batch);
    await vi.advanceTimersByTimeAsync(VIEW_REFETCH_MS * 2);
    expect(vols).not.toHaveBeenCalled();
    expect(other).not.toHaveBeenCalled();
    applyLiveMessage(qc, update(5), batch);
    cancelViewRefetch(qc);
    await vi.advanceTimersByTimeAsync(VIEW_REFETCH_MS * 2);
    expect(vols).not.toHaveBeenCalled();
    off();
    batch.dispose();
  });
});
