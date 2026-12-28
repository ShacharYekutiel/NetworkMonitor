// [1.10.0 search, on-prem] The Flows page's search in the device scope (NetFlow / IPFIX / sFlow;
// architecture § 15.2.34): the ONE search bar of the AWS scope (`FlowSearchBar scope="device"`),
// saved filters (the shared list, scope marker "device"), Copy link, Export CSV of the matching
// conversation rows, the limits panel of the on-prem summaries, and the conversation rows table.
// No / an empty `q` leaves every query of the page exactly as before; the expression goes to the
// existing /api/flows/* endpoints as `filter`.
import { useState, type ReactNode } from 'react';
import { keepPreviousData, useInfiniteQuery, useQuery } from '@tanstack/react-query';
import { useTranslation } from 'react-i18next';
import { endpointsDeviceSearch, flowSearchApi, qkFlowSearch } from '../../api/endpointsFlowSearch';
import type {
  DeviceFlowRecord,
  DeviceFlowRecordPage,
  FilterInfo,
  FlowTopItem,
} from '../../api/types';
import { formatDateTime } from '../../lib/format';
import { formatBytes, formatCount } from '../../lib/flows';
import { addTerms, type PickTerm } from '../../lib/flowFilter';
import { HelpTip } from '../HelpTip';
import { Banner } from '../kit';
import { ExportButton } from '../operations/ExportButton';
import { Button, Card, cx, Empty, ErrorBox, Loading, Table, td, th } from '../ui';
import { FilterValue } from './FilterValue';
import { addressLabel } from './FlowRecordsTable';
import { FlowLimitsPanel } from './FlowLimitsPanel';
import { CopyLinkButton, SavedFiltersButton } from './FlowSavedFilters';
import { FlowSearchBar } from './FlowSearchBar';

const PAGE = 100;

/** The applied expression's check (FilterInfo of exactly `q`, else undefined) and its error. */
export function useDeviceFilter(q: string) {
  const info = useQuery({
    queryKey: qkFlowSearch.filterCheck('device', q),
    queryFn: () => flowSearchApi('device').filterCheck(q),
    enabled: !!q,
    staleTime: 30_000,
    retry: false,
  });
  const fi = q && info.data?.expr === q ? info.data : undefined;
  return { fi, error: q ? info.error : null, ready: !q || !!fi };
}

/** A talker → `src_ip` / `dst_ip` / `ip` by the side shown. */
export function deviceTalkerTerms(x: FlowTopItem, side: 'src' | 'dst' | 'both'): PickTerm[] | null {
  const ip = x.ip ?? null;
  if (!ip) return null;
  return [[side === 'src' ? 'src_ip' : side === 'dst' ? 'dst_ip' : 'ip', ip]];
}
/** An application → its service port (and protocol); port 0 (no ports) → the protocol only. */
export function deviceAppTerms(x: FlowTopItem): PickTerm[] | null {
  if (x.protocol === undefined) return null;
  const proto: PickTerm = ['protocol', String(x.protocol)];
  return x.port ? [['port', String(x.port)], proto] : [proto];
}
/** A conversation → both addresses. */
export function deviceConversationTerms(x: FlowTopItem): PickTerm[] | null {
  return x.src_ip && x.dst_ip
    ? [
        ['src_ip', x.src_ip],
        ['dst_ip', x.dst_ip],
      ]
    : null;
}
/** An interface value: its name when the inventory has one, else the ifIndex. */
export function interfaceValue(name: string, index: number): string {
  return name && !name.startsWith('ifIndex ') && name !== 'local / none' ? name : String(index);
}

/** The search bar of the device scope (Top tab) with its actions and the limits panel. */
export function DeviceSearchBar({
  q,
  fi,
  infoError,
  onApply,
  range,
  exporterId,
  search,
}: {
  q: string;
  fi: FilterInfo | undefined;
  infoError: unknown;
  onApply: (expr: string) => void;
  range: { since: string; until: string };
  exporterId: number | null;
  /** the page URL's query (Copy link) */
  search: string;
}) {
  const { t } = useTranslation();
  const [limitsOpen, setLimitsOpen] = useState(false);
  const status = useQuery({
    queryKey: qkFlowSearch.deviceStatus,
    queryFn: endpointsDeviceSearch.status,
    staleTime: 60_000,
  });
  const st = status.data;
  const exportQ = {
    filter: q,
    since: range.since,
    until: range.until,
    ...(exporterId !== null ? { exporter_id: exporterId } : {}),
  };
  return (
    <>
      <FlowSearchBar
        scope="device"
        q={q}
        info={fi}
        infoError={infoError}
        onApply={onApply}
        actions={
          <>
            <SavedFiltersButton scope="device" q={q} onApply={onApply} />
            <CopyLinkButton search={search} />
            <ExportButton
              kind="export.flow_conversations_csv"
              size="sm"
              label={t('awsFlow.search.exportCsv')}
              params={exportQ}
              directHref={endpointsDeviceSearch.recordsCsvUrl(exportQ)}
              testId="records-export"
            />
          </>
        }
        below={
          <div className="mt-2 flex flex-wrap items-center gap-x-4 gap-y-1 text-xs">
            <button
              type="button"
              className="text-accent-ink hover:underline"
              aria-controls="flow-limits"
              aria-expanded={limitsOpen}
              onClick={() => {
                setLimitsOpen(true);
                setTimeout(
                  () =>
                    document.getElementById('flow-limits')?.scrollIntoView?.({ block: 'nearest' }),
                  0,
                );
              }}
              data-testid="limits-link"
            >
              {t('flows.search.limits.title')}
            </button>
            <span className="text-ink-muted">{t('awsFlow.search.clickHint')}</span>
          </div>
        }
      />
      <FlowLimitsPanel
        open={limitsOpen}
        onToggle={setLimitsOpen}
        device={{
          retentionH: st?.retention_h ?? null,
          boundary: st?.boundary ?? null,
          topN: st?.top_conversations ?? null,
          unsearched: null, // shown with the answer (DeviceSearchNotices)
        }}
      />
    </>
  );
}

/** The notices of a filter answered from the conversation summaries. */
export function DeviceSearchNotices({
  meta,
}: {
  meta: {
    clipped?: boolean;
    records_since?: string;
    retention_h?: number;
    unsearched_bytes?: number;
  } | null;
}) {
  const { t } = useTranslation();
  if (!meta || meta.records_since === undefined) return null;
  return (
    <div className="space-y-2" data-testid="device-search-notices">
      <p className="flex flex-wrap items-center gap-1 text-xs text-ink-muted">
        <span id="device-search-basis" data-testid="device-search-basis">
          {t('flows.search.conversations')}
        </span>
        <HelpTip
          helpKey="help.flowsSearch.conversations"
          fieldId="device-search-basis"
          label={t('flows.search.conversations')}
        />
        {meta.unsearched_bytes ? (
          <span data-testid="device-unsearched">
            · {t('flows.search.unsearched', { bytes: formatBytes(meta.unsearched_bytes) })}
          </span>
        ) : null}
      </p>
      {meta.clipped && (
        <Banner tone="warn" title={t('flows.search.beyondTitle')}>
          <span data-testid="device-boundary">
            {t('flows.search.beyond', {
              h: meta.retention_h,
              time: formatDateTime(meta.records_since),
            })}
          </span>
        </Banner>
      )}
    </div>
  );
}

function Cell({ children, className }: { children: ReactNode; className?: string }) {
  return <td className={cx(td, 'text-xs', className)}>{children}</td>;
}

/** The matching conversation rows (one per exporter, minute and conversation), newest first. */
export function DeviceRecordsTable({
  filter,
  since,
  until,
  exporterId,
  enabled,
}: {
  filter: string;
  since: string;
  until: string;
  exporterId: number | null;
  enabled: boolean;
}) {
  const { t } = useTranslation();
  const [order, setOrder] = useState<'desc' | 'asc'>('desc');
  const base = {
    filter,
    since,
    until,
    order,
    limit: PAGE,
    ...(exporterId !== null ? { exporter_id: exporterId } : {}),
  };
  const q = useInfiniteQuery({
    queryKey: qkFlowSearch.deviceRecords(base),
    queryFn: ({ pageParam }) =>
      endpointsDeviceSearch.records({ ...base, ...(pageParam ? { cursor: pageParam } : {}) }),
    initialPageParam: null as string | null,
    getNextPageParam: (last: DeviceFlowRecordPage) => (last.has_more ? last.next_cursor : null),
    enabled,
    placeholderData: keepPreviousData,
  });
  const pages = q.data?.pages ?? [];
  const items: DeviceFlowRecord[] = pages.flatMap((p) => p.items);
  const first = pages[0];
  const outside = first && Date.parse(first.records_since) >= Date.parse(first.until);
  const exporter = (r: DeviceFlowRecord) =>
    r.device_name
      ? `${r.device_name} (${r.exporter_address ?? r.exporter_id})`
      : r.exporter_address;
  return (
    <Card
      title={t('flows.search.records.title')}
      actions={
        <Button
          size="sm"
          variant="ghost"
          onClick={() => setOrder((o) => (o === 'desc' ? 'asc' : 'desc'))}
          data-testid="records-order"
          aria-label={t('awsFlow.records.orderToggle')}
        >
          {t(order === 'desc' ? 'awsFlow.records.newest' : 'awsFlow.records.oldest')}
        </Button>
      }
      bodyClassName="p-0"
    >
      <div data-testid="device-records">
        {q.isLoading && <Loading />}
        <ErrorBox error={q.error} className="m-3" />
        {first && !items.length && (
          <Empty>
            <span data-testid="records-empty" data-reason={outside ? 'outside' : 'no_match'}>
              {outside
                ? t('flows.search.records.emptyOutside', { h: first.retention_h })
                : t('flows.search.records.emptyNoMatch')}
            </span>
          </Empty>
        )}
        {items.length > 0 && (
          <Table>
            <thead>
              <tr>
                {(
                  [
                    'time',
                    'exporter',
                    'source',
                    'destination',
                    'port',
                    'protocol',
                    'interfaces',
                  ] as const
                ).map((c) => (
                  <th key={c} className={th}>
                    {t(`flows.search.records.cols.${c}`)}
                  </th>
                ))}
                <th className={cx(th, 'text-end')}>{t('flows.search.records.cols.packets')}</th>
                <th className={cx(th, 'text-end')}>{t('flows.search.records.cols.bytes')}</th>
              </tr>
            </thead>
            <tbody>
              {items.map((r) => {
                const port = r.src_port || r.dst_port;
                const ex = r.device_name ?? r.exporter_address;
                return (
                  <tr key={r.id} data-record={r.id}>
                    <Cell className="whitespace-nowrap">{formatDateTime(r.time)}</Cell>
                    <Cell>
                      <bdi dir="ltr">
                        {ex ? (
                          <FilterValue terms={[['exporter', ex]]} testId="rec-exporter">
                            {exporter(r)}
                          </FilterValue>
                        ) : (
                          '—'
                        )}
                      </bdi>
                    </Cell>
                    <Cell className="font-mono">
                      <bdi dir="ltr">
                        <FilterValue terms={[['src_ip', r.src_ip]]} testId="rec-src">
                          {addressLabel(r.src_ip, r.src_name)}
                        </FilterValue>
                      </bdi>
                    </Cell>
                    <Cell className="font-mono">
                      <bdi dir="ltr">
                        <FilterValue terms={[['dst_ip', r.dst_ip]]} testId="rec-dst">
                          {addressLabel(r.dst_ip, r.dst_name)}
                        </FilterValue>
                      </bdi>
                    </Cell>
                    <Cell className="whitespace-nowrap font-mono">
                      <bdi dir="ltr">
                        {port ? (
                          <FilterValue terms={[['port', String(port)]]} testId="rec-port">
                            {r.service ? `${port} (${r.service})` : port}
                          </FilterValue>
                        ) : (
                          '—'
                        )}
                      </bdi>
                    </Cell>
                    <Cell>
                      <FilterValue terms={[['protocol', r.protocol_name ?? String(r.protocol)]]}>
                        {r.protocol_name ?? r.protocol}
                      </FilterValue>
                    </Cell>
                    <Cell className="whitespace-nowrap">
                      <bdi dir="ltr">
                        <FilterValue
                          terms={[['in_if', interfaceValue(r.in_if_name, r.in_if)]]}
                          testId="rec-in-if"
                        >
                          {r.in_if_name}
                        </FilterValue>
                        {' → '}
                        <FilterValue
                          terms={[['out_if', interfaceValue(r.out_if_name, r.out_if)]]}
                          testId="rec-out-if"
                        >
                          {r.out_if_name}
                        </FilterValue>
                      </bdi>
                    </Cell>
                    <td className={cx(td, 'text-end tabular-nums')}>{formatCount(r.packets)}</td>
                    <td className={cx(td, 'text-end tabular-nums')}>
                      <bdi dir="ltr">{formatBytes(r.bytes)}</bdi>
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </Table>
        )}
        {q.hasNextPage && (
          <div className="flex justify-center p-3">
            <Button
              size="sm"
              busy={q.isFetchingNextPage}
              onClick={() => void q.fetchNextPage()}
              data-testid="records-more"
            >
              {t('awsFlow.records.more')}
            </Button>
          </div>
        )}
      </div>
    </Card>
  );
}

/** The expression after a click (Alt-click: excluded) on a table value. */
export function pickInto(q: string, fi: FilterInfo | undefined) {
  return (terms: readonly PickTerm[], negated: boolean) => addTerms(q.trim(), fi, terms, negated);
}
