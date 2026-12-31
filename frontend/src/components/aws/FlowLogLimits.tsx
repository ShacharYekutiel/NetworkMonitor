// [1.10.0] *Limits* of the VPC Flow Logs card (architecture § 15.2.11 / 15.2.15): every global
// `cloud_traffic_*` setting with its range, default and reason (data-model "Flow-log settings
// keys"), the require-test protection and the named CIDR blocks of flow-only grouping.
// [1.10.0 search, on-prem] `groups` / `aws={false}`: only some groups (the search limits on the
// Flows settings tab, for the on-prem search), without the AWS-only protection and CIDR blocks.
import { type FormEvent } from 'react';
import { useTranslation } from 'react-i18next';
import type { Settings, SettingsInput } from '../../api/types';
import { useSettingsForm } from '../features/common';
import { ServerChangeNotice } from '../ServerChangeNotice';
import { Button, Checkbox, ErrorBox, Field, FieldGroup, Input, cx } from '../ui';
import {
  allFlowLogLimits,
  EXPOSURE_PORTS_MAX,
  EXPOSURE_SENSITIVE_PORTS,
  FLOWLOG_LIMIT_GROUPS,
  parsePortList,
  type FlowLogLimitDef,
} from '../../lib/flowLogs';

type Block = { name: string; cidr: string };
type LimitsForm = {
  nums: Record<string, string>;
  requireTest: boolean;
  blocks: Block[];
  /** [1.10.0 search, exposure] the view's toggle and its sensitive ports (as typed) */
  exposureOn: boolean;
  ports: string;
  /** [1.11 exposure rollup] blocked scans merged per ENI and protocol (OFF by default) */
  rollupOn: boolean;
};

const V4 = /^(\d{1,3})\.(\d{1,3})\.(\d{1,3})\.(\d{1,3})\/(\d{1,2})$/;
const V6 = /^[0-9a-fA-F:]+\/(\d{1,3})$/;

/** A CIDR the server accepts (shape check only; the server validates exactly). */
export function cidrValid(v: string): boolean {
  const s = v.trim();
  const m = V4.exec(s);
  if (m) return m.slice(1, 5).every((x) => Number(x) <= 255) && Number(m[5]) <= 32;
  const m6 = V6.exec(s);
  return !!m6 && s.includes(':') && Number(m6[1]) <= 128;
}

function settingValue(s: Settings, k: string): unknown {
  return (s as unknown as Record<string, unknown>)[k];
}

function toForm(s: Settings, defs: FlowLogLimitDef[]): LimitsForm {
  const nums: Record<string, string> = {};
  for (const d of defs) {
    const v = settingValue(s, d.key);
    nums[d.key] = String(typeof v === 'number' ? v : d.def);
  }
  const rt = settingValue(s, 'cloud_traffic_require_test');
  const blocks = settingValue(s, 'cloud_traffic_cidr_blocks');
  const ports = settingValue(s, 'cloud_traffic_exposure_sensitive_ports');
  return {
    nums,
    requireTest: rt === undefined ? true : rt === true,
    exposureOn: settingValue(s, 'flows_exposure_enabled') === true,
    rollupOn: settingValue(s, 'cloud_traffic_exposure_reject_rollup') === true,
    ports: (Array.isArray(ports) ? (ports as number[]) : EXPOSURE_SENSITIVE_PORTS).join(', '),
    blocks: Array.isArray(blocks)
      ? (blocks as Block[]).map((b) => ({ name: b.name ?? '', cidr: b.cidr ?? '' }))
      : [],
  };
}

function numOk(raw: string, d: FlowLogLimitDef): boolean {
  if (!/^\d+$/.test(raw.trim())) return false;
  const n = Number(raw);
  return n >= d.min && n <= d.max;
}

export function FlowLogLimits({
  settings,
  groups,
  aws = true,
}: {
  settings: Settings;
  /** the groups shown (default: all) */
  groups?: string[];
  /** the AWS-only parts: the require-test protection and the CIDR blocks */
  aws?: boolean;
}) {
  const { t, i18n } = useTranslation();
  const shown = FLOWLOG_LIMIT_GROUPS.filter((g) => !groups || groups.includes(g.id));
  const defs = groups ? shown.flatMap((g) => g.defs) : allFlowLogLimits();
  const { form, save, submit } = useSettingsForm(settings, (s) => toForm(s, defs));
  const v = form.values;
  const set = form.setValues;
  const fmt = (n: number) => n.toLocaleString(i18n.language);
  const bad = Object.fromEntries(defs.map((d) => [d.key, !numOk(v.nums[d.key] ?? '', d)]));
  const cidrs = v.blocks.map((b) => b.cidr.trim());
  const blockBad = v.blocks.map(
    (b, i) =>
      !b.name.trim() ||
      b.name.trim().length > 64 ||
      !cidrValid(b.cidr) ||
      cidrs.indexOf(b.cidr.trim()) !== i,
  );
  const withExposure = aws && shown.some((g) => g.id === 'exposure');
  const portList = parsePortList(v.ports);
  const invalid =
    Object.values(bad).some(Boolean) ||
    (aws && blockBad.some(Boolean)) ||
    (withExposure && portList === null);
  const onSubmit = (e: FormEvent) => {
    e.preventDefault();
    if (invalid) return;
    submit(
      (x) =>
        ({
          ...Object.fromEntries(defs.map((d) => [d.key, Number(x.nums[d.key])])),
          ...(aws
            ? {
                cloud_traffic_require_test: x.requireTest,
                cloud_traffic_cidr_blocks: x.blocks.map((b) => ({
                  name: b.name.trim(),
                  cidr: b.cidr.trim(),
                })),
              }
            : {}),
          ...(withExposure
            ? {
                flows_exposure_enabled: x.exposureOn,
                cloud_traffic_exposure_sensitive_ports: parsePortList(x.ports) ?? [],
                cloud_traffic_exposure_reject_rollup: x.rollupOn,
              }
            : {}),
        }) as unknown as SettingsInput,
    );
  };
  return (
    <form
      onSubmit={onSubmit}
      className="space-y-4"
      data-testid={aws ? 'flowlog-limits' : 'flow-search-limits'}
    >
      <ServerChangeNotice form={form} />
      <p className="text-xs text-ink-muted">
        {t(aws ? 'awsFlow.limits.intro' : 'settings3.flowSearchLimitsIntro')}
      </p>
      {aws && (
        <FieldGroup
          label={t('awsFlow.limits.protection')}
          hint={t('awsFlow.limits.requireTestHint')}
        >
          <Checkbox
            label={t('awsFlow.limits.requireTest')}
            checked={v.requireTest}
            onChange={(c) => set((x) => ({ ...x, requireTest: c }))}
            help="help.awsFlowLimits.cloud_traffic_require_test"
          />
        </FieldGroup>
      )}
      {shown.map((g) => (
        <section key={g.id} className="space-y-2" data-limit-group={g.id}>
          {g.id !== 'ingest' && aws && (
            <>
              <h4 className="text-sm font-semibold">{t(`awsFlow.limits.group.${g.id}`)}</h4>
              <p className="text-xs text-ink-muted">{t(`awsFlow.limits.groupIntro.${g.id}`)}</p>
            </>
          )}
          {g.id === 'exposure' && aws && (
            <div className="space-y-3" data-testid="exposure-settings">
              <div data-testid="exposure-enabled">
                <Checkbox
                  label={t('awsFlow.limits.exposureOn')}
                  checked={v.exposureOn}
                  onChange={(c) => set((x) => ({ ...x, exposureOn: c }))}
                  help="help.awsFlowLimits.flows_exposure_enabled"
                />
              </div>
              <p className="text-xs text-ink-muted">{t('awsFlow.limits.exposureOnHint')}</p>
              <Field
                label={t('awsFlow.limits.exposurePorts')}
                help="help.awsFlowLimits.cloud_traffic_exposure_sensitive_ports"
                hint={
                  <span className={cx('block', portList === null && 'text-status-down')}>
                    {portList === null
                      ? t('awsFlow.limits.exposurePortsInvalid', {
                          max: fmt(EXPOSURE_PORTS_MAX),
                        })
                      : t('awsFlow.limits.exposurePortsHint')}
                  </span>
                }
              >
                <Input
                  value={v.ports}
                  onChange={(e) => set((x) => ({ ...x, ports: e.target.value }))}
                  dir="ltr"
                  aria-invalid={portList === null}
                  data-testid="exposure-ports"
                />
              </Field>
              <div data-testid="exposure-rollup">
                <Checkbox
                  label={t('awsFlow.limits.exposureRollup')}
                  checked={v.rollupOn}
                  onChange={(c) => set((x) => ({ ...x, rollupOn: c }))}
                  help="help.awsFlowLimits.cloud_traffic_exposure_reject_rollup"
                />
              </div>
              <p className="text-xs text-ink-muted">{t('awsFlow.limits.exposureRollupHint')}</p>
            </div>
          )}
          <div className="grid grid-cols-1 gap-3 sm:grid-cols-2 lg:grid-cols-3">
            {g.defs.map((d) => (
              <Field
                key={d.key}
                label={t(`awsFlow.limit.${d.key}.label`)}
                help={`help.awsFlowLimits.${d.key}`}
                hint={
                  <>
                    <span className={cx('block', bad[d.key] && 'text-status-down')}>
                      {t('awsFlow.limits.range', {
                        min: fmt(d.min),
                        max: fmt(d.max),
                        def: fmt(d.def),
                      })}
                    </span>
                    <span className="block">{t(`awsFlow.limit.${d.key}.reason`)}</span>
                  </>
                }
              >
                <Input
                  type="number"
                  min={d.min}
                  max={d.max}
                  step={1}
                  value={v.nums[d.key] ?? ''}
                  onChange={(e) =>
                    set((x) => ({ ...x, nums: { ...x.nums, [d.key]: e.target.value } }))
                  }
                  dir="ltr"
                  aria-invalid={bad[d.key]}
                  data-testid={`limit-${d.key}`}
                />
              </Field>
            ))}
          </div>
        </section>
      ))}
      {aws && (
        <FieldGroup
          label={t('awsFlow.limits.cidrBlocks')}
          hint={t('awsFlow.limits.cidrBlocksHint')}
          help="help.awsFlowLimits.cloud_traffic_cidr_blocks"
        >
          <div className="space-y-2" data-testid="cidr-blocks">
            {v.blocks.map((b, i) => {
              const upd = (patch: Partial<Block>) =>
                set((x) => ({
                  ...x,
                  blocks: x.blocks.map((y, j) => (j === i ? { ...y, ...patch } : y)),
                }));
              return (
                <div
                  key={i}
                  className="grid grid-cols-[1fr_1fr_auto] items-center gap-2"
                  data-cidr-row={i}
                >
                  <Input
                    value={b.name}
                    maxLength={64}
                    aria-label={t('awsFlow.limits.cidrName')}
                    placeholder={t('awsFlow.limits.cidrName')}
                    onChange={(e) => upd({ name: e.target.value })}
                    aria-invalid={blockBad[i]}
                  />
                  <Input
                    value={b.cidr}
                    aria-label="CIDR"
                    placeholder="10.20.0.0/16"
                    dir="ltr"
                    onChange={(e) => upd({ cidr: e.target.value })}
                    aria-invalid={blockBad[i]}
                  />
                  <Button
                    size="sm"
                    variant="ghost"
                    onClick={() =>
                      set((x) => ({ ...x, blocks: x.blocks.filter((_, j) => j !== i) }))
                    }
                  >
                    {t('aws.form.removeOverride')}
                  </Button>
                </div>
              );
            })}
            {blockBad.some(Boolean) && (
              <p className="text-xs text-status-down">{t('awsFlow.limits.cidrInvalid')}</p>
            )}
            <Button
              size="sm"
              disabled={v.blocks.length >= 1000}
              onClick={() => set((x) => ({ ...x, blocks: [...x.blocks, { name: '', cidr: '' }] }))}
              data-testid="cidr-add"
            >
              {t('awsFlow.limits.cidrAdd')}
            </Button>
          </div>
        </FieldGroup>
      )}
      <ErrorBox error={save.error} />
      <div className="flex justify-end">
        <Button type="submit" variant="primary" busy={save.isPending} disabled={invalid}>
          {t('common.save')}
        </Button>
      </div>
    </form>
  );
}
