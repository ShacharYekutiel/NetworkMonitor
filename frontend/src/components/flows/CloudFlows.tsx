// [1.10.0] Flows page, cloud scope (architecture § 15.2.15): VPC Flow Logs in the existing views
// with Group by, the Breakdown card, ENI interface traffic, the flow-only note and the degradation
// banner. Device and cloud data never mix (api.md: `scope=cloud` answers carry VPC flow logs only).
// [1.10.0 search] (§ 15.2.29) On the Top tab the ONE search bar (FlowSearchBar) replaces the
// cascading account / region / VPC / subnet / ENI / source selects and applies to the whole page
// (chart, talkers, applications, conversations, breakdown and the records table); every table value
// adds itself to the search. The state is in the page URL (shareable). The Interfaces tab keeps the
// selects (api.md: `/api/flows/interfaces` is unchanged).
import { useMemo, useState } from 'react';
import { keepPreviousData, useQuery } from '@tanstack/react-query';
import { Link } from 'react-router';
import { useTranslation } from 'react-i18next';
import { endpointsFlowLogs, qkFlowLogs } from '../../api/endpointsFlowLogs';
import type {
  CloudAction,
  CloudBreakdown,
  CloudBreakdownItem,
  CloudEntityKind,
  CloudFlowQuery,
  CloudGroup,
  CloudTopItem,
  FilterCoarse,
  FlowDegraded,
  FlowNames,
  FlowsCloudPref,
} from '../../api/types';
import { CLOUD_ACTIONS, CLOUD_BREAKDOWNS, CLOUD_GROUPS } from '../../api/types';
import { useAuth } from '../../hooks/auth';
import { useAccountPref } from '../../hooks/prefs';
import { formatDateTime } from '../../lib/format';
import {
  CONVERSATION_MAX_RANGE_MS,
  formatBits,
  formatBytes,
  formatCount,
  formatShare,
  mirroredSeries,
  peakRate,
} from '../../lib/flows';
import {
  addTerms,
  FLOW_RANGES,
  fromLocalInput,
  hasActionTerm,
  toLocalInput,
  type FlowRangeKey,
  type FlowUrl,
  type PickTerm,
} from '../../lib/flowFilter';
import { ExportButton } from '../operations/ExportButton';
import { FilterPickProvider, FilterValue } from './FilterValue';
import { FlowExposure } from './FlowExposure';
import { FlowLimitsPanel } from './FlowLimitsPanel';
import { FlowRecordsTable } from './FlowRecordsTable';
import { FlowRequestsReplies, RrHint } from './FlowRequestsReplies';
import { CopyLinkButton, SavedFiltersButton } from './FlowSavedFilters';
import { FlowSearchBar } from './FlowSearchBar';
import {
  cloudItemLabel,
  entityLabel,
  FLOWS_CLOUD_DEFAULT,
  formatLag,
  normalizeFlowsCloud,
  setCloudFilter,
  type CloudFilters,
  statusRange,
} from '../../lib/flowLogs';
import { HealthChip, useReasonText } from '../aws/FlowLogParts';
import { Banner } from '../kit';
import {
  Button,
  Card,
  cx,
  Empty,
  ErrorBox,
  Field,
  Loading,
  SegmentedControl,
  Select,
  Table,
  td,
  th,
} from '../ui';
import { EChart } from './EChart';
import { BigStat, TopCard, TrafficBars } from './FlowParts';

/** [prefs] `flows_cloud`: scope, action, group, breakdown_by (restored on load). */
export function useFlowsCloudPref() {
  return useAccountPref<FlowsCloudPref>('flows_cloud', FLOWS_CLOUD_DEFAULT, {
    normalize: normalizeFlowsCloud,
  });
}

/**
 * The source switch (owner decision): shown only when both `flows` and `cloud_traffic` are ON;
 * it offers only the sources whose feature is ON.
 */
export function FlowScopeSwitch({
  value,
  onChange,
}: {
  value: 'device' | 'cloud';
  onChange: (v: 'device' | 'cloud') => void;
}) {
  const { t } = useTranslation();
  return (
    <div data-testid="flows-scope">
      <SegmentedControl
        label={t('awsFlow.page.scope')}
        size="sm"
        value={value}
        onChange={onChange}
        options={[
          { value: 'device', label: t('awsFlow.page.scopeDevice') },
          { value: 'cloud', label: t('awsFlow.page.scopeCloud') },
        ]}
      />
    </div>
  );
}

export const CLOUD_TABS = ['top', 'interfaces', 'status'] as const;
/** [1.10.0 search, exposure] the tabs while the Internet exposure view is ON */
export const CLOUD_TABS_EXPOSURE = ['top', 'exposure', 'interfaces', 'status'] as const;
export type CloudTab = (typeof CLOUD_TABS_EXPOSURE)[number];

type Range = { since: string; until: string };

function EntitySelect({
  kind,
  label,
  value,
  parents,
  onChange,
}: {
  kind: CloudEntityKind;
  label: string;
  value: string;
  parents: CloudFilters;
  onChange: (v: string) => void;
}) {
  const { t } = useTranslation();
  const [search, setSearch] = useState('');
  const q = {
    kind,
    account_id: parents.account_id,
    region: parents.region,
    vpc_id: parents.vpc_id,
    subnet_id: parents.subnet_id,
    q: search.trim() || undefined,
    limit: 500,
  };
  const ents = useQuery({
    queryKey: qkFlowLogs.cloudEntities(q),
    queryFn: () => endpointsFlowLogs.cloudEntities(q),
    placeholderData: keepPreviousData,
  });
  const items = ents.data?.items ?? [];
  return (
    <Field label={label} className="min-w-[10rem] flex-1">
      {items.length >= 50 || search ? (
        <input
          className="mb-1 w-full rounded-md border border-line bg-surface px-2 py-1 text-xs"
          placeholder={t('awsFlow.filter.search')}
          value={search}
          onChange={(e) => setSearch(e.target.value)}
          dir="ltr"
          aria-label={t('awsFlow.filter.searchIn', { name: label })}
        />
      ) : null}
      <Select
        value={value}
        onChange={(e) => onChange(e.target.value)}
        data-testid={`cloud-filter-${kind}`}
      >
        <option value="">{t('awsFlow.filter.all')}</option>
        {value && !items.some((x) => x.id === value) && <option value={value}>{value}</option>}
        {items.map((x) => (
          <option key={x.id} value={x.id}>
            {kind === 'source' ? (x.name ?? x.id) : entityLabel(x)}
            {x.deleted ? ` (${t('awsFlow.filter.deleted')})` : ''}
          </option>
        ))}
      </Select>
    </Field>
  );
}

function FilterBar({
  filters,
  setFilters,
  action,
  setAction,
}: {
  filters: CloudFilters;
  setFilters: (f: CloudFilters) => void;
  action: FlowsCloudPref['action'];
  setAction: (a: FlowsCloudPref['action']) => void;
}) {
  const { t } = useTranslation();
  const sel = (k: keyof CloudFilters, v: string) =>
    setFilters(setCloudFilter(filters, k, k === 'source_id' ? (v ? Number(v) : undefined) : v));
  return (
    <Card bodyClassName="p-3">
      <div className="flex flex-wrap items-end gap-3" data-testid="cloud-filters">
        <EntitySelect
          kind="account"
          label={t('awsFlow.filter.account')}
          value={filters.account_id ?? ''}
          parents={{}}
          onChange={(v) => sel('account_id', v)}
        />
        <EntitySelect
          kind="region"
          label={t('awsFlow.filter.region')}
          value={filters.region ?? ''}
          parents={{ account_id: filters.account_id }}
          onChange={(v) => sel('region', v)}
        />
        <EntitySelect
          kind="vpc"
          label={t('awsFlow.filter.vpc')}
          value={filters.vpc_id ?? ''}
          parents={{ account_id: filters.account_id, region: filters.region }}
          onChange={(v) => sel('vpc_id', v)}
        />
        <EntitySelect
          kind="subnet"
          label={t('awsFlow.filter.subnet')}
          value={filters.subnet_id ?? ''}
          parents={{
            account_id: filters.account_id,
            region: filters.region,
            vpc_id: filters.vpc_id,
          }}
          onChange={(v) => sel('subnet_id', v)}
        />
        <EntitySelect
          kind="eni"
          label={t('awsFlow.filter.eni')}
          value={filters.eni_id ?? ''}
          parents={{
            account_id: filters.account_id,
            region: filters.region,
            vpc_id: filters.vpc_id,
            subnet_id: filters.subnet_id,
          }}
          onChange={(v) => sel('eni_id', v)}
        />
        <EntitySelect
          kind="source"
          label={t('awsFlow.filter.source')}
          value={filters.source_id !== undefined ? String(filters.source_id) : ''}
          parents={{}}
          onChange={(v) => sel('source_id', v)}
        />
        <div data-testid="cloud-action">
          <span className="mb-1.5 block text-[13.5px] text-ink-muted">
            {t('awsFlow.filter.action')}
          </span>
          <SegmentedControl
            label={t('awsFlow.filter.action')}
            size="sm"
            value={action}
            onChange={setAction}
            options={CLOUD_ACTIONS.map((a) => ({ value: a, label: t(`awsFlow.action.${a}`) }))}
          />
        </div>
      </div>
    </Card>
  );
}

/** The degradation banner and the flow-only note (cloud scope; the approximate hint is the top view's). */
function CloudNotices({
  degraded,
  names,
}: {
  degraded: FlowDegraded[];
  names: FlowNames | undefined;
}) {
  const { t } = useTranslation();
  const reasonText = useReasonText();
  const { isAdmin } = useAuth();
  return (
    <>
      {degraded.length > 0 && (
        <Banner
          tone="warn"
          title={t('awsFlow.degraded.title')}
          actions={
            isAdmin ? (
              <Link
                to="/settings?tab=cloud"
                className="text-sm font-medium text-accent-ink hover:underline"
              >
                {t('awsFlow.degraded.openSources')}
              </Link>
            ) : undefined
          }
        >
          <span className="block" data-testid="cloud-degraded">
            {degraded.map((d, i) => (
              <span key={`${d.source_id}-${d.code}-${i}`} className="block" data-code={d.code}>
                {d.count === null
                  ? // a health reason of the source (limit:<setting>, failed_objects:<code>, …): the
                    // same words as on Settings › AWS, never the raw code
                    t('awsFlow.degraded.reason', {
                      source: d.source_name,
                      reason: reasonText(d.code),
                    })
                  : t([`awsFlow.degraded.code.${d.code}`, 'awsFlow.degraded.code.other'], {
                      count: d.count,
                      n: formatCount(d.count),
                      source: d.source_name,
                      code: d.code,
                    })}
                {d.setting && (
                  <>
                    {' '}
                    {t('awsFlow.degraded.raise')}{' '}
                    <bdi dir="ltr" className="font-mono text-xs">
                      {d.setting}
                    </bdi>
                  </>
                )}
              </span>
            ))}
          </span>
        </Banner>
      )}
      {names === 'ids' && (
        <Banner tone="neutral" title={t('awsFlow.page.flowOnly')}>
          <span data-testid="flow-only-note">
            {isAdmin && (
              <Link
                to="/settings?tab=features"
                className="font-medium text-accent-ink hover:underline"
              >
                {t('awsFlow.page.openFeatures')}
              </Link>
            )}
          </span>
        </Banner>
      )}
      {names === 'partial' && (
        <p className="text-xs text-ink-muted" data-testid="names-partial">
          {t('awsFlow.page.namesPartial')}
        </p>
      )}
    </>
  );
}

/** [1.10.0 search] The filter term a breakdown row adds when clicked (ids; the chip shows the name). */
export function breakdownTerm(by: FlowsCloudPref['breakdown_by'], key: string): PickTerm | null {
  switch (by) {
    case 'vpc':
      return ['vpc', key];
    case 'subnet':
      return ['subnet', key];
    case 'eni':
      return ['eni', key];
    case 'account':
      return ['account', key];
    case 'action':
      return key === 'accept' || key === 'reject' ? ['action', key.toUpperCase()] : null;
  }
}

const breakdownLabel = (x: CloudBreakdownItem) =>
  x.name && x.name !== x.label ? `${x.name} (${x.label})` : x.label;

function BreakdownCard({
  q,
  by,
  setBy,
  termOf,
  onPick,
}: {
  q: { isLoading: boolean; error: unknown; data?: CloudBreakdown };
  by: FlowsCloudPref['breakdown_by'];
  setBy: (b: FlowsCloudPref['breakdown_by']) => void;
  termOf: (x: CloudBreakdownItem) => readonly PickTerm[] | null;
  onPick: (x: CloudBreakdownItem, exclude: boolean) => void;
}) {
  const { t } = useTranslation();
  const items = useMemo(() => q.data?.items ?? [], [q.data]);
  const sides = by === 'subnet' || by === 'eni';
  const option = useMemo(
    () => ({
      grid: { left: 8, right: 16, top: 30, bottom: 8, containLabel: true },
      legend: { top: 0 },
      tooltip: { trigger: 'axis', valueFormatter: (v: number) => formatBytes(v) },
      xAxis: { type: 'value', axisLabel: { formatter: (v: number) => formatBytes(v) } },
      yAxis: { type: 'category', inverse: true, data: items.map(breakdownLabel) },
      series: (sides
        ? [
            ['sent_bytes', t('awsFlow.breakdown.sent')],
            ['received_bytes', t('awsFlow.breakdown.received')],
          ]
        : [
            ['accept_bytes', t('awsFlow.breakdown.accepted')],
            ['reject_bytes', t('awsFlow.breakdown.rejected')],
          ]
      ).map(([k, name]) => ({
        name,
        type: 'bar',
        stack: 'b',
        data: items.map((x) => (x as unknown as Record<string, number | null>)[k] ?? 0),
      })),
    }),
    [items, sides, t],
  );
  return (
    <Card
      title={t('awsFlow.breakdown.title')}
      actions={
        <Select
          value={by}
          onChange={(e) => setBy(e.target.value as FlowsCloudPref['breakdown_by'])}
          className="w-auto text-[13px]"
          aria-label={t('awsFlow.breakdown.by')}
          data-testid="breakdown-by"
        >
          {CLOUD_BREAKDOWNS.map((b) => (
            <option key={b} value={b}>
              {t(`awsFlow.breakdown.byOpt.${b}`)}
            </option>
          ))}
        </Select>
      }
    >
      <div data-testid="cloud-breakdown">
        {q.isLoading && <Loading />}
        <ErrorBox error={q.error} />
        {q.data && !items.length && <Empty>{t('flows.noData')}</Empty>}
        {items.length > 0 && (
          <>
            <EChart
              option={option}
              className={items.length > 8 ? 'h-96' : 'h-64'}
              testId="chart-breakdown"
            />
            <Table>
              <thead>
                <tr>
                  <th className={th}>{t(`awsFlow.breakdown.byOpt.${by}`)}</th>
                  <th className={cx(th, 'text-end')}>{t('awsFlow.breakdown.accepted')}</th>
                  <th className={cx(th, 'text-end')}>{t('awsFlow.breakdown.rejected')}</th>
                  {sides && (
                    <>
                      <th className={cx(th, 'text-end')}>{t('awsFlow.breakdown.sent')}</th>
                      <th className={cx(th, 'text-end')}>{t('awsFlow.breakdown.received')}</th>
                    </>
                  )}
                  <th className={cx(th, 'text-end')}>{t('flows.share')}</th>
                </tr>
              </thead>
              <tbody>
                {items.map((x) => (
                  <tr
                    key={x.key}
                    data-breakdown={x.key}
                    className="cursor-pointer hover:bg-chip"
                    onClick={(e) => onPick(x, e.altKey)}
                    title={t('awsFlow.breakdown.pick')}
                  >
                    <td className={td}>
                      <bdi dir="ltr" className="font-mono text-xs">
                        <FilterValue terms={termOf(x)}>
                          {by === 'action'
                            ? t(`awsFlow.action.${x.key}`, { defaultValue: x.label })
                            : breakdownLabel(x)}
                        </FilterValue>
                      </bdi>
                    </td>
                    <td className={cx(td, 'text-end tabular-nums')}>
                      <bdi dir="ltr">{formatBytes(x.accept_bytes)}</bdi>
                    </td>
                    <td className={cx(td, 'text-end tabular-nums')}>
                      <bdi dir="ltr">{formatBytes(x.reject_bytes)}</bdi>
                    </td>
                    {sides && (
                      <>
                        <td className={cx(td, 'text-end tabular-nums')}>
                          <bdi dir="ltr">{formatBytes(x.sent_bytes)}</bdi>
                        </td>
                        <td className={cx(td, 'text-end tabular-nums')}>
                          <bdi dir="ltr">{formatBytes(x.received_bytes)}</bdi>
                        </td>
                      </>
                    )}
                    <td className={cx(td, 'text-end tabular-nums')}>{formatShare(x.share)}</td>
                  </tr>
                ))}
              </tbody>
            </Table>
          </>
        )}
      </div>
    </Card>
  );
}

/** [1.10.0 search] The filter terms of a talker (by the side shown and the grouping). */
export function talkerTerms(
  x: CloudTopItem,
  side: 'src' | 'dst' | 'both',
  group: CloudGroup,
): PickTerm[] | null {
  if (x.group_kind === 'internet' || x.group_kind === 'outside') return null;
  const ipField = side === 'src' ? 'src_ip' : side === 'dst' ? 'dst_ip' : 'ip';
  switch (group) {
    case 'ip':
      return [[ipField, x.ip ?? x.key]];
    case 'cidr':
      return x.key.includes('/') ? [[ipField, x.key]] : null;
    case 'eni':
      return [['eni', x.eni_id ?? x.key]];
    case 'subnet':
      return [['subnet', x.subnet_id ?? x.key]];
    case 'vpc':
      return [['vpc', x.vpc_id ?? x.key]];
  }
}

/** An application row: its port (and protocol); a conversation: both addresses. */
export function appTerms(x: CloudTopItem): PickTerm[] | null {
  if (x.port === undefined) return null;
  const out: PickTerm[] = [['port', String(x.port)]];
  if (x.protocol !== undefined) out.push(['protocol', String(x.protocol)]);
  return out;
}
export function conversationTerms(x: CloudTopItem): PickTerm[] | null {
  return x.src_ip && x.dst_ip
    ? [
        ['src_ip', x.src_ip],
        ['dst_ip', x.dst_ip],
      ]
    : null;
}

function CloudTopView({
  base,
  rangeMs,
  coarse,
  pref,
  setPref,
  pick,
  boundary,
  records,
}: {
  base: CloudFlowQuery;
  rangeMs: number;
  /** the filter's summary parameters (null: records basis) */
  coarse: FilterCoarse | null;
  pref: FlowsCloudPref;
  setPref: (p: Partial<FlowsCloudPref>) => void;
  pick: (terms: readonly PickTerm[], negated: boolean) => void;
  boundary: { at: string; label: string } | null;
  /** the records table (when a source stores records), between the chart and the tops */
  records?: React.ReactNode;
}) {
  const { t } = useTranslation();
  const [side, setSide] = useState<'src' | 'dst' | 'both'>('both');
  const ifLevel = !!(coarse?.subnet_id || coarse?.eni_id);
  const dayOk = rangeMs <= CONVERSATION_MAX_RANGE_MS;
  // subnet / ENI tops come from the conversation table (≤ 24 h, as phase 3)
  const topsOk = !ifLevel || dayOk;
  const tq = { ...base, side, group: pref.group };
  const talkers = useQuery({
    queryKey: qkFlowLogs.cloudTop('talkers', tq),
    queryFn: () => endpointsFlowLogs.topTalkers(tq),
    enabled: topsOk,
    placeholderData: keepPreviousData,
  });
  const apps = useQuery({
    queryKey: qkFlowLogs.cloudTop('apps', base),
    queryFn: () => endpointsFlowLogs.topApplications(base),
    enabled: topsOk,
    placeholderData: keepPreviousData,
  });
  const convOk = dayOk;
  const conv = useQuery({
    queryKey: qkFlowLogs.cloudTop('conversations', base),
    queryFn: () => endpointsFlowLogs.topConversations(base),
    enabled: convOk,
    placeholderData: keepPreviousData,
  });
  const sq = { ...base, split: 'none' as const };
  const series = useQuery({
    queryKey: qkFlowLogs.cloudSeries(sq),
    queryFn: () => endpointsFlowLogs.series(sq),
    placeholderData: keepPreviousData,
  });
  const breakQ = {
    since: base.since,
    until: base.until,
    filter: base.filter,
    action: base.action,
    by: pref.breakdown_by,
    limit: 20,
  };
  const breakdown = useQuery({
    queryKey: qkFlowLogs.cloudBreakdown(breakQ),
    queryFn: () => endpointsFlowLogs.cloudBreakdown(breakQ),
    placeholderData: keepPreviousData,
  });
  const approximate = [talkers.data, apps.data, conv.data, series.data, breakdown.data].some(
    (x) => x?.approximate,
  );
  const labelOf = (x: CloudTopItem) => cloudItemLabel(x, t);
  const convExtra = (x: CloudTopItem) =>
    x.in_eni || x.out_eni ? (
      <span className="text-xs text-ink-muted" dir="ltr" data-testid="conv-enis">
        {x.in_eni ?? '—'} → {x.out_eni ?? '—'}
      </span>
    ) : null;
  const unavailable = { isLoading: false, error: null };
  // the answer's own clipped start wins over the status' boundary
  const clippedAt = series.data?.clipped ? series.data.records_since : null;
  const bound = clippedAt && boundary ? { ...boundary, at: clippedAt } : boundary;
  return (
    <div className="space-y-6">
      {approximate && (
        <Banner tone="info" title={t('awsFlow.page.approximate')} className="text-sm" />
      )}
      <section
        className="rounded-xl bg-surface px-[22px] py-5 shadow-card"
        aria-label={t('flows.overTime')}
      >
        <div className="flex flex-wrap gap-10">
          <BigStat label={t('flows.peakIn')} text={formatBits(peakRate(series.data, 'in'))} />
          <BigStat
            label={t('flows.volume')}
            text={formatBytes(
              breakdown.data?.total_bytes ??
                apps.data?.total_bytes ??
                talkers.data?.total_bytes ??
                0,
            )}
          />
        </div>
        <ErrorBox error={series.error} />
        {series.data && <TrafficBars series={series.data} boundary={bound} />}
      </section>
      {records}
      {!topsOk && (
        <p className="text-sm text-ink-muted" data-testid="cloud-if-range">
          {t('awsFlow.page.ifRange')}
        </p>
      )}
      <div className="grid grid-cols-1 items-start gap-4 xl:grid-cols-3">
        <TopCard<CloudTopItem>
          title={t('flows.topTalkers')}
          q={topsOk ? talkers : unavailable}
          kind="talkers"
          testId="chart-talkers"
          labelOf={labelOf}
          pickOf={(x) => talkerTerms(x, side, pref.group)}
          actions={
            <>
              <Select
                value={pref.group}
                onChange={(e) => setPref({ group: e.target.value as CloudGroup })}
                className="w-auto text-[13px]"
                aria-label={t('awsFlow.group.label')}
                data-testid="cloud-group"
              >
                {CLOUD_GROUPS.map((g) => (
                  <option key={g} value={g}>
                    {t(`awsFlow.group.${g}`)}
                  </option>
                ))}
              </Select>
              <Select
                value={side}
                onChange={(e) => setSide(e.target.value as 'src' | 'dst' | 'both')}
                className="w-auto text-[13px]"
                aria-label={t('flows.side')}
              >
                {(['both', 'src', 'dst'] as const).map((s) => (
                  <option key={s} value={s}>
                    {t(`flows.sides.${s}`)}
                  </option>
                ))}
              </Select>
            </>
          }
        />
        <TopCard<CloudTopItem>
          title={t('flows.topApps')}
          q={topsOk ? apps : unavailable}
          kind="apps"
          testId="chart-apps"
          pickOf={appTerms}
        />
        <TopCard<CloudTopItem>
          title={t('flows.topConversations')}
          q={convOk ? conv : unavailable}
          kind="conversations"
          testId="top-conversations"
          extra={convExtra}
          pickOf={conversationTerms}
        >
          {!convOk && (
            <p className="m-0 py-3 text-sm text-ink-muted">{t('flows.conversationsRange')}</p>
          )}
        </TopCard>
      </div>
      <BreakdownCard
        q={breakdown}
        by={pref.breakdown_by}
        setBy={(b) => setPref({ breakdown_by: b })}
        termOf={(x) => {
          const r = breakdownTerm(pref.breakdown_by, x.key);
          return r ? [r] : null;
        }}
        onPick={(x, exclude) => {
          const r = breakdownTerm(pref.breakdown_by, x.key);
          if (r) pick([r], exclude);
        }}
      />
    </div>
  );
}

function CloudInterfacesView({
  base,
  filters,
  setFilters,
}: {
  base: CloudFlowQuery;
  filters: CloudFilters;
  setFilters: (f: CloudFilters) => void;
}) {
  const { t } = useTranslation();
  const [split, setSplit] = useState<'none' | 'app' | 'host'>('none');
  const eni = filters.eni_id;
  const eq = {
    kind: 'eni' as const,
    account_id: filters.account_id,
    region: filters.region,
    vpc_id: filters.vpc_id,
    subnet_id: filters.subnet_id,
    limit: 100,
  };
  const enis = useQuery({
    queryKey: qkFlowLogs.cloudEntities(eq),
    queryFn: () => endpointsFlowLogs.cloudEntities(eq),
    enabled: !eni,
  });
  const sq = { ...base, split };
  const series = useQuery({
    queryKey: qkFlowLogs.cloudSeries(sq),
    queryFn: () => endpointsFlowLogs.series(sq),
    enabled: !!eni,
    placeholderData: keepPreviousData,
  });
  const option = useMemo(() => {
    const lines = mirroredSeries(series.data);
    return {
      grid: { left: 8, right: 16, top: 36, bottom: 40, containLabel: true },
      legend: { type: 'scroll', top: 0 },
      tooltip: { trigger: 'axis', valueFormatter: (v: number) => formatBits(Math.abs(v)) },
      dataZoom: [{ type: 'inside' }, { type: 'slider', height: 18, bottom: 6 }],
      xAxis: { type: 'time' },
      yAxis: { type: 'value', axisLabel: { formatter: (v: number) => formatBits(Math.abs(v)) } },
      series: lines.map((l) => ({
        // in = sent by the ENI, out = received by the ENI (api.md)
        name: `${l.name} (${t(`awsFlow.eniDir.${l.direction}`)})`,
        type: 'line',
        stack: l.direction,
        areaStyle: { opacity: 0.6 },
        showSymbol: false,
        lineStyle: { width: 1 },
        data: l.data,
      })),
    };
  }, [series.data, t]);
  if (!eni)
    return (
      <Card title={t('awsFlow.page.pickEni')}>
        {enis.isLoading && <Loading />}
        <ErrorBox error={enis.error} />
        {enis.data && !enis.data.items.length && <Empty>{t('flows.noData')}</Empty>}
        <ul className="divide-y divide-line" data-testid="cloud-eni-list">
          {enis.data?.items.map((x) => (
            <li key={x.id}>
              <button
                type="button"
                className="w-full py-2 text-start text-sm hover:underline"
                onClick={() => setFilters(setCloudFilter(filters, 'eni_id', x.id))}
              >
                <bdi dir="ltr">{entityLabel(x)}</bdi>
              </button>
            </li>
          ))}
        </ul>
      </Card>
    );
  return (
    <div className="space-y-4">
      <Card bodyClassName="p-3">
        <Field label={t('flows.split')} className="w-44">
          <Select value={split} onChange={(e) => setSplit(e.target.value as typeof split)}>
            {(['none', 'app', 'host'] as const).map((s) => (
              <option key={s} value={s}>
                {t(`flows.splits.${s}`)}
              </option>
            ))}
          </Select>
        </Field>
      </Card>
      <ErrorBox error={series.error} />
      {series.data && (
        <Card
          title={
            <bdi dir="ltr">
              {series.data.interface?.name || series.data.interface?.eni_id || eni}
            </bdi>
          }
          actions={
            <span className="text-xs text-ink-muted">
              {t('awsFlow.page.eniPeak', {
                in: formatBits(peakRate(series.data, 'in')),
                out: formatBits(peakRate(series.data, 'out')),
              })}
            </span>
          }
        >
          <EChart option={option} className="h-96" testId="chart-eni" />
          <p className="mt-1 text-xs text-ink-muted">{t('awsFlow.page.eniMirror')}</p>
        </Card>
      )}
    </div>
  );
}

function CloudStatusView({ range }: { range: Range }) {
  const { t } = useTranslation();
  const q = useQuery({
    queryKey: qkFlowLogs.cloudStatus(statusRange(range)),
    queryFn: () => endpointsFlowLogs.cloudStatus(statusRange(range)),
    refetchInterval: 30_000,
  });
  const s = q.data;
  return (
    <div className="space-y-4">
      {q.isLoading && <Loading />}
      <ErrorBox error={q.error} />
      {s && (
        <>
          <Card bodyClassName="p-3">
            <div className="text-xs text-ink-muted">{t('flows.st.rate')}</div>
            <div className="text-lg font-semibold tabular-nums">
              <bdi dir="ltr">
                {formatCount(s.records_per_s)} / {formatCount(s.budget_per_s)}
              </bdi>
            </div>
          </Card>
          <Card title={t('awsFlow.page.sources')} bodyClassName="p-0">
            {!s.sources.length && <Empty>{t('awsFlow.sources.empty')}</Empty>}
            {s.sources.length > 0 && (
              <Table>
                <thead>
                  <tr>
                    <th className={th}>{t('awsFlow.col.name')}</th>
                    <th className={th}>{t('awsFlow.col.health')}</th>
                    <th className={cx(th, 'text-end')}>{t('awsFlow.col.lag')}</th>
                    <th className={cx(th, 'text-end')}>{t('awsFlow.col.records')}</th>
                    <th className={th}>{t('awsFlow.col.lastPoll')}</th>
                  </tr>
                </thead>
                <tbody>
                  {s.sources.map((x) => (
                    <tr key={x.id} data-source={x.name}>
                      <td className={td}>
                        <span className="font-medium">{x.name}</span>
                        <span className="block text-xs text-ink-muted">
                          {t(`awsFlow.destination.${x.destination}`)}
                        </span>
                      </td>
                      <td className={td}>
                        <HealthChip health={x.health} reasons={x.health_reasons} />
                      </td>
                      <td className={cx(td, 'text-end tabular-nums')}>
                        <bdi dir="ltr">{formatLag(x.lag_s)}</bdi>
                      </td>
                      <td className={cx(td, 'text-end tabular-nums')}>
                        {x.records_last_poll === null ? '—' : formatCount(x.records_last_poll)}
                      </td>
                      <td className={cx(td, 'text-xs')}>
                        {x.last_poll ? formatDateTime(x.last_poll) : '—'}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </Table>
            )}
          </Card>
        </>
      )}
    </div>
  );
}

/**
 * [1.10.0 search] The range of the cloud scope: today's presets plus Custom (since / until), in the
 * page URL (`range`, `since`, `until`).
 */
export function CloudRangeControl({
  url,
  setUrl,
}: {
  url: FlowUrl;
  setUrl: (patch: Partial<FlowUrl>) => void;
}) {
  const { t } = useTranslation();
  const value: FlowRangeKey = url.range ?? '1h';
  const [custom, setCustom] = useState<{ since: string; until: string } | null>(null);
  const showCustom = value === 'custom' || custom !== null;
  const draft = custom ?? { since: toLocalInput(url.since), until: toLocalInput(url.until) };
  const since = fromLocalInput(draft.since);
  const until = fromLocalInput(draft.until);
  const bad = !since || !until || since >= until;
  return (
    <div className="flex flex-wrap items-center gap-2" data-testid="cloud-range">
      <SegmentedControl
        label={t('flows.range')}
        size="sm"
        value={showCustom ? 'custom' : value}
        onChange={(v) => {
          if (v === 'custom') {
            const now = Date.now();
            setCustom({
              since: draft.since || toLocalInput(new Date(now - 3_600_000).toISOString()),
              until: draft.until || toLocalInput(new Date(now).toISOString()),
            });
            return;
          }
          setCustom(null);
          setUrl({ range: v === '1h' ? null : v, since: null, until: null, sym: false });
        }}
        options={FLOW_RANGES.map((x) => ({
          value: x,
          label: x === 'custom' ? t('awsFlow.search.custom') : t(`flows.preset.${x}`),
        }))}
      />
      {showCustom && (
        <form
          className="flex flex-wrap items-center gap-2"
          onSubmit={(e) => {
            e.preventDefault();
            if (bad) return;
            setUrl({ range: 'custom', since, until });
            setCustom(null);
          }}
          data-testid="cloud-range-custom"
        >
          <label className="inline-flex items-center gap-1 text-xs text-ink-muted">
            {t('awsFlow.search.from')}
            <input
              type="datetime-local"
              className="h-8 rounded-md border border-line bg-surface px-2 text-xs text-ink"
              value={draft.since}
              onChange={(e) => setCustom({ ...draft, since: e.target.value })}
              data-testid="range-since"
            />
          </label>
          <label className="inline-flex items-center gap-1 text-xs text-ink-muted">
            {t('awsFlow.search.to')}
            <input
              type="datetime-local"
              className="h-8 rounded-md border border-line bg-surface px-2 text-xs text-ink"
              value={draft.until}
              onChange={(e) => setCustom({ ...draft, until: e.target.value })}
              data-testid="range-until"
            />
          </label>
          <Button type="submit" size="sm" disabled={bad} data-testid="range-apply">
            {t('awsFlow.search.applyRange')}
          </Button>
        </form>
      )}
    </div>
  );
}

/** The cloud scope of the Flows page (below the tab bar). */
export function CloudFlowsView({
  tab,
  range,
  url,
  setUrl,
  search,
  pref,
  setPref,
}: {
  tab: CloudTab;
  range: Range & { ms: number };
  /** [1.10.0 search] the search state of the page URL */
  url: FlowUrl;
  setUrl: (patch: Partial<FlowUrl>) => void;
  /** the page URL's query (Copy link) */
  search: string;
  pref: FlowsCloudPref;
  setPref: (p: Partial<FlowsCloudPref>) => void;
}) {
  const { t } = useTranslation();
  const [filters, setFilters] = useState<CloudFilters>({});
  const [limitsOpen, setLimitsOpen] = useState(false);
  const status = useQuery({
    queryKey: qkFlowLogs.cloudStatus(statusRange(range)),
    queryFn: () => endpointsFlowLogs.cloudStatus(statusRange(range)),
    placeholderData: keepPreviousData,
  });
  const top = tab === 'top';
  const q = top ? url.q.trim() : '';
  const info = useQuery({
    queryKey: qkFlowLogs.filterCheck(q),
    queryFn: () => endpointsFlowLogs.filterCheck(q),
    enabled: !!q,
    staleTime: 30_000,
    retry: false,
  });
  const fi = q && info.data?.expr === q ? info.data : undefined;
  const sources = status.data?.sources ?? [];
  const storing = sources.some((s) => s.raw_store);
  const recStatus = useQuery({
    queryKey: qkFlowLogs.recordsStatus,
    queryFn: endpointsFlowLogs.recordsStatus,
    enabled: top && storing,
    staleTime: 60_000,
  });
  // the URL's action wins (a shared link); an `action` term in the expression sends `all`
  const actionPinned = !!q && hasActionTerm(q);
  const chosenAction = url.action ?? pref.action;
  const action = actionPinned ? 'all' : chosenAction;
  const setAction = (a: CloudAction) => {
    setPref({ action: a });
    setUrl({ action: a });
  };
  const apply = (expr: string) => setUrl({ q: expr, sym: false });
  const pick = (terms: readonly PickTerm[], negated: boolean) =>
    apply(addTerms(url.q.trim(), fi, terms, negated));
  const ready = !q || !!fi;
  const recordsBasis = !!fi && !fi.empty && fi.coarse === null;
  const legacy = top ? {} : filters;
  const base: CloudFlowQuery = {
    scope: 'cloud',
    since: range.since,
    until: range.until,
    ...legacy,
    action,
    limit: 10,
    ...(q ? { filter: q } : {}),
  };
  // the banner: the counters of the sources in scope that touch the range
  const degraded = (status.data?.degraded ?? []).filter(
    (d) => legacy.source_id === undefined || d.source_id === legacy.source_id,
  );
  const rs = recStatus.data;
  const beyond = recordsBasis && rs && Date.parse(range.since) < Date.parse(rs.boundary);
  const boundary =
    recordsBasis && rs
      ? {
          at: rs.boundary,
          label: t('awsFlow.search.recordsFrom', { time: formatDateTime(rs.boundary) }),
        }
      : null;
  const notSearched = sources.filter((s) => !s.raw_store).map((s) => s.name);
  const scrollTo = (id: string) =>
    setTimeout(() => document.getElementById(id)?.scrollIntoView?.({ block: 'nearest' }), 0);
  const openLimits = () => {
    setLimitsOpen(true);
    scrollTo('flow-limits');
  };
  // [1.10.0 search] C: a window of the requests-vs-replies chart → its records (both directions)
  const openWindow = (w: { start: string; end: string }) => {
    setUrl({ range: 'custom', since: w.start, until: w.end, sym: true });
    scrollTo('flow-records-anchor');
  };
  return (
    <div className="space-y-4" data-testid="flows-cloud">
      {tab === 'interfaces' && (
        <FilterBar
          filters={filters}
          setFilters={setFilters}
          action={chosenAction}
          setAction={setAction}
        />
      )}
      {top && (
        <FlowSearchBar
          q={q}
          info={fi}
          infoError={q ? info.error : null}
          onApply={apply}
          actions={
            <>
              <div data-testid="cloud-action" className="flex items-center gap-2">
                <SegmentedControl
                  label={t('awsFlow.filter.action')}
                  size="sm"
                  value={action}
                  onChange={(a) => {
                    if (!actionPinned) setAction(a);
                  }}
                  options={CLOUD_ACTIONS.map((a) => ({
                    value: a,
                    label: t(`awsFlow.action.${a}`),
                  }))}
                />
              </div>
              <SavedFiltersButton q={q} onApply={apply} />
              <CopyLinkButton search={search} />
              {storing && (
                <ExportButton
                  kind="export.flow_records_csv"
                  size="sm"
                  label={t('awsFlow.search.exportCsv')}
                  params={{
                    filter: q,
                    since: range.since,
                    until: range.until,
                    action,
                    symmetric: url.sym,
                  }}
                  directHref={endpointsFlowLogs.recordsCsvUrl({
                    filter: q,
                    since: range.since,
                    until: range.until,
                    action,
                    symmetric: url.sym,
                  })}
                  testId="records-export"
                />
              )}
            </>
          }
          below={
            <div className="mt-2 flex flex-wrap items-center gap-x-4 gap-y-1 text-xs">
              <button
                type="button"
                className="text-accent-ink hover:underline"
                aria-controls="flow-limits"
                aria-expanded={limitsOpen}
                onClick={openLimits}
                data-testid="limits-link"
              >
                {t('awsFlow.limitsPanel.title')}
              </button>
              {actionPinned && (
                <span className="text-ink-muted" data-testid="action-in-filter">
                  {t('awsFlow.search.actionInFilter')}
                </span>
              )}
              <span className="text-ink-muted">{t('awsFlow.search.clickHint')}</span>
            </div>
          }
        />
      )}
      <ErrorBox error={status.error} />
      <CloudNotices degraded={degraded} names={status.data?.names} />
      {top && beyond && rs && (
        <Banner tone="warn" title={t('awsFlow.search.beyondTitle')}>
          <span data-testid="records-boundary">
            {t('awsFlow.limitsPanel.boundary', {
              h: rs.retention_h,
              time: formatDateTime(rs.boundary),
            })}
          </span>
        </Banner>
      )}
      {top && recordsBasis && !storing && (
        <Banner tone="warn" title={t('awsFlow.search.noStoreTitle')}>
          <span data-testid="records-none">{t('awsFlow.search.noStore')}</span>
        </Banner>
      )}
      {top && recordsBasis && storing && notSearched.length > 0 && (
        <p className="text-xs text-ink-muted" data-testid="records-not-searched">
          {t('awsFlow.limitsPanel.notSearched', { names: notSearched.join(', ') })}
        </p>
      )}
      {top && (
        <FlowLimitsPanel
          open={limitsOpen}
          onToggle={setLimitsOpen}
          sources={sources}
          retentionH={rs?.retention_h ?? null}
          boundary={rs?.boundary ?? null}
        />
      )}
      {top && ready && (
        <FilterPickProvider onPick={pick}>
          <CloudTopView
            base={base}
            rangeMs={range.ms}
            coarse={fi ? fi.coarse : null}
            pref={pref}
            setPref={setPref}
            pick={pick}
            boundary={boundary}
            records={
              storing ? (
                <>
                  {/* [1.10.0 search] C: requests vs replies, when the filter is narrow enough */}
                  {recordsBasis && fi?.rr.eligible && (
                    <FlowRequestsReplies
                      filter={q}
                      since={range.since}
                      until={range.until}
                      orientation={url.rr}
                      setOrientation={(o) => setUrl({ rr: o })}
                      onOpen={openWindow}
                      onOpenLimits={openLimits}
                    />
                  )}
                  {recordsBasis && fi && !fi.rr.eligible && <RrHint />}
                  <div id="flow-records-anchor">
                    <FlowRecordsTable
                      filter={q}
                      since={range.since}
                      until={range.until}
                      action={action}
                      symmetric={url.sym}
                      enabled={ready}
                    />
                  </div>
                </>
              ) : null
            }
          />
        </FilterPickProvider>
      )}
      {tab === 'interfaces' && (
        <CloudInterfacesView base={base} filters={filters} setFilters={setFilters} />
      )}
      {tab === 'status' && <CloudStatusView range={range} />}
      {tab === 'exposure' && <FlowExposure range={range} setUrl={setUrl} />}
    </div>
  );
}
