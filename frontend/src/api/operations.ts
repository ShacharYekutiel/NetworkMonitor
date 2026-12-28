// [ops] My operations: every type and endpoint of docs/api.md § "[ops] My operations".
// Paths and fields are exact. The kind registry mirror (titles, routes, own screens) is
// lib/operations.ts; the live cache is lib/operationsCache.ts; the hooks are hooks/operations.tsx.
import { api, buildUrl } from './client';
import type { Page } from './types';

export type OperationState =
  'queued' | 'running' | 'succeeded' | 'partial' | 'failed' | 'cancelled' | 'interrupted';

export const OPERATION_STATES: readonly OperationState[] = [
  'queued',
  'running',
  'succeeded',
  'partial',
  'failed',
  'cancelled',
  'interrupted',
];
export const ACTIVE_STATES: readonly OperationState[] = ['queued', 'running'];
export const TERMINAL_STATES: readonly OperationState[] = [
  'succeeded',
  'partial',
  'failed',
  'cancelled',
  'interrupted',
];

export type OperationKind =
  | 'discovery.scan'
  | 'topology.refresh'
  | 'config_backup.run'
  | 'ports.refresh'
  | 'report.run'
  | 'report.preview'
  | 'report.resend'
  | 'syslog.cleanup'
  | 'assistant.template_walk'
  | 'assistant.digest'
  | 'assistant.incident_summary'
  | 'discovery.import'
  | 'sensors.bulk_impact'
  | 'sensors.bulk_severity'
  | 'sensors.bulk_event_noise'
  | 'sensors.bulk_delete'
  | 'sensors.create_many'
  | 'event_rules.enable_many'
  | 'tree.move'
  | 'template.apply'
  | 'alert_rule.existing_problems'
  | 'export.audit_csv'
  | 'export.config_zip'
  | 'export.ports_csv'
  | 'export.assistant_table'
  | 'export.flow_records_csv'
  | 'export.flow_conversations_csv'
  | 'export.flow_exposure_csv';

export const OPERATION_KINDS: readonly OperationKind[] = [
  'discovery.scan',
  'topology.refresh',
  'config_backup.run',
  'ports.refresh',
  'report.run',
  'report.preview',
  'report.resend',
  'syslog.cleanup',
  'assistant.template_walk',
  'assistant.digest',
  'assistant.incident_summary',
  'discovery.import',
  'sensors.bulk_impact',
  'sensors.bulk_severity',
  'sensors.bulk_event_noise',
  'sensors.bulk_delete',
  'sensors.create_many',
  'event_rules.enable_many',
  'tree.move',
  'template.apply',
  'alert_rule.existing_problems',
  'export.audit_csv',
  'export.config_zip',
  'export.ports_csv',
  'export.assistant_table',
  'export.flow_records_csv',
  'export.flow_conversations_csv',
  'export.flow_exposure_csv',
];

/** The kinds started with `POST /api/operations` (api.md § Starting). */
export type StartableKind =
  | 'discovery.import'
  | 'sensors.bulk_impact'
  | 'sensors.bulk_severity'
  | 'sensors.bulk_event_noise'
  | 'sensors.bulk_delete'
  | 'sensors.create_many'
  | 'event_rules.enable_many'
  | 'tree.move'
  | 'template.apply'
  | 'alert_rule.existing_problems'
  | 'export.audit_csv'
  | 'export.config_zip'
  | 'export.ports_csv'
  | 'export.assistant_table'
  | 'export.flow_records_csv'
  | 'export.flow_conversations_csv'
  | 'export.flow_exposure_csv';

export type ExportKind =
  | 'export.audit_csv'
  | 'export.config_zip'
  | 'export.ports_csv'
  | 'export.assistant_table'
  | 'export.flow_records_csv'
  | 'export.flow_conversations_csv'
  | 'export.flow_exposure_csv';

export type OperationUnit =
  'hosts' | 'devices' | 'sensors' | 'items' | 'rules' | 'rows' | 'subtrees';

export type OperationErrorCode =
  | 'restart'
  | 'shutdown'
  | 'feature_off'
  | 'timeout'
  | 'cap_reached'
  | 'target_gone'
  | 'conflict'
  | 'export_space'
  | 'subsystem'
  | 'internal';

export interface OperationTarget {
  type:
    | 'device'
    | 'group'
    | 'discovery_profile'
    | 'discovery_scan'
    | 'report'
    | 'report_run'
    | 'syslog_filter'
    | 'alert_rule'
    | 'incident'
    | 'message';
  id: number | null;
  /** snapshot at start: the target may be renamed or deleted later */
  name: string | null;
}

export interface OperationResult {
  type:
    | 'discovery_scan'
    | 'topology'
    | 'config_backups'
    | 'device'
    | 'group'
    | 'report_run'
    | 'syslog_filter'
    | 'template_walk'
    | 'digest'
    | 'incident'
    | 'alert_rule';
  id: number | null;
  /** non-integer keys: digest day "2026-12-01"; device tab "ports" / "config" / "sensors" */
  key: string | null;
  /** false: the result no longer exists or the caller may not open it */
  available: boolean;
  reason: 'gone' | 'forbidden' | null;
}

export interface OperationFile {
  name: string;
  media_type: string;
  /** bytes; null while building */
  size: number | null;
  state: 'building' | 'ready' | 'expired' | 'removed';
  expires_at: string | null;
}

export type OperationParamValue = string | number | boolean | null;

export interface OperationProgressValue {
  done: number;
  /** null = indeterminate */
  total: number | null;
  unit: OperationUnit | null;
}

/** [ops] x [infra-S7] api.md § [ops] Types "Warnings": params are ids and names, never a secret */
export interface OperationWarning {
  code: string;
  /** sanitized English text (dir="auto"); the UI words known codes itself */
  message: string | null;
  params: Record<string, string | number | boolean | null>;
}

export interface Operation {
  id: number;
  kind: OperationKind;
  /** [ops-sched] "schedule": a scheduled run of something the caller configured */
  origin: 'user' | 'schedule';
  params: Record<string, OperationParamValue>;
  target: OperationTarget | null;
  state: OperationState;
  progress: OperationProgressValue;
  /** per-kind keys, always integers, absent key = 0 */
  counters: Record<string, number>;
  failures_total: number;
  failures_stored: number;
  /** exact number of per-item results (template.apply, discovery.import; else 0) */
  results_total: number;
  /** how many are stored (GET …/results); <= results_total ("showing N of M") */
  results_stored: number;
  /**
   * [ops] x [infra-S7] non-blocking notices of the finished work (tree.move, discovery.import:
   * `vhost_credential_not_sent`); at most 200 stored, `warnings_total` counts them all
   */
  warnings: OperationWarning[];
  warnings_total: number;
  error_code: OperationErrorCode | null;
  /** sanitized, often English device text: show with dir="auto" */
  error: string | null;
  result: OperationResult | null;
  file: OperationFile | null;
  cancellable: boolean;
  cancel_requested: boolean;
  rerun: boolean;
  created_at: string;
  started_at: string | null;
  updated_at: string;
  finished_at: string | null;
  seen: boolean;
  dismissed: boolean;
}

export interface OperationSummary {
  running: number;
  queued: number;
  unseen: number;
  unseen_failed: number;
  unseen_partial: number;
}

export interface OperationFailure {
  seq: number;
  item: { type: string | null; id: number | null; name: string };
  code: string;
  /** sanitized, <= 500 chars, dir="auto" */
  message: string | null;
}

/**
 * A per-item result (api.md § [ops] Item results): template.apply (`created`, `replaced`,
 * `removed`, `kept_important`, `skipped`) and discovery.import (`created`, `failed`,
 * `not_started`). Other kinds have none.
 */
export interface OperationResultItem {
  /** 1.. in the order written (the order the old response listed them) */
  seq: number;
  outcome: string;
  item: { type: string | null; id: number | null; name: string };
  /** e.g. a skip reason ("exists", "not_applicable", …) */
  code: string | null;
  /** sanitized, <= 500 chars, dir="auto" */
  message: string | null;
  /** only the kind's whitelisted keys; never a secret */
  detail: Record<string, unknown>;
}

export interface OperationResultsQuery {
  /** the kind's outcomes (sent as csv) */
  outcome?: string[];
  page?: number;
  page_size?: number;
}

export type OperationsPage = Page<Operation> & { summary: OperationSummary };

export interface OperationStart {
  kind: StartableKind;
  /** UUID chosen by the client per user action (idempotency; keep it for retries of the same confirm) */
  request_id: string;
  /** the kind's input (api.md § Starting: BulkImpactIn, TreeMoveIn, `{device_id}`, ...) */
  params: Record<string, unknown>;
}

export interface OperationStartResult {
  operation: Operation;
  replayed: boolean;
}

export interface OperationLimits {
  sync: {
    sensor_bulk: number;
    tree_move_devices: number;
    tree_move_groups: number;
    discovery_import: number;
  };
  exports: {
    direct_max_rows: { 'export.audit_csv': number; 'export.assistant_table': number };
    direct_max_devices: { 'export.config_zip': number };
    retention_hours: number;
    /** admins only */
    usage: { used_mb: number; free_mb: number; max_total_mb: number; min_free_mb: number } | null;
  };
}

export interface ExportEstimate {
  /** null = cannot be known before it runs (assistant data tables) */
  rows: number | null;
  /** null = no limit */
  direct_max: number | null;
  direct: boolean;
}

export type OperationsView = 'active' | 'finished';
export type DismissedFilter = 'include' | 'only' | 'exclude';

export interface OperationHistoryFilters {
  state?: OperationState[];
  kind?: OperationKind[];
  /** [ops-sched] */
  origin?: ('user' | 'schedule')[];
  from?: string;
  to?: string;
  q?: string;
  dismissed?: DismissedFilter;
  page?: number;
  page_size?: number;
}

/** `{ids}` (1–1000) or `{finished_before}` (ISO) */
export type OperationSelection = { ids: number[] } | { finished_before: string };

/** The panel's finished list: 20 per page, "Show more" (architecture § 18.8). */
export const FINISHED_PAGE_SIZE = 20;
/** The panel's running list (one page; more running than this is unusual). */
export const ACTIVE_PAGE_SIZE = 100;

/** Page size of `opsApi.allResults` (the API's maximum page size). */
export const RESULTS_PAGE_SIZE = 1000;

const csv = (v: readonly string[] | undefined) => (v && v.length ? v.join(',') : undefined);

/** Query keys (architecture § 18.8 "Live cache"); every key starts with 'operations'. */
export const qkOps = {
  all: ['operations'] as const,
  summary: ['operations', 'summary'] as const,
  active: ['operations', 'list', 'active'] as const,
  finishedAll: ['operations', 'list', 'finished'] as const,
  finished: (page: number) => ['operations', 'list', 'finished', page] as const,
  detail: (id: number) => ['operations', 'detail', id] as const,
  failuresAll: (id: number) => ['operations', 'failures', id] as const,
  failures: (id: number, page: number) => ['operations', 'failures', id, page] as const,
  resultsAll: (id: number) => ['operations', 'results', id] as const,
  results: (id: number, q: OperationResultsQuery = {}) => ['operations', 'results', id, q] as const,
  historyAll: ['operations', 'history'] as const,
  history: (filters: OperationHistoryFilters) => ['operations', 'history', filters] as const,
  limits: ['operations', 'limits'] as const,
};

export const opsApi = {
  list: (
    view: OperationsView,
    page = 1,
    page_size = view === 'active' ? ACTIVE_PAGE_SIZE : FINISHED_PAGE_SIZE,
  ) => api.get<OperationsPage>('/operations', { view, page, page_size }),
  summary: () => api.get<OperationSummary>('/operations/summary'),
  history: (f: OperationHistoryFilters = {}) =>
    api.get<Page<Operation>>('/operations/history', {
      state: csv(f.state),
      kind: csv(f.kind),
      origin: csv(f.origin),
      from: f.from,
      to: f.to,
      q: f.q,
      dismissed: f.dismissed,
      page: f.page,
      page_size: f.page_size,
    }),
  get: (id: number) => api.get<Operation>(`/operations/${id}`),
  failures: (id: number, page = 1, page_size = 100) =>
    api.get<Page<OperationFailure>>(`/operations/${id}/failures`, { page, page_size }),
  results: (id: number, q: OperationResultsQuery = {}) =>
    api.get<Page<OperationResultItem>>(`/operations/${id}/results`, {
      outcome: csv(q.outcome),
      page: q.page ?? 1,
      page_size: q.page_size ?? 1000,
    }),
  /**
   * Every stored result item (all pages of RESULTS_PAGE_SIZE, by `seq`), e.g. to rebuild the old
   * ApplyTemplateResult / ImportResponse. Bounded by `operations_result_details_max`.
   */
  allResults: async (id: number, outcome?: string[]): Promise<OperationResultItem[]> => {
    const out: OperationResultItem[] = [];
    for (let page = 1; ; page++) {
      const r = await opsApi.results(id, { outcome, page, page_size: RESULTS_PAGE_SIZE });
      out.push(...r.items);
      if (!r.items.length || out.length >= r.total) return out;
    }
  },
  start: (body: OperationStart) => api.post<OperationStartResult>('/operations', body),
  cancel: (id: number) => api.post<Operation>(`/operations/${id}/cancel`),
  rerun: (id: number) => api.post<{ operation: Operation }>(`/operations/${id}/rerun`),
  seen: (sel: OperationSelection) =>
    api.post<{ summary: OperationSummary }>('/operations/seen', sel),
  dismiss: (sel: OperationSelection) =>
    api.post<{ summary: OperationSummary; dismissed: number }>('/operations/dismiss', sel),
  /** The export file: a plain link (the browser downloads it with the session cookie). */
  fileUrl: (id: number) => buildUrl(`/operations/${id}/file`),
  limits: () => api.get<OperationLimits>('/operations/limits'),
  estimate: (kind: ExportKind, params: Record<string, unknown>) =>
    api.post<ExportEstimate>('/operations/estimate', { kind, params }),
};

/** A fresh `request_id` for one user action (keep it for retries of the same confirm). */
export function newRequestId(): string {
  const c = globalThis.crypto as Crypto | undefined;
  if (c && typeof c.randomUUID === 'function') return c.randomUUID();
  // fallback (old browsers / plain-HTTP pages without randomUUID): RFC 4122 v4 from getRandomValues
  const b = new Uint8Array(16);
  if (c && typeof c.getRandomValues === 'function') c.getRandomValues(b);
  else for (let i = 0; i < 16; i++) b[i] = Math.floor(Math.random() * 256);
  b[6] = (b[6] & 0x0f) | 0x40;
  b[8] = (b[8] & 0x3f) | 0x80;
  const h = [...b].map((x) => x.toString(16).padStart(2, '0')).join('');
  return `${h.slice(0, 8)}-${h.slice(8, 12)}-${h.slice(12, 16)}-${h.slice(16, 20)}-${h.slice(20)}`;
}

export const isActiveState = (s: OperationState) => s === 'queued' || s === 'running';
export const isTerminalState = (s: OperationState) => !isActiveState(s);
