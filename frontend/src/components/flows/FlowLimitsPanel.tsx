// [1.10.0 search] "What flow logs can and cannot tell" (architecture § 15.2.29, the scope doc's
// limits, shown on the page, not hidden): 1- or 10-minute windows, no content, cloud side only, AWS
// lag, NODATA / SKIPDATA as missing data, the record retention boundary, names need the inventory,
// and the sources that are not searched.
// [1.10.0 search, on-prem] `device`: the same panel for the on-prem flows, with what their
// summaries keep (top conversations per minute, the service port, the retention boundary,
// sampling, the fields not kept, where names come from).
import { useTranslation } from 'react-i18next';
import type { CloudFlowStatusSource } from '../../api/types';
import { formatDateTime } from '../../lib/format';
import { formatBytes } from '../../lib/flows';
import { formatLag } from '../../lib/flowLogs';
import { HelpTip } from '../HelpTip';

export type DeviceLimits = {
  retentionH: number | null;
  boundary: string | null;
  topN: number | null;
  /** the "other" bytes of the current range when a filter is applied, else null */
  unsearched: number | null;
};

export function FlowLimitsPanel({
  open,
  onToggle,
  sources = [],
  retentionH = null,
  boundary = null,
  device,
}: {
  open: boolean;
  onToggle: (open: boolean) => void;
  sources?: CloudFlowStatusSource[];
  retentionH?: number | null;
  boundary?: string | null;
  /** [1.10.0 search, on-prem] the device scope's panel (the AWS fields are then unused) */
  device?: DeviceLimits;
}) {
  const { t } = useTranslation();
  if (device) return <DeviceLimitsPanel open={open} onToggle={onToggle} d={device} />;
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

function DeviceLimitsPanel({
  open,
  onToggle,
  d,
}: {
  open: boolean;
  onToggle: (open: boolean) => void;
  d: DeviceLimits;
}) {
  const { t } = useTranslation();
  return (
    <details
      id="flow-limits"
      className="rounded-xl bg-surface shadow-card"
      open={open}
      onToggle={(e) => onToggle((e.currentTarget as HTMLDetailsElement).open)}
      data-testid="flow-limits"
      data-scope="device"
    >
      <summary className="cursor-pointer select-none px-[22px] py-3 text-sm font-semibold">
        {t('flows.search.limits.title')}
      </summary>
      <ul className="list-disc space-y-1.5 px-[22px] pb-4 ps-10 text-sm text-ink-muted">
        <li data-limit="topN">
          {t('flows.search.limits.topN', { n: d.topN ?? '—' })}{' '}
          <HelpTip
            helpKey="help.flowsSearch.conversations"
            fieldId="flow-limits-topn"
            label={t('flows.search.conversations')}
          />
        </li>
        <li data-limit="servicePort">
          {t('flows.search.limits.servicePort')}{' '}
          <HelpTip
            helpKey="help.flowsSearch.servicePort"
            fieldId="flow-limits-port"
            label={t('flows.search.fields.port.name')}
          />
        </li>
        {d.retentionH !== null && d.boundary && (
          <li data-limit="retention">
            {t('flows.search.limits.retention', {
              h: d.retentionH,
              time: formatDateTime(d.boundary),
            })}
          </li>
        )}
        <li data-limit="sampling">{t('flows.search.limits.sampling')}</li>
        <li data-limit="notKept">{t('flows.search.limits.notKept')}</li>
        <li data-limit="content">{t('flows.search.limits.content')}</li>
        <li data-limit="names">{t('flows.search.limits.names')}</li>
        {d.unsearched !== null && d.unsearched > 0 && (
          <li data-limit="unsearched">
            {t('flows.search.unsearched', { bytes: formatBytes(d.unsearched) })}
          </li>
        )}
      </ul>
    </details>
  );
}
