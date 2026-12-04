// [dash-D1] D1-F6: live frames patched into a dashboard's data, per widget type.
import { describe, expect, it } from 'vitest';
import type {
  ChartPayload,
  StatusGridPayload,
  StatusListPayload,
  TablePayload,
  TopNPayload,
  SensorValuePayload,
  ValuePayload,
} from '../api/dashboards';
import {
  gaugePayload,
  mkData,
  mkDefinition,
  mkWidget,
  ok,
  valuePayload,
} from '../test/dashFixtures';
import { applyFrame, declaresOwnValues, needsAllValues, type LiveFrame } from './dashLive';

const sel = (of: 'sensors' | 'devices' | 'groups', channel: string | null = null) => ({
  selector: {
    of,
    scope: null,
    sensor_types: [],
    name_regex: null,
    status: [],
    channel,
    template: null,
  },
});
const DEF = mkDefinition([
  mkWidget('v', 'value', 0, 0, 3, 2),
  mkWidget('g', 'gauge', 3, 0, 3, 2, {
    bind: { sensor: { sensor_id: 812, channel: 'latency_ms' } },
  }),
  mkWidget('c', 'chart', 0, 2, 6, 4, {
    bind: { series: [{ sensor_id: 812, channel: 'latency_ms' }] },
  }),
  mkWidget('sg', 'status_grid', 6, 2, 6, 4, { bind: sel('sensors') }),
  mkWidget('dg', 'status_grid', 0, 6, 6, 4, { bind: sel('devices') }),
  mkWidget('sl', 'status_list', 6, 6, 6, 4, { bind: sel('sensors') }),
  mkWidget('t', 'table', 0, 10, 12, 4, { bind: sel('sensors') }),
  mkWidget('n', 'top_n', 0, 14, 6, 4, { bind: sel('sensors', 'latency_ms') }),
  mkWidget('x', 'text', 6, 14, 6, 2),
]);
const deps = { sensor_ids: [812], device_ids: [] };
const grid: StatusGridPayload = {
  of: 'sensors',
  items: [
    {
      id: 812,
      name: 'Latency',
      status: 'up',
      counts: null,
      device_id: 7,
      device_name: 'sw',
      group_name: 'HQ',
      acknowledged: false,
    },
  ],
  groups: null,
  total: 1,
  shown: 1,
};
const devGrid: StatusGridPayload = {
  ...grid,
  of: 'devices',
  items: [{ ...grid.items[0], id: 7, name: 'sw' }],
};
const list: StatusListPayload = {
  of: 'sensors',
  rows: [
    {
      id: 812,
      name: 'Latency',
      status: 'up',
      message: '',
      since: null,
      acknowledged: false,
      device_id: 7,
      device_name: 'sw',
      group_name: 'HQ',
    },
  ],
  total: 1,
};
const table: TablePayload = {
  columns: ['name', 'value'],
  rows: [
    {
      id: 812,
      name: 'Latency',
      device_id: 7,
      device_name: 'sw',
      group_name: 'HQ',
      type: 'ping',
      status: 'up',
      value: { channel: 'latency_ms', value: 1, unit: 'ms' },
      since: null,
      message: '',
      address: null,
    },
  ],
  total: 1,
  page_size: 25,
  next_cursor: null,
  prev_cursor: null,
};
const top: TopNPayload = {
  rows: [
    {
      sensor_id: 812,
      sensor_name: 'Latency',
      device_id: 7,
      device_name: 'sw',
      value: 1,
      unit: 'ms',
      status: 'up',
    },
  ],
  candidates: 1,
};
const chart: ChartPayload = {
  range: '1h',
  from: '2026-11-30T09:00:00Z',
  to: '2026-11-30T10:00:00Z',
  series: [
    {
      sensor_id: 812,
      sensor_name: 'Latency',
      device_name: 'sw',
      channel: 'latency_ms',
      unit: 'ms',
      points: [['2026-11-30T09:59:00Z', 1]],
      downsampled: false,
    },
  ],
};
const DATA = mkData({
  v: ok(valuePayload(), deps),
  g: ok(gaugePayload(), deps),
  c: ok(chart, deps),
  sg: ok(grid, deps),
  dg: ok(devGrid, { device_ids: [7] }),
  sl: ok(list, deps),
  t: ok(table, deps),
  n: ok(top, deps),
  x: ok(null),
});

const update = (
  o: Partial<Extract<LiveFrame, { type: 'sensor.update' }>['data']> = {},
  ts = '2026-11-30T10:00:30Z',
): LiveFrame => ({
  type: 'sensor.update',
  ts,
  data: {
    id: 812,
    device_id: 7,
    status: 'down',
    status_message: 'Timeout',
    status_changed: false,
    channels: [{ key: 'latency_ms', value: 250, status: 'down' }],
    ...o,
  },
});

describe('[dash-D1] dashLive: sensor.update', () => {
  it('patches value / gauge (value and status), the chart, rows and tiles; leaves others alone', () => {
    const r = applyFrame(DATA, DEF, update(), 5);
    const v = r.data.widgets.v.data as ValuePayload;
    expect(v.channel).toMatchObject({ value: 250, status: 'down' });
    expect(v.sensor).toMatchObject({ status: 'down', status_message: 'Timeout' });
    expect((r.data.widgets.g.data as ValuePayload).channel.value).toBe(250);
    const c = r.data.widgets.c.data as ChartPayload;
    expect(c.series[0].points.at(-1)).toEqual(['2026-11-30T10:00:30Z', 250]);
    expect(c.to).toBe('2026-11-30T10:00:30Z');
    expect((r.data.widgets.sg.data as StatusGridPayload).items[0].status).toBe('down');
    expect((r.data.widgets.sl.data as StatusListPayload).rows[0]).toMatchObject({
      status: 'down',
      message: 'Timeout',
    });
    expect((r.data.widgets.t.data as TablePayload).rows[0].value?.value).toBe(250);
    expect((r.data.widgets.n.data as TopNPayload).rows[0].value).toBe(250);
    expect(r.data.widgets.x).toBe(DATA.widgets.x);
    expect(r.data.widgets.dg).toBe(DATA.widgets.dg);
    expect(r.refetch).toEqual([]);
    expect(r.refetchSoon).toEqual([]); // no status change
  });

  it('status_changed: selector widgets are refetched after the debounce; since = the frame time', () => {
    const r = applyFrame(DATA, DEF, update({ status_changed: true }), 5);
    expect(r.refetchSoon.sort()).toEqual(['n', 'sg', 'sl', 't']);
    expect((r.data.widgets.sl.data as StatusListPayload).rows[0].since).toBe(
      '2026-11-30T10:00:30Z',
    );
  });

  it('IT-X5: a value frame never sets the acknowledgement; a status-change frame does', () => {
    const v = applyFrame(DATA, DEF, update({ acknowledged: true }), 5);
    expect((v.data.widgets.v.data as SensorValuePayload).sensor.acknowledged).toBe(false);
    expect((v.data.widgets.sg.data as StatusGridPayload).items[0].acknowledged).toBe(false);
    const c = applyFrame(DATA, DEF, update({ acknowledged: false, status_changed: true }), 5);
    expect((c.data.widgets.sl.data as StatusListPayload).rows[0].acknowledged).toBe(false);
  });

  it('a frame of another sensor, an older chart point, a missing channel change nothing', () => {
    expect(applyFrame(DATA, DEF, update({ id: 9, device_id: 9 }), 5).data).toBe(DATA);
    const old = applyFrame(DATA, DEF, update({}, '2026-11-30T09:58:00Z'), 5);
    expect(old.data.widgets.c).toBe(DATA.widgets.c);
    const before = applyFrame(DATA, DEF, update({}, '2026-11-30T08:00:00Z'), 5);
    expect(before.data.widgets.c).toBe(DATA.widgets.c);
    const noCh = applyFrame(DATA, DEF, update({ channels: [] }), 5);
    expect((noCh.data.widgets.v.data as ValuePayload).channel.value).toBe(42.3456);
    expect((noCh.data.widgets.v.data as SensorValuePayload).sensor.status).toBe('down');
    expect(noCh.data.widgets.n).toBe(DATA.widgets.n);
  });

  it('a status change of a sensor not in a list yet refetches that list', () => {
    const empty = mkData({
      sl: ok({ ...list, rows: [] }, deps),
      t: ok({ ...table, rows: [] }, deps),
    });
    const r = applyFrame(empty, DEF, update({ status_changed: true }), 5);
    expect(r.refetchSoon.sort()).toEqual(['sl', 't']);
  });

  it('widgets that are not ok are never patched', () => {
    const d = mkData({ v: { ...ok(valuePayload(), deps), state: 'pending', data: null } });
    expect(applyFrame(d, DEF, update(), 5).data).toBe(d);
  });
});

const ack = (acknowledgement: object | null, id = 812): LiveFrame => ({
  type: 'sensor.ack',
  ts: '2026-11-30T10:01:00Z',
  data: { id, device_id: 7, acknowledgement },
});

describe('[infra-F0] IT-X5 dashLive: sensor.ack (the only source of acknowledgement state)', () => {
  it('an ack (no value frame needed, the sensor need not be subscribed) sets the marks without a refetch', () => {
    const r = applyFrame(DATA, DEF, ack({ comment: 'on it' }), 5);
    expect((r.data.widgets.v.data as SensorValuePayload).sensor.acknowledged).toBe(true);
    expect((r.data.widgets.g.data as SensorValuePayload).sensor.acknowledged).toBe(true);
    expect((r.data.widgets.sg.data as StatusGridPayload).items[0].acknowledged).toBe(true);
    expect((r.data.widgets.sl.data as StatusListPayload).rows[0].acknowledged).toBe(true);
    expect(r.data.widgets.c).toBe(DATA.widgets.c);
    expect(r.refetch).toEqual([]);
    expect(r.refetchSoon).toEqual([]);
  });

  it('an unack clears the mark; a later value frame claiming "acknowledged" cannot bring it back', () => {
    const acked = applyFrame(DATA, DEF, ack({ comment: 'x' }), 5).data;
    const un = applyFrame(acked, DEF, ack(null), 5).data;
    expect((un.widgets.sg.data as StatusGridPayload).items[0].acknowledged).toBe(false);
    const stale = applyFrame(un, DEF, update({ acknowledged: true }), 5).data;
    expect((stale.widgets.v.data as SensorValuePayload).sensor.acknowledged).toBe(false);
    expect((stale.widgets.sl.data as StatusListPayload).rows[0].acknowledged).toBe(false);
  });

  it('a list without acknowledged sensors and scoped blocks are fetched again; other sensors: nothing', () => {
    const def = mkDefinition([
      mkWidget('sl', 'status_list', 0, 0, 6, 4, {
        bind: sel('sensors'),
        options: { include_acknowledged: false },
      }),
      mkWidget('b', 'builtin', 0, 4, 12, 4, {
        bind: { builtin: { block: 'problems', scope: { group_id: 1 } } },
      }),
    ]);
    const d = mkData({ sl: ok(list, deps), b: ok({ problem_sensors: [] }, deps) });
    expect(applyFrame(d, def, ack({}), 5).refetchSoon.sort()).toEqual(['b', 'sl']);
    expect(applyFrame(DATA, DEF, ack({}, 999), 5).data).toBe(DATA);
  });
});

describe('[infra-F0] F0-06 dashLive: infra.instances', () => {
  it('refetches (debounced) the widgets whose deps hold the binding', () => {
    const d = mkData({ t: ok(table, { ...deps, binding_ids: [3] }), sg: ok(grid, deps) });
    const r = applyFrame(
      d,
      DEF,
      {
        type: 'infra.instances',
        ts: 'x',
        data: { binding_id: 3, set_key: 'volumes', added: 1, removed: 0, changed: 0 },
      },
      5,
    );
    expect(r.refetchSoon).toEqual(['t']);
    expect(r.data).toBe(d);
  });
});

describe('[dash-D1] dashLive: device / group status and config changes', () => {
  it('device.status patches device tiles (status and counts)', () => {
    const counts = { up: 1, warning: 0, down: 2, paused: 0, unknown: 0, unreachable: 0, total: 3 };
    const r = applyFrame(
      DATA,
      DEF,
      { type: 'device.status', ts: '', data: { id: 7, status: 'down', status_counts: counts } },
      5,
    );
    expect((r.data.widgets.dg.data as StatusGridPayload).items[0]).toMatchObject({
      status: 'down',
      counts,
    });
    expect(r.data.widgets.sg).toBe(DATA.widgets.sg);
    expect(
      applyFrame(DATA, DEF, { type: 'group.status', ts: '', data: { id: 7, status: 'down' } }, 5)
        .data,
    ).toBe(DATA);
  });

  it('a problems-only list refetches when an item outside its rows changes (owner decision 2026-12-03)', () => {
    const def = mkDefinition([
      mkWidget('dl', 'status_list', 0, 0, 6, 4, {
        bind: sel('devices'),
        options: { show: 'problems' },
      }),
      mkWidget('gl', 'status_list', 6, 0, 6, 4, {
        bind: sel('groups'),
        options: { show: 'problems' },
      }),
      mkWidget('ga', 'status_list', 0, 4, 6, 4, { bind: sel('groups') }),
    ]);
    const empty = (of: 'devices' | 'groups'): StatusListPayload => ({
      of,
      rows: [],
      total: 0,
      problems: 0,
    });
    const d = mkData({
      dl: ok(empty('devices'), { device_ids: [7, 8] }),
      gl: ok(empty('groups')),
      ga: ok(empty('groups')),
    });
    const dev = applyFrame(
      d,
      def,
      { type: 'device.status', ts: '', data: { id: 8, status: 'down' } },
      5,
    );
    expect(dev.refetchSoon).toEqual(['dl']);
    expect(dev.data).toBe(d);
    const other = applyFrame(
      d,
      def,
      { type: 'device.status', ts: '', data: { id: 99, status: 'down' } },
      5,
    );
    expect(other.refetchSoon).toEqual([]);
    const grp = applyFrame(
      d,
      def,
      { type: 'group.status', ts: '', data: { id: 3, status: 'warning' } },
      5,
    );
    expect(grp.refetchSoon).toEqual(['gl']); // a list of every group ("all", absent) is as before
  });

  it('config.changed of a sensor / device in the deps refetches those widgets; a group change the selectors', () => {
    const s = applyFrame(
      DATA,
      DEF,
      { type: 'config.changed', ts: '', data: { entity: 'sensor', id: 812, action: 'updated' } },
      5,
    );
    expect(s.refetch.sort()).toEqual(['c', 'g', 'n', 'sg', 'sl', 't', 'v']);
    const d = applyFrame(
      DATA,
      DEF,
      { type: 'config.changed', ts: '', data: { entity: 'device', id: 7, action: 'deleted' } },
      5,
    );
    expect(d.refetch).toEqual(['dg']);
    const g = applyFrame(
      DATA,
      DEF,
      { type: 'config.changed', ts: '', data: { entity: 'group', id: 1, action: 'updated' } },
      5,
    );
    expect(g.refetch.sort()).toEqual(['dg', 'n', 'sg', 'sl', 't']);
    const other = applyFrame(
      DATA,
      DEF,
      { type: 'config.changed', ts: '', data: { entity: 'alert_rule', id: 1, action: 'updated' } },
      5,
    );
    expect(other).toEqual({ data: DATA, refetch: [], refetchSoon: [], definition: false });
  });

  it('config.changed of this dashboard refetches the definition (not another one)', () => {
    const f = (id: number): LiveFrame => ({
      type: 'config.changed',
      ts: '',
      data: { entity: 'dashboard', id, action: 'updated' },
    });
    expect(applyFrame(DATA, DEF, f(5), 5).definition).toBe(true);
    expect(applyFrame(DATA, DEF, f(6), 5).definition).toBe(false);
  });
});

describe('[dash-D1] value interest helpers', () => {
  it('unscoped home blocks need every value frame', () => {
    expect(needsAllValues(DATA)).toBe(false);
    expect(needsAllValues(mkData({ p: ok({ client_source: 'dashboard' }) }))).toBe(true);
    expect(needsAllValues(undefined)).toBe(false);
  });

  it('only `/` and a dashboard view declare their own values; every other page claims all', () => {
    expect(declaresOwnValues('/')).toBe(true);
    expect(declaresOwnValues('/dashboards/5')).toBe(true);
    expect(declaresOwnValues('/dashboards/5/edit')).toBe(false);
    expect(declaresOwnValues('/dashboards')).toBe(false);
    expect(declaresOwnValues('/sensors/5')).toBe(false);
  });
});
