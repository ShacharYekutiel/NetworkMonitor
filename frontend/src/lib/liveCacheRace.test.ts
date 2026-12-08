// A WebSocket frame applied while a GET of the same query is in flight must survive that GET
// resolving with a snapshot the server took BEFORE the event (page-load fetch / remount refetch
// racing a live update). Each test forces the order: fetch started -> frame applied -> fetch
// resolves with the older snapshot.
import { afterEach, describe, expect, it } from 'vitest';
import { QueryClient, QueryObserver, type QueryKey } from '@tanstack/react-query';
import type {
  Dashboard,
  Device,
  Group,
  NmEvent,
  Page,
  Sensor,
  Tree,
  WsMessage,
} from '../api/types';
import { qk } from '../api/endpoints';
import { applyLiveMessage, InvalidationBatcher } from './liveCache';

const counts = (p: Partial<Record<string, number>> = {}) => ({
  up: 1,
  warning: 0,
  down: 0,
  paused: 0,
  unknown: 0,
  unreachable: 0,
  total: 1,
  ...p,
});
const tree = (status: Sensor['status'] = 'up'): Tree => ({
  groups: [
    {
      id: 1,
      name: 'Default',
      parent_id: null,
      status: 'up',
      status_counts: counts(),
      children: [],
      devices: [
        {
          id: 3,
          name: 'sw-1',
          host: '10.0.0.3',
          enabled: true,
          status: 'up',
          status_counts: counts(),
          in_maintenance: false,
          parent_device_id: null,
          sensors: [
            {
              id: 7,
              name: 'Ping',
              type: 'ping',
              enabled: true,
              status,
              status_message: '',
              primary_channel: 'latency_ms',
              primary_value: 1,
              primary_unit: 'ms',
              last_check_at: null,
              acknowledged: false,
            },
          ],
        },
      ],
    },
  ],
});
const sensor = (p: Partial<Sensor> = {}): Sensor =>
  ({
    id: 7,
    device_id: 3,
    name: 'Ping',
    status: 'up',
    status_message: '',
    last_check_at: null,
    acknowledgement: null,
    channels: [{ key: 'latency_ms', last_value: 1, status: 'ok' }],
    ...p,
  }) as Sensor;
const dashboard = (p: Partial<Dashboard> = {}): Dashboard =>
  ({
    recent_events: [],
    problem_sensors: [sensor({ status: 'down' })],
    problem_count: 1,
    acknowledged_sensors: [],
    acknowledged_count: 0,
    ...p,
  }) as unknown as Dashboard;
const device = (p: Partial<Device> = {}): Device =>
  ({ id: 3, name: 'sw-1', status: 'up', status_counts: counts(), ...p }) as Device;
const group = (p: Partial<Group> = {}): Group =>
  ({ id: 1, name: 'Default', status: 'up', status_counts: counts(), ...p }) as Group;

const down = (n = 0): WsMessage => ({
  type: 'sensor.update',
  ts: `2026-12-06T10:00:${String(n % 60).padStart(2, '0')}Z`,
  data: {
    id: 7,
    device_id: 3,
    status: 'down',
    status_message: `timeout ${n}`,
    last_check_at: '2026-12-06T10:00:00Z',
    status_changed: n === 0,
    channels: [{ key: 'latency_ms', value: null, status: 'down' }],
  },
});

type Deferred<T> = { promise: Promise<T>; resolve: (v: T) => void; reject: (e: Error) => void };
function deferred<T>(): Deferred<T> {
  let resolve!: (v: T) => void;
  let reject!: (e: Error) => void;
  const promise = new Promise<T>((res, rej) => ((resolve = res), (reject = rej)));
  return { promise, resolve, reject };
}

let cleanups: (() => void)[] = [];
afterEach(() => {
  cleanups.forEach((c) => c());
  cleanups = [];
});

/**
 * An observed query (as a mounted page has) whose GETs are answered by the test: `pending` holds
 * one deferred per request, `requests` counts them.
 */
async function page<T>(qc: QueryClient, key: QueryKey, initial: T) {
  const pending: Deferred<T>[] = [];
  const state = { requests: 0, pending };
  const obs = new QueryObserver<T>(qc, {
    queryKey: key,
    queryFn: () => {
      state.requests += 1;
      const d = deferred<T>();
      pending.push(d);
      return d.promise;
    },
    staleTime: Infinity,
    retry: false,
  });
  cleanups.push(obs.subscribe(() => {}));
  pending.shift()!.resolve(initial);
  await settle();
  return state;
}

const settle = () => new Promise((r) => setTimeout(r, 0));

function setup() {
  const qc = new QueryClient();
  // The batcher's own invalidations are kept out of the way (long delay): they would only mask
  // the window, the screen is wrong from the GET's answer until that flush.
  const batch = new InvalidationBatcher(qc, 60_000);
  cleanups.push(
    () => batch.dispose(),
    () => qc.clear(),
  );
  return { qc, batch };
}

/** Starts a page-load style refetch of `key` (the in-flight GET). */
function startFetch(qc: QueryClient, key: QueryKey) {
  void qc.refetchQueries({ queryKey: key, exact: true });
}

describe('live frames vs an in-flight GET of the same key', () => {
  it('sensor.update -> qk.sensor(id) survives a stale GET', async () => {
    const { qc, batch } = setup();
    const p = await page(qc, qk.sensor(7), sensor());
    startFetch(qc, qk.sensor(7));
    applyLiveMessage(qc, down(), batch);
    expect(qc.getQueryData<Sensor>(qk.sensor(7))!.status).toBe('down');
    p.pending.shift()!.resolve(sensor()); // snapshot taken before the event
    await settle();
    expect(qc.getQueryData<Sensor>(qk.sensor(7))!.status).toBe('down');
    expect(qc.getQueryData<Sensor>(qk.sensor(7))!.status_message).toBe('timeout 0');
  });

  it('sensor.update -> qk.tree survives a stale GET (status and primary value)', async () => {
    const { qc, batch } = setup();
    const p = await page(qc, qk.tree, tree());
    startFetch(qc, qk.tree);
    applyLiveMessage(qc, down(), batch);
    p.pending.shift()!.resolve(tree());
    await settle();
    const s = qc.getQueryData<Tree>(qk.tree)!.groups[0].devices[0].sensors[0];
    expect(s.status).toBe('down');
    expect(s.primary_value).toBeNull();
  });

  it('sensor.update -> the sensors list page survives a stale GET', async () => {
    const { qc, batch } = setup();
    const list = (s: Sensor): Page<Sensor> => ({ items: [s], total: 1, page: 1, page_size: 50 });
    const p = await page(qc, qk.sensors({}), list(sensor()));
    startFetch(qc, qk.sensors({}));
    applyLiveMessage(qc, down(), batch);
    p.pending.shift()!.resolve(list(sensor()));
    await settle();
    expect(qc.getQueryData<Page<Sensor>>(qk.sensors({}))!.items[0].status).toBe('down');
  });

  it('sensor.ack -> qk.dashboard (ack count) survives a stale GET', async () => {
    const { qc, batch } = setup();
    const p = await page(qc, qk.dashboard, dashboard());
    startFetch(qc, qk.dashboard);
    applyLiveMessage(
      qc,
      {
        type: 'sensor.ack',
        ts: '',
        data: {
          id: 7,
          device_id: 3,
          acknowledgement: { by: 'op', at: '2026-12-06T10:00:00Z', comment: '', status: 'down' },
        },
      },
      batch,
    );
    p.pending.shift()!.resolve(dashboard());
    await settle();
    const d = qc.getQueryData<Dashboard>(qk.dashboard)!;
    expect(d.acknowledged_count).toBe(1);
    expect(d.problem_count).toBe(0);
  });

  it('event.created -> qk.dashboard recent events survive a stale GET', async () => {
    const { qc, batch } = setup();
    const p = await page(qc, qk.dashboard, dashboard());
    startFetch(qc, qk.dashboard);
    const ev = {
      id: 99,
      time: '2026-12-06T10:00:00Z',
      kind: 'status_change',
      sensor_id: 7,
      device_id: 3,
      group_id: 1,
      sensor_name: 'Ping',
      device_name: 'sw-1',
      old_status: 'up',
      new_status: 'down',
      message: 'timeout',
      in_maintenance: false,
    } as NmEvent;
    applyLiveMessage(qc, { type: 'event.created', ts: '', data: ev }, batch);
    p.pending.shift()!.resolve(dashboard());
    await settle();
    expect(qc.getQueryData<Dashboard>(qk.dashboard)!.recent_events.map((e) => e.id)).toEqual([99]);
  });

  it('device.status -> qk.device(id) and the tree survive stale GETs', async () => {
    const { qc, batch } = setup();
    const pd = await page(qc, qk.device(3), device());
    const pt = await page(qc, qk.tree, tree());
    startFetch(qc, qk.device(3));
    startFetch(qc, qk.tree);
    applyLiveMessage(
      qc,
      {
        type: 'device.status',
        ts: '',
        data: { id: 3, status: 'down', status_counts: counts({ up: 0, down: 1 }) },
      },
      batch,
    );
    pd.pending.shift()!.resolve(device());
    pt.pending.shift()!.resolve(tree());
    await settle();
    expect(qc.getQueryData<Device>(qk.device(3))!.status).toBe('down');
    expect(qc.getQueryData<Tree>(qk.tree)!.groups[0].devices[0].status).toBe('down');
  });

  it('group.status -> qk.group(id) survives a stale GET', async () => {
    const { qc, batch } = setup();
    const p = await page(qc, qk.group(1), group());
    startFetch(qc, qk.group(1));
    applyLiveMessage(
      qc,
      {
        type: 'group.status',
        ts: '',
        data: { id: 1, status: 'down', status_counts: counts({ up: 0, down: 1 }) },
      },
      batch,
    );
    p.pending.shift()!.resolve(group());
    await settle();
    expect(qc.getQueryData<Group>(qk.group(1))!.status).toBe('down');
  });
});

describe('live frames: cost and edge cases', () => {
  it('no GET in flight: the frame is written as before, no request and nothing kept', async () => {
    const { qc, batch } = setup();
    const p = await page(qc, qk.sensor(7), sensor());
    applyLiveMessage(qc, down(), batch);
    expect(qc.getQueryData<Sensor>(qk.sensor(7))!.status).toBe('down');
    expect(p.requests).toBe(1);
    // a later GET answered by the server (sensor recovered) is taken as is: nothing replayed
    startFetch(qc, qk.sensor(7));
    p.pending.shift()!.resolve(sensor({ status: 'up' }));
    await settle();
    expect(qc.getQueryData<Sensor>(qk.sensor(7))!.status).toBe('up');
    expect(p.requests).toBe(2); // the initial load and the GET this test started
  });

  it('a frame for a query with no data does not create it', () => {
    const { qc, batch } = setup();
    applyLiveMessage(qc, down(), batch);
    expect(qc.getQueryData(qk.sensor(7))).toBeUndefined();
    expect(qc.getQueryData(qk.tree)).toBeUndefined();
  });

  it('a failed GET drops the kept frames (the next GET is taken as is)', async () => {
    const { qc, batch } = setup();
    const p = await page(qc, qk.sensor(7), sensor());
    startFetch(qc, qk.sensor(7));
    applyLiveMessage(qc, down(), batch);
    p.pending.shift()!.reject(new Error('502'));
    await settle();
    expect(qc.getQueryData<Sensor>(qk.sensor(7))!.status).toBe('down');
    startFetch(qc, qk.sensor(7));
    p.pending.shift()!.resolve(sensor({ status: 'up' }));
    await settle();
    expect(qc.getQueryData<Sensor>(qk.sensor(7))!.status).toBe('up');
  });

  it('a burst of 5000 sensor.update frames during one GET: no extra request, last frame wins', async () => {
    const qc = new QueryClient();
    const batch = new InvalidationBatcher(qc, 400);
    cleanups.push(
      () => batch.dispose(),
      () => qc.clear(),
    );
    const ps = await page(qc, qk.sensor(7), sensor());
    const pt = await page(qc, qk.tree, tree());
    startFetch(qc, qk.sensor(7));
    startFetch(qc, qk.tree);
    for (let n = 0; n < 5000; n++) applyLiveMessage(qc, down(n), batch);
    ps.pending.shift()!.resolve(sensor());
    pt.pending.shift()!.resolve(tree());
    await settle();
    expect(qc.getQueryData<Sensor>(qk.sensor(7))!.status_message).toBe('timeout 4999');
    const node = qc.getQueryData<Tree>(qk.tree)!.groups[0].devices[0].sensors[0];
    expect(node.status).toBe('down');
    expect(node.status_message).toBe('timeout 4999');
    // the batcher's own flush adds none (sensor.update does not invalidate the sensor or the tree)
    batch.flush();
    await settle();
    expect(ps.requests).toBe(2);
    expect(pt.requests).toBe(2);
    expect(ps.pending).toHaveLength(0);
    expect(pt.pending).toHaveLength(0);
  });
});
