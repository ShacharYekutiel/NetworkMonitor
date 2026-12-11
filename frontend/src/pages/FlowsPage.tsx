import { useMemo, useState } from 'react';
import { keepPreviousData, useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { Link, useSearchParams } from 'react-router';
import { useTranslation } from 'react-i18next';
import { endpoints3, qk3 } from '../api/endpoints3';
import type { FlowExporter } from '../api/types3';
import { FLOW_DROP_REASONS } from '../api/types3';
import { EChart } from '../components/flows/EChart';
import { BigStat, TopCard, TrafficBars } from '../components/flows/FlowParts';
import {
  CLOUD_TABS,
  CLOUD_TABS_EXPOSURE,
  CloudFlowsView,
  CloudRangeControl,
  FlowScopeSwitch,
  useFlowsCloudPref,
  type CloudTab,
} from '../components/flows/CloudFlows';
import { rangeOf, readFlowUrl, writeFlowUrl, type FlowUrl } from '../lib/flowFilter';
import {
  DeviceRecordsTable,
  DeviceSearchBar,
  DeviceSearchNotices,
  deviceAppTerms,
  deviceConversationTerms,
  deviceTalkerTerms,
  pickInto,
  useDeviceFilter,
} from '../components/flows/DeviceFlowSearch';
import { FilterPickProvider } from '../components/flows/FilterValue';
import { useFlowsDeviceSearch, useFlowsExposure } from '../hooks/features';
import type { FlowsCloudPref } from '../api/types';
import { effectiveScope } from '../lib/flowLogs';
import { DevicePicker } from '../components/Dependency';
import { TabBar } from '../components/TabBar';
import { useToast } from '../components/toast';
import {
  Button,
  Card,
  ConfirmDialog,
  cx,
  Empty,
  ErrorBox,
  Field,
  FieldGroup,
  Input,
  Loading,
  Modal,
  ModalActions,
  PageHeader,
  SegmentedControl,
  Select,
  TAG,
  TAG_TONE,
  Table,
  td,
  th,
} from '../components/ui';
import { useAuth } from '../hooks/auth';
import { FeatureOffNotice, useFeatures } from '../hooks/features';
import { useLiveMessages } from '../hooks/live';
import { formatDateTime, formatRelative } from '../lib/format';
import { Banner } from '../components/kit';
import {
  CONVERSATION_MAX_RANGE_MS,
  effectiveSampling,
  FLOW_PRESETS,
  flowRange,
  presetMs,
  type FlowPreset,
  formatBits,
  formatBytes,
  formatCount,
  mirroredSeries,
  peakRate,
  samplingError,
  totalDropped,
} from '../lib/flows';

const TABS = ['top', 'interfaces', 'exporters', 'status'] as const;
type FlowTab = (typeof TABS)[number] | 'exposure'; // [exposure] cloud only

function useRange(preset: FlowPreset) {
  // re-anchored once a minute so queries stay cached between renders
  const minute = Math.floor(Date.now() / 60_000);
  return useMemo(() => flowRange(preset, minute * 60_000), [preset, minute]);
}

function TopView({
  range,
  rangeMs,
  exporterId,
  multiExporter,
  filter,
  records,
  searchable = false,
}: {
  range: { since: string; until: string };
  /** the range's length (the conversations card needs ≤ 24 h) */
  rangeMs: number;
  exporterId: number | null;
  multiExporter: boolean;
  /** [1.10.0 search, on-prem] the applied expression (null: none, today's queries exactly) */
  filter: string | null;
  /** [1.10.0 search, on-prem] the conversation rows table (with a filter) */
  records?: React.ReactNode;
  /** [1.10.0 search, on-prem] values add themselves to the search (the toggle ON) */
  searchable?: boolean;
}) {
  const { t } = useTranslation();
  const [side, setSide] = useState<'src' | 'dst' | 'both'>('both');
  const base = {
    ...range,
    exporter_id: exporterId ?? undefined,
    limit: 10,
    ...(filter ? { filter } : {}),
  };
  const talkers = useQuery({
    queryKey: qk3.flowTop('talkers', { ...base, side }),
    queryFn: () => endpoints3.topTalkers({ ...base, side }),
    placeholderData: keepPreviousData,
  });
  const apps = useQuery({
    queryKey: qk3.flowTop('apps', base),
    queryFn: () => endpoints3.topApplications(base),
    placeholderData: keepPreviousData,
  });
  const convOk = rangeMs <= CONVERSATION_MAX_RANGE_MS;
  const conv = useQuery({
    queryKey: qk3.flowTop('conversations', base),
    queryFn: () => endpoints3.topConversations(base),
    enabled: convOk,
    placeholderData: keepPreviousData,
  });
  const sq = {
    ...range,
    exporter_id: exporterId ?? undefined,
    split: 'none' as const,
    ...(filter ? { filter } : {}),
  };
  const series = useQuery({
    queryKey: qk3.flowSeries(sq),
    queryFn: () => endpoints3.flowSeries(sq),
    placeholderData: keepPreviousData,
  });
  // [1.10.0 search, on-prem] a filter answered from the conversation summaries
  const meta = filter && series.data?.source === 'conversations' ? series.data : null;
  const boundary =
    meta?.clipped && meta.records_since
      ? {
          at: meta.records_since,
          label: t('flows.search.from', { time: formatDateTime(meta.records_since) }),
        }
      : null;
  return (
    <div className="space-y-6">
      {exporterId === null && multiExporter && (
        <Banner tone="warn" title={t('flows.doubleCount')} />
      )}
      <section
        className="rounded-xl bg-surface px-[22px] py-5 shadow-card"
        aria-label={t('flows.overTime')}
      >
        <div className="flex flex-wrap gap-10">
          <BigStat label={t('flows.peakIn')} text={formatBits(peakRate(series.data, 'in'))} />
          <BigStat
            label={t('flows.volume')}
            text={formatBytes(apps.data?.total_bytes ?? talkers.data?.total_bytes ?? 0)}
          />
        </div>
        <ErrorBox error={series.error} />
        {series.data && <TrafficBars series={series.data} boundary={boundary} />}
      </section>
      {filter && <DeviceSearchNotices meta={meta} />}
      {records}
      <div className="grid grid-cols-1 items-start gap-4 xl:grid-cols-3">
        <TopCard
          title={t('flows.topTalkers')}
          q={talkers}
          kind="talkers"
          testId="chart-talkers"
          pickOf={searchable ? (x) => deviceTalkerTerms(x, side) : undefined}
          actions={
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
          }
        />
        <TopCard
          title={t('flows.topApps')}
          q={apps}
          kind="apps"
          testId="chart-apps"
          pickOf={searchable ? deviceAppTerms : undefined}
        />
        <TopCard
          title={t('flows.topConversations')}
          q={convOk ? conv : { isLoading: false, error: null }}
          kind="conversations"
          testId="top-conversations"
          pickOf={searchable ? deviceConversationTerms : undefined}
        >
          {!convOk && (
            <p className="m-0 py-3 text-sm text-ink-muted">{t('flows.conversationsRange')}</p>
          )}
        </TopCard>
      </div>
    </div>
  );
}

function InterfacesView({
  range,
  exporters,
  exporterId,
}: {
  range: { since: string; until: string };
  exporters: FlowExporter[];
  exporterId: number | null;
}) {
  const { t } = useTranslation();
  const exp = exporterId ?? exporters[0]?.id ?? null;
  const [ifIndex, setIfIndex] = useState<number | null>(null);
  const [split, setSplit] = useState<'none' | 'app' | 'host'>('none');
  const ifs = useQuery({
    queryKey: qk3.flowInterfaces({ exporter_id: exp, ...range }),
    queryFn: () => endpoints3.flowInterfaces({ exporter_id: exp ?? undefined, ...range }),
    enabled: exp !== null,
  });
  const chosen = ifIndex ?? ifs.data?.items[0]?.if_index ?? null;
  const sq = { exporter_id: exp ?? undefined, if_index: chosen ?? undefined, split, ...range };
  const series = useQuery({
    queryKey: qk3.flowSeries(sq),
    queryFn: () => endpoints3.flowSeries(sq),
    enabled: exp !== null && chosen !== null,
    placeholderData: keepPreviousData,
  });
  const option = useMemo(() => {
    const lines = mirroredSeries(series.data);
    return {
      grid: { left: 8, right: 16, top: 36, bottom: 40, containLabel: true },
      legend: { type: 'scroll', top: 0 },
      tooltip: {
        trigger: 'axis',
        valueFormatter: (v: number) => formatBits(Math.abs(v)),
      },
      dataZoom: [{ type: 'inside' }, { type: 'slider', height: 18, bottom: 6 }],
      xAxis: { type: 'time' },
      yAxis: {
        type: 'value',
        axisLabel: { formatter: (v: number) => formatBits(Math.abs(v)) },
      },
      series: lines.map((l) => ({
        name: `${l.name} (${t(`flows.dir.${l.direction}`)})`,
        type: 'line',
        stack: l.direction,
        areaStyle: { opacity: 0.6 },
        showSymbol: false,
        lineStyle: { width: 1 },
        data: l.data,
      })),
    };
  }, [series.data, t]);
  if (exp === null) return <Empty>{t('flows.noExporters')}</Empty>;
  return (
    <div className="space-y-4">
      <Card bodyClassName="p-3">
        <div className="flex flex-wrap items-end gap-3">
          <Field label={t('flows.interface')} className="w-72">
            <Select
              value={chosen ?? ''}
              onChange={(e) => setIfIndex(Number(e.target.value))}
              disabled={!ifs.data?.items.length}
            >
              {ifs.data?.items.map((i) => (
                <option key={i.if_index} value={i.if_index}>
                  {i.name || `ifIndex ${i.if_index}`} — {formatBytes(i.in_bytes + i.out_bytes)}
                </option>
              ))}
            </Select>
          </Field>
          <Field label={t('flows.split')} className="w-44">
            <Select value={split} onChange={(e) => setSplit(e.target.value as typeof split)}>
              {(['none', 'app', 'host'] as const).map((s) => (
                <option key={s} value={s}>
                  {t(`flows.splits.${s}`)}
                </option>
              ))}
            </Select>
          </Field>
          {series.data?.interface?.speed_bps ? (
            <span className="pb-2 text-xs text-ink-muted">
              {t('flows.speed', { speed: formatBits(series.data.interface.speed_bps) })}
            </span>
          ) : null}
        </div>
      </Card>
      <ErrorBox error={ifs.error ?? series.error} />
      {ifs.data && !ifs.data.items.length && <Empty>{t('flows.noData')}</Empty>}
      {series.data && (
        <Card
          title={series.data.interface?.name ?? t('flows.interface')}
          actions={
            <span className="text-xs text-ink-muted">
              {t('flows.peak', {
                in: formatBits(peakRate(series.data, 'in')),
                out: formatBits(peakRate(series.data, 'out')),
              })}
            </span>
          }
        >
          <EChart option={option} className="h-96" testId="chart-interface" />
          <p className="mt-1 text-xs text-ink-muted">{t('flows.mirrorHint')}</p>
        </Card>
      )}
    </div>
  );
}

function ExporterModal({ e, onClose }: { e: FlowExporter | null; onClose: () => void }) {
  const { t } = useTranslation();
  const qc = useQueryClient();
  const toast = useToast();
  const [sampling, setSampling] = useState('');
  const [device, setDevice] = useState<number | null>(null);
  const [opened, setOpened] = useState<number | null>(null);
  if (e && opened !== e.id) {
    setOpened(e.id);
    setSampling(e.sampling_override ? String(e.sampling_override) : '');
    setDevice(e.device_id);
  }
  const m = useMutation({
    mutationFn: () =>
      endpoints3.updateExporter((e as FlowExporter).id, {
        sampling_override: sampling.trim() ? Number(sampling) : null,
        device_id: device,
      }),
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: qk3.flowExporters });
      toast.push('success', t('common.saved'));
      onClose();
    },
  });
  const err = samplingError(sampling);
  return (
    <Modal open={!!e} onClose={onClose} title={t('exporter.edit', { address: e?.address ?? '' })}>
      <form
        className="space-y-3"
        onSubmit={(ev) => {
          ev.preventDefault();
          if (!err) m.mutate();
        }}
      >
        <Field
          label={t('exporter.samplingOverride')}
          hint={
            err ? (
              <span className="text-status-down">{t(err)}</span>
            ) : (
              t('exporter.samplingHint', { seen: e?.sampling_seen ?? '—' })
            )
          }
        >
          <Input
            type="number"
            min={1}
            value={sampling}
            onChange={(x) => setSampling(x.target.value)}
            dir="ltr"
          />
        </Field>
        <FieldGroup label={t('exporter.device')} hint={t('exporter.deviceHint')}>
          <DevicePicker
            value={device}
            onChange={setDevice}
            allowNone
            label={t('exporter.device')}
          />
        </FieldGroup>
        <ErrorBox error={m.error} />
        <ModalActions>
          <Button onClick={onClose}>{t('common.cancel')}</Button>
          <Button type="submit" variant="primary" busy={m.isPending} disabled={!!err}>
            {t('common.save')}
          </Button>
        </ModalActions>
      </form>
    </Modal>
  );
}

function ExportersView({
  exporters,
  error,
}: {
  exporters: FlowExporter[] | undefined;
  error: unknown;
}) {
  const { t } = useTranslation();
  const { isAdmin } = useAuth();
  const qc = useQueryClient();
  const toast = useToast();
  const [edit, setEdit] = useState<FlowExporter | null>(null);
  const [del, setDel] = useState<FlowExporter | null>(null);
  const setState = useMutation({
    mutationFn: (x: { id: number; state: 'accepted' | 'ignored' }) =>
      endpoints3.updateExporter(x.id, { state: x.state }),
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: qk3.flowExporters });
      toast.push('success', t('common.saved'));
    },
  });
  const remove = useMutation({
    mutationFn: (id: number) => endpoints3.deleteExporter(id),
    onSuccess: () => {
      setDel(null);
      void qc.invalidateQueries({ queryKey: qk3.flowExporters });
      toast.push('success', t('common.deleted'));
    },
  });
  return (
    <Card bodyClassName="p-0">
      <ErrorBox error={error ?? setState.error} className="m-3" />
      {exporters && !exporters.length && <Empty>{t('flows.noExporters')}</Empty>}
      {exporters && exporters.length > 0 && (
        <Table>
          <thead>
            <tr>
              <th className={th}>{t('exporter.address')}</th>
              <th className={th}>{t('exporter.state')}</th>
              <th className={th}>{t('common.device')}</th>
              <th className={th}>{t('exporter.protocols')}</th>
              <th className={`${th} text-end`}>{t('exporter.rate')}</th>
              <th className={th}>{t('exporter.sampling')}</th>
              <th className={th}>{t('exporter.lastSeen')}</th>
              {isAdmin && <th className={th} />}
            </tr>
          </thead>
          <tbody>
            {exporters.map((e) => (
              <tr key={e.id}>
                <td className={td}>
                  <bdi dir="ltr" className="font-mono">
                    {e.address}
                  </bdi>
                  {e.both_directions_warning && (
                    <div className="text-xs text-status-warning">
                      {t('exporter.bothDirections')}
                    </div>
                  )}
                  {e.unsampled_warning && (
                    <div className="text-xs text-status-warning">{t('exporter.unsampled')}</div>
                  )}
                </td>
                <td className={td}>
                  <span
                    className={cx(
                      'rounded px-1.5 py-0.5 text-xs font-medium',
                      e.state === 'accepted' && 'bg-status-up-soft text-status-up',
                      e.state === 'pending' && 'bg-status-warning-soft text-status-warning',
                      e.state === 'ignored' && 'bg-surface-sunken text-ink-muted',
                    )}
                  >
                    {t(`exporter.states.${e.state}`)}
                  </span>
                </td>
                <td className={td}>
                  {e.device_id ? (
                    <Link
                      to={`/devices/${e.device_id}`}
                      className="text-accent-ink hover:underline"
                    >
                      {e.device_name ?? `#${e.device_id}`}
                    </Link>
                  ) : (
                    '—'
                  )}
                </td>
                <td className={td}>
                  <bdi dir="ltr" className="text-xs">
                    {e.protocols.map((p) => t(`exporter.proto.${p}`)).join(', ')}
                  </bdi>
                </td>
                <td className={`${td} text-end font-mono text-[13px] tabular-nums`}>
                  {t('exporter.perSecond', { n: formatCount(e.records_per_s) })}
                </td>
                <td className={`${td} tabular-nums`}>
                  1:{effectiveSampling(e)}
                  {e.sampling_override !== null && (
                    <span className="ms-1 text-xs text-ink-muted">({t('exporter.override')})</span>
                  )}
                </td>
                <td className={td}>{formatRelative(e.last_seen)}</td>
                {isAdmin && (
                  <td className={`${td} text-end`}>
                    <span className="inline-flex flex-wrap justify-end gap-1">
                      {e.state !== 'accepted' && (
                        <Button
                          size="sm"
                          variant="primary"
                          onClick={() => setState.mutate({ id: e.id, state: 'accepted' })}
                        >
                          {t('exporter.accept')}
                        </Button>
                      )}
                      {e.state !== 'ignored' && (
                        <Button
                          size="sm"
                          onClick={() => setState.mutate({ id: e.id, state: 'ignored' })}
                        >
                          {t('exporter.ignore')}
                        </Button>
                      )}
                      <Button size="sm" variant="ghost" onClick={() => setEdit(e)}>
                        {t('common.edit')}
                      </Button>
                      <Button size="sm" variant="ghost" onClick={() => setDel(e)}>
                        {t('common.delete')}
                      </Button>
                    </span>
                  </td>
                )}
              </tr>
            ))}
          </tbody>
        </Table>
      )}
      <ExporterModal e={edit} onClose={() => setEdit(null)} />
      <ConfirmDialog
        open={!!del}
        title={t('exporter.deleteTitle')}
        message={t('exporter.deleteConfirm', { address: del?.address ?? '' })}
        onConfirm={() => del && remove.mutate(del.id)}
        onClose={() => setDel(null)}
        busy={remove.isPending}
        error={remove.error}
      />
    </Card>
  );
}

function StatusView() {
  const { t } = useTranslation();
  const q = useQuery({
    queryKey: qk3.flowStatus,
    queryFn: endpoints3.flowStatus,
    refetchInterval: 10_000,
  });
  const s = q.data;
  return (
    <div className="space-y-4">
      {q.isLoading && <Loading />}
      <ErrorBox error={q.error} />
      {s && (
        <>
          <div className="grid grid-cols-2 gap-3 md:grid-cols-4">
            {[
              [
                t('flows.st.rate'),
                `${formatCount(s.records_per_s)} / ${formatCount(s.budget_per_s)}`,
              ],
              [t('flows.st.queue'), `${s.queue} / ${s.queue_capacity}`],
              [t('flows.st.templates'), String(s.templates)],
              [
                t('flows.st.storage'),
                s.storage_bytes === null ? '—' : formatBytes(s.storage_bytes),
              ],
            ].map(([k, v]) => (
              <Card key={k} bodyClassName="p-3">
                <div className="text-xs text-ink-muted">{k}</div>
                <div className="text-lg font-semibold tabular-nums">
                  <bdi dir="ltr">{v}</bdi>
                </div>
              </Card>
            ))}
          </div>
          <Card title={t('flows.st.receivers')}>
            <ul className="space-y-1 text-sm">
              {s.receivers.map((r) => (
                <li key={r.kind} className="flex flex-wrap items-center gap-2">
                  <span className="font-medium">{t(`flows.receiver.${r.kind}`)}</span>
                  <bdi dir="ltr" className="text-xs">
                    UDP {r.port}
                  </bdi>
                  <span
                    className={
                      r.state === 'listening'
                        ? 'text-status-up'
                        : r.state === 'error'
                          ? 'text-status-down'
                          : 'text-ink-muted'
                    }
                  >
                    {t(`ingest.state.${r.state}`)}
                  </span>
                  {r.error && (
                    <bdi dir="ltr" className="text-xs text-status-down">
                      {r.error}
                    </bdi>
                  )}
                </li>
              ))}
            </ul>
            <p className="mt-2 text-xs text-ink-muted">
              {t('flows.st.rollup', { mode: s.rollup ? t(`flows.rollup.${s.rollup}`) : '—' })}
            </p>
          </Card>
          <Card
            title={t('flows.st.counters')}
            actions={
              <span className="text-xs text-ink-muted">
                {t('flows.st.since', { time: formatDateTime(s.counters_since) })}
              </span>
            }
          >
            <div className="grid grid-cols-1 gap-4 md:grid-cols-2">
              <dl className="grid grid-cols-[auto_1fr] gap-x-4 gap-y-1 text-sm">
                <dt className="text-ink-muted">{t('flows.st.datagrams')}</dt>
                <dd className="tabular-nums">{formatCount(s.counters.received_datagrams)}</dd>
                <dt className="text-ink-muted">{t('flows.st.records')}</dt>
                <dd className="tabular-nums">{formatCount(s.counters.records)}</dd>
                <dt className="text-ink-muted">{t('flows.st.stored')}</dt>
                <dd className="tabular-nums">{formatCount(s.counters.stored_rows)}</dd>
                <dt className="text-ink-muted">{t('flows.st.dropped')}</dt>
                <dd
                  className={cx('tabular-nums', totalDropped(s.counters) > 0 && 'text-status-down')}
                >
                  {formatCount(totalDropped(s.counters))}
                </dd>
              </dl>
              <dl
                className="grid grid-cols-[auto_1fr] gap-x-4 gap-y-1 text-sm"
                data-testid="flow-drops"
              >
                {FLOW_DROP_REASONS.map((r) => (
                  <div key={r} className="contents">
                    <dt className="text-ink-muted">{t(`flows.drop.${r}`)}</dt>
                    <dd
                      className={cx(
                        'tabular-nums',
                        s.counters.dropped[r] > 0 && 'text-status-down',
                      )}
                    >
                      {formatCount(s.counters.dropped[r] ?? 0)}
                    </dd>
                  </div>
                ))}
              </dl>
            </div>
          </Card>
        </>
      )}
    </div>
  );
}

/**
 * [3] Flows (/flows): tops, interface traffic, exporters, receiver status. [1.10.0] Shown when
 * `flows` or `aws_flow_logs` is ON (owner decision): device data (NetFlow / IPFIX / sFlow) and
 * cloud data (VPC Flow Logs) stay separate behind a source switch that offers only the sources
 * whose feature is ON.
 */
export function FlowsPage() {
  const { t } = useTranslation();
  const { features } = useFeatures();
  const qc = useQueryClient();
  const [params, setParams] = useSearchParams();
  const [exporterId, setExporterId] = useState<number | null>(null);
  // the device scope's range while the on-prem search is OFF: today's local preset
  const [preset, setPreset] = useState<FlowPreset>('1h');
  const presetRange = useRange(preset);
  const searchOn = useFlowsDeviceSearch();
  const on = features.flows;
  const cloudOn = features.aws_flow_logs;
  const [cloudPref, setCloudPrefValue] = useFlowsCloudPref();
  const setCloudPref = (p: Partial<FlowsCloudPref>) => setCloudPrefValue((x) => ({ ...x, ...p }));
  // [1.10.0 search] the cloud scope's state is in the URL (shareable); `scope=cloud` there wins
  // over the stored preference without changing it
  const url = readFlowUrl(params);
  const scope = effectiveScope(url.scope ?? cloudPref.scope, on, cloudOn);
  const cloud = scope === 'cloud';
  // [1.10.0 search, exposure] the Internet exposure tab only while its setting is ON
  const exposureOn = useFlowsExposure() && cloudOn;
  const tabs: readonly string[] = cloud ? (exposureOn ? CLOUD_TABS_EXPOSURE : CLOUD_TABS) : TABS;
  const p = params.get('tab');
  const tab = (p && tabs.includes(p) ? p : 'top') as FlowTab;
  const setUrl = (patch: Partial<FlowUrl>) =>
    setParams((cur) => writeFlowUrl(cur, patch), { replace: true });
  const minute = Math.floor(Date.now() / 60_000);
  const cloudRange = useMemo(
    () => rangeOf(url, minute * 60_000),
    // eslint-disable-next-line react-hooks/exhaustive-deps -- by value
    [url.range, url.since, url.until, minute],
  );
  const exporters = useQuery({
    queryKey: qk3.flowExporters,
    queryFn: () => endpoints3.flowExporters(),
    enabled: on,
  });
  useLiveMessages(
    ['flows.exporter'],
    () => void qc.invalidateQueries({ queryKey: qk3.flowExporters }),
  );
  const accepted = (exporters.data?.items ?? []).filter((e) => e.state === 'accepted');
  const pending = (exporters.data?.items ?? []).filter((e) => e.state === 'pending').length;
  const device = on && !cloud;
  // [1.10.0 search, on-prem] the device scope's search (setting `flows_device_search_enabled`):
  // ON, the URL's `q` on the Top tab and the range in the URL; OFF, exactly 1.9 (no bar, no
  // clickable values, the local preset range, tab switches clear the URL, no search request)
  const search = device && searchOn;
  const dq = search && tab === 'top' ? url.q.trim() : '';
  const dev = useDeviceFilter(dq);
  const deviceApply = (expr: string) => setUrl({ q: expr });
  const range = search ? { since: cloudRange.since, until: cloudRange.until } : presetRange;
  const rangeMs = search ? cloudRange.ms : presetMs(preset);
  return (
    <div className="space-y-4">
      <PageHeader
        title={t('flows.title')}
        subtitle={
          cloud ? t('awsFlow.page.subline') : on && t('flows.subline', { count: accepted.length })
        }
        actions={
          device &&
          (tab === 'top' || tab === 'interfaces') && (
            <>
              <Select
                value={exporterId ?? ''}
                onChange={(e) => setExporterId(e.target.value ? Number(e.target.value) : null)}
                className="w-56"
                aria-label={t('flows.exporter')}
              >
                {tab === 'top' && <option value="">{t('flows.allExporters')}</option>}
                {accepted.map((e) => (
                  <option key={e.id} value={e.id}>
                    {e.device_name ? `${e.device_name} (${e.address})` : e.address}
                  </option>
                ))}
              </Select>
            </>
          )
        }
      />
      {!on && !cloudOn && <FeatureOffNotice feature="flows" />}
      {on && cloudOn && (
        <FlowScopeSwitch
          value={scope}
          onChange={(v) => {
            setCloudPref({ scope: v });
            setParams({}, { replace: true });
          }}
        />
      )}
      {(on || cloudOn) && (
        <>
          <div className="flex flex-wrap items-center justify-between gap-3">
            <TabBar
              tabs={[...tabs]}
              value={tab}
              label={t('flows.title')}
              onChange={(k) =>
                cloud || search
                  ? setUrl({ tab: k === 'top' ? null : k })
                  : setParams(k === 'top' ? {} : { tab: k }, { replace: true })
              }
              render={(k) => (
                <>
                  {t(`flows.tab.${k}`)}
                  {device && k === 'exporters' && pending > 0 && (
                    <span className={cx(TAG, TAG_TONE.warning)}>{pending}</span>
                  )}
                </>
              )}
            />
            {(cloud || search) &&
              (tab === 'top' || tab === 'interfaces' || (cloud && tab === 'exposure')) && (
                // [1.10.0 search] presets plus Custom, in the page URL
                <CloudRangeControl url={url} setUrl={setUrl} />
              )}
            {!cloud && !search && (tab === 'top' || tab === 'interfaces') && (
              // the range (prototype: segmented שעה / 6 שעות / 24 שעות / 7 ימים)
              <SegmentedControl
                label={t('flows.range')}
                size="sm"
                value={preset}
                onChange={setPreset}
                options={FLOW_PRESETS.map((x) => ({ value: x, label: t(`flows.preset.${x}`) }))}
              />
            )}
          </div>
          {cloud && (
            <CloudFlowsView
              tab={tab as CloudTab}
              range={cloudRange}
              url={url}
              setUrl={setUrl}
              search={params.toString()}
              pref={cloudPref}
              setPref={setCloudPref}
            />
          )}
          {search && tab === 'top' && (
            <DeviceSearchBar
              q={dq}
              fi={dev.fi}
              infoError={dev.error}
              onApply={deviceApply}
              range={range}
              exporterId={exporterId}
              search={params.toString()}
            />
          )}
          {device && !search && tab === 'top' && (
            <TopView
              range={range}
              rangeMs={rangeMs}
              exporterId={exporterId}
              multiExporter={accepted.length > 1}
              filter={null}
            />
          )}
          {search && tab === 'top' && dev.ready && (
            <FilterPickProvider
              onPick={(terms, negated) => deviceApply(pickInto(url.q, dev.fi)(terms, negated))}
            >
              <TopView
                range={range}
                rangeMs={rangeMs}
                exporterId={exporterId}
                multiExporter={accepted.length > 1}
                filter={dq || null}
                searchable
                records={
                  dq ? (
                    <DeviceRecordsTable
                      filter={dq}
                      since={range.since}
                      until={range.until}
                      exporterId={exporterId}
                      enabled={dev.ready}
                    />
                  ) : null
                }
              />
            </FilterPickProvider>
          )}
          {device && tab === 'interfaces' && (
            <InterfacesView range={range} exporters={accepted} exporterId={exporterId} />
          )}
          {device && tab === 'exporters' && (
            <ExportersView exporters={exporters.data?.items} error={exporters.error} />
          )}
          {device && tab === 'status' && <StatusView />}
        </>
      )}
    </div>
  );
}
