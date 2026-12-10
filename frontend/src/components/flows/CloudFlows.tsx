// [1.10.0] Flows page, cloud scope (architecture § 15.2.15): VPC Flow Logs in the existing views
// with the cloud filters (account, region, VPC, subnet, ENI, source, action), Group by, the
// Breakdown card, ENI interface traffic, the flow-only note and the degradation banner. Device
// and cloud data never mix (api.md: `scope=cloud` answers carry VPC flow logs only).
import { useMemo, useState } from 'react';
import { keepPreviousData, useQuery } from '@tanstack/react-query';
import { Link } from 'react-router';
import { useTranslation } from 'react-i18next';
import { endpointsFlowLogs, qkFlowLogs } from '../../api/endpointsFlowLogs';
import type {
  CloudBreakdown,
  CloudBreakdownItem,
  CloudEntityKind,
  CloudFlowQuery,
  CloudGroup,
  CloudTopItem,
  FlowDegraded,
  FlowNames,
  FlowsCloudPref,
} from '../../api/types';
import { CLOUD_ACTIONS, CLOUD_BREAKDOWNS, CLOUD_GROUPS } from '../../api/types';
import { useAuth } from '../../hooks/auth';
import { useAccountPref } from '../../hooks/prefs';
import { formatDateTime } from '../../lib/format';
import {
  conversationsAllowed,
  formatBits,
  formatBytes,
  formatCount,
  formatShare,
  mirroredSeries,
  peakRate,
  type FlowPreset,
} from '../../lib/flows';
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
 * The source switch (owner decision): shown only when both `flows` and `aws_flow_logs` are ON;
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
export type CloudTab = (typeof CLOUD_TABS)[number];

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
                to="/settings?tab=aws"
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

/** The filter a breakdown row sets when clicked. */
function rowFilter(
  by: FlowsCloudPref['breakdown_by'],
  key: string,
): { filter?: keyof CloudFilters; action?: FlowsCloudPref['action'] } {
  switch (by) {
    case 'vpc':
      return { filter: 'vpc_id' };
    case 'subnet':
      return { filter: 'subnet_id' };
    case 'eni':
      return { filter: 'eni_id' };
    case 'account':
      return { filter: 'account_id' };
    case 'action':
      return key === 'accept' || key === 'reject' ? { action: key } : {};
  }
}

const breakdownLabel = (x: CloudBreakdownItem) =>
  x.name && x.name !== x.label ? `${x.name} (${x.label})` : x.label;

function BreakdownCard({
  q,
  by,
  setBy,
  onPick,
}: {
  q: { isLoading: boolean; error: unknown; data?: CloudBreakdown };
  by: FlowsCloudPref['breakdown_by'];
  setBy: (b: FlowsCloudPref['breakdown_by']) => void;
  onPick: (x: CloudBreakdownItem) => void;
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
                    onClick={() => onPick(x)}
                    title={t('awsFlow.breakdown.pick')}
                  >
                    <td className={td}>
                      <bdi dir="ltr" className="font-mono text-xs">
                        {by === 'action'
                          ? t(`awsFlow.action.${x.key}`, { defaultValue: x.label })
                          : breakdownLabel(x)}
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

function CloudTopView({
  base,
  preset,
  filters,
  setFilters,
  pref,
  setPref,
}: {
  base: CloudFlowQuery;
  preset: FlowPreset;
  filters: CloudFilters;
  setFilters: (f: CloudFilters) => void;
  pref: FlowsCloudPref;
  setPref: (p: Partial<FlowsCloudPref>) => void;
}) {
  const { t } = useTranslation();
  const [side, setSide] = useState<'src' | 'dst' | 'both'>('both');
  const ifLevel = !!(filters.subnet_id || filters.eni_id);
  // subnet / ENI tops come from the conversation table (≤ 24 h, as phase 3)
  const topsOk = !ifLevel || conversationsAllowed(preset);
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
  const convOk = conversationsAllowed(preset);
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
    ...filters,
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
        {series.data && <TrafficBars series={series.data} />}
      </section>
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
        />
        <TopCard<CloudTopItem>
          title={t('flows.topConversations')}
          q={convOk ? conv : unavailable}
          kind="conversations"
          testId="top-conversations"
          extra={convExtra}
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
        onPick={(x) => {
          const r = rowFilter(pref.breakdown_by, x.key);
          if (r.action) setPref({ action: r.action });
          if (r.filter) setFilters(setCloudFilter(filters, r.filter, x.key));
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

/** The cloud scope of the Flows page (below the tab bar). */
export function CloudFlowsView({
  tab,
  range,
  preset,
  pref,
  setPref,
}: {
  tab: CloudTab;
  range: Range;
  preset: FlowPreset;
  pref: FlowsCloudPref;
  setPref: (p: Partial<FlowsCloudPref>) => void;
}) {
  const [filters, setFilters] = useState<CloudFilters>({});
  const status = useQuery({
    queryKey: qkFlowLogs.cloudStatus(statusRange(range)),
    queryFn: () => endpointsFlowLogs.cloudStatus(statusRange(range)),
    placeholderData: keepPreviousData,
  });
  const base: CloudFlowQuery = {
    scope: 'cloud',
    ...range,
    ...filters,
    action: pref.action,
    limit: 10,
  };
  // the banner: the counters of the sources in scope that touch the range
  const degraded = (status.data?.degraded ?? []).filter(
    (d) => filters.source_id === undefined || d.source_id === filters.source_id,
  );
  return (
    <div className="space-y-4" data-testid="flows-cloud">
      {tab !== 'status' && (
        <FilterBar
          filters={filters}
          setFilters={setFilters}
          action={pref.action}
          setAction={(a) => setPref({ action: a })}
        />
      )}
      <ErrorBox error={status.error} />
      <CloudNotices degraded={degraded} names={status.data?.names} />
      {tab === 'top' && (
        <CloudTopView
          base={base}
          preset={preset}
          filters={filters}
          setFilters={setFilters}
          pref={pref}
          setPref={setPref}
        />
      )}
      {tab === 'interfaces' && (
        <CloudInterfacesView base={base} filters={filters} setFilters={setFilters} />
      )}
      {tab === 'status' && <CloudStatusView range={range} />}
    </div>
  );
}
