// [ops] Per-item results of template.apply and discovery.import (api.md § [ops] Item results):
// read every stored item (GET /api/operations/{id}/results), rebuild the old synchronous
// responses and show them with the old components, unchanged ("showing N of M" when capped).
import { useQuery } from '@tanstack/react-query';
import { Link } from 'react-router';
import { useTranslation } from 'react-i18next';
import {
  isActiveState,
  opsApi,
  qkOps,
  type Operation,
  type OperationResultItem,
} from '../../api/operations';
import type {
  ApplyTemplateResult,
  CredentialMode,
  DeviceTemplate,
  DiscoveryResult,
  SensorType,
  SkippedSensor,
} from '../../api/types';
import { retryIds, templateName, type ImportRow } from '../../lib/templates';
import { CheckIcon, XIcon } from '../icons';
import { SkippedList } from '../Templates';
import { ErrorBox, Loading, Ltr, Notice } from '../ui';

const num = (v: unknown): number | null => (typeof v === 'number' ? v : null);
const str = (v: unknown): string | null => (typeof v === 'string' ? v : null);

/** The old `ApplyTemplateResult` from the result items (order kept by `seq`). */
export function applyResultFromItems(
  op: Operation,
  items: OperationResultItem[],
): ApplyTemplateResult & { kept_important: { sensor_id: number; name: string }[] } {
  const sensor = (i: OperationResultItem) => ({ sensor_id: i.item.id ?? 0, name: i.item.name });
  const of = (o: string) => items.filter((i) => i.outcome === o);
  return {
    device_id: op.target?.id ?? 0,
    template_id: str(op.params.template_id) ?? '',
    created: of('created').map((i) => ({
      ...sensor(i),
      type: i.detail.type as SensorType,
      ...(str(i.detail.template_id) ? { template_id: String(i.detail.template_id) } : {}),
    })),
    replaced: of('replaced').map((i) => ({ ...sensor(i), type: i.detail.type as SensorType })),
    removed: of('removed').map(sensor),
    kept_important: of('kept_important').map(sensor),
    skipped: of('skipped').map((i): SkippedSensor => ({
      name: i.item.name,
      type: i.detail.type as SensorType,
      reason: (i.code ?? 'not_applicable') as SkippedSensor['reason'],
      message: i.message ?? '',
    })),
    // [1.11 H7] a parent's apply: one `included` item per child link
    ...(of('included').length
      ? {
          includes: of('included').map((i) => ({
            template_id: i.item.name,
            parent_template_id: str(i.detail.parent_template_id) ?? '',
            link_id: i.item.id ?? null,
            linked: (str(i.detail.linked) ?? 'child') as 'child' | 'own',
            created: num(i.detail.created) ?? 0,
            skipped: 0,
          })),
        }
      : {}),
  };
}

/** Profile names the old screen read from the scan results (now in the item's detail). */
type CredNames = Pick<DiscoveryResult, 'id' | 'snmp_profile_name' | 'ssh_profile_name'>;

/**
 * The old import rows (`importRows`) from the result items, plus the profile names `CredSaved`
 * shows. `not_started` (cancelled) hosts read as not imported, to retry.
 */
export function importRowsFromItems(items: OperationResultItem[]): {
  rows: ImportRow[];
  names: CredNames[];
} {
  const rows: ImportRow[] = [];
  const names: CredNames[] = [];
  for (const i of items) {
    const d = i.detail;
    const resultId = num(d.result_id) ?? i.item.id ?? 0;
    const ip = str(d.ip) ?? i.item.name;
    if (i.outcome === 'created') {
      rows.push({
        kind: 'created',
        result_id: resultId,
        ip,
        device_id: i.item.id ?? 0,
        device_name: i.item.name,
        template_id: str(d.template_id) ?? '',
        sensors_created: num(d.sensors_created) ?? 0,
        // an empty skip message comes back as null (the sanitizer): the old shape had ""
        sensors_skipped: Array.isArray(d.sensors_skipped)
          ? (d.sensors_skipped as SkippedSensor[]).map((x) => ({ ...x, message: x.message ?? '' }))
          : [],
        snmp_mode: (str(d.snmp_mode) as CredentialMode | null) ?? null,
        snmp_profile_id: num(d.snmp_profile_id),
        ssh_mode: (str(d.ssh_mode) as CredentialMode | null) ?? null,
        ssh_profile_id: num(d.ssh_profile_id),
      });
      names.push({
        id: resultId,
        snmp_profile_name: str(d.snmp_profile_name),
        ssh_profile_name: str(d.ssh_profile_name),
      } as CredNames);
    } else if (i.outcome === 'failed') {
      const code = i.code ?? 'internal_error';
      const message = i.message ?? '';
      rows.push({
        kind: 'error',
        result_id: resultId,
        ip,
        code,
        message,
        device_id: num(d.device_id),
        retry: code === 'internal_error',
        timedOut: code === 'internal_error' && /time budget/i.test(message),
      });
    } else rows.push({ kind: 'missing', result_id: resultId, ip });
  }
  return { rows, names };
}

/** Every stored result item of a finished operation (none while it runs). */
export function useOperationResults(op: Operation | null | undefined) {
  const on = !!op && !isActiveState(op.state) && op.results_stored > 0;
  return useQuery({
    queryKey: [...qkOps.resultsAll(op?.id ?? 0), 'all'],
    queryFn: () => opsApi.allResults(op!.id),
    enabled: on,
    staleTime: Infinity,
  });
}

/** "Showing 1,000 of 4,210 items" when not every item was kept. */
export function ResultsCapped({ op }: { op: Operation }) {
  const { t, i18n } = useTranslation();
  if (op.results_stored >= op.results_total) return null;
  return (
    <p className="m-0 text-[13px] text-status-warning" data-testid="ops-results-capped">
      {t('opsHistory.resultsCapped', {
        stored: op.results_stored.toLocaleString(i18n.language),
        total: op.results_total.toLocaleString(i18n.language),
      })}
    </p>
  );
}

/** [profiles] What the import stored for SNMP / SSH on a created device. */
function CredSaved({
  row,
  results,
}: {
  row: Extract<ImportRow, { kind: 'created' }>;
  results: DiscoveryResult[];
}) {
  const { t } = useTranslation();
  const r = results.find((x) => x.id === row.result_id);
  const parts: string[] = [];
  if (row.snmp_mode)
    parts.push(
      t(`discovery.importSnmp.${row.snmp_mode}`, {
        name: r?.snmp_profile_name ?? `#${row.snmp_profile_id ?? ''}`,
      }),
    );
  if (row.ssh_mode)
    parts.push(
      t(`discovery.importSsh.${row.ssh_mode}`, {
        name: r?.ssh_profile_name ?? `#${row.ssh_profile_id ?? ''}`,
      }),
    );
  if (!parts.length) return null;
  return (
    <span className="basis-full text-xs text-ink-muted" data-testid="import-cred-saved">
      <bdi>{parts.join(' · ')}</bdi>
    </span>
  );
}

export function ImportSummary({
  rows,
  templates,
  results,
}: {
  rows: ImportRow[];
  templates: DeviceTemplate[] | undefined;
  results: DiscoveryResult[];
}) {
  const { t, i18n } = useTranslation();
  const created = rows.filter((r) => r.kind === 'created').length;
  return (
    <div className="space-y-3 text-sm" data-testid="import-summary">
      <Notice tone={created ? 'success' : 'info'}>
        {t('discovery.importSummary', { created, failed: rows.length - created })}
      </Notice>
      {retryIds(rows).length > 0 && (
        <p className="text-sm text-status-warning">{t('discovery.retrySelected')}</p>
      )}
      <ul className="divide-y divide-line">
        {rows.map((row) => (
          <li key={row.result_id} className="flex gap-2 py-2">
            {row.kind === 'created' ? (
              <CheckIcon size={16} className="mt-0.5 shrink-0 text-status-up" />
            ) : (
              <XIcon size={16} className="mt-0.5 shrink-0 text-status-down" />
            )}
            <div className="min-w-0 flex-1 space-y-1">
              <div className="flex flex-wrap items-baseline gap-x-2">
                <span className="font-mono text-xs text-ink-muted">
                  <Ltr>{row.ip}</Ltr>
                </span>
                {row.kind === 'created' && (
                  <>
                    <Link
                      to={`/devices/${row.device_id}`}
                      className="font-medium text-accent-ink hover:underline"
                    >
                      <bdi dir="auto">{row.device_name}</bdi>
                    </Link>
                    <span className="text-xs text-ink-muted">
                      {templateName(templates, row.template_id, i18n.language)} ·{' '}
                      {t('discovery.sensorsCreated', { count: row.sensors_created })}
                    </span>
                    <CredSaved row={row} results={results} />
                  </>
                )}
                {row.kind === 'error' && row.retry && (
                  <span className="text-status-warning">
                    {t('discovery.notImportedRetry')}
                    {' — '}
                    {row.timedOut ? t('discovery.importBudget') : t('errors.internal_error')}
                  </span>
                )}
                {row.kind === 'error' && !row.retry && (
                  <span className="text-status-down">
                    {t(`errors.${row.code}`, { defaultValue: row.message || row.code })}
                    {row.device_id !== null && (
                      <>
                        {' '}
                        <Link
                          to={`/devices/${row.device_id}`}
                          className="text-accent-ink hover:underline"
                        >
                          {t('discovery.openDevice')}
                        </Link>
                      </>
                    )}
                  </span>
                )}
                {row.kind === 'missing' && (
                  <span className="text-status-warning">{t('discovery.notImportedRetry')}</span>
                )}
              </div>
              {row.kind === 'created' && row.sensors_skipped.length > 0 && (
                <SkippedList skipped={row.sensors_skipped} compact />
              )}
            </div>
          </li>
        ))}
      </ul>
    </div>
  );
}

/** The import summary of a finished discovery.import operation (scan page, history detail). */
export function ImportOperationResult({
  op,
  templates,
}: {
  op: Operation;
  templates: DeviceTemplate[] | undefined;
}) {
  const q = useOperationResults(op);
  if (q.isLoading) return <Loading />;
  if (q.error) return <ErrorBox error={q.error} />;
  const { rows, names } = importRowsFromItems(q.data ?? []);
  return (
    <div className="space-y-2">
      <ResultsCapped op={op} />
      <ImportSummary rows={rows} templates={templates} results={names as DiscoveryResult[]} />
    </div>
  );
}
