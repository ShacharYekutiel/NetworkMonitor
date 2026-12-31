// [dash-D1] Live updates of a dashboard view (api.md § [dash-D1] "Live updates"): a WebSocket frame
// patched into the batch data of the view, plus which widgets to fetch again. Pure.
//
// sensor.update → value / gauge (value, status), chart (a point within range), status_grid /
//   status_list / top_n / selector table (the row; `status_changed` also refetches the widget,
//   debounced by the caller);
// device.status / group.status → tiles and rows of `of: devices / groups`;
// config.changed of a sensor / device / group in a widget's deps → refetch that widget;
// config.changed `dashboard` with this id → refetch the definition.
// sensor.ack → acknowledged marks (IT-X5, a424205): the acknowledgement state comes only from this
//   message (never filtered) and from status-change frames, never from a value frame — a filtered
//   socket does not receive the value frames of sensors it did not subscribe.
import type {
  ChartPayload,
  DashboardData,
  GaugePayload,
  StatusGridPayload,
  StatusListPayload,
  TablePayload,
  TopNPayload,
  SensorValuePayload,
  ValuePayload,
  WidgetResult,
} from '../api/dashboards';
import type { DashboardDefinition, DashWidget } from '../api/dashboards';
import type { Status } from '../api/types';
import type { MessageCode } from './statusMessages';

/** The WebSocket message type (a protocol name, not an i18n key: backticks keep it out of that check). */
export const INFRA_INSTANCES = `infra.instances` as const;

export type SensorFrame = {
  id: number;
  device_id: number;
  status: Status;
  status_message: string;
  status_message_code?: MessageCode | null; // [1.11 F]
  status_changed: boolean;
  channels: { key: string; value: number | null; status: string }[];
  acknowledged?: boolean;
};
export type LiveFrame =
  | { type: 'sensor.update'; ts: string; data: SensorFrame }
  | {
      type: 'device.status' | 'group.status';
      ts: string;
      data: { id: number; status: Status; status_counts?: unknown };
    }
  | { type: 'config.changed'; ts: string; data: { entity: string; id: number; action: string } }
  | {
      type: 'sensor.ack';
      ts: string;
      data: { id: number; device_id: number; acknowledgement: object | null };
    }
  | {
      type: typeof INFRA_INSTANCES;
      ts: string;
      data: {
        binding_id: number;
        set_key: string;
        added: number;
        removed: number;
        changed: number;
      };
    };

/** The acknowledgement a frame may set: only a status-change frame (IT-X5). */
const ackOf = (f: SensorFrame) =>
  f.status_changed && f.acknowledged !== undefined ? { acknowledged: f.acknowledged } : {};

export type LiveResult = {
  data: DashboardData;
  /** fetch again now (a config change in the widget's deps) */
  refetch: string[];
  /** fetch again after the debounce (a status change in a selector widget) */
  refetchSoon: string[];
  /** the dashboard itself changed: refetch the definition */
  definition: boolean;
};

const SELECTOR_TYPES = new Set(['status_grid', 'status_list', 'table', 'top_n']);

function channelOf(w: DashWidget | undefined): string | null {
  const b = w?.bind;
  if (b && 'sensor' in b) return b.sensor.channel;
  return null;
}

function patchValue<T extends SensorValuePayload | GaugePayload>(
  p: T,
  f: SensorFrame,
  channel: string | null,
): T {
  const key = channel ?? p.channel.key;
  const c = f.channels.find((x) => x.key === key);
  return {
    ...p,
    sensor: {
      ...p.sensor,
      status: f.status,
      status_message: f.status_message,
      status_message_code: f.status_message_code ?? null,
      ...ackOf(f),
    },
    channel: c ? { ...p.channel, value: c.value, status: c.status as Status } : p.channel,
  };
}

function patchChart(p: ChartPayload, f: SensorFrame, ts: string): ChartPayload | null {
  const t = Date.parse(ts);
  if (Number.isNaN(t) || t < Date.parse(p.from)) return null;
  let changed = false;
  const series = p.series.map((s) => {
    if (s.sensor_id !== f.id) return s;
    const c = f.channels.find((x) => x.key === s.channel);
    const last = s.points.length ? Date.parse(s.points[s.points.length - 1][0]) : -Infinity;
    if (!c || t <= last) return s;
    changed = true;
    return { ...s, points: [...s.points, [ts, c.value] as [string, number | null]] };
  });
  return changed ? { ...p, series, to: t > Date.parse(p.to) ? ts : p.to } : null;
}

/** Applies one frame to the view's data. Unchanged widgets keep their identity. */
export function applyFrame(
  data: DashboardData,
  def: DashboardDefinition,
  frame: LiveFrame,
  dashboardId: number | null,
): LiveResult {
  const out: LiveResult = { data, refetch: [], refetchSoon: [], definition: false };
  const widgets: Record<string, WidgetResult> = { ...data.widgets };
  let touched = false;
  const byId = new Map(def.widgets.map((w) => [w.id, w]));
  const set = (id: string, r: WidgetResult) => {
    widgets[id] = r;
    touched = true;
  };

  if (frame.type === 'config.changed') {
    const { entity, id } = frame.data;
    if (entity === 'dashboard') {
      out.definition = id === dashboardId;
      return out;
    }
    const fam =
      entity === 'sensor'
        ? 'sensor_ids'
        : entity === 'device'
          ? 'device_ids'
          : entity === 'group'
            ? null
            : undefined;
    if (fam === undefined) return out;
    for (const [wid, r] of Object.entries(data.widgets)) {
      // a group change can move devices in or out of any selector: those widgets refetch
      const hit =
        fam === null ? SELECTOR_TYPES.has(byId.get(wid)?.type ?? '') : r.deps[fam].includes(id);
      if (hit) out.refetch.push(wid);
    }
    return out;
  }

  // [infra-F0] instance rows of a binding changed (only on `bindings:<id>`): its view widgets refetch
  if (frame.type === INFRA_INSTANCES) {
    for (const [wid, r] of Object.entries(data.widgets))
      if (r.deps.binding_ids?.includes(frame.data.binding_id)) out.refetchSoon.push(wid);
    return out;
  }

  if (frame.type === 'sensor.ack') {
    const { id, device_id } = frame.data;
    const acknowledged = frame.data.acknowledgement !== null;
    for (const [wid, r] of Object.entries(data.widgets)) {
      if (r.state !== 'ok' || !r.data) continue;
      if (!r.deps.sensor_ids.includes(id) && !r.deps.device_ids.includes(device_id)) continue;
      const type = byId.get(wid)?.type;
      if (type === 'value' || type === 'gauge') {
        const p = r.data as ValuePayload;
        // [infra-S3] an aggregate over copies has no sensor of its own (the server recomputes it)
        if (p.aggregate) continue;
        if (p.sensor?.id === id && p.sensor.acknowledged !== acknowledged)
          set(wid, { ...r, data: { ...p, sensor: { ...p.sensor, acknowledged } } });
      } else if (type === 'status_grid' || type === 'status_list') {
        const p = r.data as StatusGridPayload | StatusListPayload;
        if (p.of !== 'sensors') continue;
        if ('items' in p) {
          if (p.items.some((i) => i.id === id && i.acknowledged !== acknowledged))
            set(wid, {
              ...r,
              data: { ...p, items: p.items.map((i) => (i.id === id ? { ...i, acknowledged } : i)) },
            });
        } else {
          if (p.rows.some((i) => i.id === id && i.acknowledged !== acknowledged))
            set(wid, {
              ...r,
              data: { ...p, rows: p.rows.map((i) => (i.id === id ? { ...i, acknowledged } : i)) },
            });
          // a list that leaves acknowledged sensors out changes membership: the server decides
          if (byId.get(wid)?.options.include_acknowledged === false) out.refetchSoon.push(wid);
        }
      } else if (type === 'builtin') {
        // scoped blocks (problems / acknowledged / header counts) move the sensor between lists
        out.refetchSoon.push(wid);
      }
    }
    if (touched) out.data = { ...data, widgets };
    return out;
  }

  for (const [wid, r] of Object.entries(data.widgets)) {
    if (r.state !== 'ok' || !r.data) continue;
    const w = byId.get(wid);
    const type = w?.type;
    if (frame.type === 'sensor.update') {
      const f = frame.data;
      if (!r.deps.sensor_ids.includes(f.id) && !r.deps.device_ids.includes(f.device_id)) continue;
      if (type === 'value' || type === 'gauge') {
        const p = r.data as ValuePayload;
        if (p.aggregate || p.sensor?.id !== f.id) continue;
        set(wid, { ...r, data: patchValue(p, f, channelOf(w)) });
      } else if (type === 'chart') {
        const p = patchChart(r.data as ChartPayload, f, frame.ts);
        if (p) set(wid, { ...r, data: p });
      } else if (type === 'status_grid' || type === 'status_list') {
        const p = r.data as StatusGridPayload | StatusListPayload;
        if (p.of !== 'sensors') continue;
        if ('items' in p) {
          if (!p.items.some((i) => i.id === f.id)) continue;
          set(wid, {
            ...r,
            data: {
              ...p,
              items: p.items.map((i) =>
                i.id === f.id
                  ? {
                      ...i,
                      status: f.status,
                      ...ackOf(f),
                    }
                  : i,
              ),
            },
          });
        } else {
          if (!p.rows.some((i) => i.id === f.id)) {
            if (f.status_changed) out.refetchSoon.push(wid);
            continue;
          }
          set(wid, {
            ...r,
            data: {
              ...p,
              rows: p.rows.map((i) =>
                i.id === f.id
                  ? {
                      ...i,
                      status: f.status,
                      message: f.status_message,
                      message_code: f.status_message_code ?? null,
                      ...(f.status_changed ? { since: frame.ts } : {}),
                      ...ackOf(f),
                    }
                  : i,
              ),
            },
          });
        }
        if (f.status_changed) out.refetchSoon.push(wid);
      } else if (type === 'table') {
        const p = r.data as TablePayload;
        if (!p.rows?.some((i) => i.id === f.id)) {
          if (f.status_changed) out.refetchSoon.push(wid);
          continue;
        }
        set(wid, {
          ...r,
          data: {
            ...p,
            rows: p.rows.map((i) => {
              if (i.id !== f.id) return i;
              const c = i.value ? f.channels.find((x) => x.key === i.value!.channel) : undefined;
              return {
                ...i,
                status: f.status,
                message: f.status_message,
                message_code: f.status_message_code ?? null,
                ...(f.status_changed ? { since: frame.ts } : {}),
                value: c && i.value ? { ...i.value, value: c.value } : i.value,
              };
            }),
          },
        });
        if (f.status_changed) out.refetchSoon.push(wid);
      } else if (type === 'top_n') {
        const p = r.data as TopNPayload;
        const ch = w?.bind && 'selector' in w.bind ? w.bind.selector.channel : null;
        const c = ch ? f.channels.find((x) => x.key === ch) : undefined;
        if (!p.rows.some((i) => i.sensor_id === f.id) || !c) {
          if (f.status_changed) out.refetchSoon.push(wid);
          continue;
        }
        set(wid, {
          ...r,
          data: {
            ...p,
            rows: p.rows.map((i) =>
              i.sensor_id === f.id ? { ...i, value: c.value, status: f.status } : i,
            ),
          },
        });
        if (f.status_changed) out.refetchSoon.push(wid);
      }
    } else {
      // device.status / group.status
      const of = frame.type === 'device.status' ? 'devices' : 'groups';
      if (type !== 'status_grid' && type !== 'status_list') continue;
      const p = r.data as StatusGridPayload | StatusListPayload;
      if (p.of !== of) continue;
      const { id, status, status_counts } = frame.data;
      if ('items' in p) {
        if (!p.items.some((i) => i.id === id)) continue;
        set(wid, {
          ...r,
          data: {
            ...p,
            items: p.items.map((i) =>
              i.id === id
                ? {
                    ...i,
                    status,
                    ...(status_counts ? { counts: status_counts as typeof i.counts } : {}),
                  }
                : i,
            ),
          },
        });
      } else {
        if (!p.rows.some((i) => i.id === id)) {
          // [dash-D1] 2026-12-03: an item outside the shown rows (a problems-only list, or beyond
          // its limit) may now belong in it: the server decides (devices: every candidate is a
          // dependency; groups have none, so a problems-only list of groups refetches)
          if (
            (of === 'devices' && r.deps.device_ids.includes(id)) ||
            (of === 'groups' && byId.get(wid)?.options.show === 'problems')
          )
            out.refetchSoon.push(wid);
          continue;
        }
        set(wid, {
          ...r,
          data: { ...p, rows: p.rows.map((i) => (i.id === id ? { ...i, status } : i)) },
        });
        out.refetchSoon.push(wid);
      }
    }
  }
  if (touched) out.data = { ...data, widgets };
  return out;
}

/** The view needs every value frame (unscoped home blocks read today's live cache). */
export function needsAllValues(data: DashboardData | undefined): boolean {
  return Object.values(data?.widgets ?? {}).some(
    (r) =>
      r.state === 'ok' &&
      (r.data as { client_source?: unknown } | null)?.client_source === 'dashboard',
  );
}

/**
 * Routes whose page declares its own value interest (a dashboard view, and `/`, which is either
 * today's page with its own claim or the home dashboard). Every other page holds an "all values"
 * claim through the Layout.
 */
export function declaresOwnValues(pathname: string): boolean {
  return pathname === '/' || /^\/dashboards\/\d+\/?$/.test(pathname);
}
