// [1.8.0] Notification send log (api.md "Notification send log"): every send attempt and every
// decision not to send, newest first, with a per-outcome / per-channel summary.
import { api } from './client';
import type { NotificationType, Page, Status } from './types';
import type { Severity } from './severity';

export type SendOutcome = 'sent' | 'failed' | 'skipped';
export const SEND_OUTCOMES: SendOutcome[] = ['sent', 'failed', 'skipped'];

/** A reference copied into the row when written; `id` null once the thing no longer exists. */
export type NotificationLogRef = { id: number | null; name: string };

export type NotificationLogRow = {
  id: number;
  time: string;
  outcome: SendOutcome;
  /** problem | recovery | escalation | reminder | incident_* | test | … (unknown values shown raw) */
  stage: string;
  /** skipped rows: why nothing was sent (a reason code) */
  reason: string | null;
  channel: { id: number | null; name: string; type: NotificationType } | null;
  rule: NotificationLogRef | null;
  sensor: NotificationLogRef | null;
  device: NotificationLogRef | null;
  old_status: Status | null;
  new_status: Status | null;
  severity: Severity | null;
  duration_ms: number | null;
  /** sent / failed when the target answered: "HTTP 204", "ok", "250" … */
  transport_status: string | null;
  /** failed: the kind of failure (timeout, dns, tls, connection_refused, http_4xx, …) */
  error_class: string | null;
  /** failed: short error text, secrets already removed by the server */
  error: string | null;
  attempt: number;
  will_retry: boolean;
  incident_id: number | null;
  detail: Record<string, unknown> | null;
};

export type NotificationLogQuery = {
  outcome?: string;
  channel_id?: number;
  rule_id?: number;
  device_id?: number;
  sensor_id?: number;
  stage?: string;
  reason?: string;
  from?: string;
  to?: string;
  q?: string;
  page?: number;
  page_size?: number;
};

export type NotificationLogSummary = {
  hours: number;
  since: string;
  counts: Record<SendOutcome, number>;
  skipped_by_reason: Record<string, number>;
  channels: {
    channel: { id: number | null; name: string; type: NotificationType };
    sent: number;
    failed: number;
    skipped: number;
    last_sent_at: string | null;
    last_failure: { time: string; error_class: string | null; error: string | null } | null;
  }[];
};

/** WS `notification_log.created` (admins): rows were written (one message per write batch). */
export type NotificationLogCreated = {
  count: number;
  outcomes: Partial<Record<SendOutcome, number>>;
  channel_ids: number[];
  latest: string;
};

export const qkLog = {
  all: ['notification-log'] as const,
  list: (q: NotificationLogQuery) => ['notification-log', 'list', q] as const,
  summary: (q: object) => ['notification-log', 'summary', q] as const,
};

export const logEndpoints = {
  list: (q: NotificationLogQuery) => api.get<Page<NotificationLogRow>>('/notification-log', q),
  summary: (q: { hours?: number } = {}) =>
    api.get<NotificationLogSummary>('/notification-log/summary', q),
};
