// [1.10.0] Create / edit one VPC flow-log source (architecture § 15.2.15, drawer): name, enabled,
// destination, connection + access (AwsAccessBlock), region, the S3 or CloudWatch Logs fields,
// advanced limits with their reasons, Test (steps + Detected) and the expected IAM policies.
import { useMemo, useState, type FormEvent, type ReactNode } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { useTranslation } from 'react-i18next';
import { isApiError } from '../../api/client';
import { endpoints4, qk4 } from '../../api/endpoints4';
import { endpointsFlowLogs, qkFlowLogs } from '../../api/endpointsFlowLogs';
import type {
  FlowLogSource,
  FlowLogSourceIn,
  FlowLogTestResult,
  FlowLogVolumeEstimate,
} from '../../api/types';
import { FLOWLOG_DESTINATIONS, FLOWLOG_LAYOUTS } from '../../api/types';
import { awsTestFor, rememberAwsTest } from '../../lib/aws';
import { formatDateTime } from '../../lib/format';
import {
  CWL_LIMIT_KEYS,
  fieldsMissing,
  flowLogErrors,
  flowLogFormFrom,
  flowLogInput,
  flowLogKey,
  parseFields,
  SOURCE_LIMIT_KEYS,
  SOURCE_LIMITS,
  splitList,
  testRequiredReason,
  type FlowLogForm,
} from '../../lib/flowLogs';
import { cardAnchor } from '../../lib/settingsIndex';
import { Drawer } from '../Drawer';
import { useToast } from '../toast';
import {
  Button,
  Checkbox,
  ErrorBox,
  Field,
  FieldGroup,
  Input,
  Notice,
  Select,
  Textarea,
  CHIP,
  CHIP_TONE,
  cx,
} from '../ui';
import { AwsAccessBlock, type AccessValue } from './AwsAccessBlock';
import {
  FlowLogPoliciesPanel,
  FlowLogTestView,
  RawUsage,
  SourceCounters,
  VolumeEstimate,
} from './FlowLogParts';
import { useHelpFieldId } from '../HelpTip';

function Err({ k }: { k?: string }) {
  const { t } = useTranslation();
  if (!k) return null;
  return (
    <span className="text-status-down" data-error={k}>
      {t(`awsFlow.err.${k}`)}
    </span>
  );
}

/** A list typed as text (commas / spaces), echoed as chips; empty = all. */
/** chips shown under a list field (display only; the field keeps every item) */
const CHIPS_SHOWN = 50;

function ListField({
  label,
  hint,
  value,
  err,
  onChange,
  placeholder,
  testId,
  help,
}: {
  label: string;
  hint: string;
  /** [help] the (i) of the list */
  help?: string;
  value: string;
  err?: string;
  onChange: (v: string) => void;
  placeholder: string;
  testId: string;
}) {
  const { t } = useTranslation();
  const items = splitList(value);
  const fieldId = useHelpFieldId();
  // display only: at most CHIPS_SHOWN chips, the rest counted (every item is still saved)
  const more = items.length - CHIPS_SHOWN;
  return (
    <Field
      label={label}
      hint={err ? <Err k={err} /> : hint}
      help={help ? { key: help, fieldId } : undefined}
    >
      <Input
        id={fieldId}
        value={value}
        onChange={(e) => onChange(e.target.value)}
        dir="ltr"
        placeholder={placeholder}
        aria-invalid={!!err}
        data-testid={testId}
      />
      {items.length > 0 && (
        <span className="mt-1 flex flex-wrap gap-1" dir="ltr">
          {items.slice(0, CHIPS_SHOWN).map((x) => (
            <span key={x} className={cx(CHIP, CHIP_TONE.neutral, '!h-6 font-mono !text-[11px]')}>
              {x}
            </span>
          ))}
          {more > 0 && (
            <span
              className={cx(CHIP, CHIP_TONE.neutral, '!h-6 !text-[11px]')}
              data-testid={`${testId}-more`}
            >
              {t('awsFlow.form.chipsMore', { count: more })}
            </span>
          )}
        </span>
      )}
    </Field>
  );
}

export function FlowLogSourceForm({
  source: s,
  prefill,
  requireTest,
  onClose,
  onSaved,
}: {
  source: FlowLogSource | null;
  /** a Discover row's prefill (new source only) */
  prefill?: FlowLogSourceIn | null;
  /** `cloud_traffic_require_test` (protection, ON by default) */
  requireTest: boolean;
  onClose: () => void;
  onSaved: (s: FlowLogSource) => void;
}) {
  const { t } = useTranslation();
  const qc = useQueryClient();
  const toast = useToast();
  const conns = useQuery({ queryKey: qk4.connections, queryFn: endpoints4.connections });
  const def = conns.data?.find((c) => c.is_default) ?? null;
  const [f, setF] = useState<FlowLogForm>(() =>
    flowLogFormFrom(s ?? prefill ?? null, def?.region ?? ''),
  );
  const [result, setResult] = useState<FlowLogTestResult | null>(null);
  // the estimate survives a later Test that stopped before `parse`
  const [lastEstimate, setLastEstimate] = useState<FlowLogVolumeEstimate | null>(null);
  const [, force] = useState(0);
  const set = <K extends keyof FlowLogForm>(k: K, v: FlowLogForm[K]) =>
    setF((x) => ({ ...x, [k]: v }));
  const id = s?.id ?? null;
  const selectedConn = f.connection_id
    ? (conns.data?.find((c) => String(c.id) === f.connection_id) ?? null)
    : def;
  const errs = flowLogErrors(f, selectedConn?.auth_mode ?? null);
  const invalid = Object.keys(errs).length > 0;
  const input = useMemo(() => flowLogInput(f), [f]);
  const key = useMemo(() => flowLogKey(id, f), [id, f]);
  const storedKey = s ? flowLogKey(id, flowLogFormFrom(s)) : '';
  const testId = awsTestFor(key);
  // an enabled source needs a Test of exactly these values (new, changed, or being enabled)
  const needsTest = requireTest && f.enabled && (!s || key !== storedKey || !s.enabled) && !testId;
  const s3 = f.destination === 's3';
  const missingFields = s3 ? [] : fieldsMissing(parseFields(f.fields));
  const access: AccessValue = {
    connection_id: f.connection_id,
    mode: f.mode,
    role_arn: f.role_arn,
    external_id: f.external_id,
  };

  const save = useMutation({
    mutationFn: () => {
      const body: FlowLogSourceIn = { ...input, ...(testId ? { test_id: testId } : {}) };
      return s ? endpointsFlowLogs.updateSource(s.id, body) : endpointsFlowLogs.createSource(body);
    },
    onSuccess: (r) => {
      toast.push('success', t('common.saved'));
      void qc.invalidateQueries({ queryKey: qkFlowLogs.sources });
      onSaved(r);
    },
  });
  const test = useMutation({
    mutationFn: () => endpointsFlowLogs.test({ source_id: id, source: input }),
    onMutate: () => setResult(null),
    onSuccess: (r) => {
      setResult(r);
      if (r.detected.estimate) setLastEstimate(r.detected.estimate);
      if (r.ok && r.test_id) {
        rememberAwsTest(key, r.test_id, r.expires_at);
        force((n) => n + 1);
      }
      if (s) void qc.invalidateQueries({ queryKey: qkFlowLogs.sources });
    },
  });
  const submit = (e: FormEvent) => {
    e.preventDefault();
    if (!invalid && !needsTest) save.mutate();
  };
  const testRequired =
    isApiError(save.error) && save.error.code === 'test_required'
      ? (testRequiredReason(save.error.details) ?? 'changed')
      : null;
  const limitField = (k: (typeof SOURCE_LIMIT_KEYS)[number]): ReactNode => {
    const r = SOURCE_LIMITS[k];
    return (
      <Field
        key={k}
        label={t(`awsFlow.form.limit.${k}.label`)}
        help={`help.awsFlowSource.${k}`}
        hint={
          <>
            <span className={cx('block', errs[k] && 'text-status-down')}>
              {errs[k] === 'tailSafety'
                ? t('awsFlow.err.tailSafety')
                : t('awsFlow.limits.range', { min: r.min, max: r.max, def: r.def })}
            </span>
            <span className="block">{t(`awsFlow.form.limit.${k}.reason`)}</span>
          </>
        }
      >
        <Input
          type="number"
          min={r.min}
          max={r.max}
          value={f[k]}
          onChange={(e) => set(k, e.target.value)}
          dir="ltr"
          aria-invalid={!!errs[k]}
          data-testid={`flowlog-${k}`}
        />
      </Field>
    );
  };
  // [1.10.0 search] the latest estimate of this form session (never blocks the toggle)
  const estimate = result?.detected.estimate ?? lastEstimate;
  const rereads = Math.round(Number(f.cwl_overlap_s) / Math.max(1, Number(f.cwl_slice_s))) + 1;

  return (
    <Drawer
      open
      title={s ? t('awsFlow.form.titleEdit', { name: s.name }) : t('awsFlow.form.titleNew')}
      onClose={onClose}
      testId="flowlog-source-form"
    >
      <form onSubmit={submit} className="space-y-4" data-anchor={cardAnchor('awsFlowLogSource')}>
        <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
          <Field
            label={t('awsFlow.form.name')}
            required
            hint={<Err k={errs.name} />}
            help="help.awsFlowSource.name"
          >
            <Input
              value={f.name}
              onChange={(e) => set('name', e.target.value)}
              maxLength={128}
              aria-invalid={!!errs.name}
              data-testid="flowlog-name"
            />
          </Field>
          <div className="flex items-end pb-2">
            <Checkbox
              label={t('awsFlow.form.enabled')}
              checked={f.enabled}
              onChange={(v) => set('enabled', v)}
              help="help.awsFlowSource.enabled"
            />
          </div>
        </div>

        <FieldGroup label={t('awsFlow.form.destination')} help="help.awsFlowSource.destination">
          <div role="radiogroup" className="flex flex-wrap gap-4 text-sm">
            {FLOWLOG_DESTINATIONS.map((d) => (
              <label key={d} className="inline-flex items-center gap-1.5">
                <input
                  type="radio"
                  name="flowlog_destination"
                  checked={f.destination === d}
                  onChange={() => set('destination', d)}
                  data-testid={`flowlog-dest-${d}`}
                />
                {t(`awsFlow.destination.${d}`)}
              </label>
            ))}
          </div>
        </FieldGroup>

        <AwsAccessBlock
          value={access}
          connections={conns.data}
          errors={errs.access ?? {}}
          onChange={(v) =>
            setF((x) => ({
              ...x,
              connection_id: v.connection_id,
              mode: v.mode,
              role_arn: v.role_arn,
              external_id: v.external_id,
            }))
          }
          showPolicies={false}
        />

        <Field
          label={t('awsFlow.form.region')}
          help="help.awsFlowSource.region"
          required
          hint={errs.region ? <Err k={errs.region} /> : t('awsFlow.form.regionHint')}
        >
          <Input
            value={f.region}
            onChange={(e) => set('region', e.target.value)}
            dir="ltr"
            placeholder="eu-west-1"
            aria-invalid={!!errs.region}
            data-testid="flowlog-region"
          />
        </Field>

        {s3 ? (
          <div className="grid grid-cols-1 gap-3 sm:grid-cols-2" data-testid="flowlog-s3">
            <Field
              label={t('awsFlow.form.bucket')}
              required
              hint={<Err k={errs.bucket} />}
              help="help.awsFlowSource.bucket"
            >
              <Input
                value={f.bucket}
                onChange={(e) => set('bucket', e.target.value)}
                dir="ltr"
                placeholder="example-flow-logs"
                aria-invalid={!!errs.bucket}
                data-testid="flowlog-bucket"
              />
            </Field>
            <Field
              label={t('awsFlow.form.bucketOwner')}
              help="help.awsFlowSource.bucketOwner"
              required
              hint={
                errs.bucket_owner ? (
                  <Err k={errs.bucket_owner} />
                ) : (
                  t('awsFlow.form.bucketOwnerHint')
                )
              }
            >
              <Input
                value={f.bucket_owner}
                onChange={(e) => set('bucket_owner', e.target.value)}
                dir="ltr"
                inputMode="numeric"
                placeholder="123456789010"
                aria-invalid={!!errs.bucket_owner}
                data-testid="flowlog-bucket-owner"
              />
            </Field>
            <Field
              label={t('awsFlow.form.prefix')}
              help="help.awsFlowSource.prefix"
              className="sm:col-span-2"
              hint={errs.prefix ? <Err k={errs.prefix} /> : t('awsFlow.form.prefixHint')}
            >
              <Input
                value={f.prefix}
                onChange={(e) => set('prefix', e.target.value)}
                dir="ltr"
                placeholder="central/"
                aria-invalid={!!errs.prefix}
                data-testid="flowlog-prefix"
              />
            </Field>
            <Field label={t('awsFlow.form.layout')} help="help.awsFlowSource.layout">
              <Select
                value={f.layout}
                onChange={(e) => set('layout', e.target.value as FlowLogForm['layout'])}
                data-testid="flowlog-layout"
              >
                {FLOWLOG_LAYOUTS.map((l) => (
                  <option key={l} value={l}>
                    {t(`awsFlow.layout.${l}`)}
                  </option>
                ))}
              </Select>
            </Field>
            <Field label={t('awsFlow.form.hourly')} help="help.awsFlowSource.hourly">
              <Select
                value={f.hourly}
                onChange={(e) => set('hourly', e.target.value as FlowLogForm['hourly'])}
              >
                {(['auto', 'yes', 'no'] as const).map((h) => (
                  <option key={h} value={h}>
                    {t(`awsFlow.form.hourlyOpt.${h}`)}
                  </option>
                ))}
              </Select>
            </Field>
            <ListField
              label={t('awsFlow.form.logAccounts')}
              hint={t('awsFlow.form.emptyAll')}
              value={f.log_accounts}
              err={errs.log_accounts}
              onChange={(v) => set('log_accounts', v)}
              placeholder="123456789010"
              testId="flowlog-log-accounts"
              help="help.awsFlowSource.logAccounts"
            />
            <ListField
              label={t('awsFlow.form.logRegions')}
              hint={t('awsFlow.form.emptyAll')}
              value={f.log_regions}
              err={errs.log_regions}
              onChange={(v) => set('log_regions', v)}
              placeholder="eu-west-1"
              testId="flowlog-log-regions"
              help="help.awsFlowSource.logRegions"
            />
            <div className="sm:col-span-2">
              <ListField
                label={t('awsFlow.form.flowLogIds')}
                hint={t('awsFlow.form.emptyAll')}
                value={f.flow_log_ids}
                err={errs.flow_log_ids}
                onChange={(v) => set('flow_log_ids', v)}
                placeholder="fl-0123456789abcdef0"
                testId="flowlog-ids"
                help="help.awsFlowSource.flowLogIds"
              />
            </div>
          </div>
        ) : (
          <div className="grid grid-cols-1 gap-3 sm:grid-cols-2" data-testid="flowlog-cwl">
            <Field
              label={t('awsFlow.form.logGroup')}
              help="help.awsFlowSource.logGroup"
              required
              className="sm:col-span-2"
              hint={errs.log_group ? <Err k={errs.log_group} /> : t('awsFlow.form.logGroupHint')}
            >
              <Input
                value={f.log_group}
                onChange={(e) => set('log_group', e.target.value)}
                dir="ltr"
                placeholder="/aws/vpc/flowlogs"
                aria-invalid={!!errs.log_group}
                data-testid="flowlog-log-group"
              />
            </Field>
            <Field
              label={t('awsFlow.form.streamPrefix')}
              help="help.awsFlowSource.streamPrefix"
              hint={
                errs.stream_prefix ? (
                  <Err k={errs.stream_prefix} />
                ) : (
                  t('awsFlow.form.streamPrefixHint')
                )
              }
            >
              <Input
                value={f.stream_prefix}
                onChange={(e) => set('stream_prefix', e.target.value)}
                dir="ltr"
                placeholder="eni-0abc"
                data-testid="flowlog-stream-prefix"
              />
            </Field>
            <Field
              label={t('awsFlow.form.fields')}
              help="help.awsFlowSource.fields"
              className="sm:col-span-2"
              hint={
                errs.fields ? (
                  <Err k={errs.fields} />
                ) : missingFields.length ? (
                  <span className="text-status-warning" data-testid="fields-missing">
                    {t('awsFlow.form.fieldsMissing', { list: missingFields.join(', ') })}
                  </span>
                ) : (
                  t('awsFlow.form.fieldsHint')
                )
              }
            >
              <Textarea
                value={f.fields}
                rows={3}
                onChange={(e) => set('fields', e.target.value)}
                dir="ltr"
                spellCheck={false}
                className="font-mono text-[11px]"
                placeholder="${version} ${vpc-id} ${subnet-id} ${interface-id} ${srcaddr} ${dstaddr} …"
                data-testid="flowlog-fields"
              />
            </Field>
          </div>
        )}

        {/* [1.10.0 search] the record store of this source: OFF by default, the Test's estimate */}
        <section
          className="space-y-2 rounded-md border border-line p-3"
          data-testid="flowlog-raw-store"
          data-on={f.raw_store}
        >
          <Checkbox
            label={t('awsFlow.raw.toggle')}
            checked={f.raw_store}
            onChange={(v) => set('raw_store', v)}
            help="help.awsFlowSource.raw_store"
          />
          <p className="text-xs text-ink-muted">{t('awsFlow.raw.toggleHint')}</p>
          <div className="text-xs">
            {estimate ? (
              <VolumeEstimate e={estimate} />
            ) : (
              <span className="text-ink-muted" data-testid="flowlog-estimate-none">
                {t('awsFlow.raw.runTest')}
              </span>
            )}
          </div>
          {s?.raw && <RawUsage raw={s.raw} />}
        </section>

        <details className="rounded-md border border-line" data-testid="flowlog-advanced">
          <summary className="cursor-pointer select-none px-3 py-2 text-sm font-semibold">
            {t('awsFlow.form.advanced')}
          </summary>
          <div className="space-y-3 border-t border-line p-3">
            <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
              {SOURCE_LIMIT_KEYS.filter((k) => !s3 || !CWL_LIMIT_KEYS.includes(k)).map(limitField)}
            </div>
            {!s3 && Number.isFinite(rereads) && (
              <p className="text-xs text-ink-muted" data-testid="cwl-rereads">
                {t('awsFlow.form.cwlRereads', { n: rereads })}
              </p>
            )}
            <Field
              label={t('awsFlow.form.kms')}
              help="help.awsFlowSource.kms"
              hint={errs.kms_key_arn ? <Err k={errs.kms_key_arn} /> : t('awsFlow.form.kmsHint')}
            >
              <Input
                value={f.kms_key_arn}
                onChange={(e) => set('kms_key_arn', e.target.value)}
                dir="ltr"
                placeholder="arn:aws:kms:eu-west-1:123456789010:key/…"
                aria-invalid={!!errs.kms_key_arn}
              />
            </Field>
          </div>
        </details>

        {s && <SourceCounters s={s} />}

        {testRequired && (
          <Notice tone="warning" className="text-[13.5px]">
            <span data-testid="flowlog-test-required">
              {t(`awsFlow.form.testRequired.${testRequired}`)}
            </span>
          </Notice>
        )}
        <ErrorBox error={testRequired ? null : save.error} />
        <div className="flex flex-wrap items-center justify-end gap-2">
          {needsTest && (
            <p className="me-auto text-xs text-status-warning" data-testid="flowlog-needs-test">
              {t('awsFlow.form.needsTest')}
            </p>
          )}
          <Button
            onClick={() => test.mutate()}
            busy={test.isPending}
            disabled={invalid}
            data-testid="flowlog-test"
          >
            {t('awsFlow.form.test')}
          </Button>
          <Button
            type="submit"
            variant="primary"
            busy={save.isPending}
            disabled={invalid || needsTest}
            data-testid="flowlog-save"
          >
            {s ? t('common.save') : t('awsFlow.form.create')}
          </Button>
        </div>
        {s?.last_test && (
          <p className="text-xs text-ink-muted">
            {t('assistant.settings.lastTest', {
              result: s.last_test.ok ? t('assistant.test.okShort') : (s.last_test.error_code ?? ''),
              time: formatDateTime(s.last_test.at),
              by: s.last_test.by,
            })}
          </p>
        )}
        {isApiError(test.error) && test.error.code === 'rate_limited' ? (
          <p role="alert" className="text-sm text-status-down" data-testid="test-rate-limited">
            {t('aws.form.rateLimited')}
          </p>
        ) : (
          <ErrorBox error={test.error} />
        )}
        {result && <FlowLogTestView r={result} />}
        {!invalid && <FlowLogPoliciesPanel body={{ source_id: id, source: input }} />}
      </form>
    </Drawer>
  );
}
