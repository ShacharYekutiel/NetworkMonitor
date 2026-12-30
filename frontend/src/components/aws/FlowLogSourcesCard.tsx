// [1.10.0] Settings → AWS → *VPC Flow Logs* (architecture § 15.2.15), shown only while
// `cloud_traffic` is ON: the sources with health, lag and last poll; Edit, Test, Poll now,
// Enable / Disable, Delete; *Add source*, *Discover flow logs*; the Limits section.
import { useState } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { useTranslation } from 'react-i18next';
import { isApiError } from '../../api/client';
import { endpointsFlowLogs, qkFlowLogs } from '../../api/endpointsFlowLogs';
import type {
  FlowLogSource,
  FlowLogSourceIn,
  FlowLogTestResult,
  FlowRecordsStatus,
  Settings,
} from '../../api/types';
import { formatDateTime } from '../../lib/format';
import { formatBytes, formatCount } from '../../lib/flows';
import { formatLag, sourceLocation } from '../../lib/flowLogs';
import { cardAnchor } from '../../lib/settingsIndex';
import { PlusIcon } from '../icons';
import { useToast } from '../toast';
import {
  Button,
  Card,
  ConfirmDialog,
  cx,
  Empty,
  ErrorBox,
  Loading,
  Modal,
  Table,
  TAG,
  TAG_TONE,
  td,
  th,
} from '../ui';
import { FlowLogDiscoverDialog } from './FlowLogDiscoverDialog';
import { FlowLogLimits } from './FlowLogLimits';
import { FlowLogTestView, HealthChip, RawStoreCell } from './FlowLogParts';
import { FlowLogSourceForm } from './FlowLogSourceForm';

type Editing = { id: number } | { prefill: FlowLogSourceIn | null } | null;

/** Row *Test* (saved values) and *Enable* (a Test first while the protection is ON). */
function RunDialog({
  s,
  mode,
  requireTest,
  onClose,
}: {
  s: FlowLogSource;
  mode: 'test' | 'enable';
  requireTest: boolean;
  onClose: () => void;
}) {
  const { t } = useTranslation();
  const qc = useQueryClient();
  const toast = useToast();
  const [result, setResult] = useState<FlowLogTestResult | null>(null);
  const run = useMutation({
    mutationFn: async () => {
      setResult(null);
      let testId: string | null = null;
      if (mode === 'test' || requireTest) {
        const r = await endpointsFlowLogs.test({ source_id: s.id, source: null });
        setResult(r);
        if (!r.ok || !r.test_id) return null;
        testId = r.test_id;
      }
      if (mode === 'test') return null;
      return endpointsFlowLogs.updateSource(s.id, {
        enabled: true,
        ...(testId ? { test_id: testId } : {}),
      });
    },
    onSuccess: (r) => {
      void qc.invalidateQueries({ queryKey: qkFlowLogs.sources });
      if (r) {
        toast.push('success', t('awsFlow.sources.enabledOk', { name: s.name }));
        onClose();
      }
    },
  });
  return (
    <Modal
      open
      wide
      title={t(mode === 'test' ? 'awsFlow.sources.testTitle' : 'awsFlow.sources.enableTitle', {
        name: s.name,
      })}
      onClose={onClose}
      testId="flowlog-run"
      footer={
        <>
          <Button onClick={onClose}>{t('common.close')}</Button>
          <Button
            variant="primary"
            busy={run.isPending}
            onClick={() => run.mutate()}
            data-testid="flowlog-run-confirm"
          >
            {mode === 'test'
              ? t('awsFlow.form.test')
              : requireTest
                ? t('awsFlow.sources.testAndEnable')
                : t('awsFlow.sources.enable')}
          </Button>
        </>
      }
    >
      <div className="space-y-3 text-sm">
        {mode === 'enable' && requireTest && <p>{t('awsFlow.sources.enableIntro')}</p>}
        {isApiError(run.error) && run.error.code === 'rate_limited' ? (
          <p role="alert" className="text-sm text-status-down">
            {t('aws.form.rateLimited')}
          </p>
        ) : (
          <ErrorBox error={run.error} />
        )}
        {result && <FlowLogTestView r={result} />}
      </div>
    </Modal>
  );
}

/** [1.10.0 search] The record store in one line: mode, total size, compression, oldest record. */
function RecordStoreLine() {
  const { t } = useTranslation();
  const q = useQuery({
    queryKey: qkFlowLogs.recordsStatus,
    queryFn: endpointsFlowLogs.recordsStatus,
    refetchInterval: 60_000,
  });
  const st: FlowRecordsStatus | undefined = q.data;
  if (!st) return null;
  const parts = [
    t(`awsFlow.raw.mode.${st.mode ?? 'none'}`),
    t('awsFlow.raw.retention', { h: st.retention_h }),
    st.table_bytes !== null ? t('awsFlow.raw.total', { size: formatBytes(st.table_bytes) }) : null,
    st.compression === null
      ? null
      : st.compression
        ? t('awsFlow.raw.compressionOn', { h: st.compress_after_h ?? '—' })
        : t('awsFlow.raw.compressionOff'),
    st.oldest_record_at
      ? t('awsFlow.raw.oldest', { time: formatDateTime(st.oldest_record_at) })
      : null,
  ].filter(Boolean);
  return (
    <p className="border-t border-line px-[22px] py-3 text-xs" data-testid="record-store-line">
      <span className="font-semibold">{t('awsFlow.raw.storeLine')}</span>{' '}
      <span className="text-ink-muted">{parts.join(' · ')}</span>
    </p>
  );
}

export function FlowLogSourcesCard({ settings }: { settings: Settings }) {
  const { t } = useTranslation();
  const qc = useQueryClient();
  const toast = useToast();
  const requireTest =
    (settings as unknown as Record<string, unknown>).cloud_traffic_require_test !== false;
  const q = useQuery({ queryKey: qkFlowLogs.sources, queryFn: endpointsFlowLogs.sources });
  const [editing, setEditing] = useState<Editing>(null);
  const [discover, setDiscover] = useState(false);
  const [running, setRunning] = useState<{ s: FlowLogSource; mode: 'test' | 'enable' } | null>(
    null,
  );
  const [deleting, setDeleting] = useState<FlowLogSource | null>(null);
  const refresh = () => void qc.invalidateQueries({ queryKey: qkFlowLogs.sources });
  const del = useMutation({
    mutationFn: (id: number) => endpointsFlowLogs.deleteSource(id),
    onSuccess: () => {
      setDeleting(null);
      refresh();
      toast.push('success', t('common.deleted'));
    },
  });
  const disable = useMutation({
    mutationFn: (id: number) => endpointsFlowLogs.updateSource(id, { enabled: false }),
    onSuccess: refresh,
  });
  const poll = useMutation({
    mutationFn: (id: number) => endpointsFlowLogs.pollNow(id),
    onSuccess: (r) =>
      toast.push(
        r.queued ? 'success' : 'info',
        r.queued
          ? t('awsFlow.sources.pollQueued')
          : t(`awsFlow.sources.pollNot.${r.reason ?? 'running'}`),
      ),
  });
  const list = q.data ?? [];
  const current =
    editing && 'id' in editing ? (list.find((s) => s.id === editing.id) ?? null) : null;
  const names = new Map(list.map((s) => [s.id, s.name]));

  return (
    <Card
      title={t('awsFlow.title')}
      anchor={cardAnchor('awsFlowLogs')}
      actions={
        <>
          <Button size="sm" onClick={() => setDiscover(true)} data-testid="flowlog-discover-open">
            {t('awsFlow.sources.discover')}
          </Button>
          <Button
            size="sm"
            variant="primary"
            onClick={() => setEditing({ prefill: null })}
            data-testid="flowlog-add"
          >
            <PlusIcon size={12} /> {t('awsFlow.sources.add')}
          </Button>
        </>
      }
      bodyClassName="p-0"
    >
      <div data-testid="flowlog-sources-card">
        <p className="px-[22px] pb-2 text-xs text-ink-muted">{t('awsFlow.intro')}</p>
        {q.isLoading && <Loading />}
        <ErrorBox error={q.error ?? disable.error ?? poll.error} className="m-4" />
        {q.data && list.length === 0 && <Empty>{t('awsFlow.sources.empty')}</Empty>}
        {list.length > 0 && (
          <Table>
            <thead>
              <tr>
                <th className={th}>{t('awsFlow.col.name')}</th>
                <th className={th}>{t('awsFlow.col.location')}</th>
                <th className={th}>{t('awsFlow.col.connection')}</th>
                <th className={th}>{t('awsFlow.col.health')}</th>
                <th className={cx(th, 'text-end')}>{t('awsFlow.col.lag')}</th>
                <th className={cx(th, 'text-end')}>{t('awsFlow.col.records')}</th>
                <th className={th}>{t('awsFlow.col.lastPoll')}</th>
                <th className={cx(th, 'text-end')}>{t('awsFlow.col.stored')}</th>
                <th className={th} />
              </tr>
            </thead>
            <tbody>
              {list.map((s) => (
                <tr key={s.id} data-source={s.name}>
                  <td className={td}>
                    <span className="font-medium">{s.name}</span>
                    <span className="block text-xs text-ink-muted">
                      {t(`awsFlow.destination.${s.destination}`)}
                    </span>
                  </td>
                  <td className={cx(td, 'max-w-[18rem]')}>
                    <bdi dir="ltr" className="block break-all font-mono text-xs">
                      {sourceLocation(s)}
                    </bdi>
                    <bdi dir="ltr" className="text-xs text-ink-muted">
                      {s.region}
                    </bdi>
                  </td>
                  <td className={cx(td, 'text-xs')}>
                    {s.connection
                      ? s.connection_id === null
                        ? t('aws.access.defaultOption', { name: s.connection.name })
                        : s.connection.name
                      : '—'}
                    {s.access.mode !== 'direct' && (
                      <span className={cx(TAG, TAG_TONE.accent, 'ms-1')} data-testid="hop-badge">
                        {t(`aws.connections.accessShort.${s.access.mode}`)}
                      </span>
                    )}
                  </td>
                  <td className={td}>
                    <HealthChip health={s.health} reasons={s.health_reasons} />
                  </td>
                  <td className={cx(td, 'text-end tabular-nums')}>
                    <bdi dir="ltr">{formatLag(s.stats.lag_s)}</bdi>
                  </td>
                  <td className={cx(td, 'text-end tabular-nums')}>
                    {s.stats.last_poll ? formatCount(s.stats.last_poll.records) : '—'}
                  </td>
                  <td className={cx(td, 'text-xs')}>
                    {s.stats.last_poll ? formatDateTime(s.stats.last_poll.at) : '—'}
                  </td>
                  <td className={cx(td, 'text-end')}>
                    <RawStoreCell s={s} />
                  </td>
                  <td className={cx(td, 'text-end')}>
                    <div className="flex flex-wrap justify-end gap-1">
                      <Button
                        size="sm"
                        onClick={() => setEditing({ id: s.id })}
                        data-testid="flowlog-edit"
                      >
                        {t('common.edit')}
                      </Button>
                      <Button
                        size="sm"
                        onClick={() => setRunning({ s, mode: 'test' })}
                        data-testid="flowlog-row-test"
                      >
                        {t('awsFlow.form.test')}
                      </Button>
                      <Button
                        size="sm"
                        disabled={!s.enabled}
                        busy={poll.isPending && poll.variables === s.id}
                        onClick={() => poll.mutate(s.id)}
                        data-testid="flowlog-poll"
                      >
                        {t('awsFlow.sources.pollNow')}
                      </Button>
                      {s.enabled ? (
                        <Button
                          size="sm"
                          busy={disable.isPending && disable.variables === s.id}
                          onClick={() => disable.mutate(s.id)}
                          data-testid="flowlog-disable"
                        >
                          {t('awsFlow.sources.disable')}
                        </Button>
                      ) : (
                        <Button
                          size="sm"
                          onClick={() => setRunning({ s, mode: 'enable' })}
                          data-testid="flowlog-enable"
                        >
                          {t('awsFlow.sources.enable')}
                        </Button>
                      )}
                      <Button
                        size="sm"
                        variant="ghost"
                        onClick={() => setDeleting(s)}
                        data-testid="flowlog-delete"
                      >
                        {t('common.delete')}
                      </Button>
                    </div>
                  </td>
                </tr>
              ))}
            </tbody>
          </Table>
        )}
        {list.some((s) => s.raw_store) && <RecordStoreLine />}
        <details className="border-t border-line" data-anchor="flowlog-limits">
          <summary
            className="cursor-pointer select-none px-[22px] py-3 text-sm font-semibold"
            data-testid="flowlog-limits-toggle"
          >
            {t('awsFlow.limits.title')}
          </summary>
          <div className="px-[22px] pb-5">
            <FlowLogLimits settings={settings} />
          </div>
        </details>
      </div>
      {editing && ('prefill' in editing || current) && (
        <FlowLogSourceForm
          key={'id' in editing ? editing.id : 'new'}
          source={current}
          prefill={'prefill' in editing ? editing.prefill : null}
          requireTest={requireTest}
          onClose={() => setEditing(null)}
          onSaved={(r) => {
            qc.setQueryData<FlowLogSource[]>(qkFlowLogs.sources, (old) => [
              ...(old ?? []).filter((x) => x.id !== r.id),
              r,
            ]);
            setEditing({ id: r.id });
          }}
        />
      )}
      {discover && (
        <FlowLogDiscoverDialog
          sourceNames={names}
          onClose={() => setDiscover(false)}
          onUse={(p) => {
            setDiscover(false);
            setEditing({ prefill: p });
          }}
        />
      )}
      {running && (
        <RunDialog
          s={running.s}
          mode={running.mode}
          requireTest={requireTest}
          onClose={() => setRunning(null)}
        />
      )}
      <ConfirmDialog
        open={!!deleting}
        title={t('common.delete')}
        message={deleting ? t('awsFlow.sources.deleteConfirm', { name: deleting.name }) : ''}
        onConfirm={() => deleting && del.mutate(deleting.id)}
        onClose={() => {
          setDeleting(null);
          del.reset();
        }}
        busy={del.isPending}
        error={del.error}
      />
    </Card>
  );
}
