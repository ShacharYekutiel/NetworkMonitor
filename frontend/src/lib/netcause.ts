// [1.10.0] owner item 3: the plain cause of a connection failure and its "What to check" hints
// (backend `netmon/util/netcause.py`). Every cause / hint code below has an en and a he text
// (`netcause.cause.<cause>`, `netcause.hint.<code>`; parity: netcause.test.ts).
import type { TFunction } from 'i18next';
import { isApiError } from '../api/client';
import type { NetHint } from '../api/types';

export const NET_CAUSES = [
  'tls_untrusted',
  'tls_expired',
  'tls_name',
  'tls',
  'proxy',
  'dns',
  'refused',
  'timeout',
  'connect',
] as const;
export type NetCause = (typeof NET_CAUSES)[number];

export const NET_HINT_CODES = [
  'net_tls_ca',
  'net_tls_expired',
  'net_tls_name',
  'net_tls',
  'net_proxy',
  'net_dns',
  'net_refused',
  'net_timeout',
  'net_connect',
] as const;

export type NetCauseInfo = { cause: string | null; hints: NetHint[] };

/** The cause + hints of an API error (`error.cause` / `error.hints`), or null when none. */
export function apiNetCause(e: unknown): NetCauseInfo | null {
  if (!isApiError(e)) return null;
  if (!e.netCause && e.netHints.length === 0) return null;
  return { cause: e.netCause, hints: e.netHints };
}

/** True when a failed Test's steps (`details[0].steps`) carry the cause themselves (the step
 * list shows it there; the error box does not repeat it). */
export function stepsCarryCause(e: unknown): boolean {
  if (!isApiError(e)) return false;
  const d = (e.details as unknown[] | null)?.[0] as { steps?: unknown } | undefined;
  const steps = Array.isArray(d?.steps) ? (d.steps as { cause?: unknown }[]) : [];
  return steps.some((s) => typeof s?.cause === 'string');
}

/** "<message> — <plain cause>" for a one-line place (a toast). */
export function withNetCause(t: TFunction, message: string, e: unknown): string {
  const info = apiNetCause(e);
  if (!info?.cause) return message;
  return `${message} — ${t(`netcause.cause.${info.cause}`, { defaultValue: info.cause })}`;
}
