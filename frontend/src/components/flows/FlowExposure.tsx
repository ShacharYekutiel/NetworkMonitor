// [1.10.0 search, exposure] The "Internet exposure" tab of Flows › AWS (architecture § 15.2.36):
// which ENIs public addresses reached, on which protocol and port, over the stored records of the
// page's range. Sensitive ports first (a glyph and the word, never colour alone); per row the target
// (name + ENI), port / protocol, distinct public sources, the ACCEPT / REJECT split, bytes, first /
// last seen and the top sources ("and K more"). "Open in search" puts the row's exact filter in the
// search (Top tab, same range); "Save filter" saves it with the saved-filters dialog. Rendered only
// while `flows_exposure_enabled` is ON (FlowsPage leaves the tab out otherwise: no request).
// [1.11 exposure rollup] While `cloud_traffic_exposure_reject_rollup` is ON a row may merge the
// rejected-only ports of one ENI and protocol (a blocked scan): the range and the port count with
// a tag and its (i); OFF: the answer has no `rollup` and every row is as before.
import { useState } from 'react';
import { keepPreviousData, useQuery } from '@tanstack/react-query';
import { Link } from 'react-router';
import { useTranslation } from 'react-i18next';
import { endpointsFlowLogs, qkFlowLogs } from '../../api/endpointsFlowLogs';
import type { ExposureAction, ExposureItem } from '../../api/types';
import { useAuth } from '../../hooks/auth';
import { formatDateTime, formatNumber } from '../../lib/format';
import { formatBytes, formatCount } from '../../lib/flows';
import type { FlowUrl } from '../../lib/flowFilter';
import { HelpTip } from '../HelpTip';
import { AlertIcon, ChevronIcon, GlobeIcon } from '../icons';
import { Banner, EmptyState } from '../kit';
import { ExportButton } from '../operations/ExportButton';
import { Button, Card, cx, ErrorBox, Loading, SegmentedControl, TAG, TAG_TONE } from '../ui';
import { SavedFiltersButton } from './FlowSavedFilters';

const ACTIONS: ExposureAction[] = ['all', 'accept', 'reject'];

function SensitiveTag() {
  const { t } = useTranslation();
  return (
    <span className={cx(TAG, TAG_TONE.down)} data-testid="exposure-sensitive">
      <AlertIcon size={12} />
      {t('awsFlow.exposure.sensitive')}
    </span>
  );
}

function Row({ it, onOpen }: { it: ExposureItem; onOpen: (q: string) => void }) {
  const { t } = useTranslation();
  const [open, setOpen] = useState(false);
  const proto = it.protocol_name ?? String(it.protocol);
  const roll = it.rollup ?? null;
  const listId = `exposure-top-${it.target.eni}-${it.protocol}-${it.port}`;
  const noQ = it.search_q
    ? undefined
    : t('awsFlow.exposure.noSearchQ', { reason: it.search_q_reason ?? '' });
  return (
    <li
      className="space-y-2 px-4 py-3"
      data-testid="exposure-row"
      data-eni={it.target.eni}
      data-port={it.port}
      data-protocol={it.protocol}
      data-sensitive={it.sensitive}
      data-rollup={roll ? roll.ports : undefined}
    >
      <div className="flex flex-wrap items-center gap-x-3 gap-y-1">
        {it.sensitive && <SensitiveTag />}
        <span className="min-w-0 font-medium" data-testid="exposure-target">
          {it.target.name && (
            <>
              <bdi>{it.target.name}</bdi>{' '}
            </>
          )}
          <bdi dir="ltr" className="font-mono text-xs text-ink-muted">
            {it.target.eni}
          </bdi>
        </span>
        {roll ? (
          <span className="inline-flex items-center gap-1" data-testid="exposure-rollup">
            <span className={cx(TAG, TAG_TONE.neutral)} data-testid="exposure-port">
              <bdi dir="ltr">
                {roll.port_from}–{roll.port_to}/{proto}
              </bdi>{' '}
              {t('awsFlow.exposure.rollupPorts', { n: formatNumber(roll.ports, 0) })}
            </span>
            <span className={cx(TAG, TAG_TONE.neutral)}>{t('awsFlow.exposure.rollupTag')}</span>
            <HelpTip
              helpKey="help.flowsExposure.rollup"
              fieldId="flow-exposure"
              label={t('awsFlow.exposure.rollupTag')}
            />
          </span>
        ) : (
          <span className={cx(TAG, TAG_TONE.neutral)} data-testid="exposure-port">
            <bdi dir="ltr">
              {it.port}/{proto}
            </bdi>
          </span>
        )}
      </div>
      <dl className="grid grid-cols-2 gap-x-4 gap-y-1 text-xs sm:grid-cols-5">
        <div>
          <dt className="text-ink-muted">{t('awsFlow.exposure.col.sources')}</dt>
          <dd className="tabular-nums font-semibold" data-testid="exposure-sources">
            {formatCount(it.public_sources)}
          </dd>
        </div>
        <div>
          <dt className="text-ink-muted">ACCEPT</dt>
          <dd className="tabular-nums" data-testid="exposure-accept">
            {t('awsFlow.exposure.packets', { n: formatCount(it.accept.packets) })} ·{' '}
            <bdi dir="ltr">{formatBytes(it.accept.bytes)}</bdi>
          </dd>
        </div>
        <div>
          <dt className="text-ink-muted">REJECT</dt>
          <dd className="tabular-nums" data-testid="exposure-reject">
            {t('awsFlow.exposure.packets', { n: formatCount(it.reject.packets) })} ·{' '}
            <bdi dir="ltr">{formatBytes(it.reject.bytes)}</bdi>
          </dd>
        </div>
        <div>
          <dt className="text-ink-muted">{t('awsFlow.exposure.col.bytes')}</dt>
          <dd className="tabular-nums" data-testid="exposure-bytes">
            <bdi dir="ltr">{formatBytes(it.bytes)}</bdi>
          </dd>
        </div>
        <div className="col-span-2 sm:col-span-1">
          <dt className="text-ink-muted">{t('awsFlow.exposure.col.seen')}</dt>
          <dd data-testid="exposure-seen">
            {formatDateTime(it.first_seen)} – {formatDateTime(it.last_seen)}
          </dd>
        </div>
      </dl>
      <div className="flex flex-wrap items-center gap-2">
        <Button
          size="sm"
          variant="ghost"
          aria-expanded={open}
          aria-controls={listId}
          onClick={() => setOpen((o) => !o)}
          data-testid="exposure-expand"
        >
          <ChevronIcon
            size={12}
            className={cx('transition-transform rtl:-scale-x-100', open && 'rotate-90')}
          />
          {t('awsFlow.exposure.topSources', { n: it.top_sources.length })}
        </Button>
        <Button
          size="sm"
          variant="primary"
          disabled={!it.search_q}
          title={noQ}
          onClick={() => it.search_q && onOpen(it.search_q)}
          data-testid="exposure-open"
        >
          {t('awsFlow.exposure.openInSearch')}
        </Button>
        <SavedFiltersButton
          q={it.search_q ?? ''}
          onApply={onOpen}
          label={t('awsFlow.search.save')}
          testId="exposure-save"
          disabled={!it.search_q}
        />
      </div>
      {open && (
        <div id={listId}>
          <ul
            className="divide-y divide-line rounded-md ring-1 ring-inset ring-line text-xs"
            data-testid="exposure-top"
          >
            {it.top_sources.map((s) => (
              <li
                key={s.ip}
                className="flex flex-wrap items-center gap-x-3 gap-y-1 px-3 py-1.5"
                data-testid="exposure-top-source"
                data-ip={s.ip}
                data-mix={s.action_mix}
              >
                <bdi dir="ltr" className="font-mono">
                  {s.ip}
                </bdi>
                <span className="tabular-nums">
                  {t('awsFlow.exposure.packets', { n: formatCount(s.packets) })} ·{' '}
                  <bdi dir="ltr">{formatBytes(s.bytes)}</bdi>
                </span>
                <span className={s.action_mix === 'reject' ? 'text-status-down' : undefined}>
                  {t(`awsFlow.exposure.mix.${s.action_mix}`)}
                </span>
              </li>
            ))}
          </ul>
          {it.more_sources > 0 && (
            <p className="mt-1 text-xs text-ink-muted" data-testid="exposure-more">
              {t('awsFlow.exposure.more', { n: formatCount(it.more_sources) })}
            </p>
          )}
        </div>
      )}
    </li>
  );
}

export function FlowExposure({
  range,
  setUrl,
}: {
  range: { since: string; until: string };
  setUrl: (patch: Partial<FlowUrl>) => void;
}) {
  const { t } = useTranslation();
  const { isAdmin } = useAuth();
  const [action, setAction] = useState<ExposureAction>('all');
  const query = { since: range.since, until: range.until, action };
  const q = useQuery({
    queryKey: qkFlowLogs.exposure(query),
    queryFn: () => endpointsFlowLogs.exposure(query),
    placeholderData: keepPreviousData,
  });
  const d = q.data;
  // the exact window of the answer, so the search shows exactly the row's records
  const open = (expr: string) =>
    setUrl({
      tab: null,
      q: expr,
      action: 'all',
      sym: false,
      range: 'custom',
      since: d?.since ?? range.since,
      until: d?.until ?? range.until,
    });
  return (
    <Card
      title={
        <span className="inline-flex items-center gap-1">
          {t('awsFlow.exposure.title')}
          <HelpTip
            helpKey="help.flowsExposure.title"
            fieldId="flow-exposure"
            label={t('awsFlow.exposure.title')}
          />
        </span>
      }
      actions={
        <div className="flex flex-wrap items-center gap-2">
          <div data-testid="exposure-action">
            <SegmentedControl
              label={t('awsFlow.filter.action')}
              size="sm"
              value={action}
              onChange={setAction}
              options={ACTIONS.map((a) => ({ value: a, label: t(`awsFlow.action.${a}`) }))}
            />
          </div>
          <ExportButton
            kind="export.flow_exposure_csv"
            size="sm"
            label={t('awsFlow.search.exportCsv')}
            params={query}
            directHref={endpointsFlowLogs.exposureCsvUrl(query)}
            testId="exposure-export"
          />
        </div>
      }
      bodyClassName="p-0"
    >
      <div id="flow-exposure" data-testid="flow-exposure" className="space-y-0">
        <p className="px-4 pt-3 text-xs text-ink-muted" data-testid="exposure-limits">
          {t('awsFlow.exposure.limits')}
        </p>
        <p className="flex flex-wrap items-center gap-x-4 gap-y-1 px-4 pt-1 text-xs text-ink-muted">
          <span className="inline-flex items-center gap-1">
            {t('awsFlow.exposure.legendPublic')}
            <HelpTip
              helpKey="help.flowsExposure.public"
              fieldId="flow-exposure"
              label={t('awsFlow.exposure.legendPublic')}
            />
          </span>
          <span className="inline-flex items-center gap-1">
            {t('awsFlow.exposure.legendSensitive')}
            <HelpTip
              helpKey="help.flowsExposure.sensitive"
              fieldId="flow-exposure"
              label={t('awsFlow.exposure.legendSensitive')}
            />
          </span>
          <span className="inline-flex items-center gap-1">
            {t('awsFlow.exposure.legendSearch')}
            <HelpTip
              helpKey="help.flowsExposure.search"
              fieldId="flow-exposure"
              label={t('awsFlow.exposure.legendSearch')}
            />
          </span>
          {d?.reject_rollup && (
            <span className="inline-flex items-center gap-1" data-testid="exposure-legend-rollup">
              {t('awsFlow.exposure.legendRollup', { n: formatCount(d.reject_rollup.min_ports) })}
              <HelpTip
                helpKey="help.awsFlowLimits.cloud_traffic_exposure_reject_rollup"
                fieldId="flow-exposure"
                label={t('awsFlow.exposure.legendRollup', {
                  n: formatCount(d.reject_rollup.min_ports),
                })}
              />
            </span>
          )}
        </p>
        {q.isLoading && <Loading />}
        <ErrorBox error={q.error} className="m-3" />
        {d?.clipped && d.reason === null && (
          <p className="px-4 pt-2 text-xs text-ink-muted" data-testid="exposure-clipped">
            {t('awsFlow.exposure.clipped', {
              h: d.retention_h,
              time: formatDateTime(d.records_since),
            })}
          </p>
        )}
        {d?.reason === 'no_records_stored' && (
          <div data-testid="exposure-empty" data-reason="no_records_stored">
            <EmptyState
              icon={GlobeIcon}
              title={t('awsFlow.exposure.noStoreTitle')}
              actions={
                <Link className="text-accent-ink hover:underline" to="/settings?tab=cloud">
                  {t('awsFlow.exposure.noStoreLink')}
                </Link>
              }
            >
              {t('awsFlow.exposure.noStore')}
            </EmptyState>
          </div>
        )}
        {d && d.reason === null && d.items.length === 0 && (
          <div data-testid="exposure-empty" data-reason="none_public">
            <EmptyState icon={GlobeIcon} title={t('awsFlow.exposure.noneTitle')}>
              {t('awsFlow.exposure.none')}
            </EmptyState>
          </div>
        )}
        {d && d.truncated && (
          <div className="px-4 pt-2">
            <Banner tone="warn" title={t('awsFlow.exposure.truncatedTitle')}>
              <span data-testid="exposure-truncated">
                {t('awsFlow.exposure.truncated', {
                  n: formatCount(d.row_cap),
                  setting: d.row_cap_setting,
                })}
              </span>
              {/* [1.11 cloud fixes] E: where the cap is set (a setting, no hard ceiling) */}
              {isAdmin && (
                <>
                  {' '}
                  <Link
                    className="font-medium text-accent-ink hover:underline"
                    to="/settings?tab=cloud"
                    data-testid="exposure-truncated-setting"
                  >
                    {t('awsFlow.exposure.truncatedLink')}
                  </Link>
                </>
              )}
            </Banner>
          </div>
        )}
        {d && d.items.length > 0 && (
          <ul className="mt-2 divide-y divide-line" data-testid="exposure-rows">
            {d.items.map((it) => (
              <Row key={`${it.target.eni}|${it.protocol}|${it.port}`} it={it} onOpen={open} />
            ))}
          </ul>
        )}
      </div>
    </Card>
  );
}
