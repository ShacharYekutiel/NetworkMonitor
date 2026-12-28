// [1.10.0 search] The records table of the Flows page, AWS scope (architecture § 15.2.29): one row
// per AWS record (Time, Source, Destination, Ports, Protocol, Action, Packets, Bytes), addresses as
// "10.0.1.10 (web-1)", every value adds itself to the search (click / Alt-click / Enter menu), a row
// expands to the ENI, instance, subnet, VPC, account, region, source, directions, TCP flags,
// packet-level addresses, window end and log status. Newest first (toggle), "Load more" (cursor).
import { Fragment, useState } from 'react';
import { keepPreviousData, useInfiniteQuery } from '@tanstack/react-query';
import { useTranslation } from 'react-i18next';
import { endpointsFlowLogs, qkFlowLogs } from '../../api/endpointsFlowLogs';
import type { CloudAction, FlowRecord, FlowRecordPage } from '../../api/types';
import { formatDateTime } from '../../lib/format';
import { formatBytes, formatCount } from '../../lib/flows';
import { ChevronIcon } from '../icons';
import { Button, Card, cx, Empty, ErrorBox, Loading, Table, td, th } from '../ui';
import { FilterValue } from './FilterValue';

const PAGE = 100;

/** "10.0.1.10 (web-1)" or the address alone. */
export function addressLabel(ip: string | null, name: string | null): string {
  if (!ip) return '—';
  return name ? `${ip} (${name})` : ip;
}

const ACTION_VALUE = { accept: 'ACCEPT', reject: 'REJECT' } as const;

function Detail({ r }: { r: FlowRecord }) {
  const { t } = useTranslation();
  const named = (id: string | null, name: string | null) =>
    id ? (name && name !== id ? `${name} (${id})` : id) : '—';
  const rows: [string, React.ReactNode][] = [
    [
      t('awsFlow.records.eni'),
      r.eni_id ? (
        <FilterValue terms={[['eni', r.eni_id]]}>{named(r.eni_id, r.eni_name)}</FilterValue>
      ) : (
        '—'
      ),
    ],
    [
      t('awsFlow.records.instance'),
      r.instance_id ? (
        <FilterValue terms={[['instance', r.instance_id]]}>
          {named(r.instance_id, r.instance_name)}
        </FilterValue>
      ) : (
        '—'
      ),
    ],
    [
      t('awsFlow.filter.subnet'),
      r.subnet_id ? (
        <FilterValue terms={[['subnet', r.subnet_id]]}>
          {named(r.subnet_id, r.subnet_name)}
        </FilterValue>
      ) : (
        '—'
      ),
    ],
    [
      'VPC',
      r.vpc_id ? (
        <FilterValue terms={[['vpc', r.vpc_id]]}>{named(r.vpc_id, r.vpc_name)}</FilterValue>
      ) : (
        '—'
      ),
    ],
    [
      t('awsFlow.filter.account'),
      r.account_id ? (
        <FilterValue terms={[['account', r.account_id]]}>{r.account_id}</FilterValue>
      ) : (
        '—'
      ),
    ],
    [
      t('awsFlow.filter.region'),
      r.region ? <FilterValue terms={[['region', r.region]]}>{r.region}</FilterValue> : '—',
    ],
    [
      t('awsFlow.filter.source'),
      r.source_name ? (
        <FilterValue terms={[['source', r.source_name]]}>{r.source_name}</FilterValue>
      ) : (
        t('awsFlow.filter.deleted')
      ),
    ],
    [
      t('awsFlow.records.direction'),
      r.direction ? (
        <FilterValue terms={[['direction', r.direction]]}>
          {t(`awsFlow.records.dir.${r.direction}`)}
        </FilterValue>
      ) : (
        t('awsFlow.records.unknown')
      ),
    ],
    [
      t('awsFlow.records.flowDirection'),
      r.flow_direction ? (
        <FilterValue terms={[['flow_direction', r.flow_direction]]}>{r.flow_direction}</FilterValue>
      ) : (
        '—'
      ),
    ],
    [
      t('awsFlow.records.tcpFlags'),
      r.tcp_flags === null
        ? '—'
        : `${r.tcp_flags}${r.tcp_flag_names.length ? ` (${r.tcp_flag_names.join(', ')})` : ''}`,
    ],
    [
      t('awsFlow.records.pktAddresses'),
      r.pkt_src_ip || r.pkt_dst_ip ? `${r.pkt_src_ip ?? '—'} → ${r.pkt_dst_ip ?? '—'}` : '—',
    ],
    [t('awsFlow.records.window'), `${formatDateTime(r.start)} – ${formatDateTime(r.end)}`],
    [t('awsFlow.records.logStatus'), t(`awsFlow.records.status.${r.log_status}`)],
  ];
  return (
    <dl className="grid grid-cols-1 gap-x-6 gap-y-1 text-xs sm:grid-cols-[auto_1fr_auto_1fr]">
      {rows.map(([k, v]) => (
        <div key={k} className="contents">
          <dt className="text-ink-muted">{k}</dt>
          <dd className="min-w-0">
            <bdi dir="ltr" className="break-all">
              {v}
            </bdi>
          </dd>
        </div>
      ))}
    </dl>
  );
}

export function FlowRecordsTable({
  filter,
  since,
  until,
  action,
  symmetric,
  enabled,
  rowsRef,
}: {
  filter: string;
  since: string;
  until: string;
  action: CloudAction;
  symmetric: boolean;
  enabled: boolean;
  rowsRef?: React.Ref<HTMLDivElement>;
}) {
  const { t } = useTranslation();
  const [order, setOrder] = useState<'desc' | 'asc'>('desc');
  const [open, setOpen] = useState<Set<string>>(new Set());
  const base = { filter, since, until, action, symmetric, order, limit: PAGE };
  const q = useInfiniteQuery({
    queryKey: qkFlowLogs.records(base),
    queryFn: ({ pageParam }) =>
      endpointsFlowLogs.records({ ...base, ...(pageParam ? { cursor: pageParam } : {}) }),
    initialPageParam: null as string | null,
    getNextPageParam: (last: FlowRecordPage) => (last.has_more ? last.next_cursor : null),
    enabled,
    placeholderData: keepPreviousData,
  });
  const pages = q.data?.pages ?? [];
  const items = pages.flatMap((p) => p.items);
  const first = pages[0];
  const outside = first && Date.parse(first.records_since) >= Date.parse(first.until);
  const toggle = (id: string) =>
    setOpen((s) => {
      const n = new Set(s);
      if (n.has(id)) n.delete(id);
      else n.add(id);
      return n;
    });
  return (
    <Card
      title={t('awsFlow.records.title')}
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
      <div data-testid="flow-records" ref={rowsRef}>
        {q.isLoading && <Loading />}
        <ErrorBox error={q.error} className="m-3" />
        {first && symmetric && (
          <p className="px-[22px] pb-2 text-xs text-ink-muted" data-testid="records-symmetric">
            {t('awsFlow.records.symmetric')}
          </p>
        )}
        {first && !items.length && (
          <Empty>
            <span data-testid="records-empty" data-reason={outside ? 'outside' : 'no_match'}>
              {outside
                ? t('awsFlow.records.emptyOutside', { h: first.retention_h })
                : t('awsFlow.records.emptyNoMatch')}
            </span>
          </Empty>
        )}
        {items.length > 0 && (
          <Table>
            <thead>
              <tr>
                <th className={cx(th, 'w-0')}>
                  <span className="sr-only">{t('awsFlow.records.expand')}</span>
                </th>
                <th className={th}>{t('awsFlow.records.col.time')}</th>
                <th className={th}>{t('awsFlow.records.col.source')}</th>
                <th className={th}>{t('awsFlow.records.col.destination')}</th>
                <th className={th}>{t('awsFlow.records.col.ports')}</th>
                <th className={th}>{t('awsFlow.records.col.protocol')}</th>
                <th className={th}>{t('awsFlow.records.col.action')}</th>
                <th className={cx(th, 'text-end')}>{t('awsFlow.records.col.packets')}</th>
                <th className={cx(th, 'text-end')}>{t('awsFlow.records.col.bytes')}</th>
              </tr>
            </thead>
            <tbody>
              {items.map((r) => {
                const isOpen = open.has(r.id);
                return (
                  <Fragment key={r.id}>
                    <tr data-record={r.id}>
                      <td className={td}>
                        <button
                          type="button"
                          className="grid h-6 w-6 place-items-center rounded hover:bg-chip"
                          aria-expanded={isOpen}
                          aria-label={t('awsFlow.records.expand')}
                          onClick={() => toggle(r.id)}
                        >
                          <ChevronIcon
                            size={12}
                            className={cx(
                              'transition-transform rtl:-scale-x-100',
                              isOpen && 'rotate-90',
                            )}
                          />
                        </button>
                      </td>
                      <td className={cx(td, 'whitespace-nowrap text-xs')}>
                        {formatDateTime(r.start)}
                      </td>
                      <td className={cx(td, 'font-mono text-xs')}>
                        <bdi dir="ltr">
                          {r.src_ip ? (
                            <FilterValue terms={[['src_ip', r.src_ip]]} testId="rec-src">
                              {addressLabel(r.src_ip, r.src_name)}
                            </FilterValue>
                          ) : (
                            '—'
                          )}
                        </bdi>
                      </td>
                      <td className={cx(td, 'font-mono text-xs')}>
                        <bdi dir="ltr">
                          {r.dst_ip ? (
                            <FilterValue terms={[['dst_ip', r.dst_ip]]} testId="rec-dst">
                              {addressLabel(r.dst_ip, r.dst_name)}
                            </FilterValue>
                          ) : (
                            '—'
                          )}
                        </bdi>
                      </td>
                      <td className={cx(td, 'whitespace-nowrap font-mono text-xs')}>
                        <bdi dir="ltr">
                          <FilterValue
                            terms={[['src_port', String(r.src_port)]]}
                            testId="rec-sport"
                          >
                            {r.src_port}
                          </FilterValue>
                          {' → '}
                          <FilterValue
                            terms={[['dst_port', String(r.dst_port)]]}
                            testId="rec-dport"
                          >
                            {r.dst_port}
                          </FilterValue>
                        </bdi>
                      </td>
                      <td className={cx(td, 'text-xs')}>
                        <FilterValue terms={[['protocol', r.protocol_name ?? String(r.protocol)]]}>
                          {r.protocol_name ?? r.protocol}
                        </FilterValue>
                      </td>
                      <td className={cx(td, 'text-xs')}>
                        {r.action ? (
                          <FilterValue
                            terms={[['action', ACTION_VALUE[r.action]]]}
                            testId="rec-action"
                          >
                            <span
                              className={r.action === 'reject' ? 'text-status-down' : undefined}
                            >
                              {ACTION_VALUE[r.action]}
                            </span>
                          </FilterValue>
                        ) : (
                          '—'
                        )}
                      </td>
                      <td className={cx(td, 'text-end tabular-nums')}>{formatCount(r.packets)}</td>
                      <td className={cx(td, 'text-end tabular-nums')}>
                        <bdi dir="ltr">{formatBytes(r.bytes)}</bdi>
                      </td>
                    </tr>
                    {isOpen && (
                      <tr data-record-detail={r.id}>
                        <td />
                        <td className={cx(td, 'bg-surface-sunken')} colSpan={8}>
                          <Detail r={r} />
                        </td>
                      </tr>
                    )}
                  </Fragment>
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
