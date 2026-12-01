// [grouping] Per-device alert grouping and pending-notification visibility (release 1.8.0): the
// texts the UI builds from data (alert-grouping.md "UI texts"). Every text is composed here in
// the UI language from the API's fields, never taken from a server string, so a language switch
// re-renders it without a refetch.
import type { TFunction } from 'i18next';
import type {
  DeviceIncident,
  DeviceIncidentKind,
  DeviceIncidentMember,
  DeviceIncidentRole,
  DeviceIncidentState,
  GroupingMode,
  NmEvent,
  PendingNotification,
} from '../api/types';
import { formatDuration, formatLogTime, formatShortTime } from './format';

/** A time / date inside a sentence keeps its own direction (FSI … PDI): "27.11.2026, 13:15" in he. */
export function bidiTime(s: string): string {
  return `\u2068${s}\u2069`;
}

// ------------------------------------------------------------------ durations

/** "45 s" / "2 min 5 s" / "1 h 10 min" — a countdown or a configured delay. */
export function secondsText(t: TFunction, seconds: number): string {
  const n = Math.max(0, Math.round(seconds));
  if (n < 120) return t('grouping.dur.s', { count: n });
  if (n < 3600) {
    const m = Math.floor(n / 60);
    const s = n % 60;
    return s ? t('grouping.dur.ms', { m, s }) : t('grouping.dur.m', { count: m });
  }
  return formatDuration(n);
}

// ------------------------------------------------------------------ pending notification

/** What follows "Notification held (reason) — ". */
export type PendingTail =
  | { kind: 'in'; seconds: number; windowS: number | null }
  | { kind: 'overdue' }
  | { kind: 'join'; incidentId: number | null }
  | { kind: 'untilMaintenance'; until: string | null }
  | { kind: 'untilFlapping'; until: string | null }
  | { kind: 'none' };

/**
 * The collection window included in `expected_send_at` (next = grouping_window): the time
 * between the hold's end and the estimated send, in seconds (null when unknown or 0).
 */
export function includedWindowS(p: PendingNotification): number | null {
  if (p.next !== 'grouping_window' || !p.until || !p.expected_send_at) return null;
  const w = Math.round((Date.parse(p.expected_send_at) - Date.parse(p.until)) / 1000);
  return w > 0 ? w : null;
}

/** Seconds until the estimated send (null: no estimate); negative = overdue. */
export function secondsLeft(p: PendingNotification, now: number): number | null {
  if (!p.expected_send_at) return null;
  const at = Date.parse(p.expected_send_at);
  return Number.isNaN(at) ? null : Math.ceil((at - now) / 1000);
}

export function pendingTail(p: PendingNotification, now: number): PendingTail {
  if (p.next === 'join_incident') return { kind: 'join', incidentId: p.incident_id };
  const left = secondsLeft(p, now);
  if (left === null) {
    if (p.reason === 'maintenance') return { kind: 'untilMaintenance', until: p.until };
    if (p.reason === 'flapping') return { kind: 'untilFlapping', until: p.until };
    return { kind: 'none' };
  }
  if (left <= 0) return { kind: 'overdue' };
  return { kind: 'in', seconds: left, windowS: includedWindowS(p) };
}

export function pendingTailText(t: TFunction, tail: PendingTail): string {
  switch (tail.kind) {
    case 'in': {
      const s = t('pending.in', { duration: secondsText(t, tail.seconds) });
      return tail.windowS ? `${s} ${t('pending.inclWindow', { w: tail.windowS })}` : s;
    }
    case 'overdue':
      return t('pending.overdue');
    case 'join':
      return t('pending.join', { id: tail.incidentId ?? '?' });
    case 'untilMaintenance':
      return tail.until
        ? t('pending.untilMaintenance', { time: bidiTime(formatShortTime(tail.until)) })
        : t('pending.untilMaintenanceOpen');
    case 'untilFlapping':
      return tail.until
        ? t('pending.untilFlapping', { time: bidiTime(formatShortTime(tail.until)) })
        : t('pending.untilFlappingOpen');
    case 'none':
      return '';
  }
}

/** "Notification held (rule delay) — will be sent in 75 s (including a 30 s collection window)" */
export function pendingText(t: TFunction, p: PendingNotification, now: number): string {
  const head = t('pending.head', {
    held: t('pending.held'),
    reason: t(`pending.reason.${p.reason}`),
  });
  const tail = pendingTailText(t, pendingTail(p, now));
  return tail ? t('pending.line', { head, tail }) : head;
}

/** A sensor-row tooltip: the rules held and, in maintenance, the window. */
export function pendingDetail(t: TFunction, p: PendingNotification): string {
  const parts: string[] = [];
  if (p.rules.length)
    parts.push(t('pending.rules', { rules: p.rules.map((r) => `“${r.name}”`).join(', ') }));
  if (p.maintenance_window) parts.push(t('pending.window', { name: p.maintenance_window.name }));
  if (p.expected_send_at)
    parts.push(t('pending.at', { time: bidiTime(formatLogTime(p.expected_send_at)) }));
  return parts.join(' · ');
}

// ------------------------------------------------------------------ event log lines

/**
 * The rule names of a `notification_held` message (`(rule "All down")` / `(rules "A", "B")`).
 * Names are not translated, so taking them from the English message is safe; [] when absent.
 */
export function ruleNamesOf(message: string): string[] {
  const m = /\(rules? ((?:"[^"]*"(?:, )?)+)\)/.exec(message);
  if (!m) return [];
  return [...m[1].matchAll(/"([^"]*)"/g)].map((x) => x[1]);
}

/** The translated line of a `notification_held` / `alert_grouped` event (null: other kinds). */
export function groupingEventText(t: TFunction, ev: NmEvent): string | null {
  if (ev.kind === 'alert_grouped') return t('pending.event.grouped', { id: ev.incident_id ?? '?' });
  if (ev.kind !== 'notification_held' || !ev.hold_reason) return null;
  const time = ev.hold_until ? bidiTime(formatLogTime(ev.hold_until)) : null;
  switch (ev.hold_reason) {
    case 'rule_delay': {
      const rules = ruleNamesOf(ev.message);
      const due = time ?? '—';
      return rules.length
        ? t('pending.event.rule_delay', { rules: rules.join(', '), time: due })
        : t('pending.event.rule_delay_plain', { time: due });
    }
    case 'dependency':
      return t('pending.event.dependency', { time: time ?? '—' });
    case 'grouping_window':
      return t('pending.event.grouping_window', { id: ev.incident_id ?? '?', time: time ?? '—' });
    case 'maintenance':
      return time
        ? t('pending.event.maintenance', { time: bidiTime(formatShortTime(ev.hold_until)) })
        : t('pending.event.maintenance_open');
    case 'flapping':
      return t('pending.event.flapping');
    case 'backup_run':
      return t('pending.event.backup_run', { time: time ?? '—' });
  }
  return null;
}

// ------------------------------------------------------------------ incidents

export const LISTED_ROLES: DeviceIncidentRole[] = ['immediate', 'grouped', 'joined'];
export function isListed(m: Pick<DeviceIncidentMember, 'role'>): boolean {
  return LISTED_ROLES.includes(m.role);
}

export function isCollecting(state: DeviceIncidentState): boolean {
  return state === 'open' || state === 'growing';
}

export type Tone = 'neutral' | 'accent' | 'warning' | 'down' | 'up' | 'paused';

export function incidentStateTone(state: DeviceIncidentState): Tone {
  switch (state) {
    case 'open':
    case 'growing':
      return 'accent';
    case 'notified':
      return 'down';
    case 'partially_recovered':
      return 'warning';
    case 'recovered':
      return 'up';
    case 'released':
      return 'neutral';
  }
}

export function incidentKindTone(kind: DeviceIncidentKind | null): Tone {
  return kind === 'probably_down' ? 'down' : kind === 'multiple_problems' ? 'warning' : 'neutral';
}

/** Admins may acknowledge while the incident is active and a member is in a problem. */
export function canAcknowledgeIncident(i: DeviceIncident): boolean {
  return i.active && i.failing_count > 0 && !i.acknowledgement;
}

/** "covered by device incident #12" or "covered by the incident acknowledgement" on a sensor. */
export function coverage(
  sensor: { device_incident_id?: number | null; acknowledgement: unknown },
  incident: Pick<DeviceIncident, 'id' | 'acknowledgement'> | null | undefined,
): 'none' | 'incident' | 'incidentAck' {
  if (!sensor.device_incident_id) return 'none';
  if (incident && incident.id === sensor.device_incident_id && incident.acknowledgement)
    return sensor.acknowledgement ? 'incident' : 'incidentAck';
  return 'incident';
}

/** Members in the order of the API (listed first by joined_at, then held, released, left). */
export function sortMembers(ms: DeviceIncidentMember[]): DeviceIncidentMember[] {
  const rank = (m: DeviceIncidentMember) =>
    isListed(m) ? 0 : m.role === 'held' ? 1 : m.role === 'released' ? 2 : 3;
  return [...ms].sort(
    (a, b) => rank(a) - rank(b) || Date.parse(a.joined_at) - Date.parse(b.joined_at),
  );
}

/** Member status at a glance: recovered / handed over / failing. */
export function memberPhase(m: DeviceIncidentMember): 'handedOver' | 'recovered' | 'failing' {
  if (m.handed_over_to) return 'handedOver';
  if (m.recovered_at) return 'recovered';
  return 'failing';
}

// ------------------------------------------------------------------ rule form

/** The rule form's sentence on when the first message about a device goes out. */
export type FirstMessage =
  | { kind: 'wait'; delayS: number; windowS: number; totalS: number }
  | { kind: 'immediate'; delayS: number; windowS: number }
  | { kind: 'noWindow'; delayS: number };

export function firstMessage(opts: {
  delayS: number;
  mode: GroupingMode | null;
  globalMode: GroupingMode;
  windowS: number;
}): FirstMessage {
  const mode = opts.mode ?? opts.globalMode;
  const delayS = Math.max(0, opts.delayS);
  if (opts.windowS <= 0) return { kind: 'noWindow', delayS };
  if (mode === 'immediate') return { kind: 'immediate', delayS, windowS: opts.windowS };
  return { kind: 'wait', delayS, windowS: opts.windowS, totalS: delayS + opts.windowS };
}

export function firstMessageText(t: TFunction, f: FirstMessage): string {
  switch (f.kind) {
    case 'wait':
      return t('groupingRule.wait', {
        total: secondsText(t, f.totalS),
        delay: secondsText(t, f.delayS),
        window: secondsText(t, f.windowS),
      });
    case 'immediate':
      return t('groupingRule.immediate', {
        delay: secondsText(t, f.delayS),
        window: secondsText(t, f.windowS),
      });
    case 'noWindow':
      return t('groupingRule.noWindow', { delay: secondsText(t, f.delayS) });
  }
}
