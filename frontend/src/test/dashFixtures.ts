// [dash-D1] Fixtures shaped exactly as api.md § [dash-D1] (Vitest only).
import type {
  Dashboard,
  DashboardData,
  DashboardDefinition,
  DashWidget,
  GaugePayload,
  SensorValuePayload,
  WidgetResult,
} from '../api/dashboards';

export function mkWidget(
  id: string,
  type: DashWidget['type'],
  x: number,
  y: number,
  w: number,
  h: number,
  extra: Partial<DashWidget> = {},
): DashWidget {
  const bind: DashWidget['bind'] =
    type === 'text'
      ? null
      : type === 'builtin'
        ? { builtin: { block: id as never, scope: null } }
        : { sensor: { sensor_id: 812, channel: null } };
  return { id, type, x, y, w, h, title: null, bind, options: {}, ...extra };
}

export function mkDefinition(
  widgets: DashWidget[],
  extra: Partial<DashboardDefinition> = {},
): DashboardDefinition {
  return { schema: 1, variables: [], widgets, mobile: { order: null, heights: {} }, ...extra };
}

export function mkDashboard(
  id: number,
  definition: DashboardDefinition,
  extra: Partial<Dashboard> = {},
): Dashboard {
  return {
    id,
    name: `Dash ${id}`,
    owner: { kind: 'personal', user_id: 1 },
    shared_all: false,
    team_can_edit: false,
    revision: 3,
    definition,
    source: null,
    rights: { can_edit: true, can_delete: true, can_share: true, can_set_team_edit: false },
    kiosk_screens: [],
    created_by_name: 'admin',
    updated_by_name: 'admin',
    created_at: '2026-11-30T08:00:00Z',
    updated_at: '2026-11-30T08:00:00Z',
    ...extra,
  };
}

export function ok(
  data: WidgetResult['data'],
  deps: Partial<WidgetResult['deps']> = {},
): WidgetResult {
  return {
    state: 'ok',
    reason: null,
    reason_detail: null,
    data,
    deps: { sensor_ids: [], device_ids: [], binding_ids: [], ...deps },
    truncated: false,
    outside_scope: 0,
  };
}

export function state(
  s: WidgetResult['state'],
  reason: string | null = null,
  detail: string | null = null,
): WidgetResult {
  return { ...ok(null), state: s, reason, reason_detail: detail };
}

export function mkData(
  widgets: Record<string, WidgetResult>,
  extra: Partial<DashboardData> = {},
): DashboardData {
  return {
    dashboard_id: 5,
    revision: 3,
    definition_changed: false,
    generated_at: '2026-11-30T10:00:00Z',
    variables: {},
    widgets,
    subscribe: { sensor_ids: [], device_ids: [], binding_ids: [] },
    pending: [],
    retry_after_ms: null,
    ...extra,
  };
}

export function valuePayload(
  extra: Partial<SensorValuePayload['channel']> = {},
): SensorValuePayload {
  return {
    sensor: {
      id: 812,
      name: 'Latency',
      type: 'ping',
      device_id: 7,
      device_name: 'core-sw1',
      status: 'warning',
      status_message: '',
      acknowledged: false,
      in_maintenance: false,
    },
    channel: {
      key: 'latency_ms',
      name: 'Latency',
      unit: 'ms',
      value: 42.3456,
      status: 'warning',
      warning_min: null,
      warning_max: 40,
      down_min: null,
      down_max: 100,
      ...extra,
    },
    sparkline: [
      ['2026-11-30T09:00:00Z', 10],
      ['2026-11-30T09:30:00Z', null],
      ['2026-11-30T09:40:00Z', 30],
      ['2026-11-30T10:00:00Z', 42],
    ],
  };
}

export function gaugePayload(): GaugePayload {
  const { sparkline: _s, ...rest } = valuePayload({ unit: '%', value: 72 });
  void _s;
  return {
    ...rest,
    min: 0,
    max: 100,
    bands: [
      { from: 70, to: 90, status: 'warning' },
      { from: 90, to: 100, status: 'down' },
    ],
  };
}

/** The Overview (data-model § Built-in blocks), as the server normalises it. */
export const OVERVIEW_LAYOUT: [string, number, number, number, number][] = [
  ['home_header', 0, 0, 12, 3],
  ['home_map', 0, 3, 12, 8],
  ['quick_actions', 0, 11, 12, 2],
  ['status_counts', 0, 13, 12, 2],
  ['maintenance_banner', 0, 15, 12, 1],
  ['ai_incidents', 0, 16, 12, 1],
  ['problems', 0, 17, 6, 6],
  ['acknowledged', 0, 23, 6, 3],
  ['unreachable', 0, 26, 6, 3],
  ['screens_nav', 6, 17, 6, 12],
  ['recent_events', 0, 29, 12, 6],
];
export function overviewDashboard(id = 1): Dashboard {
  return mkDashboard(
    id,
    mkDefinition(OVERVIEW_LAYOUT.map(([b, x, y, w, h]) => mkWidget(b, 'builtin', x, y, w, h))),
    {
      name: 'Overview',
      owner: { kind: 'builtin', key: 'overview' },
      revision: 1,
      rights: { can_edit: false, can_delete: false, can_share: false, can_set_team_edit: false },
    },
  );
}
