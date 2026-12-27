// [1.11 stage C] One discovery rule (api.md § [1.11 stage C] Discovery rules): its settings (an admin
// edits exactly the fields the rule lists in `editable`; `keep_days` is always 0 = keep forever and is
// shown read-only), its preview (SNMP rules) and its objects, paged, with present / gone, first / last
// seen, missing since, the sensor's status and a monitor selector limited to `monitor_choices`.
import { useEffect, useState } from 'react';
import { Link } from 'react-router';
import { useInfiniteQuery, useMutation, useQueryClient } from '@tanstack/react-query';
import { useTranslation } from 'react-i18next';
import {
  editableOnly,
  qkRules,
  rulesApi,
  type DiscoveredObject,
  type MissingPolicy,
  type MonitorChoice,
  type ObjectState,
  type Rule,
  type RulePatch,
} from '../../api/discoveryRules';
import { formatDateTime } from '../../lib/format';
import { useAuth } from '../../hooks/auth';
import { useToast } from '../toast';
import { HelpTip } from '../HelpTip';
import { StatusBadge } from '../Status';
import {
  Button,
  Empty,
  Field,
  Input,
  Loading,
  Modal,
  ModalActions,
  SegmentedControl,
  Select,
  TAG,
  TAG_TONE,
  Table,
  cx,
  td,
  th,
} from '../ui';
import { PreviewView, RuleErrorBox, ruleName } from './DiscoveryParts';

const POLICIES: MissingPolicy[] = ['alert', 'warning', 'pause_after_days'];
const PAGE = 100;

function keyText(k: unknown): string {
  return typeof k === 'string' ? k : JSON.stringify(k);
}

/** The scalar settings an admin edits here (only those in `editable`). */
function SettingsForm({ rule, deviceId }: { rule: Rule; deviceId: number }) {
  const { t } = useTranslation();
  const { isAdmin } = useAuth();
  const qc = useQueryClient();
  const toast = useToast();
  const ed = (f: keyof RulePatch) => isAdmin && rule.editable.includes(f);
  const num = (v: number | null) => (v === null ? '' : String(v));
  const [max, setMax] = useState(num(rule.max_objects));
  const [policy, setPolicy] = useState<MissingPolicy>(rule.missing_policy);
  const [days, setDays] = useState(num(rule.missing_days));
  const [interval, setInterval] = useState(num(rule.sync_interval_s));
  useEffect(() => {
    setMax(num(rule.max_objects));
    setPolicy(rule.missing_policy);
    setDays(num(rule.missing_days));
    setInterval(num(rule.sync_interval_s));
  }, [rule.max_objects, rule.missing_policy, rule.missing_days, rule.sync_interval_s]);
  const toNum = (s: string) => (s.trim() === '' ? null : Number(s));
  const body: RulePatch = {};
  if (ed('max_objects') && toNum(max) !== rule.max_objects) body.max_objects = toNum(max);
  if (ed('missing_policy') && policy !== rule.missing_policy) body.missing_policy = policy;
  if (ed('missing_days') && toNum(days) !== rule.missing_days) body.missing_days = toNum(days);
  if (ed('sync_interval_s') && toNum(interval) !== rule.sync_interval_s)
    body.sync_interval_s = toNum(interval);
  const send = editableOnly(rule, body);
  const dirty = Object.keys(send).length > 0;
  const bad = Object.values(send).some((v) => typeof v === 'number' && !Number.isFinite(v));
  const save = useMutation({
    mutationFn: () => rulesApi.patch(rule.rule_id, send),
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: qkRules.device(deviceId) });
      toast.push('success', t('links.disc.saved'));
    },
  });
  const anyEditable =
    ed('max_objects') || ed('missing_policy') || ed('missing_days') || ed('sync_interval_s');
  const showRules = rule.kind === 'instance_set';
  return (
    <section className="grid gap-3" data-testid="rule-settings">
      <div className="grid gap-3 sm:grid-cols-2">
        {ed('max_objects') && (
          <Field label={t('links.disc.field.max_objects')} help="help.discovery.maxObjects">
            <Input
              type="number"
              min={1}
              inputMode="numeric"
              value={max}
              onChange={(e) => setMax(e.target.value)}
              data-testid="rule-max"
            />
          </Field>
        )}
        {ed('missing_policy') && (
          <Field label={t('links.disc.field.missing_policy')} help="help.discovery.missingPolicy">
            <Select
              value={policy}
              onChange={(e) => setPolicy(e.target.value as MissingPolicy)}
              data-testid="rule-policy"
            >
              {POLICIES.map((p) => (
                <option key={p} value={p}>
                  {t(`links.disc.policy.${p}`)}
                </option>
              ))}
            </Select>
          </Field>
        )}
        {ed('missing_days') && policy === 'pause_after_days' && (
          <Field label={t('links.disc.field.missing_days')} help="help.discovery.missingDays">
            <Input
              type="number"
              min={1}
              inputMode="numeric"
              value={days}
              onChange={(e) => setDays(e.target.value)}
              data-testid="rule-days"
            />
          </Field>
        )}
        {ed('sync_interval_s') && (
          <Field label={t('links.disc.field.sync_interval_s')} help="help.discovery.interval">
            <Input
              type="number"
              inputMode="numeric"
              value={interval}
              placeholder={t('links.disc.field.intervalDefault')}
              onChange={(e) => setInterval(e.target.value)}
              data-testid="rule-interval"
            />
          </Field>
        )}
      </div>
      <dl className="m-0 grid gap-1 text-[13.5px]">
        <div className="flex flex-wrap items-center gap-2" data-testid="rule-keep">
          <dt className="text-ink-muted" id={`rule-keep-${rule.rule_id}`}>
            {t('links.disc.field.keep_days')}
          </dt>
          <dd className="m-0 font-medium" aria-labelledby={`rule-keep-${rule.rule_id}`}>
            {t('links.disc.keepForever')}
          </dd>
          <HelpTip helpKey="help.discovery.keepDays" fieldId={`rule-keep-${rule.rule_id}`} />
        </div>
        {!ed('missing_policy') && rule.kind !== 'instance_set' && (
          <div className="flex flex-wrap gap-2">
            <dt className="text-ink-muted">{t('links.disc.field.missing_policy')}</dt>
            <dd className="m-0">{t('links.disc.policy.pause')}</dd>
          </div>
        )}
        {!ed('sync_interval_s') && rule.kind === 'snmp_table' && (
          <div className="flex flex-wrap gap-2">
            <dt className="text-ink-muted">{t('links.disc.field.sync_interval_s')}</dt>
            <dd className="m-0">{t('links.disc.field.intervalDefault')}</dd>
          </div>
        )}
        {showRules && (
          <div className="flex flex-wrap gap-2" data-testid="rule-rules">
            <dt className="text-ink-muted">{t('links.disc.field.rules')}</dt>
            <dd className="m-0">
              {rule.rules === null || rule.rules === undefined
                ? t('links.disc.rulesTemplate')
                : t('links.disc.rulesOwn')}
            </dd>
          </div>
        )}
      </dl>
      {anyEditable && (
        <div className="flex justify-end">
          <Button
            variant="primary"
            size="sm"
            disabled={!dirty || bad}
            busy={save.isPending}
            onClick={() => save.mutate()}
            data-testid="rule-save"
          >
            {t('links.disc.save')}
          </Button>
        </div>
      )}
      <RuleErrorBox error={save.error} />
    </section>
  );
}

function MonitorCell({ rule, o }: { rule: Rule; o: DiscoveredObject }) {
  const { t } = useTranslation();
  const { isAdmin } = useAuth();
  const qc = useQueryClient();
  const set = useMutation({
    mutationFn: (m: MonitorChoice) => rulesApi.monitor(rule.rule_id, o.id, m),
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: qkRules.objectsOf(rule.rule_id) });
      void qc.invalidateQueries({ queryKey: qkRules.device(rule.device_id) });
      void qc.invalidateQueries({ queryKey: ['sensors'] });
    },
  });
  const choices = rule.monitor_choices;
  if (!isAdmin || !choices.length)
    return <span data-testid="object-monitor">{t(`links.disc.monitor.${o.monitor}`)}</span>;
  // the current value is listed even when it is not a choice (shown, never sent)
  const opts = choices.includes(o.monitor) ? choices : [o.monitor, ...choices];
  return (
    <div className="grid gap-1">
      <Select
        value={o.monitor}
        aria-label={t('links.disc.col.monitor')}
        disabled={set.isPending}
        onChange={(e) => {
          const v = e.target.value as MonitorChoice;
          if (choices.includes(v)) set.mutate(v);
        }}
        data-testid="object-monitor"
        className="!h-8 !py-0 text-[13px]"
      >
        {opts.map((m) => (
          <option key={m} value={m} disabled={!choices.includes(m)}>
            {t(`links.disc.monitor.${m}`)}
          </option>
        ))}
      </Select>
      <RuleErrorBox error={set.error} className="!px-2 !py-1 !text-xs" />
    </div>
  );
}

function ObjectsTable({ rule }: { rule: Rule }) {
  const { t } = useTranslation();
  const [state, setState] = useState<ObjectState>('all');
  const [q, setQ] = useState('');
  const [query, setQuery] = useState('');
  useEffect(() => {
    const h = setTimeout(() => setQuery(q.trim()), 300);
    return () => clearTimeout(h);
  }, [q]);
  const objects = useInfiniteQuery({
    queryKey: qkRules.objects(rule.rule_id, state, query),
    queryFn: ({ pageParam }) => rulesApi.objects(rule.rule_id, state, query, pageParam, PAGE),
    initialPageParam: null as string | null,
    getNextPageParam: (last) => last.next_cursor ?? undefined,
    retry: false,
  });
  const items = objects.data?.pages.flatMap((p) => p.items) ?? [];
  const searchId = `rule-q-${rule.rule_id}`;
  return (
    <section className="grid gap-2" data-testid="rule-objects">
      <div className="flex flex-wrap items-end gap-2">
        <SegmentedControl<ObjectState>
          size="sm"
          label={t('links.disc.state.label')}
          value={state}
          onChange={setState}
          options={(['all', 'present', 'gone'] as const).map((s) => ({
            value: s,
            label: t(`links.disc.state.${s}`),
          }))}
        />
        <label htmlFor={searchId} className="sr-only">
          {t('links.disc.search')}
        </label>
        <Input
          id={searchId}
          type="search"
          maxLength={200}
          value={q}
          placeholder={t('links.disc.search')}
          onChange={(e) => setQ(e.target.value)}
          className="!h-8 max-w-[240px] text-[13px]"
          data-testid="rule-search"
        />
      </div>
      {objects.isLoading && <Loading />}
      <RuleErrorBox error={objects.error} />
      {objects.data && !items.length && <Empty>{t('links.disc.noObjects')}</Empty>}
      {items.length > 0 && (
        <Table>
          <thead>
            <tr>
              <th className={th}>{t('links.disc.col.object')}</th>
              <th className={th}>{t('links.disc.col.state')}</th>
              <th className={th}>{t('links.disc.col.firstSeen')}</th>
              <th className={th}>{t('links.disc.col.lastSeen')}</th>
              <th className={th}>{t('links.disc.col.missingSince')}</th>
              <th className={th}>{t('links.disc.col.sensor')}</th>
              <th className={th}>{t('links.disc.col.monitor')}</th>
            </tr>
          </thead>
          <tbody>
            {items.map((o) => (
              <tr key={o.id} data-testid="rule-object" data-present={String(o.present)}>
                <td className={td}>
                  <div className="font-medium">
                    <bdi dir="auto">{o.label}</bdi>
                  </div>
                  <bdi dir="ltr" className="block text-xs text-ink-subtle">
                    {keyText(o.key)}
                  </bdi>
                </td>
                <td className={td}>
                  <span
                    className={cx(TAG, o.present ? TAG_TONE.up : TAG_TONE.paused)}
                    data-testid="object-state"
                  >
                    <span aria-hidden="true">{o.present ? '●' : '◌'}</span>
                    {o.present ? t('links.disc.state.present') : t('links.disc.state.gone')}
                  </span>
                </td>
                <td className={cx(td, 'whitespace-nowrap')}>{formatDateTime(o.first_seen)}</td>
                <td className={cx(td, 'whitespace-nowrap')}>{formatDateTime(o.last_seen)}</td>
                <td className={cx(td, 'whitespace-nowrap')}>
                  {o.missing_since ? formatDateTime(o.missing_since) : '—'}
                </td>
                <td className={td}>
                  {o.sensor_id !== null ? (
                    <span className="inline-flex items-center gap-1.5">
                      {o.sensor_status && <StatusBadge status={o.sensor_status} />}
                      <Link
                        to={`/sensors/${o.sensor_id}`}
                        className="text-accent-ink hover:underline"
                        data-testid="object-sensor"
                      >
                        {t('links.disc.sensorLink')}
                      </Link>
                      {o.sensor_enabled === false && (
                        <span className="text-xs text-ink-muted">{t('links.disc.sensorOff')}</span>
                      )}
                    </span>
                  ) : (
                    <span className="text-ink-muted">{t('links.disc.noSensor')}</span>
                  )}
                </td>
                <td className={td}>
                  <MonitorCell rule={rule} o={o} />
                </td>
              </tr>
            ))}
          </tbody>
        </Table>
      )}
      {objects.hasNextPage && (
        <div className="flex justify-center">
          <Button
            size="sm"
            busy={objects.isFetchingNextPage}
            onClick={() => void objects.fetchNextPage()}
            data-testid="rule-more"
          >
            {t('links.disc.more')}
          </Button>
        </div>
      )}
    </section>
  );
}

export function RuleDialog({
  rule,
  deviceId,
  onClose,
}: {
  rule: Rule;
  deviceId: number;
  onClose: () => void;
}) {
  const { t, i18n } = useTranslation();
  const { isAdmin } = useAuth();
  const preview = useMutation({ mutationFn: () => rulesApi.preview(rule.rule_id) });
  const snmp = rule.kind !== 'instance_set';
  return (
    <Modal
      open
      wide
      onClose={onClose}
      testId="rule-dialog"
      title={t('links.disc.dialogTitle', {
        name: ruleName(rule.name, i18n.language),
        template: ruleName(rule.template_name, i18n.language),
      })}
    >
      <div className="grid gap-4">
        <SettingsForm rule={rule} deviceId={deviceId} />
        {isAdmin && snmp && (
          <section className="grid gap-2">
            <div>
              <Button
                size="sm"
                busy={preview.isPending}
                onClick={() => preview.mutate()}
                data-testid="rule-preview-btn"
              >
                {t('links.disc.preview.button')}
              </Button>
            </div>
            {preview.data && <PreviewView kind={rule.kind} p={preview.data} />}
            <RuleErrorBox error={preview.error} />
          </section>
        )}
        <ObjectsTable rule={rule} />
      </div>
      <ModalActions>
        <Button onClick={onClose}>{t('links.disc.close')}</Button>
      </ModalActions>
    </Modal>
  );
}
