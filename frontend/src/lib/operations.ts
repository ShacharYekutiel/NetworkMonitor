// [ops] The frontend mirror of the kind registry (docs/api.md § "[ops] Kinds"): titles, the
// counters line, progress text, result routes, own screens (where no completion toast is shown)
// and the summary shown by the top-bar button. Pure functions; the i18n namespace is `operations`.
import type { TFunction } from 'i18next';
import { isApiError } from '../api/client';
import {
  isActiveState,
  type Operation,
  type OperationFile,
  type OperationKind,
  type OperationState,
  type OperationSummary,
} from '../api/operations';
import { errorMessage } from './errors';
import { formatDateTime, formatNumber } from './format';

export type OwnScreen =
  /** the operation's result route (api.md "the result route") */
  | 'result'
  /** only the dialog that started it, while it is open (useOwnScreen) */
  | 'dialog'
  /** never: every completion may toast */
  | 'none';

type KindMeta = {
  /** counter keys in display order (api.md § Kinds) */
  counters: readonly string[];
  /** counters that are problems (shown in the problem tone) */
  bad?: readonly string[];
  /** where the toast is not shown; `routes` adds fixed routes */
  own: OwnScreen;
  routes?: (op: Operation) => string[];
  /** the dialog that started it is also its own screen */
  dialog?: boolean;
  /** ask before cancelling: cancelling throws work away (a partial scan, a file being built) */
  confirmCancel?: boolean;
  /** an export kind: the result is a file */
  export?: boolean;
};

const BULK = ['updated', 'unchanged', 'gone', 'not_started'] as const;

export const KINDS: Record<OperationKind, KindMeta> = {
  'discovery.scan': {
    counters: ['found', 'new'],
    own: 'result',
    confirmCancel: true,
  },
  'topology.refresh': {
    counters: ['ok', 'failed', 'links'],
    bad: ['failed'],
    own: 'none',
    routes: () => ['/topology'],
  },
  'config_backup.run': { counters: ['ok', 'failed', 'skipped'], bad: ['failed'], own: 'result' },
  'ports.refresh': { counters: [], own: 'result' },
  'report.run': {
    counters: ['deliveries_ok', 'deliveries_failed'],
    bad: ['deliveries_failed'],
    own: 'result',
  },
  'report.preview': { counters: [], own: 'result' },
  'report.resend': {
    counters: ['deliveries_ok', 'deliveries_failed'],
    bad: ['deliveries_failed'],
    own: 'result',
  },
  'syslog.cleanup': { counters: ['deleted'], own: 'none', routes: () => ['/logs?tab=protection'] },
  'assistant.template_walk': { counters: ['varbinds'], own: 'result', confirmCancel: true },
  'assistant.digest': { counters: [], own: 'result' },
  'assistant.incident_summary': { counters: [], own: 'result' },
  'discovery.import': {
    counters: ['created', 'failed', 'not_started'],
    bad: ['failed'],
    own: 'none',
    routes: (op) =>
      typeof op.params.scan_id === 'number' ? [`/discovery/scans/${op.params.scan_id}`] : [],
    dialog: true,
    confirmCancel: true,
  },
  'sensors.bulk_impact': { counters: BULK, own: 'dialog', dialog: true },
  'sensors.bulk_severity': { counters: BULK, own: 'dialog', dialog: true },
  'sensors.bulk_event_noise': {
    counters: [...BULK, 'skipped_passive'],
    own: 'dialog',
    dialog: true,
  },
  'sensors.bulk_delete': {
    counters: ['deleted', 'gone', 'not_started'],
    own: 'dialog',
    dialog: true,
  },
  'sensors.create_many': {
    counters: ['created', 'failed', 'not_started'],
    bad: ['failed'],
    own: 'dialog',
    dialog: true,
  },
  'event_rules.enable_many': {
    counters: ['updated', 'unchanged', 'gone'],
    own: 'dialog',
    dialog: true,
  },
  'tree.move': {
    counters: ['moved_devices', 'moved_groups', 'skipped'],
    own: 'dialog',
    dialog: true,
    confirmCancel: true,
  },
  'template.apply': {
    counters: ['created', 'exists', 'skipped', 'removed', 'kept_important'],
    own: 'dialog',
    dialog: true,
  },
  'alert_rule.existing_problems': {
    counters: ['messages_sent', 'messages_failed', 'notifications'],
    bad: ['messages_failed'],
    own: 'dialog',
    dialog: true,
  },
  'export.audit_csv': { counters: ['rows'], own: 'none', export: true, confirmCancel: true },
  'export.config_zip': { counters: ['devices'], own: 'none', export: true, confirmCancel: true },
  'export.ports_csv': { counters: ['rows'], own: 'none', export: true, confirmCancel: true },
  'export.assistant_table': {
    counters: ['rows', 'capped'],
    own: 'none',
    export: true,
    confirmCancel: true,
  },
  // [1.10.0 search] flow-log records of a filter. Like the audit export: no own screen. The Flows
  // page shows nothing of the operation, so treating /flows as its own screen silenced the finish
  // toast (and its Download) there.
  'export.flow_records_csv': {
    counters: ['rows'],
    own: 'none',
    export: true,
    confirmCancel: true,
  },
  // [1.10.0 search, on-prem] the conversation rows of a device-scope flow filter (as above)
  'export.flow_conversations_csv': {
    counters: ['rows'],
    own: 'none',
    export: true,
    confirmCancel: true,
  },
  // [1.10.0 search, exposure] the Internet exposure rows (as above)
  'export.flow_exposure_csv': {
    counters: ['rows'],
    own: 'none',
    export: true,
    confirmCancel: true,
  },
};

const num = (v: unknown): number | null => (typeof v === 'number' && Number.isFinite(v) ? v : null);
const str = (v: unknown): string | null => (typeof v === 'string' && v.trim() ? v : null);

/** The name shown for the operation's target (snapshot at start), or null. */
export function targetName(op: Operation): string | null {
  return str(op.target?.name);
}

/**
 * The operation's title, e.g. "Discovery scan: HQ", "Delete 4,210 sensors" (i18n
 * `operations.kind.*`, with the kind's `params`). Unknown kinds (a newer server) get a generic
 * title.
 */
export function operationTitle(t: TFunction, op: Operation): string {
  const p = op.params;
  const name = targetName(op);
  const k = (key: string, vars: Record<string, unknown> = {}) =>
    t(`operations.kind.${key}`, vars as Record<string, string>);
  const count = (v: unknown) => ({ count: num(v) ?? 0 });
  switch (op.kind) {
    case 'discovery.scan': {
      const n = str(p.profile_name) ?? name;
      return n ? k('discoveryScanNamed', { name: n }) : k('discoveryScan');
    }
    case 'topology.refresh':
      return k('topologyRefresh');
    case 'config_backup.run':
      return name
        ? k('configBackupDevice', { name })
        : k('configBackupMany', count(p.device_count));
    case 'ports.refresh':
      return name ? k('portsRefreshNamed', { name }) : k('portsRefresh');
    case 'report.run': {
      const n = str(p.report_name) ?? name;
      return n ? k('reportRunNamed', { name: n }) : k('reportRun');
    }
    case 'report.preview':
      return k('reportPreview');
    case 'report.resend': {
      const n = str(p.report_name) ?? name;
      return n ? k('reportResendNamed', { name: n }) : k('reportResend');
    }
    case 'syslog.cleanup': {
      const n = str(p.rule_name) ?? name;
      return n ? k('syslogCleanupNamed', { name: n }) : k('syslogCleanup');
    }
    case 'assistant.template_walk': {
      const n = str(p.device_name) ?? name;
      return n ? k('templateWalkNamed', { name: n }) : k('templateWalk');
    }
    case 'assistant.digest':
      return str(p.day) ? k('digestDay', { day: str(p.day) }) : k('digest');
    case 'assistant.incident_summary':
      return name ? k('incidentSummaryNamed', { name }) : k('incidentSummary');
    case 'discovery.import':
      return k('discoveryImport', count(p.items));
    case 'sensors.bulk_impact':
      return k('bulkImpact', count(p.sensors));
    case 'sensors.bulk_severity':
      return k('bulkSeverity', count(p.sensors));
    case 'sensors.bulk_event_noise':
      return k('bulkEventNoise', count(p.sensors));
    case 'sensors.bulk_delete':
      return k('bulkDelete', count(p.sensors));
    case 'sensors.create_many':
      return k('createMany', count(p.sensors));
    case 'event_rules.enable_many':
      return p.enabled === false
        ? k('disableRules', count(p.rules))
        : k('enableRules', count(p.rules));
    case 'tree.move':
      return k('treeMove', { count: (num(p.devices) ?? 0) + (num(p.groups) ?? 0) });
    case 'template.apply': {
      const n = str(p.template_name);
      return n ? k('templateApplyNamed', { name: n }) : k('templateApply');
    }
    case 'alert_rule.existing_problems': {
      const n = str(p.rule_name) ?? name;
      return n ? k('existingProblemsNamed', { name: n }) : k('existingProblems');
    }
    case 'export.audit_csv':
      return k('exportAudit');
    case 'export.config_zip': {
      const n = str(p.group_name) ?? name;
      return n ? k('exportConfigNamed', { name: n }) : k('exportConfigAll');
    }
    case 'export.ports_csv':
      return name ? k('exportPortsNamed', { name }) : k('exportPorts');
    case 'export.assistant_table':
      return k('exportAssistant');
    case 'export.flow_records_csv':
      return k('exportFlowRecords');
    case 'export.flow_conversations_csv':
      return k('exportFlowConversations');
    case 'export.flow_exposure_csv':
      return k('exportFlowExposure');
    default:
      return k('unknown');
  }
}

/**
 * The target line under the title, when the title does not already name it (e.g. the device of
 * a bulk "Add 12 sensors", the group a tree move goes to).
 */
export function targetLine(t: TFunction, op: Operation): string | null {
  const name = targetName(op);
  switch (op.kind) {
    case 'sensors.create_many':
    case 'template.apply':
      return name;
    case 'tree.move': {
      const g = str(op.params.target_group_name) ?? name;
      return g ? t('operations.target.moveTo', { name: g }) : t('operations.target.moveToTop');
    }
    case 'discovery.import': {
      const g = str(op.params.group_name) ?? null;
      return g ? t('operations.target.importTo', { name: g }) : null;
    }
    default:
      return null;
  }
}

export type CounterPart = { key: string; text: string; bad: boolean };

/** The kind's counters as short phrases ("4 new", "12 found"); zero counters are left out. */
export function counterParts(t: TFunction, op: Operation): CounterPart[] {
  const meta = KINDS[op.kind];
  if (!meta) return [];
  const out: CounterPart[] = [];
  for (const key of meta.counters) {
    const n = op.counters[key] ?? 0;
    if (!n) continue;
    if (key === 'capped') {
      out.push({ key, text: t('operations.counter.capped'), bad: false });
      continue;
    }
    out.push({
      key,
      text: t(`operations.counter.${key}`, { count: n }),
      bad: !!meta.bad?.includes(key),
    });
  }
  return out;
}

/** The counters line ("4 new · 12 found"), or '' when every counter is 0. */
export function countersLine(t: TFunction, op: Operation): string {
  return counterParts(t, op)
    .map((p) => p.text)
    .join(' · ');
}

/** 0–100 (the bar is clamped: `done` may pass `total`, the number stays exact), or null. */
export function progressPct(op: Operation): number | null {
  const { done, total } = op.progress;
  if (total === null || total <= 0) return null;
  return Math.max(0, Math.min(100, (done / total) * 100));
}

/** "120 of 254 hosts" / "120 rows" / '' (no unit, indeterminate). */
export function progressText(t: TFunction, op: Operation): string {
  const { done, total, unit } = op.progress;
  if (!unit) return total === null ? '' : t('operations.progress.ofPlain', nums(done, total));
  if (total === null)
    return t('operations.progress.doneOnly', { ...nums(done), unit: unitWord(t, unit, done) });
  return t('operations.progress.of', { ...nums(done, total), unit: unitWord(t, unit, total) });
}

const nums = (done: number, total?: number) => ({
  done: formatNumber(done, 0),
  total: total === undefined ? '' : formatNumber(total, 0),
});

function unitWord(t: TFunction, unit: string, n: number): string {
  return t(`operations.unit.${unit}`, { count: n });
}

/** Seconds from start (or creation) to the finish (or `now`). */
export function elapsedSeconds(op: Operation, now: number = Date.now()): number {
  const start = Date.parse(op.started_at ?? op.created_at);
  const end = op.finished_at ? Date.parse(op.finished_at) : now;
  if (Number.isNaN(start) || Number.isNaN(end)) return 0;
  return Math.max(0, Math.round((end - start) / 1000));
}

/** The state word ("Succeeded", "Finished with problems", ...). */
export function stateLabel(t: TFunction, state: OperationState): string {
  return t(`operations.state.${state}`);
}

/**
 * For interrupted / cancelled operations: what was done before it stopped ("Stopped by a server
 * restart after 3,000 of 10,000 sensors; those stay changed"), or null.
 */
export function stoppedText(t: TFunction, op: Operation): string | null {
  if (op.state !== 'interrupted' && op.state !== 'cancelled') return null;
  const { done, total, unit } = op.progress;
  const cause =
    op.state === 'cancelled' ? 'cancelled' : op.error_code === 'shutdown' ? 'shutdown' : 'restart';
  if (!unit || done <= 0) return t(`operations.stopped.${cause}`);
  const what =
    total === null
      ? t('operations.progress.doneOnly', { ...nums(done), unit: unitWord(t, unit, done) })
      : t('operations.progress.of', { ...nums(done, total), unit: unitWord(t, unit, total) });
  return t(`operations.stopped.${cause}After`, { what });
}

export type Tone = 'success' | 'error' | 'info';

/** Toast tone (architecture § 18.8): succeeded → success; failed / interrupted → error; else info. */
export function toastTone(state: OperationState): Tone {
  if (state === 'succeeded') return 'success';
  if (state === 'failed' || state === 'interrupted') return 'error';
  return 'info';
}

export type ToastPref = 'all' | 'failures' | 'off';
export const TOAST_PREFS: readonly ToastPref[] = ['all', 'failures', 'off'];
export type ExportsMode = 'direct' | 'background';
export const EXPORTS_MODES: readonly ExportsMode[] = ['direct', 'background'];

/** Does the `operations.toast` preference allow a toast for this terminal state? */
export function toastAllowed(pref: ToastPref, state: OperationState): boolean {
  if (isActiveState(state)) return false;
  if (pref === 'off') return false;
  if (pref === 'failures')
    return state === 'failed' || state === 'partial' || state === 'interrupted';
  return true;
}

/** The result's route, or null (no result, not available, or a file). */
export function resultRoute(op: Operation): string | null {
  const r = op.result;
  if (!r || !r.available) return null;
  switch (r.type) {
    case 'discovery_scan':
      return r.id !== null ? `/discovery/scans/${r.id}` : null;
    case 'topology':
      return '/topology';
    case 'config_backups':
      return '/config-backups';
    case 'device':
      return r.id !== null
        ? `/devices/${r.id}${r.key ? `?tab=${encodeURIComponent(r.key)}` : ''}`
        : null;
    case 'group':
      return r.id !== null ? `/groups/${r.id}` : null;
    case 'report_run':
      return r.id !== null ? `/reports/runs/${r.id}` : null;
    case 'syslog_filter':
      return '/logs?tab=protection';
    case 'template_walk':
      return r.id !== null ? `/templates?walk=${r.id}` : null;
    case 'digest':
      return r.key ? `/assistant/digests/${encodeURIComponent(r.key)}` : null;
    case 'incident':
      return r.id !== null ? `/incidents/${r.id}` : null;
    case 'alert_rule':
      return r.id !== null ? `/notifications?tab=rules&rule=${r.id}` : null;
    default:
      return null;
  }
}

/** Is this an export kind (its result is a file)? */
export const isExportKind = (kind: OperationKind): boolean => !!KINDS[kind]?.export;

/** Ask before cancelling (the work done so far is thrown away or the action stops half-way). */
export const confirmsCancel = (kind: OperationKind): boolean => !!KINDS[kind]?.confirmCancel;

/** A route's path and the query params it requires. */
function parseRoute(route: string): { path: string; params: [string, string][] } {
  const [path, qs = ''] = route.split('?');
  return { path, params: [...new URLSearchParams(qs).entries()] };
}

/** The routes on which the operation's completion is shown by the screen itself. */
export function ownScreenRoutes(op: Operation): string[] {
  const meta = KINDS[op.kind];
  if (!meta) return [];
  const routes = meta.routes ? meta.routes(op) : [];
  if (meta.own === 'result') {
    // the result route without needing `available` (the screen shows its own state)
    const r = resultRoute({ ...op, result: op.result ? { ...op.result, available: true } : null });
    if (r) routes.push(r);
  }
  return routes;
}

/** Is `pathname` + `search` one of the operation's own screens (route matcher)? */
export function isOnOwnScreen(op: Operation, pathname: string, search: string): boolean {
  const here = new URLSearchParams(search);
  const path = pathname.replace(/\/+$/, '') || '/';
  return ownScreenRoutes(op).some((route) => {
    const r = parseRoute(route);
    if ((r.path.replace(/\/+$/, '') || '/') !== path) return false;
    return r.params.every(([k, v]) => here.get(k) === v);
  });
}

// --- the top-bar button -------------------------------------------------------------------------

export type SummaryDot = 'down' | 'warning' | 'muted' | null;

/** The badge number (running + queued) and the unseen dot (only when nothing runs). */
export function summaryBadge(s: OperationSummary | undefined): { count: number; dot: SummaryDot } {
  if (!s) return { count: 0, dot: null };
  const count = s.running + s.queued;
  if (count > 0 || s.unseen <= 0) return { count, dot: null };
  if (s.unseen_failed > 0) return { count, dot: 'down' };
  if (s.unseen_partial > 0) return { count, dot: 'warning' };
  return { count, dot: 'muted' };
}

/** "99+" above 99 (visual only: the accessible name keeps the exact number). */
export const badgeText = (n: number): string => (n > 99 ? '99+' : String(n));

/** "My operations, 2 running, 1 finished not seen" (exact numbers). */
export function buttonLabel(t: TFunction, s: OperationSummary | undefined): string {
  const parts = [t('operations.title')];
  if (s) {
    const running = s.running + s.queued;
    if (running) parts.push(t('operations.aria.running', { count: running }));
    if (s.unseen) parts.push(t('operations.aria.unseen', { count: s.unseen }));
    if (s.unseen_failed) parts.push(t('operations.aria.unseenFailed', { count: s.unseen_failed }));
  }
  return parts.join(', ');
}

/**
 * The text of a completion: toast and live announcement, "Discovery scan finished: 4 new · 12
 * found" (state words for the problem states).
 */
export function finishText(t: TFunction, op: Operation): string {
  const title = operationTitle(t, op);
  const counters = countersLine(t, op);
  const key = `operations.finish.${op.state}${counters ? 'With' : ''}`;
  return t(key, { title, counters });
}

/**
 * An export file as the user sees it now: a `ready` file whose `expires_at` passed is expired
 * already (its download answers 410 `export_expired`), before the frame that says so arrives.
 */
export function fileShownState(
  file: OperationFile,
  now: number = Date.now(),
): OperationFile['state'] {
  if (file.state === 'ready' && file.expires_at) {
    const end = Date.parse(file.expires_at);
    if (!Number.isNaN(end) && end <= now) return 'expired';
  }
  return file.state;
}

/** "Available until <date time>" of a ready file, for plain text (a toast); null without a date. */
export function fileUntilText(t: TFunction, file: OperationFile): string | null {
  if (!file.expires_at) return null;
  return t('operations.fileAvailableUntil', {
    date: `\u2066${formatDateTime(file.expires_at)}\u2069`,
  });
}

/** A number for plain text, isolated left-to-right (U+2066 … U+2069) so it reads right in Hebrew. */
export const ltrNumber = (n: number): string => `\u2066${formatNumber(n, 0)}\u2069`;

/** An error of an operations request, with the [ops] codes translated (api.md § Errors). */
export function operationErrorMessage(t: TFunction, e: unknown): string {
  if (isApiError(e)) {
    const own = t(`operations.apiError.${e.code}`, { defaultValue: '' });
    if (own) {
      if (e.code === 'too_many_operations') {
        const d = e.details?.[0] as Record<string, unknown> | undefined;
        if (d && typeof d.max === 'number' && typeof d.active === 'number')
          return t('operations.apiError.too_many_operations_detail', {
            active: ltrNumber(d.active),
            max: ltrNumber(d.max),
          });
      }
      if (e.code === 'export_space') {
        const d = e.details?.[0] as Record<string, unknown> | undefined;
        if (d && typeof d.limit === 'string')
          return t('operations.apiError.export_space_detail', {
            limit: t(`operations.spaceLimit.${d.limit}`, { defaultValue: d.limit }),
            used: String(d.used_mb ?? ''),
            free: String(d.free_mb ?? ''),
            max: String(d.limit_mb ?? ''),
          });
      }
      return own;
    }
  }
  return errorMessage(t, e);
}

/** Pull a stable sort key for "newest first" (id desc). */
export const byIdDesc = (a: Operation, b: Operation) => b.id - a.id;

/** finished_at desc, then id desc (the finished list's order). */
export function byFinishedDesc(a: Operation, b: Operation): number {
  const fa = a.finished_at ? Date.parse(a.finished_at) : 0;
  const fb = b.finished_at ? Date.parse(b.finished_at) : 0;
  return fb - fa || b.id - a.id;
}
