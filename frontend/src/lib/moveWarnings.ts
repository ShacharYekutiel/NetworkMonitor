// [infra-S7] NL-V 5 (network lead, option b; api.md § tree-move "[infra-S7] warnings"): every move
// response — PATCH /api/devices/{id}, PATCH /api/groups/{id}, POST /api/tree/move, POST
// /api/discovery/scans/{id}/import — carries `warnings: MoveWarning[]` (always present, [] when
// none). A move is never refused for it; the UI says once per move, in one short line, which
// devices' site-name (vhost) checks will not send their credentials: the first MOVE_WARNINGS_LISTED
// names, then "(+N more)". Pure parts here; the toast is `useMoveWarnings` (hooks/moveWarnings.ts).
// Never a secret: device names only.
import type { MoveWarning } from '../api/types';
import type { InfraT } from '../i18n/infra';

export type { MoveWarning };
export const MOVE_WARNING_CODES = ['vhost_credential_not_sent'] as const;
/** device names in the notice (one short line at phone width); the rest are counted */
export const MOVE_WARNINGS_LISTED = 2;

/**
 * The known warnings of a move response (anything else, or an older server: []), one per device.
 * [ops] x [infra-S7] also an Operation (tree.move, discovery.import): its `warnings` are
 * `{code, message, params: {device_id, device}}`.
 */
export function moveWarningsOf(r: unknown): MoveWarning[] {
  const w = (r as { warnings?: unknown } | null | undefined)?.warnings;
  if (!Array.isArray(w)) return [];
  const seen = new Set<number>();
  const out: MoveWarning[] = [];
  const flat = (w as Record<string, unknown>[]).map((x) =>
    x && typeof x === 'object' && x.params && typeof x.params === 'object'
      ? { code: x.code, ...(x.params as Record<string, unknown>) }
      : x,
  );
  for (const x of flat as Partial<MoveWarning>[]) {
    if (
      !x ||
      !(MOVE_WARNING_CODES as readonly unknown[]).includes(x.code) ||
      typeof x.device_id !== 'number' ||
      typeof x.device !== 'string' ||
      seen.has(x.device_id)
    )
      continue;
    seen.add(x.device_id);
    out.push(x as MoveWarning);
  }
  return out;
}

/** A name kept in its own direction inside a sentence of the other one (U+2068 … U+2069). */
const isolate = (s: string) => `⁨${s}⁩`;

/**
 * The one notice for all warnings of a move (plain text), or null when there are none. `total`:
 * every warning when only some are listed (an operation's `warnings_total`).
 */
export function moveWarningText(
  ti: InfraT,
  warnings: MoveWarning[],
  total: number = warnings.length,
): string | null {
  if (!warnings.length) return null;
  const count = Math.max(total, warnings.length);
  const listed = warnings.slice(0, MOVE_WARNINGS_LISTED).map((w) => isolate(w.device));
  const more = count - listed.length;
  const list = listed.join(', ');
  const devices = more > 0 ? ti('s7.moveWarn.more', { list, n: more }) : list;
  return ti('s7.moveWarn.text', { count, devices });
}

/** The total an operation reports (`warnings_total`), else the listed number. */
export function moveWarningsTotal(r: unknown, listed: number): number {
  const n = (r as { warnings_total?: unknown } | null | undefined)?.warnings_total;
  return typeof n === 'number' && n > listed ? n : listed;
}

/**
 * The device an "Open device" action would open (the first one; several → the first), ready for
 * the shared toast's action once it lands on this line (1.8.1 `ToastAction`, lead's follow-up).
 */
export function moveWarningTarget(warnings: MoveWarning[]): number | null {
  return warnings[0]?.device_id ?? null;
}
