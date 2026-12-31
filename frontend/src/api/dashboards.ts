// [dash-D1] Dashboard builder: types and endpoints (docs/api.md § [dash-D1], § [teams-T] `/api/teams/mine`).
// Paths, fields and error codes are exactly the contract's; nothing here is invented.
import { api, buildUrl, parseError, ApiError, type Query } from './client';
import type { Status, StatusCounts } from './types';
import type { MessageCode } from '../lib/statusMessages';

// ---------------------------------------------------------------------------------------------
// Definition document (data-model § [dash-D1] Definition; the API returns the normalised form)
// ---------------------------------------------------------------------------------------------

export type L10n = { en: string; he: string };
export type DashScope =
  { group_id: number } | { device_id: number } | { var: string } | { binding_id: number };
export type SelectorOf = 'sensors' | 'devices' | 'groups';
export type DashSelector = {
  of: SelectorOf;
  scope: DashScope | null;
  sensor_types: string[];
  name_regex: string | null;
  status: Status[];
  channel: string | null;
  template: string | null;
};
export const BUILTIN_BLOCKS = [
  'home_header',
  'home_map',
  'quick_actions',
  'status_counts',
  'maintenance_banner',
  'ai_incidents',
  'problems',
  'acknowledged',
  'unreachable',
  'screens_nav',
  'recent_events',
  'group_tiles',
  'topology_map',
] as const;
export type BuiltinBlock = (typeof BUILTIN_BLOCKS)[number];
export type DashBinding =
  | { sensor: { sensor_id: number; channel: string | null } }
  | { series: { sensor_id: number; channel: string }[] }
  | { selector: DashSelector }
  | { builtin: { block: BuiltinBlock; scope: { group_id: number } | null } }
  | { view: { template: string; view: string; scope: DashScope } } // [infra-F0]
  | {
      template_sensor: {
        template: string;
        sensor: string;
        channel: string | null;
        scope: DashScope;
      };
    }; // [infra-F0]
export const WIDGET_TYPES = [
  'value',
  'gauge',
  'status_grid',
  'status_list',
  'table',
  'chart',
  'top_n',
  'text',
  'builtin',
] as const;
export type WidgetType = (typeof WIDGET_TYPES)[number];
export type DashWidget = {
  id: string;
  type: WidgetType;
  x: number;
  y: number;
  w: number;
  h: number;
  title: string | L10n | null;
  bind: DashBinding | null;
  options: Record<string, unknown>;
};
export type DashVariable = {
  key: string;
  type: 'device' | 'group' | 'binding';
  label: string | L10n;
  default: number | null;
  filter: Record<string, unknown>;
};
export type DashboardDefinition = {
  schema: 1;
  variables: DashVariable[];
  widgets: DashWidget[];
  mobile: { order: string[] | null; heights: Record<string, number> };
};

export const EMPTY_DEFINITION: DashboardDefinition = {
  schema: 1,
  variables: [],
  widgets: [],
  mobile: { order: null, heights: {} },
};

// ---------------------------------------------------------------------------------------------
// Dashboards
// ---------------------------------------------------------------------------------------------

export type DashboardOwner =
  | { kind: 'personal'; user_id: number }
  | { kind: 'team'; team_id: number; team_name: string }
  | { kind: 'builtin'; key: 'overview' };
/** The owner a client asks for (create, duplicate, import, move). */
export type DashboardOwnerInput = { kind: 'personal' } | { kind: 'team'; team_id: number };
export type DashboardSource =
  | {
      kind: 'template';
      template: string;
      template_version: number;
      dashboard: string;
      newer_version: number | null;
    }
  | { kind: 'import'; file_name: string; imported_at: string }
  | { kind: 'duplicate'; dashboard_id: number; revision: number };
export type DashboardRights = {
  can_edit: boolean;
  can_delete: boolean;
  can_share: boolean;
  can_set_team_edit: boolean;
};
export type Dashboard = {
  id: number;
  name: string;
  owner: DashboardOwner;
  shared_all: boolean;
  team_can_edit: boolean;
  revision: number;
  definition: DashboardDefinition;
  source: DashboardSource | null;
  rights: DashboardRights;
  /** screens showing it; [dash-D1] 2026-12-03: + how each shows a tall dashboard, and its size */
  kiosk_screens: KioskScreenRef[];
  created_by_name: string | null;
  updated_by_name: string | null;
  created_at: string;
  updated_at: string;
};
export type DashboardListItem = Omit<Dashboard, 'definition' | 'kiosk_screens'> & {
  widget_count: number;
  on_kiosk: boolean;
};
export type DashboardRevision = {
  revision: number;
  name: string;
  saved_by_name: string | null;
  saved_at: string;
  widget_count: number;
  definition?: DashboardDefinition;
};
export type DashboardListKind = 'all' | 'personal' | 'team' | 'shared' | 'builtin';

// ---------------------------------------------------------------------------------------------
// Batch data
// ---------------------------------------------------------------------------------------------

export type TablePageRequest = {
  cursor?: string | null;
  sort?: { col: string; dir: 'asc' | 'desc' } | null;
  q?: string;
};
export type DashboardDataRequest = {
  revision?: number;
  variables?: Record<string, number>;
  widgets?: string[] | null;
  pages?: Record<string, TablePageRequest>;
};
export type DashboardPreviewRequest = {
  definition: DashboardDefinition;
  variables: Record<string, number>;
  widgets?: string[];
  pages?: Record<string, TablePageRequest>;
};
export type WidgetState =
  'ok' | 'not_found' | 'misconfigured' | 'unavailable' | 'pending' | 'error';
export type WidgetReason =
  | 'variable_unset'
  | 'channel_not_found'
  | 'channel_not_numeric'
  | 'gauge_needs_max'
  | 'selector_empty_channel'
  | 'feature_off'
  | 'needs_infra'
  /** [infra-S3] IT.8.5a (0654ed3): a companion template not bound on the scope's device;
   *  reason_detail = its template id */
  | 'not_bound'
  | 'budget'
  | 'too_large'
  | 'internal';

export type WidgetSensorRef = {
  id: number;
  name: string;
  type: string;
  device_id: number;
  device_name: string;
  status: Status;
  status_message: string;
  /** [1.11 F] the stable code of a system message */
  status_message_code?: MessageCode | null;
  acknowledged: boolean;
  in_maintenance: boolean;
};
export type WidgetChannel = {
  key: string;
  name: string;
  unit: string;
  value: number | string | null;
  status: Status;
  warning_min: number | null;
  warning_max: number | null;
  down_min: number | null;
  down_max: number | null;
};
export type Point = [string, number | null];
/** One sensor's channel (a `value` or `gauge` bound to a sensor). */
export type SensorValuePayload = {
  sensor: WidgetSensorRef;
  channel: WidgetChannel;
  sparkline: Point[] | null;
  aggregate?: undefined;
};
/** [infra-S3] 09008ad: `value` + `options.aggregate` over the copies of a for_each sensor:
 *  `channel.value` = the aggregate, `channel.status` = the worst copy; no sensor, no sparkline. */
export type AggregateValuePayload = {
  sensor: null;
  channel: WidgetChannel;
  sparkline: null;
  aggregate: ForEachAggregate;
};
export type ForEachAggregate = { op: string; copies: number; items_without_value: number };
/** Narrowed on `aggregate`: absent = one sensor's value. */
export type ValuePayload = SensorValuePayload | AggregateValuePayload;
export type GaugePayload = Omit<SensorValuePayload, 'sparkline'> & {
  min: number;
  max: number;
  bands: { from: number; to: number; status: 'warning' | 'down' }[];
};
export type StatusGridItem = {
  id: number;
  name: string;
  status: Status;
  counts: StatusCounts | null;
  device_id: number | null;
  device_name: string | null;
  group_name: string | null;
  acknowledged: boolean;
  /** [infra-S3] a copy of a for_each sensor: its list item id */
  item_id?: string | null;
};
export type StatusGridPayload = {
  of: SelectorOf;
  items: StatusGridItem[];
  groups: { key: string; name: string; item_ids: number[] }[] | null;
  total: number;
  shown: number;
};
export type StatusListRow = {
  id: number;
  name: string;
  status: Status;
  message: string;
  message_code?: MessageCode | null; // [1.11 F]
  since: string | null;
  acknowledged: boolean;
  device_id: number | null;
  device_name: string | null;
  group_name: string | null;
  /** [infra-S3] a copy of a for_each sensor: its list item id */
  item_id?: string | null;
};
export type StatusListPayload = {
  of: SelectorOf;
  rows: StatusListRow[];
  total: number;
  /** [dash-D1] 2026-12-03: down / unreachable / warning items (the title's count) */
  problems?: number;
};
/** `status_list` option `show` (absent = "all"; a new widget: "problems"). */
export type StatusListShow = 'problems' | 'all';
export type TableColumn =
  'name' | 'device' | 'group' | 'type' | 'status' | 'value' | 'since' | 'message' | 'address';
export type TableRow = {
  id: number;
  name: string;
  device_id: number | null;
  device_name: string | null;
  group_name: string | null;
  type: string | null;
  status: Status;
  value: { channel: string; value: number | string | null; unit: string } | null;
  since: string | null;
  message: string;
  message_code?: MessageCode | null; // [1.11 F]
  address: string | null;
  /** [infra-S3] a copy of a for_each sensor: its list item id */
  item_id?: string | null;
};
export type TablePayload = {
  columns: string[];
  rows: TableRow[];
  total: number;
  page_size: number;
  next_cursor: string | null;
  prev_cursor: string | null;
};
export type ChartRange = '1h' | '6h' | '24h' | '7d' | '30d' | '90d';
export type ChartSeries = {
  sensor_id: number;
  sensor_name: string;
  device_name: string;
  channel: string;
  unit: string;
  points: Point[];
  downsampled: boolean;
  /** [infra-S3] a copy of a for_each sensor: its list item id */
  item_id?: string | null;
};
export type ChartPayload = {
  range: ChartRange;
  from: string;
  to: string;
  series: ChartSeries[];
  /** [infra-S3] S3-14 (65491cc): a chart over for_each copies — the copies in scope */
  total?: number;
};
export type TopNRow = {
  sensor_id: number;
  sensor_name: string;
  device_id: number;
  device_name: string;
  value: number | null;
  unit: string;
  status: Status;
};
export type TopNPayload = { rows: TopNRow[]; candidates: number };
/** Unscoped block in a session: the client renders today's component from today's queries. */
export type BuiltinClientPayload = { client_source: 'dashboard' };
export type WidgetPayload =
  | ValuePayload
  | GaugePayload
  | StatusGridPayload
  | StatusListPayload
  | TablePayload
  | ChartPayload
  | TopNPayload
  | BuiltinClientPayload
  | Record<string, unknown>;

export type WidgetDeps = { sensor_ids: number[]; device_ids: number[]; binding_ids: number[] };
export type WidgetResult = {
  state: WidgetState;
  reason: WidgetReason | string | null;
  reason_detail: string | null;
  data: WidgetPayload | null;
  deps: WidgetDeps;
  truncated: boolean;
  outside_scope: number;
};
export type DashboardData = {
  dashboard_id: number | null;
  revision: number | null;
  definition_changed: boolean;
  generated_at: string;
  variables: Record<string, { id: number | null; name: string | null; exists: boolean }>;
  widgets: Record<string, WidgetResult>;
  subscribe: WidgetDeps;
  pending: string[];
  retry_after_ms: number | null;
};

// ---------------------------------------------------------------------------------------------
// Import / export
// ---------------------------------------------------------------------------------------------

export type DashboardRef =
  | {
      kind: 'sensor';
      device: { name: string; host: string | null };
      sensor: { name: string; type: string };
    }
  | { kind: 'device'; name: string; host: string | null }
  | { kind: 'group'; path: string[] }
  | {
      kind: 'binding';
      template: string;
      device: { name: string; host: string | null };
      instance_key: string;
    };
export type DashboardExport = {
  netmon_dashboard: 1;
  exported_at: string;
  product_version: string;
  name: string;
  /** A definition whose ids (sensor_id, device_id, group_id, binding_id, variable default) are
   * `{"ref": "r1"}` (api.md § [dash-D1] Export); not a loadable DashboardDefinition. */
  definition: Record<string, unknown>;
  refs: Record<string, DashboardRef>;
};
export type DashboardImportPreview = {
  name: string;
  widget_count: number;
  digest: string;
  refs: {
    ref: string;
    wanted: DashboardRef;
    status: 'matched' | 'ambiguous' | 'unresolved';
    match: { id: number; label: string } | null;
    candidates: { id: number; label: string }[];
    /** [infra-F0] IT-X13, additive (absent on an older server): widget ids, and "var:<key>" */
    used_by?: string[];
    /** [infra-F0] unresolved binding refs only */
    reason?: null | 'no_device' | 'not_bound';
  }[];
  /** [infra-F0] IT-X13, additive: every template the file's widgets / binding variables name */
  templates?: {
    template: string;
    name: L10n | null;
    state: 'available' | 'not_installed' | 'feature_off';
    widgets: string[];
  }[];
  warnings: string[];
  /** [infra-F0] IT-X25 (additive): aligned with `warnings`; null / absent → `warnings` */
  warnings_l10n?: L10n[] | null;
};
export type DashboardImportRequest = {
  file_name: string;
  file: unknown;
  owner: DashboardOwnerInput;
  name?: string;
} & (
  { dry_run: true } | { dry_run: false; digest: string; mapping: Record<string, number | null> }
);

// ---------------------------------------------------------------------------------------------
// Kiosk screens (api.md § [dash-D1] Kiosk screens; additive keys of the [3] kiosk contract)
// ---------------------------------------------------------------------------------------------

export type KioskRotationItem = {
  dashboard_id: number;
  name: string;
  dwell_s: number | null;
  exists: true;
};
/** [dash-D1] 2026-12-03: a dashboard taller than the screen is scaled to fit, or scrolled slowly. */
export type KioskDisplay = 'fit' | 'scroll';
/** The CSS-pixel size the kiosk page last reported (null: not yet). */
export type KioskViewport = { w: number; h: number };
/** A screen showing a dashboard (`Dashboard.kiosk_screens`). */
export type KioskScreenRef = {
  id: number;
  name: string;
  display?: KioskDisplay;
  viewport?: KioskViewport | null;
};
/** `KioskScreen` additions. */
export type KioskScreenD1 = {
  dashboards?: KioskRotationItem[];
  rotation_s?: number;
  display?: KioskDisplay;
  viewport?: KioskViewport | null;
};
/** `KioskView` additions (null = no rotation rows, or the feature is OFF). */
export type KioskViewD1 = {
  rotation?: {
    count: number;
    step: number;
    dwell_s: number;
    next_step: number;
    display?: KioskDisplay;
  } | null;
  dashboard?: {
    id: number;
    name: string;
    revision: number;
    definition: DashboardDefinition;
    data: DashboardData;
  } | null;
};

/**
 * GET /api/kiosk/view?step=<n> with the screen's token (no session, as the [3] kiosk);
 * `viewport` ("1920x1080") reports the screen's size (kept for the editor's warning).
 */
export async function kioskViewStep<T>(
  token: string,
  step: number,
  signal?: AbortSignal,
  viewport?: string,
): Promise<T> {
  let res: Response;
  try {
    res = await fetch(buildUrl('/kiosk/view', { step, viewport }), {
      method: 'GET',
      credentials: 'omit',
      cache: 'no-store',
      headers: { Accept: 'application/json', 'X-Netmon-Kiosk': token },
      signal,
    });
  } catch (e) {
    if (e instanceof DOMException && e.name === 'AbortError') throw e;
    throw new ApiError(0, 'network_error', e instanceof Error ? e.message : 'Network error');
  }
  if (!res.ok) throw await parseError(res);
  return (await res.json()) as T;
}

/** [teams-T] */
export type TeamRef = { id: number; name: string };

// ---------------------------------------------------------------------------------------------
// Error codes and details (api.md § [dash-D1] Errors)
// ---------------------------------------------------------------------------------------------

export type DashboardChangedDetail = {
  current_revision: number;
  updated_by_name: string | null;
  updated_at: string;
};
export const DASH_ERRORS = [
  'dashboard_changed',
  'precondition_required',
  'dashboard_builtin',
  'dashboard_limit',
  'dashboard_on_kiosk',
  'user_has_dashboards',
  'import_digest_mismatch',
  'import_invalid',
] as const;

// ---------------------------------------------------------------------------------------------
// Endpoints
// ---------------------------------------------------------------------------------------------

export const qkDash = {
  all: ['dashboards'] as const,
  list: (kind: DashboardListKind = 'all', teamId: number | null = null) =>
    ['dashboards', 'list', kind, teamId] as const,
  one: (id: number) => ['dashboards', 'one', id] as const,
  data: (id: number, revision: number | null, variables: Record<string, number>) =>
    ['dashboards', 'data', id, revision, variables] as const,
  revisions: (id: number) => ['dashboards', 'revisions', id] as const,
  revision: (id: number, n: number) => ['dashboards', 'revision', id, n] as const,
  teamsMine: ['teams', 'mine'] as const,
};

/** A request with `If-Match: "<revision>"` (the shared client sends no custom headers). */
async function ifMatch<T>(
  method: string,
  path: string,
  revision: number,
  body: unknown,
): Promise<T> {
  let res: Response;
  try {
    res = await fetch(buildUrl(path), {
      method,
      credentials: 'same-origin',
      headers: {
        Accept: 'application/json',
        'Content-Type': 'application/json',
        'If-Match': `"${revision}"`,
      },
      body: JSON.stringify(body),
    });
  } catch (e) {
    throw new ApiError(0, 'network_error', e instanceof Error ? e.message : 'Network error');
  }
  if (!res.ok) throw await parseError(res);
  const text = await res.text();
  return (text ? JSON.parse(text) : undefined) as T;
}

export const dashApi = {
  list: (kind: DashboardListKind = 'all', teamId: number | null = null) => {
    const q: Query = { kind: kind === 'all' ? undefined : kind, team_id: teamId };
    return api.get<{ items: DashboardListItem[] }>('/dashboards', q);
  },
  create: (body: {
    name: string;
    owner: DashboardOwnerInput;
    definition?: DashboardDefinition;
    team_can_edit?: boolean;
  }) => api.post<Dashboard>('/dashboards', body),
  get: (id: number) => api.get<Dashboard>(`/dashboards/${id}`),
  /** Whole-document save; `revision` is the one the draft was based on (409 `dashboard_changed`). */
  save: (id: number, revision: number, body: { name: string; definition: DashboardDefinition }) =>
    ifMatch<Dashboard>('PUT', `/dashboards/${id}`, revision, body),
  patch: (
    id: number,
    body: { shared_all: boolean } | { team_can_edit: boolean } | { owner: DashboardOwnerInput },
  ) => api.patch<Dashboard>(`/dashboards/${id}`, body),
  remove: (id: number, confirmKiosk = false) =>
    api.del(`/dashboards/${id}`, { confirm_kiosk: confirmKiosk ? 'true' : undefined }),
  duplicate: (id: number, body: { name?: string; owner?: DashboardOwnerInput } = {}) =>
    api.post<Dashboard>(`/dashboards/${id}/duplicate`, body),
  revisions: (id: number) => api.get<{ items: DashboardRevision[] }>(`/dashboards/${id}/revisions`),
  revision: (id: number, n: number) =>
    api.get<DashboardRevision>(`/dashboards/${id}/revisions/${n}`),
  restore: (id: number, n: number, revision: number) =>
    ifMatch<Dashboard>('POST', `/dashboards/${id}/revisions/${n}/restore`, revision, {}),
  data: (id: number, body: DashboardDataRequest) =>
    api.post<DashboardData>(`/dashboards/${id}/data`, body),
  preview: (body: DashboardPreviewRequest) =>
    api.post<DashboardData>('/dashboards/data-preview', body),
  /** The export as a parsed object (the UI saves it as a file). */
  exportFile: (id: number) => api.get<DashboardExport>(`/dashboards/${id}/export`),
  exportUrl: (id: number) => buildUrl(`/dashboards/${id}/export`),
  importPreview: (body: Extract<DashboardImportRequest, { dry_run: true }>) =>
    api.post<DashboardImportPreview>('/dashboards/import', body),
  importApply: (body: Extract<DashboardImportRequest, { dry_run: false }>) =>
    api.post<Dashboard>('/dashboards/import', body),
  /** User delete with the dashboards choice (api.md § [dash-D1], shared `DELETE /api/users/{id}`). */
  deleteUser: (
    id: number,
    choice:
      | { dashboards: 'delete' }
      | { dashboards: 'transfer'; to_user_id?: number; to_team_id?: number },
  ) => api.del(`/users/${id}`, choice),
  /** [teams-T] every team (admins; `409 feature_disabled` while `teams` is OFF) */
  teams: () => api.get<{ items: TeamRef[] }>('/teams'),
  /** [teams-T] the caller's teams (`{"items": []}` while `teams` is OFF) */
  teamsMine: () => api.get<{ items: TeamRef[] }>('/teams/mine'),
};
