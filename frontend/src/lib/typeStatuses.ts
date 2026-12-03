// [1.8.0] Which statuses a passive sensor type is put into by its own problems, so the rule dialog
// can warn when the rule's "notify on" misses them (owner report: "a rule on the Configuration
// backup type does not notify" — its failures are Warning, the dialog's default is Down + Up).
//
// Only types whose statuses are fixed by the server are listed (verified in the backend):
// - config_backup (configbackup/runner.py): a failed backup after N failures in a row and a
//   configuration change are `warning`; an SSH host-key change is `down`.
// Event sensors (traps / syslog) take the status their event rule sets (user-defined), so they
// are not listed.
import type { TFunction } from 'i18next';
import type { SensorType, Status } from '../api/types';

export const TYPE_PROBLEM_STATUSES: Partial<Record<SensorType, Status[]>> = {
  config_backup: ['warning', 'down'],
};

export type MissedStatus = { type: SensorType; status: Status };

/** The (type, status) pairs a rule with these statuses would never notify. */
export function missedStatuses(types: SensorType[], statuses: readonly string[]): MissedStatus[] {
  const out: MissedStatus[] = [];
  for (const type of [...new Set(types)])
    for (const status of TYPE_PROBLEM_STATUSES[type] ?? [])
      if (!statuses.includes(status)) out.push({ type, status });
  return out;
}

/**
 * The failure line of a device's configuration backup: below the alert threshold it says when the
 * alert comes ("1 failed attempt; an alert is raised after 2 in a row"), else how many in a row.
 * `threshold` null: not known (the user may not read the settings).
 */
export function backupFailuresText(
  t: TFunction,
  failures: number,
  threshold: number | null,
): string {
  if (threshold != null && failures < threshold)
    return `${t('configBackup.failedAttempts', { count: failures })}; ${t(
      'configBackup.alertAfter',
      { n: threshold },
    )}`;
  return t('configBackup.failures', { count: failures });
}
