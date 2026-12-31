// [1.11 stage C] Discovery rules on the device's Templates tab (api.md § [1.11 stage C] Discovery
// rules): under each template link, its rules (SNMP table rows, interfaces, instance sets) with on/off,
// the last sync and its result, the counts (present / gone / monitored / ignored), capped and the 1.10
// origin; "Add rule" for the kinds the link's template offers (`available`). Turning an SNMP rule ON
// runs its first sync at once (interfaces: a baseline that adds nothing) and shows its result. A link
// without rules and without an available kind shows nothing new.
import { useState } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { useTranslation } from 'react-i18next';
import {
  countOf,
  editableOnly,
  qkRules,
  rulesApi,
  type AvailableRule,
  type DeviceRules,
  type Rule,
} from '../../api/discoveryRules';
import { formatDateTime, formatRelative } from '../../lib/format';
import { useAuth } from '../../hooks/auth';
import { useToast } from '../toast';
import { HelpTip } from '../HelpTip';
import {
  Button,
  Chip,
  Loading,
  Modal,
  ModalActions,
  Notice,
  Switch,
  TAG,
  TAG_TONE,
  cx,
} from '../ui';
import { RuleDialog } from './RuleDialog';
import { PreviewView, ResultDetails, ResultLine, RuleErrorBox, ruleName } from './DiscoveryParts';

export function useDeviceRules(deviceId: number, enabled = true) {
  return useQuery({
    queryKey: qkRules.device(deviceId),
    queryFn: () => rulesApi.list(deviceId),
    enabled,
    retry: false,
  });
}

/** Turning an SNMP rule ON: what happens, an optional preview, then the first sync's result. */
function TurnOnDialog({
  rule,
  deviceId,
  onClose,
}: {
  rule: Rule;
  deviceId: number;
  onClose: () => void;
}) {
  const { t, i18n } = useTranslation();
  const qc = useQueryClient();
  const preview = useMutation({ mutationFn: () => rulesApi.preview(rule.rule_id) });
  const on = useMutation({
    mutationFn: () => rulesApi.patch(rule.rule_id, editableOnly(rule, { auto_add: 'rules' })),
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: qkRules.device(deviceId) });
      void qc.invalidateQueries({ queryKey: qkRules.objectsOf(rule.rule_id) });
      void qc.invalidateQueries({ queryKey: ['links', 'links', deviceId] });
      void qc.invalidateQueries({ queryKey: ['sensors'] });
    },
  });
  const done = on.data;
  const iface = rule.kind === 'snmp_interfaces';
  return (
    <Modal
      open
      onClose={onClose}
      title={t('links.disc.turnOn.title', { name: ruleName(rule.name, i18n.language) })}
      testId="rule-turn-on"
    >
      <div className="grid gap-3 text-[14px]">
        {!done && (
          <>
            <p className="m-0">{t('links.disc.turnOn.intro')}</p>
            {iface && (
              <Notice tone="info">
                <span data-testid="rule-baseline-note">{t('links.disc.turnOn.baseline')}</span>
              </Notice>
            )}
            {preview.isPending && <Loading />}
            {preview.data && <PreviewView kind={rule.kind} p={preview.data} />}
            <RuleErrorBox error={preview.error} />
          </>
        )}
        {done && (
          <Notice tone={done.result?.error ? 'warning' : 'success'}>
            <div className="grid gap-1" data-testid="rule-turn-on-result">
              <b>{t('links.disc.turnOn.done')}</b>
              {iface && done.result?.baseline === true ? (
                <span>
                  {t('links.disc.turnOn.baselineDone', { count: countOf(done.result.present) })}
                </span>
              ) : (
                <ResultLine kind={rule.kind} result={done.result} />
              )}
              <ResultDetails result={done.result} />
            </div>
          </Notice>
        )}
        <RuleErrorBox error={on.error} />
      </div>
      <ModalActions>
        {done ? (
          <Button variant="primary" onClick={onClose} data-testid="rule-turn-on-close">
            {t('links.disc.close')}
          </Button>
        ) : (
          <>
            <Button variant="ghost" onClick={onClose}>
              {t('links.disc.cancel')}
            </Button>
            <Button
              onClick={() => preview.mutate()}
              busy={preview.isPending}
              data-testid="rule-turn-on-preview"
            >
              {t('links.disc.preview.button')}
            </Button>
            <Button
              variant="primary"
              busy={on.isPending}
              onClick={() => on.mutate()}
              data-testid="rule-turn-on-confirm"
            >
              {t('links.disc.turnOn.confirm')}
            </Button>
          </>
        )}
      </ModalActions>
    </Modal>
  );
}

function RuleRow({ rule, deviceId }: { rule: Rule; deviceId: number }) {
  const { t, i18n } = useTranslation();
  const { isAdmin } = useAuth();
  const qc = useQueryClient();
  const toast = useToast();
  const [turningOn, setTurningOn] = useState(false);
  const [open, setOpen] = useState(false);
  const snmp = rule.kind !== 'instance_set';
  // [1.11 H7] a rule of a paused link never runs: no switch, no "Run now", no "On"
  const paused = !!rule.link_paused;
  const canToggle = isAdmin && !paused && rule.editable.includes('auto_add');
  const refresh = () => {
    void qc.invalidateQueries({ queryKey: qkRules.device(deviceId) });
    void qc.invalidateQueries({ queryKey: qkRules.objectsOf(rule.rule_id) });
  };
  const setAuto = useMutation({
    mutationFn: (v: 'off' | 'rules') =>
      rulesApi.patch(rule.rule_id, editableOnly(rule, { auto_add: v })),
    onSuccess: (_r, v) => {
      refresh();
      toast.push('success', v === 'off' ? t('links.disc.turnedOff') : t('links.disc.saved'));
    },
  });
  const run = useMutation({
    mutationFn: () => rulesApi.run(rule.rule_id),
    onSuccess: () => {
      refresh();
      void qc.invalidateQueries({ queryKey: ['sensors'] });
    },
  });
  const name = ruleName(rule.name, i18n.language);
  const switchHelp = snmp ? 'help.discovery.on' : 'help.discovery.autoAdd';
  const c = rule.counts;
  return (
    <li
      className="grid gap-1.5 border-t border-line pt-2 first:border-t-0 first:pt-0"
      data-testid="discovery-rule"
      data-kind={rule.kind}
      data-rule={rule.rule_id}
    >
      <div className="flex flex-wrap items-center gap-2">
        <b dir="auto">{name}</b>
        <Chip>{t(`links.disc.kind.${rule.kind}`)}</Chip>
        {paused ? (
          <span
            className={cx(TAG, TAG_TONE.warning)}
            data-testid="rule-state"
            data-on="false"
            data-paused={rule.paused_reason}
          >
            <span aria-hidden="true">Ⅱ</span>
            {rule.paused_reason === 'not_included'
              ? t('links.tab.notIncluded')
              : t('links.disc.linkPaused')}
          </span>
        ) : snmp ? (
          <span
            className={cx(TAG, rule.on ? TAG_TONE.up : TAG_TONE.neutral)}
            data-testid="rule-state"
            data-on={String(rule.on)}
          >
            <span aria-hidden="true">{rule.on ? '●' : '○'}</span>
            {rule.on ? t('links.disc.on') : t('links.disc.off')}
          </span>
        ) : (
          <span className={cx(TAG, TAG_TONE.up)} data-testid="rule-state" data-on="true">
            <span aria-hidden="true">●</span>
            {t('links.disc.everyCollection')}
          </span>
        )}
        {rule.capped && (
          <span className={cx(TAG, TAG_TONE.warning)} data-testid="rule-capped">
            <span aria-hidden="true">▲</span>
            {t('links.disc.capped')}
          </span>
        )}
        {rule.legacy && (
          <span className="text-[12.5px] text-ink-muted" data-testid="rule-legacy">
            {t(`links.disc.legacy.${rule.legacy}`)}
          </span>
        )}
        <span className="ms-auto flex flex-wrap items-center gap-1.5">
          {canToggle && (
            <>
              <span className="text-[13px] text-ink-muted">
                {snmp ? t('links.disc.switchOn') : t('links.disc.switchAutoAdd')}
              </span>
              <Switch
                checked={rule.auto_add === 'rules'}
                label={snmp ? t('links.disc.switchOn') : t('links.disc.switchAutoAdd')}
                disabled={setAuto.isPending}
                help={switchHelp}
                onChange={(v) => {
                  if (v && snmp) setTurningOn(true);
                  else setAuto.mutate(v ? 'rules' : 'off');
                }}
              />
            </>
          )}
          {isAdmin && rule.on && !paused && (
            <Button
              size="sm"
              variant="ghost"
              busy={run.isPending}
              onClick={() => run.mutate()}
              data-testid="rule-run"
            >
              {t('links.disc.run')}
            </Button>
          )}
          <Button size="sm" onClick={() => setOpen(true)} data-testid="rule-open">
            {t('links.disc.objects')}
          </Button>
        </span>
      </div>
      <div className="flex flex-wrap items-center gap-x-3 gap-y-0.5 text-[13px] text-ink-muted">
        <span data-testid="rule-counts">
          {t('links.disc.counts', {
            present: c.present,
            gone: c.gone,
            monitored: c.monitored,
            ignored: c.ignored,
          })}
        </span>
        {(c.due_for_removal ?? 0) > 0 && (
          <span className="text-status-warning" data-testid="rule-due">
            <span aria-hidden="true">▲ </span>
            {t('links.disc.dueForRemoval', { count: c.due_for_removal ?? 0 })}
          </span>
        )}
        {rule.keep_days > 0 && (
          <span data-testid="rule-keep-line">
            {t('links.disc.keepRemove', { count: rule.keep_days })}
          </span>
        )}
        <span data-testid="rule-last-sync" title={formatDateTime(rule.last_sync_at)}>
          {rule.last_sync_at
            ? t('links.disc.lastSync', { when: formatRelative(rule.last_sync_at) })
            : t('links.disc.neverSynced')}
        </span>
        <ResultLine kind={rule.kind} result={rule.last_result} />
      </div>
      {run.data && (
        <Notice tone={run.data.error ? 'warning' : 'success'} className="!py-2">
          <span data-testid="rule-run-result">
            <ResultLine kind={rule.kind} result={run.data} />
          </span>
          <ResultDetails result={run.data} />
        </Notice>
      )}
      <RuleErrorBox error={run.error} />
      <RuleErrorBox error={setAuto.error} />
      {turningOn && (
        <TurnOnDialog rule={rule} deviceId={deviceId} onClose={() => setTurningOn(false)} />
      )}
      {open && <RuleDialog rule={rule} deviceId={deviceId} onClose={() => setOpen(false)} />}
    </li>
  );
}

function AddRule({ a, deviceId }: { a: AvailableRule; deviceId: number }) {
  const { t, i18n } = useTranslation();
  const qc = useQueryClient();
  const toast = useToast();
  const add = useMutation({
    mutationFn: () => rulesApi.create(deviceId, a.link_id, a.kind),
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: qkRules.device(deviceId) });
      toast.push('success', t('links.disc.added'));
    },
  });
  const id = `rule-add-${a.link_id}-${a.kind}`;
  return (
    <span className="grid gap-1">
      <span className="inline-flex items-center gap-1">
        <Button
          size="sm"
          id={id}
          busy={add.isPending}
          onClick={() => add.mutate()}
          data-testid="rule-add"
          data-kind={a.kind}
        >
          {t('links.disc.add', { name: ruleName(a.name, i18n.language) })}
        </Button>
        <HelpTip helpKey="help.discovery.add" fieldId={id} />
      </span>
      <RuleErrorBox error={add.error} />
    </span>
  );
}

/** The rules of one template link (and "Add rule" for an admin); nothing when it has none. */
export function LinkRules({
  linkId,
  data,
  deviceId,
}: {
  linkId: number;
  data: DeviceRules | undefined;
  deviceId: number;
}) {
  const { t } = useTranslation();
  const { isAdmin } = useAuth();
  const rules = (data?.rules ?? []).filter((r) => r.link_id === linkId);
  const available = isAdmin ? (data?.available ?? []).filter((a) => a.link_id === linkId) : [];
  if (!rules.length && !available.length) return null;
  return (
    <section
      className="grid gap-2 rounded-lg bg-surface-sunken p-3"
      data-testid="discovery-rules"
      aria-label={t('links.disc.title')}
    >
      <div className="text-[13px] font-medium text-ink-muted">{t('links.disc.title')}</div>
      {rules.length > 0 && (
        <ul className="m-0 grid list-none gap-2 p-0 text-[13.5px]">
          {rules.map((r) => (
            <RuleRow key={r.rule_id} rule={r} deviceId={deviceId} />
          ))}
        </ul>
      )}
      {available.length > 0 && (
        <div className="flex flex-wrap gap-2">
          {available.map((a) => (
            <AddRule key={`${a.link_id}-${a.kind}`} a={a} deviceId={deviceId} />
          ))}
        </div>
      )}
    </section>
  );
}

/** `hidden_rules`: instance-set rules not listed while their area is OFF. */
export function HiddenRulesNote({ count }: { count: number }) {
  const { t } = useTranslation();
  if (count <= 0) return null;
  return (
    <p className="m-0 text-[13px] text-ink-muted" data-testid="discovery-hidden">
      {t('links.disc.hidden', { count })}
    </p>
  );
}
