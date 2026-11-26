// [grouping] Alerts → Device incidents (release 1.8.0): every grouping decision, newest first, with
// state / situation, filters (state, group, one device) and live updates (WS device_incident.updated
// invalidates the list). Viewers see everything; nothing here changes data.
import { keepPreviousData, useQuery } from '@tanstack/react-query';
import { Link, useSearchParams } from 'react-router';
import { useTranslation } from 'react-i18next';
import { endpoints, qk, type DeviceIncidentQuery } from '../api/endpoints';
import type { DeviceIncident } from '../api/types';
import { IncidentKindTag, IncidentStateTag } from '../components/grouping/IncidentBits';
import { isolate } from '../components/InheritedOverride';
import { CheckIcon } from '../components/icons';
import { FilterChips } from '../components/kit';
import {
  ColumnsMenu,
  DataTable,
  labelOf,
  useDataTable,
  type DataColumn,
} from '../components/kitTable';
import { Pagination } from '../components/Pagination';
import { Card, Empty, ErrorBox, Field, Loading, PageHeader, Select } from '../components/ui';
import { useTree } from '../hooks/queries';
import { formatDateTime, formatRelative, formatShortTime } from '../lib/format';
import { bidiTime, isCollecting } from '../lib/grouping';
import { flattenGroups } from '../lib/tree';

const PAGE_SIZE = 50;
const STATES = ['active', 'closed', 'all'] as const;
type StateFilter = (typeof STATES)[number];

export function DeviceIncidentsPage() {
  const { t } = useTranslation();
  const tree = useTree();
  const [params, setParams] = useSearchParams();
  const state: StateFilter = STATES.includes(params.get('state') as StateFilter)
    ? (params.get('state') as StateFilter)
    : 'all';
  const num = (k: string) =>
    /^\d+$/.test(params.get(k) ?? '') ? Number(params.get(k)) : undefined;
  const page = Math.max(1, num('page') ?? 1);
  const query: DeviceIncidentQuery = {
    state,
    group_id: num('group_id'),
    device_id: num('device_id'),
    page,
    page_size: PAGE_SIZE,
  };
  const q = useQuery({
    queryKey: qk.deviceIncidents(query),
    queryFn: () => endpoints.deviceIncidents(query),
    placeholderData: keepPreviousData,
  });
  const set = (k: string, v: string) => {
    const next = new URLSearchParams(params);
    if (v) next.set(k, v);
    else next.delete(k);
    if (k !== 'page') next.delete('page');
    setParams(next, { replace: true });
  };

  const cols: DataColumn<DeviceIncident>[] = [
    {
      id: 'id',
      label: t('di.col.id'),
      width: 96,
      cell: (i) => (
        <Link
          to={`/device-incidents/${i.id}`}
          className="num font-medium text-accent-ink hover:underline"
          data-testid="incident-link"
        >
          {t('di.number', { id: i.id })}
        </Link>
      ),
    },
    {
      id: 'device',
      label: t('di.col.device'),
      minWidth: 140,
      title: (i) => i.device_name,
      cell: (i) => (
        <Link to={`/devices/${i.device_id}`} className="text-ink hover:underline">
          <bdi dir="ltr" className="font-display">
            {i.device_name}
          </bdi>
        </Link>
      ),
    },
    {
      id: 'group',
      label: t('di.col.group'),
      width: 140,
      title: (i) => i.group_name,
      cell: (i) => <bdi dir="auto">{i.group_name}</bdi>,
    },
    {
      id: 'state',
      label: t('di.col.state'),
      width: 190,
      cell: (i) => (
        <span className="inline-flex flex-wrap items-center gap-1">
          <IncidentStateTag state={i.state} closeReason={i.close_reason} />
          {i.close_reason && (
            <span className="text-xs text-ink-muted">{t(`di.closeReason.${i.close_reason}`)}</span>
          )}
        </span>
      ),
      wrap: true,
    },
    {
      id: 'kind',
      label: t('di.col.kind'),
      width: 170,
      cell: (i) => <IncidentKindTag kind={i.kind} />,
    },
    {
      id: 'sensors',
      label: t('di.col.sensors'),
      width: 150,
      // while collecting nothing is listed yet (member_count counts listed members only)
      cell: (i) => (
        <span className="num" data-testid="incident-sensors">
          {isCollecting(i.state)
            ? '—'
            : t('di.sensorsCount', { failing: i.failing_count, count: i.member_count })}
        </span>
      ),
    },
    {
      id: 'opened',
      label: t('di.col.opened'),
      width: 130,
      title: (i) => formatDateTime(i.opened_at),
      cell: (i) => formatRelative(i.opened_at),
    },
    {
      id: 'notified',
      label: t('di.col.notified'),
      width: 150,
      title: (i) => formatDateTime(i.notified_at ?? i.decide_at),
      cell: (i) =>
        i.notified_at ? (
          formatShortTime(i.notified_at)
        ) : isCollecting(i.state) && i.decide_at ? (
          <span className="text-accent-ink">
            {t('di.collecting', { time: bidiTime(formatShortTime(i.decide_at)) })}
          </span>
        ) : (
          '—'
        ),
      wrap: true,
    },
    {
      id: 'ack',
      label: t('di.col.ack'),
      width: 130,
      title: (i) => i.acknowledgement?.comment || undefined,
      cell: (i) =>
        i.acknowledgement ? (
          <span className="inline-flex items-center gap-1 text-ack" data-testid="incident-acked">
            <CheckIcon size={13} />
            <bdi dir="auto">{i.acknowledgement.by ?? t('ack.unknownUser')}</bdi>
          </span>
        ) : (
          '—'
        ),
    },
  ];
  const layout = useDataTable('device-incidents', cols);
  const deviceName =
    query.device_id !== undefined
      ? (q.data?.items.find((i) => i.device_id === query.device_id)?.device_name ??
        `#${query.device_id}`)
      : null;

  return (
    <div>
      <PageHeader title={t('di.title')} subtitle={t('di.subtitle')} />
      <div className="mb-[18px] flex flex-wrap items-end gap-3">
        <FilterChips
          label={t('di.filter.state')}
          testId="incident-filter-state"
          value={state}
          onChange={(v) => set('state', v === 'all' ? '' : v)}
          options={STATES.map((s) => ({ value: s, label: t(`di.filter.${s}`) }))}
        />
        <Field label={t('di.filter.group')} className="ms-auto min-w-[12rem]">
          <Select
            value={params.get('group_id') ?? ''}
            onChange={(e) => set('group_id', e.target.value)}
            data-testid="incident-filter-group"
          >
            <option value="">{t('common.all')}</option>
            {flattenGroups(tree.data?.groups ?? []).map(({ group, depth }) => (
              <option key={group.id} value={group.id}>
                {'  '.repeat(depth)}
                {group.name}
              </option>
            ))}
          </Select>
        </Field>
      </div>
      {deviceName && (
        <p className="mb-[18px] mt-0 flex flex-wrap items-center gap-2 rounded-lg bg-accent-soft px-4 py-2.5 text-[13.5px] text-ink">
          <span data-testid="incident-filter-device">
            {t('di.oneDevice', { name: isolate(deviceName) })}
          </span>
          <button
            type="button"
            onClick={() => set('device_id', '')}
            className="ms-auto font-medium text-accent-ink hover:underline"
          >
            {t('common.clearFilters')}
          </button>
        </p>
      )}
      <Card
        bodyClassName="p-0"
        actions={<ColumnsMenu layout={layout} labelOf={(id) => labelOf(cols, id)} />}
      >
        {q.isLoading && <Loading />}
        <ErrorBox error={q.error} className="m-3" />
        {q.data && !q.data.items.length && <Empty>{t('di.none')}</Empty>}
        {q.data && q.data.items.length > 0 && (
          <DataTable
            layout={layout}
            columns={layout.columns}
            rows={q.data.items}
            rowKey={(i) => i.id}
            testId="device-incidents"
            cardsWhenNarrow
          />
        )}
        {q.data && q.data.total > PAGE_SIZE && (
          <Pagination
            page={q.data.page}
            pageSize={q.data.page_size}
            total={q.data.total}
            onPage={(p) => set('page', String(p))}
          />
        )}
      </Card>
    </div>
  );
}
