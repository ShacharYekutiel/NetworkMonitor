// [1.10.0 search] "What flow logs can and cannot tell" (architecture § 15.2.29, the scope doc's
// limits, shown on the page, not hidden): 1- or 10-minute windows, no content, cloud side only, AWS
// lag, NODATA / SKIPDATA as missing data, the record retention boundary, names need the inventory,
// and the sources that are not searched.
import { useTranslation } from 'react-i18next';
import type { CloudFlowStatusSource } from '../../api/types';
import { formatDateTime } from '../../lib/format';
import { formatLag } from '../../lib/flowLogs';

export function FlowLimitsPanel({
  open,
  onToggle,
  sources,
  retentionH,
  boundary,
}: {
  open: boolean;
  onToggle: (open: boolean) => void;
  sources: CloudFlowStatusSource[];
  retentionH: number | null;
  boundary: string | null;
}) {
  const { t } = useTranslation();
  const lags = sources.map((s) => s.lag_s).filter((x): x is number => x !== null);
  const lag = lags.length ? formatLag(Math.max(...lags)) : '—';
  const notSearched = sources.filter((s) => !s.raw_store).map((s) => s.name);
  return (
    <details
      id="flow-limits"
      className="rounded-xl bg-surface shadow-card"
      open={open}
      onToggle={(e) => onToggle((e.currentTarget as HTMLDetailsElement).open)}
      data-testid="flow-limits"
    >
      <summary className="cursor-pointer select-none px-[22px] py-3 text-sm font-semibold">
        {t('awsFlow.limitsPanel.title')}
      </summary>
      <ul className="list-disc space-y-1.5 px-[22px] pb-4 ps-10 text-sm text-ink-muted">
        <li data-limit="windows">{t('awsFlow.limitsPanel.windows')}</li>
        <li data-limit="content">{t('awsFlow.limitsPanel.content')}</li>
        <li data-limit="cloud">{t('awsFlow.limitsPanel.cloud')}</li>
        <li data-limit="lag">{t('awsFlow.limitsPanel.lag', { lag })}</li>
        <li data-limit="missing">{t('awsFlow.limitsPanel.missing')}</li>
        {retentionH !== null && boundary && (
          <li data-limit="boundary">
            {t('awsFlow.limitsPanel.boundary', { h: retentionH, time: formatDateTime(boundary) })}
          </li>
        )}
        <li data-limit="names">{t('awsFlow.limitsPanel.names')}</li>
        {notSearched.length > 0 && (
          <li data-limit="notSearched">
            {t('awsFlow.limitsPanel.notSearched', { names: notSearched.join(', ') })}
          </li>
        )}
      </ul>
    </details>
  );
}
