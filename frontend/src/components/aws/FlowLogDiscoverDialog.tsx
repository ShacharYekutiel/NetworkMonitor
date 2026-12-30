// [1.10.0] *Discover flow logs* (architecture § 15.2.15): connection + access + region → a live
// DescribeFlowLogs (`POST /api/cloud/traffic/discover`); unsupported rows greyed with the reason;
// *Use* opens the source form prefilled.
import { Fragment, useState } from 'react';
import { useMutation, useQuery } from '@tanstack/react-query';
import { useTranslation } from 'react-i18next';
import { endpoints4, qk4 } from '../../api/endpoints4';
import { endpointsFlowLogs } from '../../api/endpointsFlowLogs';
import type { FlowLogDestination, FlowLogDiscovered, FlowLogSourceIn } from '../../api/types';
import { accessErrors, isRegion, normalizeAccess } from '../../lib/aws';
import { Button, ErrorBox, Field, Input, Modal, Notice, Select, Table, cx, td, th } from '../ui';
import { CELL_PINNED_END } from '../kitTable';
import { AwsAccessBlock, type AccessValue } from './AwsAccessBlock';

/**
 * The destination column (owner AWS retest, 1.10): an S3 bucket / ARN must never be squeezed to a
 * couple of letters per line. The column keeps a minimum width, long values wrap to a few lines at
 * their natural separators first (a <wbr> after each `/` `:` `.` `_`) and only then anywhere, as a
 * last resort; the full value is always in the title.
 * NET-255: with that column the table no longer fit the 760px dialog and pushed status and *Use*
 * out of view. The dialog is now the 1080px one (capped by the viewport), the destination is capped
 * at 18rem so it wraps instead of widening the table, and the action column is pinned (sticky,
 * opaque) at the inline-end edge, so *Use* stays visible when the table does scroll (e.g. 400px).
 */
const DEST_CELL = 'min-w-[13rem] max-w-[18rem]';
const DEST_VALUE = 'block font-mono text-[11px] [overflow-wrap:anywhere]';

function breakAtSeparators(value: string) {
  return value
    .replace(/([/:._])/g, '$1\n')
    .split('\n')
    .filter((part) => part !== '')
    .map((part, i) => (
      <Fragment key={i}>
        {i > 0 && <wbr />}
        {part}
      </Fragment>
    ));
}

export function FlowLogDiscoverDialog({
  sourceNames,
  onUse,
  onClose,
}: {
  /** id → name of the existing sources ("already a source") */
  sourceNames: Map<number, string>;
  onUse: (prefill: FlowLogSourceIn) => void;
  onClose: () => void;
}) {
  const { t } = useTranslation();
  const conns = useQuery({ queryKey: qk4.connections, queryFn: endpoints4.connections });
  const def = conns.data?.find((c) => c.is_default) ?? null;
  const [access, setAccess] = useState<AccessValue>({
    connection_id: '',
    mode: 'direct',
    role_arn: '',
    external_id: '',
  });
  const [region, setRegion] = useState('');
  const [dest, setDest] = useState<FlowLogDestination | ''>('');
  const conn = access.connection_id
    ? (conns.data?.find((c) => String(c.id) === access.connection_id) ?? null)
    : def;
  const effRegion = region.trim() || conn?.region || '';
  const a = normalizeAccess({
    mode: access.mode,
    role_arn: access.role_arn,
    external_id: access.external_id,
  });
  const errs = accessErrors(a, conn?.auth_mode ?? null);
  const run = useMutation({
    mutationFn: () =>
      endpointsFlowLogs.discover({
        connection_id: access.connection_id ? Number(access.connection_id) : null,
        access: a.mode === 'direct' ? null : a,
        region: effRegion,
        destination: dest || null,
      }),
  });
  const use = (x: FlowLogDiscovered) => {
    if (!x.prefill) return;
    // the dialog's connection, access and region unless the prefill names its own
    onUse({
      connection_id: access.connection_id ? Number(access.connection_id) : null,
      access: a,
      region: effRegion,
      ...x.prefill,
    });
  };
  const r = run.data;
  return (
    <Modal
      open
      wide="xl"
      title={t('awsFlow.discover.title')}
      onClose={onClose}
      testId="flowlog-discover"
      footer={
        <>
          <Button onClick={onClose}>{t('common.close')}</Button>
          <Button
            variant="primary"
            busy={run.isPending}
            disabled={Object.keys(errs).length > 0 || !isRegion(effRegion)}
            onClick={() => run.mutate()}
            data-testid="discover-run"
          >
            {t('awsFlow.discover.run')}
          </Button>
        </>
      }
    >
      <div className="space-y-4 text-sm">
        <p className="text-xs text-ink-muted">{t('awsFlow.discover.intro')}</p>
        <AwsAccessBlock
          value={access}
          connections={conns.data}
          errors={errs}
          onChange={setAccess}
          showPolicies={false}
        />
        <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
          <Field
            label={t('awsFlow.form.region')}
            hint={t('awsFlow.discover.regionHint')}
            help="help.awsFlowDiscover.region"
          >
            <Input
              value={region}
              onChange={(e) => setRegion(e.target.value)}
              placeholder={conn?.region ?? 'eu-west-1'}
              dir="ltr"
              data-testid="discover-region"
            />
          </Field>
          <Field label={t('awsFlow.form.destination')} help="help.awsFlowDiscover.destination">
            <Select
              value={dest}
              onChange={(e) => setDest(e.target.value as FlowLogDestination | '')}
            >
              <option value="">{t('awsFlow.discover.allDestinations')}</option>
              <option value="s3">{t('awsFlow.destination.s3')}</option>
              <option value="cwl">{t('awsFlow.destination.cwl')}</option>
            </Select>
          </Field>
        </div>
        <ErrorBox error={run.error} />
        {r?.error && (
          <Notice tone="warning" className="text-[13.5px]">
            <span data-testid="discover-denied" data-code={r.error.code}>
              {r.error.code === 'aws_ec2_access_denied'
                ? t('awsFlow.discover.denied')
                : t([`errors.${r.error.code}`], { defaultValue: r.error.code })}
            </span>
          </Notice>
        )}
        {r && !r.error && r.items.length === 0 && (
          <p className="text-ink-muted" data-testid="discover-empty">
            {t('awsFlow.discover.empty')}
          </p>
        )}
        {r && r.items.length > 0 && (
          <Table>
            <thead>
              <tr>
                <th className={th}>{t('awsFlow.discover.col.flowLog')}</th>
                <th className={th}>{t('awsFlow.discover.col.resource')}</th>
                <th className={cx(th, DEST_CELL)}>{t('awsFlow.discover.col.destination')}</th>
                <th className={th}>{t('awsFlow.discover.col.format')}</th>
                <th className={th}>{t('awsFlow.discover.col.status')}</th>
                <th className={cx(th, CELL_PINNED_END)} />
              </tr>
            </thead>
            <tbody>
              {r.items.map((x) => (
                <tr
                  key={x.flow_log_id}
                  data-flow-log={x.flow_log_id}
                  data-supported={x.supported}
                  className={cx(!x.supported && 'text-ink-subtle')}
                >
                  <td className={td}>
                    <bdi dir="ltr" className="whitespace-nowrap font-mono text-xs">
                      {x.flow_log_id}
                    </bdi>
                  </td>
                  <td className={td}>
                    <bdi dir="ltr" className="block whitespace-nowrap font-mono text-xs">
                      {x.resource_id}
                    </bdi>
                    <span className="text-xs">{t(`awsFlow.level.${x.level}`)}</span>
                  </td>
                  <td className={cx(td, DEST_CELL)} data-testid="discover-destination">
                    <span className="block text-xs">
                      {t(`awsFlow.destination.${x.destination_type}`)}
                    </span>
                    <bdi dir="ltr" className={DEST_VALUE} title={x.destination}>
                      {breakAtSeparators(x.destination)}
                    </bdi>
                  </td>
                  <td className={cx(td, 'max-w-[14rem]')}>
                    <bdi
                      dir="ltr"
                      className="block truncate font-mono text-[11px]"
                      title={x.log_format}
                    >
                      {x.log_format}
                    </bdi>
                  </td>
                  <td className={cx(td, 'text-xs')}>
                    <bdi dir="ltr">{x.status}</bdi>
                    {x.source_id !== null && (
                      <span className="block text-ink-muted" data-testid="already-source">
                        {t('awsFlow.discover.already', {
                          name: sourceNames.get(x.source_id) ?? `#${x.source_id}`,
                        })}
                      </span>
                    )}
                  </td>
                  <td className={cx(td, CELL_PINNED_END)} data-testid="discover-action">
                    {x.supported ? (
                      <Button size="sm" onClick={() => use(x)} data-testid="discover-use">
                        {t('awsFlow.discover.use')}
                      </Button>
                    ) : (
                      <span
                        className="inline-block max-w-[10rem] whitespace-normal text-xs"
                        data-testid="unsupported-reason"
                      >
                        {t(`awsFlow.discover.reason.${x.reason ?? 'other'}`)}
                      </span>
                    )}
                  </td>
                </tr>
              ))}
            </tbody>
          </Table>
        )}
        {r?.truncated && (
          <p className="text-xs text-status-warning">{t('awsFlow.discover.truncated')}</p>
        )}
      </div>
    </Modal>
  );
}
