// [existing] Existing problems when an alert rule is created or enabled
// (docs/alert-existing-problems.md): the preview "X sensors on Y devices are already in a problem
// state this rule covers", the three choices with the numbers they produce, a confirmation step
// for "send a summary" / "notify as new problems" (with an explicit tick above the flood
// threshold) and [ops] the live progress of the alert_rule.existing_problems operation. Every text is rendered here from numbers (the API returns no
// localised text), so a language switch re-renders everything.
import { useEffect, useId, useRef, useState, type ReactNode } from 'react';
import { keepPreviousData, useQuery, useQueryClient } from '@tanstack/react-query';
import { useTranslation } from 'react-i18next';
import type { TFunction } from 'i18next';
import { endpoints, qk, type AlertRuleInput } from '../../api/endpoints';
import { isApiError } from '../../api/client';
import type {
  AlertRule,
  ExistingAction,
  ExistingProblemsChannelEstimate,
  ExistingProblemsPreview,
} from '../../api/types';
import { formatDuration } from '../../lib/format';
import type { Operation } from '../../api/operations';
import { operationErrorMessage } from '../../lib/operations';
import {
  useOperationFailures,
  useOperationFinished,
  useStartOperation,
} from '../../hooks/operations';
import { DialogProgressFooter } from '../operations/OperationDialog';
import { OperationCounters, OperationProgress } from '../operations/OperationProgress';
import { Button, Checkbox, ErrorBox, Modal, Notice, Spinner, cx } from '../ui';
import { HelpTip, useHelpFieldId } from '../HelpTip';

export type ExistingChoice = 'none' | ExistingAction;

/** A version-4 UUID; `crypto.randomUUID` needs a secure context (the app often runs on plain
 * http in a LAN), `getRandomValues` does not. */
export function newRequestId(): string {
  const b = new Uint8Array(16);
  crypto.getRandomValues(b);
  b[6] = (b[6] & 0x0f) | 0x40;
  b[8] = (b[8] & 0x3f) | 0x80;
  const h = Array.from(b, (x) => x.toString(16).padStart(2, '0')).join('');
  return `${h.slice(0, 8)}-${h.slice(8, 12)}-${h.slice(12, 16)}-${h.slice(16, 20)}-${h.slice(20)}`;
}

/** The debounced value (the create form calls the preview on changes, 400 ms after the last). */
export function useDebounced<T>(value: T, ms = 400): T {
  const [v, setV] = useState(value);
  const key = JSON.stringify(value);
  useEffect(() => {
    const id = setTimeout(() => setV(value), ms);
    return () => clearTimeout(id);
    // eslint-disable-next-line react-hooks/exhaustive-deps -- compared by content
  }, [key, ms]);
  return v;
}

export function headline(t: TFunction, p: ExistingProblemsPreview): string {
  return t('existing.headline', {
    sensors: t('existing.sensors', { count: p.sensor_count }),
    devices: t('existing.devices', { count: p.device_count }),
  });
}

function channelLine(t: TFunction, c: ExistingProblemsChannelEstimate): string {
  const parts = [];
  if (c.incident_messages) parts.push(t('existing.deviceMessages', { count: c.incident_messages }));
  if (c.individual_messages)
    parts.push(t('existing.individualMessages', { count: c.individual_messages }));
  if (c.silent_joins) parts.push(t('existing.silentJoins', { count: c.silent_joins }));
  if (c.already_notified) parts.push(t('existing.alreadyNotified', { count: c.already_notified }));
  return t('existing.perChannel', {
    channel: c.name,
    messages: t('existing.messages', { count: c.messages }),
    detail: parts.length ? ` (${parts.join(', ')})` : '',
  });
}

/** What option (c) sends now and later, one line each. */
export function NotifyNumbers({ p }: { p: ExistingProblemsPreview }) {
  const { t } = useTranslation();
  const n = p.notify;
  const deferred = p.in_maintenance + p.flapping;
  return (
    <ul
      className="m-0 grid list-none gap-0.5 p-0 text-[13px]"
      data-testid="existing-notify-numbers"
    >
      {n.channels.map((c) => (
        <li key={c.channel_id} data-testid="existing-notify-channel">
          <bdi>{channelLine(t, c)}</bdi>
        </li>
      ))}
      {deferred > 0 && <li>{t('existing.deferred', { count: deferred })}</li>}
      {p.acknowledged > 0 && <li>{t('existing.acked', { count: p.acknowledged })}</li>}
      {n.escalation && n.escalation.messages > 0 && (
        <li>
          {t('existing.escalation', {
            duration: formatDuration(n.escalation.after_s),
            messages: t('existing.escalationMessages', { count: n.escalation.messages }),
          })}
        </li>
      )}
    </ul>
  );
}

/** The headline, the explanation, by status and the devices with the most problems. */
export function ExistingSummary({
  p,
  devices = 5,
}: {
  p: ExistingProblemsPreview;
  devices?: number;
}) {
  const { t } = useTranslation();
  const by = (['down', 'warning'] as const)
    .filter((s) => p.by_status[s] > 0)
    .map((s) => `${p.by_status[s]} ${t(`status.${s}`)}`)
    .join(', ');
  const shown = p.devices.items.slice(0, devices);
  const more = p.device_count - shown.length;
  return (
    <div className="grid gap-1.5">
      <p className="m-0 font-semibold" data-testid="existing-headline">
        {headline(t, p)}
      </p>
      <p className="m-0 text-[13px] text-ink-muted">{t('existing.explain')}</p>
      <p className="m-0 text-[13px]" data-testid="existing-by-status">
        {t('existing.byStatus', { list: by })}
        {p.already_handled > 0 && (
          <span className="text-ink-muted">
            {' · '}
            {t('existing.alreadyHandled', { count: p.already_handled })}
          </span>
        )}
      </p>
      {shown.length > 0 && (
        <ul className="m-0 grid list-none gap-0.5 p-0 text-[13px]" data-testid="existing-devices">
          {shown.map((d) => (
            <li key={d.device_id} className="flex min-w-0 gap-2">
              <bdi className="truncate font-medium" dir="auto">
                {d.device_name}
              </bdi>
              <span className="shrink-0 text-ink-muted">
                {t('existing.sensors', { count: d.sensor_count })}
              </span>
            </li>
          ))}
          {more > 0 && (
            <li className="text-ink-muted">{t('existing.moreDevices', { count: more })}</li>
          )}
        </ul>
      )}
    </div>
  );
}

/** The three choices with the numbers each one produces. (a) is the default. */
export function ExistingChoices({
  p,
  value,
  onChange,
}: {
  p: ExistingProblemsPreview;
  value: ExistingChoice;
  onChange: (v: ExistingChoice) => void;
}) {
  const { t } = useTranslation();
  const name = useId();
  const helpId = useHelpFieldId();
  const opt = (v: ExistingChoice, label: string, body?: ReactNode) => (
    <label
      className={cx(
        'flex cursor-pointer items-start gap-2.5 rounded-lg border px-3 py-2',
        value === v ? 'border-accent bg-accent-soft' : 'border-line',
      )}
    >
      <input
        type="radio"
        name={name}
        className="mt-1"
        checked={value === v}
        onChange={() => onChange(v)}
        data-testid={`existing-choice-${v}`}
      />
      <span className="grid min-w-0 gap-0.5">
        <span className="text-[14px] font-medium">{label}</span>
        {body}
      </span>
    </label>
  );
  const summaryNames = p.summary.channels.map((c) => c.name).join(', ');
  return (
    <fieldset className="m-0 grid gap-2 border-0 p-0" data-testid="existing-choices" id={helpId}>
      <legend className="sr-only">{t('existing.choose')}</legend>
      {helpId && (
        <span className="flex justify-end">
          <HelpTip
            helpKey="help.alertRule.existing"
            fieldId={helpId}
            label={t('existing.choose')}
          />
        </span>
      )}
      {opt('none', t('existing.optNone'))}
      {opt(
        'summary',
        t('existing.optSummary'),
        <>
          <span className="text-[13px]">
            <bdi>
              {t('existing.summaryCount', {
                messages: t('existing.messages', { count: p.summary.messages }),
                channels: summaryNames || '—',
              })}
            </bdi>
          </span>
          <span className="text-[12.5px] text-ink-muted">{t('existing.optSummaryHint')}</span>
        </>,
      )}
      {opt(
        'notify',
        t('existing.optNotify'),
        <>
          <NotifyNumbers p={p} />
          <span className="text-[12.5px] text-ink-muted">{t('existing.optNotifyHint')}</span>
          {p.notify.needs_flood_confirmation && (
            <span className="text-[12.5px] font-medium text-status-down">
              {t('existing.floodBadge', { max: p.flood_threshold })}
            </span>
          )}
        </>,
      )}
    </fieldset>
  );
}

/** The create form: the draft preview (debounced) and the choice, shown only when something
 * already fails. */
export function ExistingProblemsField({
  draft,
  value,
  onChange,
}: {
  /** [scope] with `rule_id` when an enabled rule's scope is edited */
  draft: (AlertRuleInput & { rule_id?: number }) | null;
  value: ExistingChoice;
  onChange: (v: ExistingChoice) => void;
}) {
  const { t } = useTranslation();
  const body = useDebounced(draft);
  const ready =
    !!body &&
    (body.on_statuses ?? []).some((s) => s === 'down' || s === 'warning') &&
    (body.channel_ids ?? []).length > 0;
  const q = useQuery({
    queryKey: qk.existingProblemsDraft(body ?? {}),
    queryFn: () => endpoints.existingProblemsDraft(body as AlertRuleInput & { rule_id?: number }),
    enabled: ready,
    placeholderData: keepPreviousData,
  });
  const p = ready ? q.data : undefined;
  const count = p?.sensor_count ?? 0;
  useEffect(() => {
    if (!count && value !== 'none') onChange('none');
  }, [count, value, onChange]);
  if (!ready) return null;
  if (q.isLoading)
    return (
      <p
        className="flex items-center gap-2 text-[13px] text-ink-muted"
        data-testid="existing-loading"
      >
        <Spinner /> {t('existing.checking')}
      </p>
    );
  if (q.error) return <ErrorBox error={q.error} />;
  if (!p) return null;
  if (!count)
    return (
      <p className="m-0 text-[13px] text-ink-muted" data-testid="existing-none">
        {t('existing.none')}
      </p>
    );
  return (
    <Notice tone="warning" className="grid gap-3">
      <div data-testid="existing-problems">
        <ExistingSummary p={p} devices={3} />
      </div>
      <ExistingChoices p={p} value={value} onChange={onChange} />
    </Notice>
  );
}

/**
 * [ops] The text the old result toast said, from the finished operation: which channels got the
 * summary and which did not (failure items name the channels), or how many sensors and messages
 * were queued; "already done" for a replayed request. The counters line stays below.
 */
export function ExistingResult({
  op,
  action,
  preview,
  replayed,
}: {
  op: Operation;
  action: ExistingAction;
  preview: ExistingProblemsPreview;
  replayed: boolean;
}) {
  const { t } = useTranslation();
  const failures = useOperationFailures(op.failures_stored > 0 ? op.id : null, 1, 1000);
  let lines: { tone: 'ok' | 'bad' | 'info'; text: string }[];
  if (replayed) lines = [{ tone: 'info', text: t('existing.replayed') }];
  else if (!preview.sensor_count) lines = [{ tone: 'info', text: t('existing.nothingLeft') }];
  else if (action === 'summary') {
    // [ops] what was actually sent: the operation's counters; the channel names (the confirmed
    // preview, minus the failures' names) only when they agree with the counters
    const sent = op.counters.messages_sent ?? 0;
    const failedN = op.counters.messages_failed ?? 0;
    const failed = new Set((failures.data?.items ?? []).map((f) => f.item.name));
    const all = preview.summary.channels.map((c) => c.name);
    const okNames = all.filter((n) => !failed.has(n));
    const named = failed.size === failedN && okNames.length === sent;
    lines = [
      ...(sent
        ? [
            {
              tone: 'ok' as const,
              text: named
                ? t('existing.toastSummary', { channels: okNames.join(', ') })
                : t('existing.toastSummaryCount', { count: sent }),
            },
          ]
        : []),
      ...(failedN
        ? [
            {
              tone: 'bad' as const,
              text: named
                ? t('existing.toastFailed', { channels: [...failed].join(', ') })
                : t('existing.toastFailedCount', { count: failedN }),
            },
          ]
        : []),
    ];
    if (!lines.length && op.state === 'succeeded')
      lines = [{ tone: 'info', text: t('existing.toastNothingSent') }];
  } else {
    // [ops] the notifications the run queued (not the pre-run estimate)
    const n = op.counters.notifications ?? 0;
    lines = n
      ? [{ tone: 'ok', text: t('existing.toastNotifyDone', { count: n }) }]
      : op.state === 'succeeded'
        ? [{ tone: 'info', text: t('existing.toastNotifyNone') }]
        : [];
  }
  return (
    <div className="grid gap-1" data-testid="existing-result">
      {lines.map((l) => (
        <p
          key={l.text}
          className={cx(
            'm-0',
            l.tone === 'bad' && 'text-status-down',
            l.tone === 'ok' && 'text-status-up',
          )}
        >
          <bdi>{l.text}</bdi>
        </p>
      ))}
      <OperationCounters op={op} />
    </div>
  );
}

/**
 * The dialog after a rule was created (`created`) or before a disabled rule is enabled (`enable`):
 * step `choose` (preview + choices) and step `confirm` (the exact numbers; the flood tick).
 */
export function ExistingProblemsDialog({
  rule,
  mode,
  initialChoice = 'none',
  onClose,
  onEnable,
}: {
  rule: AlertRule;
  /** [scope] `updated`: an enabled rule's scope was changed (the dialog runs the chosen action) */
  mode: 'created' | 'enable' | 'updated';
  initialChoice?: ExistingChoice;
  onClose: () => void;
  /** `enable`: turns the rule on (before an action, or alone for "do nothing") */
  onEnable?: () => Promise<unknown>;
}) {
  const { t } = useTranslation();
  const qc = useQueryClient();
  const [choice, setChoice] = useState<ExistingChoice>(initialChoice);
  const [step, setStep] = useState<'choose' | 'confirm'>(
    initialChoice === 'none' ? 'choose' : 'confirm',
  );
  const [requestId] = useState(newRequestId);
  const [flood, setFlood] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<unknown>(null);
  const [changed, setChanged] = useState(false);
  const [enabledDone, setEnabledDone] = useState(mode !== 'enable');
  const start = useStartOperation({ ownScreen: true });
  const [op, setOp] = useState<Operation | null>(null);
  // what the old result toast was built from: the confirmed preview names the channels
  const [done, setDone] = useState<{
    action: ExistingAction;
    preview: ExistingProblemsPreview;
    replayed: boolean;
  } | null>(null);
  const waiting = useRef<number | null>(null);
  // the old onSuccess work, once, when the operation finishes (here or after "Continue in background")
  const finished = (o: Operation) => {
    if (waiting.current !== o.id) return;
    waiting.current = null;
    void qc.invalidateQueries({ queryKey: ['alertRules'] });
    void qc.invalidateQueries({ queryKey: ['events'] });
  };
  useOperationFinished(finished);
  const q = useQuery({
    queryKey: qk.existingProblems(rule.id),
    queryFn: () => endpoints.existingProblems(rule.id),
  });
  const p = q.data;
  const action: ExistingAction | null = choice === 'none' ? null : choice;
  const needFlood = action === 'notify' && !!p?.notify.needs_flood_confirmation;

  const enable = async () => {
    if (enabledDone || !onEnable) return;
    await onEnable();
    setEnabledDone(true);
  };

  const finishNone = async () => {
    setBusy(true);
    setError(null);
    try {
      await enable();
      onClose();
    } catch (e) {
      setError(e);
    } finally {
      setBusy(false);
    }
  };

  const run = async () => {
    if (!p || !action) return;
    setBusy(true);
    setError(null);
    setChanged(false);
    try {
      await enable();
      // [ops] the action is an alert_rule.existing_problems operation; the dialog's request id is
      // the action's request id (a retry of the same confirm never sends twice)
      const r = await start.mutateAsync({
        kind: 'alert_rule.existing_problems',
        request_id: requestId,
        params: {
          rule_id: rule.id,
          action,
          ...(action === 'notify'
            ? { confirm_flood: needFlood && flood, expected_messages: p.notify.messages }
            : {}),
        },
      });
      waiting.current = r.operation.id;
      setDone({ action, preview: p, replayed: r.replayed });
      setOp(r.operation);
    } catch (e) {
      if (
        isApiError(e) &&
        (e.code === 'preview_changed' || e.code === 'flood_confirmation_required')
      ) {
        setChanged(true);
        setFlood(false);
        await q.refetch();
      } else setError(e);
    } finally {
      setBusy(false);
    }
  };

  const title =
    mode === 'enable'
      ? t('existing.enableTitle', { name: rule.name })
      : mode === 'updated'
        ? t('existing.updatedTitle', { name: rule.name })
        : t('existing.createdTitle', { name: rule.name });
  const maxChannel = p?.notify.channels.reduce<ExistingProblemsChannelEstimate | null>(
    (a, c) => (a && a.messages >= c.messages ? a : c),
    null,
  );
  let footer;
  if (op) footer = <DialogProgressFooter onClose={onClose} />;
  else if (step === 'choose')
    footer = (
      <>
        <Button onClick={onClose} disabled={busy}>
          {t('common.cancel')}
        </Button>
        {action ? (
          <Button
            variant="primary"
            onClick={() => setStep('confirm')}
            disabled={!p}
            data-testid="existing-continue"
          >
            {t('existing.continue')}
          </Button>
        ) : (
          <Button
            variant="primary"
            onClick={() => void finishNone()}
            busy={busy}
            data-testid="existing-done"
          >
            {mode === 'enable' ? t('existing.enableOnly') : t('common.close')}
          </Button>
        )}
      </>
    );
  else
    footer = (
      <>
        <Button onClick={() => setStep('choose')} disabled={busy}>
          {t('common.back')}
        </Button>
        <Button
          variant="primary"
          onClick={() => void run()}
          busy={busy}
          disabled={!p || !p.sensor_count || (needFlood && !flood)}
          data-testid="existing-confirm"
        >
          {action === 'summary'
            ? t('existing.confirmSummary')
            : t('existing.confirmNotify', { count: p?.sensor_count ?? 0 })}
        </Button>
      </>
    );

  return (
    <ModalShell title={title} onClose={onClose} footer={footer}>
      {op ? (
        <OperationProgress
          id={op.id}
          initial={op}
          showTitle={false}
          onBackground={onClose}
          onFinished={finished}
          onNavigate={onClose}
          resultText={(o) => (done ? <ExistingResult op={o} {...done} /> : null)}
        />
      ) : (
        <div className="grid gap-3" data-testid="existing-dialog">
          {q.isLoading && <Spinner />}
          <ErrorBox error={q.error} />
          {p && !p.sensor_count && (
            <p className="m-0 text-sm" data-testid="existing-none">
              {t('existing.none')}
            </p>
          )}
          {p && p.sensor_count > 0 && step === 'choose' && (
            <>
              <ExistingSummary p={p} />
              <ExistingChoices p={p} value={choice} onChange={setChoice} />
            </>
          )}
          {p && p.sensor_count > 0 && step === 'confirm' && (
            <div className="grid gap-2" data-testid="existing-confirm-step">
              <p className="m-0 font-semibold">{headline(t, p)}</p>
              {changed && (
                <Notice tone="warning" className="text-[13px]">
                  <span data-testid="existing-changed">{t('existing.changed')}</span>
                </Notice>
              )}
              {action === 'summary' ? (
                <>
                  <p className="m-0 text-sm" data-testid="existing-confirm-text">
                    <bdi>
                      {t('existing.confirmSummaryText', {
                        messages: t('existing.messages', { count: p.summary.messages }),
                        channels: p.summary.channels.map((c) => c.name).join(', ') || '—',
                      })}
                    </bdi>
                  </p>
                  <p className="m-0 text-[13px] text-ink-muted">{t('existing.optSummaryHint')}</p>
                </>
              ) : (
                <>
                  <p className="m-0 text-sm" data-testid="existing-confirm-text">
                    {t('existing.confirmNotifyText', {
                      sensors: t('existing.sensors', { count: p.sensor_count }),
                      messages: t('existing.messages', { count: p.notify.messages }),
                    })}
                  </p>
                  <NotifyNumbers p={p} />
                  <p className="m-0 text-[13px] text-ink-muted">{t('existing.optNotifyHint')}</p>
                  {needFlood && maxChannel && (
                    <Notice tone="error" className="grid gap-2 text-[13px]">
                      <span data-testid="existing-flood">
                        <bdi>
                          {t('existing.flood', {
                            messages: t('existing.messages', { count: maxChannel.messages }),
                            channel: maxChannel.name,
                            max: p.flood_threshold,
                          })}
                        </bdi>
                      </span>
                      <span data-testid="existing-flood-tick">
                        <Checkbox
                          label={t('existing.floodTick', {
                            messages: t('existing.messages', { count: p.notify.messages }),
                          })}
                          checked={flood}
                          onChange={setFlood}
                        />
                      </span>
                    </Notice>
                  )}
                </>
              )}
            </div>
          )}
          {!!error && <ErrorBox error={new Error(operationErrorMessage(t, error))} />}
        </div>
      )}
    </ModalShell>
  );
}

/** The shared Modal (focus trap, Escape, RTL, narrow widths). */
function ModalShell({
  title,
  onClose,
  footer,
  children,
}: {
  title: string;
  onClose: () => void;
  footer: ReactNode;
  children: ReactNode;
}) {
  return (
    <Modal open title={title} onClose={onClose} footer={footer} testId="existing-modal">
      {children}
    </Modal>
  );
}
