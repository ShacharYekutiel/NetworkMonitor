// [ops] Settings → "Operations and exports" (architecture § 18.8, api.md § [ops] Settings keys).
// Three cards; every field shows its range and its reason (data-model § [ops] Settings keys).
import { type FormEvent } from 'react';
import { useQuery } from '@tanstack/react-query';
import { useTranslation } from 'react-i18next';
import type { Settings, SettingsInput } from '../../api/types';
import { opsApi, qkOps } from '../../api/operations';
import { cardAnchor } from '../../lib/settingsIndex';
import { useSettingsForm } from '../features/common';
import { ServerChangeNotice } from '../ServerChangeNotice';
import { Button, Card, ErrorBox, Field, Input } from '../ui';

export type OpsSettingDef = { key: string; min: number; max: number; def: number };

/**
 * The [ops] settings keys with their ranges and defaults (api.md § [ops] Settings keys). They must
 * equal backend `netmon/services/settings_ops.py` SETTINGS_RANGES: OperationsSettings.test.tsx reads
 * that file and fails on any difference or missing key.
 */
export const OPS_SETTINGS: Record<'operations' | 'large' | 'exports', OpsSettingDef[]> = {
  operations: [
    { key: 'operations_retention_days', min: 1, max: 3650, def: 30 },
    { key: 'operations_flush_interval_s', min: 1, max: 60, def: 2 },
    { key: 'operations_frame_interval_ms', min: 100, max: 10000, def: 500 },
    { key: 'operations_failure_details_max', min: 0, max: 1000000, def: 1000 },
    { key: 'operations_result_details_max', min: 0, max: 1000000, def: 10000 },
    { key: 'operations_active_max_per_user', min: 0, max: 100000, def: 20 },
  ],
  large: [
    { key: 'operations_sensor_batch_size', min: 10, max: 10000, def: 1000 },
    { key: 'sensor_bulk_sync_max', min: 1, max: 100000, def: 1000 },
    { key: 'tree_move_sync_max_devices', min: 1, max: 1000000, def: 5000 },
    { key: 'tree_move_sync_max_groups', min: 1, max: 1000000, def: 1000 },
    { key: 'discovery_import_sync_max_items', min: 1, max: 100000, def: 256 },
    { key: 'discovery_keep_scans', min: 1, max: 100000, def: 200 },
    { key: 'existing_problems_notify_max', min: 0, max: 1000000, def: 10000 },
  ],
  exports: [
    { key: 'audit_export_direct_max_rows', min: 1000, max: 10000000, def: 100000 },
    { key: 'config_export_direct_max_devices', min: 1, max: 10000, def: 2000 },
    { key: 'assistant_export_direct_max_rows', min: 100, max: 100000, def: 5000 },
    { key: 'exports_retention_hours', min: 1, max: 8760, def: 72 },
    { key: 'exports_max_total_mb', min: 10, max: 10000000, def: 5120 },
    { key: 'exports_min_free_mb', min: 0, max: 10000000, def: 1024 },
    { key: 'exports_concurrency', min: 1, max: 16, def: 2 },
    { key: 'exports_assistant_max_rows', min: 1000, max: 10000000, def: 100000 },
    { key: 'exports_assistant_timeout_s', min: 10, max: 3600, def: 300 },
  ],
};

export type OpsCard = keyof typeof OPS_SETTINGS;

// literal calls: the settings index test looks for them in the source
const ANCHORS: Record<OpsCard, string> = {
  operations: cardAnchor('opsOperations'),
  large: cardAnchor('opsLarge'),
  exports: cardAnchor('opsExports'),
};

/** The stored value (or the default while the server does not send the key yet). */
export function opsValue(s: Settings, d: OpsSettingDef): number {
  const v = (s as unknown as Record<string, unknown>)[d.key];
  return typeof v === 'number' ? v : d.def;
}

/** A whole number inside the range. */
export function opsValid(raw: string, d: OpsSettingDef): boolean {
  if (!/^\d+$/.test(raw.trim())) return false;
  const n = Number(raw);
  return n >= d.min && n <= d.max;
}

function Num({ n }: { n: number }) {
  const { i18n } = useTranslation();
  return (
    <span className="num" dir="ltr">
      {n.toLocaleString(i18n.language)}
    </span>
  );
}

function OpsCardForm({
  card,
  settings,
  extra,
}: {
  card: OpsCard;
  settings: Settings;
  extra?: React.ReactNode;
}) {
  const { t } = useTranslation();
  const defs = OPS_SETTINGS[card];
  // [1.9] useSettingsForm: another admin's save never replaces unsaved input (the
  // <ServerChangeNotice> offers to load it), and Save sends only the fields changed here
  const {
    form: sf,
    save,
    submit: send,
  } = useSettingsForm(settings, (s): Record<string, string> =>
    Object.fromEntries(defs.map((d) => [d.key, String(opsValue(s, d))])),
  );
  const form = sf.values;
  const setForm = sf.setValues;
  const bad = Object.fromEntries(defs.map((d) => [d.key, !opsValid(form[d.key] ?? '', d)]));
  const invalid = Object.values(bad).some(Boolean);
  const submit = (e: FormEvent) => {
    e.preventDefault();
    if (invalid) return;
    send((v) => Object.fromEntries(defs.map((d) => [d.key, Number(v[d.key])])) as SettingsInput);
  };
  return (
    <Card title={t(`opsSettings.card.${card}.title`)} anchor={ANCHORS[card]}>
      <form onSubmit={submit} className="space-y-4" data-testid={`ops-settings-${card}`}>
        <ServerChangeNotice form={sf} />
        <p className="text-xs text-ink-muted">{t(`opsSettings.card.${card}.intro`)}</p>
        {extra}
        <div className="grid grid-cols-1 gap-3 sm:grid-cols-2 lg:grid-cols-3">
          {defs.map((d) => (
            <Field
              key={d.key}
              label={t(`opsSettings.key.${d.key}.label`)}
              help={`help.opsSettings.${d.key}`}
              hint={
                <>
                  <span
                    className={bad[d.key] ? 'block text-status-down' : 'block'}
                    data-testid={`range-${d.key}`}
                  >
                    {t('opsSettings.range')} <Num n={d.min} />–<Num n={d.max} />
                    {' · '}
                    {t('opsSettings.default')} <Num n={d.def} />
                  </span>
                  <span className="block">{t(`opsSettings.key.${d.key}.reason`)}</span>
                </>
              }
            >
              <Input
                type="number"
                min={d.min}
                max={d.max}
                step={1}
                value={form[d.key] ?? ''}
                onChange={(e) => setForm((f) => ({ ...f, [d.key]: e.target.value }))}
                dir="ltr"
                aria-invalid={bad[d.key]}
                data-testid={`ops-${d.key}`}
              />
            </Field>
          ))}
        </div>
        <ErrorBox error={save.error} />
        <div className="flex justify-end">
          <Button type="submit" variant="primary" busy={save.isPending} disabled={invalid}>
            {t('common.save')}
          </Button>
        </div>
      </form>
    </Card>
  );
}

/** Current export disk use (admins only: `limits.exports.usage`). */
function ExportUsage() {
  const { t } = useTranslation();
  const q = useQuery({ queryKey: qkOps.limits, queryFn: opsApi.limits });
  if (q.error) return <ErrorBox error={q.error} />;
  const u = q.data?.exports.usage;
  if (!u) return null;
  const low = u.min_free_mb > 0 && u.free_mb < u.min_free_mb;
  const full = u.used_mb >= u.max_total_mb;
  return (
    <div
      className="rounded-lg border border-line px-4 py-3 text-sm"
      data-testid="ops-export-usage"
      role="status"
    >
      <div className="font-medium">{t('opsSettings.usage.title')}</div>
      <div className="mt-1 flex flex-wrap gap-x-6 gap-y-1 text-ink-muted">
        <span className={full ? 'text-status-down' : undefined}>
          {t('opsSettings.usage.used')} <Num n={u.used_mb} /> / <Num n={u.max_total_mb} />{' '}
          {t('opsSettings.usage.mb')}
        </span>
        <span className={low ? 'text-status-down' : undefined}>
          {t('opsSettings.usage.free')} <Num n={u.free_mb} /> {t('opsSettings.usage.mb')}
          {u.min_free_mb > 0 && (
            <>
              {' '}
              ({t('opsSettings.usage.minFree')} <Num n={u.min_free_mb} />{' '}
              {t('opsSettings.usage.mb')})
            </>
          )}
        </span>
      </div>
      {(full || low) && (
        <p className="mt-1 text-xs text-status-down">{t('opsSettings.usage.blocked')}</p>
      )}
    </div>
  );
}

export function OperationsSettingsTab({ settings }: { settings: Settings }) {
  return (
    <>
      <OpsCardForm card="operations" settings={settings} />
      <OpsCardForm card="large" settings={settings} />
      <OpsCardForm card="exports" settings={settings} extra={<ExportUsage />} />
    </>
  );
}
