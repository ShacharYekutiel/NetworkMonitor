// [1.8.0] Rule dialog: hints about the chosen sensor types (see lib/typeStatuses.ts). A warning
// when "notify on" misses the status a chosen type's problems use (with a one-click fix, nothing is
// ticked automatically), and for Configuration backup when it changes status at all.
import { useQuery } from '@tanstack/react-query';
import { Link } from 'react-router';
import { useTranslation } from 'react-i18next';
import { endpoints, qk } from '../../api/endpoints';
import type { AlertRuleScope, SensorType, Status } from '../../api/types';
import { useAuth } from '../../hooks/auth';
import { missedStatuses } from '../../lib/typeStatuses';
import { Button } from '../ui';
import { useScopeData } from './RuleScope';

/** The backup alert settings, when this user may read the settings (admins); else null. */
export function useBackupAlertSettings(): { threshold: number; runReport: boolean } | null {
  const { isAdmin } = useAuth();
  const q = useQuery({
    queryKey: qk.settings,
    queryFn: endpoints.settings,
    enabled: isAdmin,
    staleTime: 60_000,
  });
  const d = q.data as
    { config_backup_fail_threshold?: number; config_backup_run_report?: boolean } | undefined;
  if (typeof d?.config_backup_fail_threshold !== 'number') return null;
  return {
    threshold: d.config_backup_fail_threshold,
    runReport: d.config_backup_run_report ?? true,
  };
}

/** config_backup_fail_threshold, when this user may read the settings (admins); else null. */
export function useFailThreshold(): number | null {
  return useBackupAlertSettings()?.threshold ?? null;
}

/** Sensor types a scope names: its type chips plus the types of its chosen sensors. */
function scopeTypes(scope: AlertRuleScope, sensorType: (id: number) => SensorType | undefined) {
  if (scope.mode !== 'selected') return [];
  const out = new Set<SensorType>(scope.sensor_types);
  for (const id of scope.sensor_ids) {
    const ty = sensorType(id);
    if (ty) out.add(ty);
  }
  return [...out];
}

export function RuleTypeHints({
  scope,
  statuses,
  onAddStatus,
}: {
  scope: AlertRuleScope;
  statuses: readonly string[];
  onAddStatus: (s: Status) => void;
}) {
  const { t } = useTranslation();
  const data = useScopeData();
  const backupCfg = useBackupAlertSettings();
  const threshold = backupCfg?.threshold ?? null;
  const types = scopeTypes(
    scope,
    (id) => data.sensors.find((x) => x.sensor.id === id)?.sensor.type,
  );
  const missed = missedStatuses(types, statuses);
  const backup = types.includes('config_backup');
  if (!missed.length && !backup) return null;
  return (
    <div className="space-y-2" data-testid="rule-type-hints">
      {backup && (
        <p className="m-0 text-xs text-ink-muted" data-testid="rule-backup-hint">
          {threshold != null
            ? t('ruleTypeHint.backup', { count: threshold })
            : t('ruleTypeHint.backupNoN')}{' '}
          {backupCfg?.runReport && <>{t('ruleTypeHint.backupRunReport')} </>}
          <Link to="/settings?tab=backup" className="text-accent-ink hover:underline">
            {t('ruleTypeHint.backupWhere')}
          </Link>
        </p>
      )}
      {missed.map((m) => (
        <div
          key={`${m.type}-${m.status}`}
          role="alert"
          className="flex flex-wrap items-center gap-2 rounded-md bg-status-warning-soft px-3 py-2 text-sm text-status-warning"
          data-testid="rule-missed-status"
          data-type={m.type}
          data-status={m.status}
        >
          <span className="min-w-0 flex-1">
            {t(`ruleTypeHint.missed.${m.type}.${m.status}`, {
              defaultValue: t('ruleTypeHint.missedGeneric', {
                type: t(`sensorType.${m.type}`),
                status: t(`status.${m.status}`),
              }),
            })}{' '}
            {t('ruleTypeHint.notNotified', { status: t(`status.${m.status}`) })}
          </span>
          <Button size="sm" onClick={() => onAddStatus(m.status)} data-testid="rule-add-status">
            {t('ruleTypeHint.add', { status: t(`status.${m.status}`) })}
          </Button>
        </div>
      ))}
    </div>
  );
}
