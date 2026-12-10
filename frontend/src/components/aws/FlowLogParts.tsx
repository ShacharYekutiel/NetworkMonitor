// [1.10.0] Shared pieces of the VPC Flow Logs settings (architecture § 15.2.15): the health chip,
// the Test result with its Detected panel, the per-source counters and the policies panel.
import { useState } from 'react';
import { useQuery } from '@tanstack/react-query';
import { useTranslation } from 'react-i18next';
import { endpointsFlowLogs, qkFlowLogs } from '../../api/endpointsFlowLogs';
import type {
  FlowLogHealth,
  FlowLogSource,
  FlowLogTestRequest,
  FlowLogTestResult,
} from '../../api/types';
import { FLOWLOG_COUNTERS } from '../../api/types';
import { formatDateTime, formatRelative } from '../../lib/format';
import { formatCount } from '../../lib/flows';
import { formatLag } from '../../lib/flowLogs';
import { STATUS_SOFT, statusClass } from '../../lib/status';
import { StatusGlyph } from '../Status';
import { useToast } from '../toast';
import { Button, ErrorBox, Spinner, cx } from '../ui';
import { PolicyList } from './AwsPoliciesPanel';
import { AwsTestSteps, TestWarnings } from './AwsTestSteps';
import { policyJson } from '../../lib/aws';

const HEALTH_STATUS: Record<FlowLogHealth, string> = {
  ok: 'up',
  warning: 'warning',
  error: 'down',
  disabled: 'paused',
};

/** A health reason in words (`limit:<setting>` names the limit; `failed_objects:<code>` why objects
 *  were not read; an error code its text). */
export function useReasonText() {
  const { t } = useTranslation();
  return (r: string): string => {
    if (r.startsWith('limit:'))
      return t('awsFlow.reason.limit', { setting: r.slice('limit:'.length) });
    // [1.10.0] objects not read and why: an AWS error code or the register reason
    if (r.startsWith('failed_objects:')) {
      const code = r.slice('failed_objects:'.length);
      return t('awsFlow.reason.failedObjects', {
        error: t([`awsFlow.reason.objectError.${code}`, `errors.${code}`], { defaultValue: code }),
      });
    }
    return t([`awsFlow.reason.${r}`, `errors.${r}`], { defaultValue: r });
  };
}

/** Health of a source: glyph + word + colour (never colour alone), the reasons after it. */
export function HealthChip({
  health,
  reasons = [],
}: {
  health: FlowLogHealth;
  reasons?: string[];
}) {
  const { t } = useTranslation();
  const reasonText = useReasonText();
  const status = HEALTH_STATUS[health];
  return (
    <span className="inline-flex flex-col items-start gap-0.5" data-health={health}>
      <span
        className={cx(
          'inline-flex h-[22px] items-center gap-1 whitespace-nowrap rounded-full pe-2 ps-1.5 text-xs font-semibold',
          statusClass(status, STATUS_SOFT),
        )}
      >
        <StatusGlyph status={status} />
        {t(`awsFlow.health.${health}`)}
      </span>
      {reasons.length > 0 && (
        <span className="text-[11px] text-ink-muted" data-testid="health-reasons">
          {reasons.map(reasonText).join(' · ')}
        </span>
      )}
    </span>
  );
}

function Ids({ ids }: { ids: string[] | undefined }) {
  if (!ids?.length) return <span className="text-ink-subtle">—</span>;
  return (
    <span dir="ltr" className="break-all font-mono text-[11px]">
      {ids.join(', ')}
    </span>
  );
}

/** What the Test found: layout, accounts, regions, flow logs, fields and the sample. */
export function DetectedPanel({ d }: { d: FlowLogTestResult['detected'] }) {
  const { t } = useTranslation();
  const rows: [string, React.ReactNode][] = [];
  if (d.layout)
    rows.push([
      t('awsFlow.detected.layout'),
      `${t(`awsFlow.layout.${d.layout}`)} · ${
        d.hourly ? t('awsFlow.detected.hourly') : t('awsFlow.detected.daily')
      }`,
    ]);
  if (d.accounts) rows.push([t('awsFlow.detected.accounts'), <Ids ids={d.accounts} />]);
  if (d.regions) rows.push([t('awsFlow.detected.regions'), <Ids ids={d.regions} />]);
  if (d.flow_logs?.length)
    rows.push([
      t('awsFlow.detected.flowLogs'),
      <ul className="space-y-0.5">
        {d.flow_logs.map((f) => (
          <li key={f.id} dir="ltr" className="text-start font-mono text-[11px]">
            {f.id} → {f.resource_id}{' '}
            <span className="font-sans text-ink-muted">({t(`awsFlow.level.${f.level}`)})</span>
          </li>
        ))}
      </ul>,
    ]);
  if (d.fields?.length)
    rows.push([
      t('awsFlow.detected.fields'),
      <>
        <span dir="ltr" className="block break-all text-start font-mono text-[11px]">
          {d.fields.join(' ')}
        </span>
        {d.field_source && (
          <span className="text-ink-muted">{t(`awsFlow.fieldSource.${d.field_source}`)}</span>
        )}
      </>,
    ]);
  if (d.newest_record_end)
    rows.push([
      t('awsFlow.detected.newestRecord'),
      `${formatDateTime(d.newest_record_end)} (${formatRelative(d.newest_record_end)})`,
    ]);
  const s = d.sample;
  if (s)
    rows.push([
      t('awsFlow.detected.sample'),
      <>
        {t('awsFlow.detected.sampleLine', {
          records: s.records,
          lines: s.lines,
          errors: s.parse_errors,
          accept: s.accept,
          reject: s.reject,
        })}
        {s.vpcs.length > 0 && (
          <span className="block">
            VPC: <Ids ids={s.vpcs} />
          </span>
        )}
        {s.enis.length > 0 && (
          <span className="block">
            ENI: <Ids ids={s.enis} />
          </span>
        )}
      </>,
    ]);
  if (!rows.length) return null;
  return (
    <section className="rounded-md border border-line p-3" data-testid="flowlog-detected">
      <h5 className="mb-1 text-sm font-semibold">{t('awsFlow.detected.title')}</h5>
      <dl className="grid grid-cols-[auto_1fr] gap-x-4 gap-y-1">
        {rows.map(([k, v]) => (
          <div key={k} className="contents">
            <dt className="text-ink-muted">{k}</dt>
            <dd className="min-w-0">{v}</dd>
          </div>
        ))}
      </dl>
    </section>
  );
}

/** The result of a source Test: steps (shared step list with hints), warnings, Detected. */
export function FlowLogTestView({ r }: { r: FlowLogTestResult }) {
  const { t } = useTranslation();
  return (
    <div className="space-y-2 text-xs" data-testid="flowlog-test-result" data-ok={r.ok}>
      <AwsTestSteps steps={r.steps} />
      <TestWarnings warnings={r.warnings} />
      {r.ok && <p className="font-medium text-status-up">{t('awsFlow.test.ok')}</p>}
      <DetectedPanel d={r.detected} />
    </div>
  );
}

/** Per-source counters (cumulative since creation; zero ones folded away) and gauges. */
export function SourceCounters({ s }: { s: FlowLogSource }) {
  const { t } = useTranslation();
  const st = s.stats;
  const nonZero = FLOWLOG_COUNTERS.filter((k) => (st.counters?.[k] ?? 0) > 0);
  return (
    <section className="space-y-2 text-xs" data-testid="flowlog-counters">
      <dl className="grid grid-cols-[auto_1fr] gap-x-4 gap-y-1">
        <dt className="text-ink-muted">{t('awsFlow.col.lastPoll')}</dt>
        <dd>
          {st.last_poll
            ? t('awsFlow.stats.lastPoll', {
                time: formatDateTime(st.last_poll.at),
                records: formatCount(st.last_poll.records),
                ms: st.last_poll.ms,
              })
            : t('awsFlow.stats.never')}
        </dd>
        <dt className="text-ink-muted">{t('awsFlow.col.lag')}</dt>
        <dd>
          <bdi dir="ltr">{formatLag(st.lag_s)}</bdi>
        </dd>
        {st.last_error && (
          <>
            <dt className="text-ink-muted">{t('awsFlow.stats.lastError')}</dt>
            <dd className="text-status-down">
              {t([`errors.${st.last_error.code}`], { defaultValue: st.last_error.code })} ·{' '}
              {formatDateTime(st.last_error.at)}
            </dd>
          </>
        )}
      </dl>
      {nonZero.length > 0 && (
        <details>
          <summary className="cursor-pointer select-none font-medium">
            {t('awsFlow.stats.counters', {
              time: st.since ? formatDateTime(st.since) : '—',
            })}
          </summary>
          <dl className="mt-1 grid grid-cols-[auto_1fr] gap-x-4 gap-y-0.5">
            {nonZero.map((k) => (
              <div key={k} className="contents" data-counter={k}>
                <dt className="text-ink-muted">{t(`awsFlow.counter.${k}`)}</dt>
                <dd className="num tabular-nums">{formatCount(st.counters[k])}</dd>
              </div>
            ))}
          </dl>
        </details>
      )}
    </section>
  );
}

const POLICY_PARTS = [
  'reader_policy',
  'bucket_policy',
  'hop_caller_policy',
  'hop_trust_policy',
] as const;

/**
 * *Expected IAM policies* of a source (`POST /api/aws/flowlogs/policies`, the AwsPoliciesPanel
 * style): the reader's identity policy, the bucket policy for another account's bucket and the
 * connection's hop policies, with copy buttons. Collapsible; fetched when opened.
 */
export function FlowLogPoliciesPanel({ body }: { body: FlowLogTestRequest }) {
  const { t } = useTranslation();
  const toast = useToast();
  const [open, setOpen] = useState(false);
  // rendered for the values at opening (or *Refresh*): the requests share the AWS Test rate limit
  const [asked, setAsked] = useState<FlowLogTestRequest | null>(null);
  const stale = !!asked && JSON.stringify(asked) !== JSON.stringify(body);
  const q = useQuery({
    queryKey: qkFlowLogs.policies(asked ?? body),
    queryFn: () => endpointsFlowLogs.policies(asked ?? body),
    enabled: open && !!asked,
  });
  const copy = (p: Record<string, unknown>) => {
    void navigator.clipboard?.writeText(policyJson(p));
    toast.push('success', t('assistant.copied'));
  };
  return (
    <details
      className="rounded-md border border-line"
      open={open}
      onToggle={(e) => {
        const o = (e.currentTarget as HTMLDetailsElement).open;
        setOpen(o);
        if (o && !asked) setAsked(body);
      }}
      data-testid="flowlog-policies"
    >
      <summary className="cursor-pointer select-none px-3 py-2 text-sm font-semibold">
        {t('awsFlow.policies.title')}
      </summary>
      <div className="space-y-3 border-t border-line p-3 text-xs">
        <p className="text-ink-muted">{t('awsFlow.policies.intro')}</p>
        {stale && (
          <p className="flex flex-wrap items-center gap-2 text-status-warning">
            {t('awsFlow.policies.stale')}
            <Button size="sm" onClick={() => setAsked(body)} data-testid="policies-refresh">
              {t('awsFlow.policies.refresh')}
            </Button>
          </p>
        )}
        {q.isLoading && <Spinner className="h-4 w-4" />}
        <ErrorBox error={q.error} />
        {q.data && (
          <PolicyList
            parts={POLICY_PARTS.filter((k) => q.data[k]).map((k) => ({
              key: k,
              title: t(`awsFlow.policies.${k}`),
              policy: q.data[k]!,
            }))}
            notes={q.data.notes}
            onCopy={copy}
          />
        )}
      </div>
    </details>
  );
}
