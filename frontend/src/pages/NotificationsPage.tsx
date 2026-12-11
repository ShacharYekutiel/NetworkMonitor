import { useEffect, useState, type FormEvent } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { Trans, useTranslation } from 'react-i18next';
import { useAiFeature } from '../components/assistant/common';
import { DraftBanner, RuleDraftBox } from '../components/assistant/RuleDraft';
import { alertDraftToForm } from '../lib/drafts';
import type { Severity } from '../api/severity';
import { SeverityChips } from '../components/severity/Severity';
import { useFeature } from '../hooks/features';
import type { RuleDraft } from '../api/types';
import { endpoints, qk, type AlertRuleInput, type ChannelInput } from '../api/endpoints';
import type {
  AlertRule,
  AlertRuleScope,
  EmailChannelConfig,
  NotificationChannel,
  NotificationType,
  TelegramChannelConfig,
  TelegramChannelConfigInput,
  TestResult,
} from '../api/types';
import { NOTIFICATION_TYPES } from '../api/types';
import type { WebhookChannelConfig } from '../api/types';
import {
  BellIcon,
  ChevronIcon,
  EditIcon,
  EscalateIcon,
  LinkIcon,
  PlusIcon,
  TrashIcon,
  UsersIcon,
} from '../components/icons';
import { ActionRow, EmptyState, Timeline, TimelineEntry } from '../components/kit';
import type { TFunction } from 'i18next';
import { escalationForm, escalationToInput, type EscalationForm } from '../lib/escalation';
import { formatDuration, formatDurationCol } from '../lib/format';
import { RuleGroupingField } from '../components/grouping/RuleGrouping';
import type { GroupingMode } from '../api/types';
import { useToast } from '../components/toast';
import { useNavigate, useSearchParams } from 'react-router';
import { TabBar } from '../components/TabBar';
import { RuleTypeHints } from '../components/alerts/RuleTypeHints';
import { AlertGroupingCard } from '../components/settings/AlertGroupingSettings';
import { useAccountPref } from '../hooks/prefs';
import {
  isNotificationTab,
  NOTIFICATION_TABS,
  notificationTab,
  type NotificationTab,
} from '../lib/notificationLog';
import { SendLogSection } from '../components/notificationLog/SendLog';
import { ChannelLastResult } from '../components/notificationLog/SendLogLink';
import { logLink } from '../lib/notificationLog';
import {
  Button,
  Card,
  Checkbox,
  ConfirmDialog,
  ErrorBox,
  Field,
  FieldGroup,
  GroupList,
  GroupTitle,
  Input,
  Loading,
  Modal,
  ModalActions,
  Notice,
  PageHeader,
  Select,
  Switch,
  Textarea,
} from '../components/ui';
import { errorMessage } from '../lib/errors';
import { storedHeadersText, webhookHeadersInput, webhookUrlError } from '../lib/webhook';
import { isTelegramChatId, isTelegramToken } from '../lib/telegram';
import { ChatAckFields } from '../components/chatack/ChannelAckFields';
import type { TeamsChannelConfig, TeamsChannelConfigInput } from '../api/types';
import { isLegacyTeamsHost, teamsUrlError, urlHost } from '../lib/teams';
import { defaultRuleInput, noActiveRule, offerDefaultRuleWithChannel } from '../lib/defaultRule';
import {
  RuleScopeField,
  RuleScopeSummary,
  useScopeData,
  useScopePreview,
} from '../components/alerts/RuleScope';
import {
  ALL_SCOPE,
  countMatches,
  scopeFromRule,
  scopeHasNoChoice,
  scopeToInput,
} from '../lib/ruleScope';
import {
  ExistingProblemsDialog,
  ExistingProblemsField,
  type ExistingChoice,
} from '../components/alerts/ExistingProblems';
import { useHelpFieldId } from '../components/HelpTip';
import { ALERT_RANGES } from '../lib/alertRanges';
import { withNetCause } from '../lib/netcause';

function channelTarget(c: NotificationChannel): string {
  if (c.type === 'email') return (c.config as EmailChannelConfig).to?.join(', ') ?? '';
  if (c.type === 'telegram') return (c.config as TelegramChannelConfig).chat_id ?? '';
  if (c.type === 'teams') return (c.config as TeamsChannelConfig).url_host ?? '';
  // [1.8.1] the webhook URL is write-only: only its host is shown
  return (c.config as WebhookChannelConfig).url_host ?? '';
}

/** LTR isolate for tokens (@BotFather, /newbot, -100…) inside translated sentences. */
const CODE = <bdi dir="ltr" className="font-mono text-[0.95em]" />;

function Tx({ k }: { k: string }) {
  return <Trans i18nKey={k} components={{ c: CODE }} />;
}

/** Short how-to for the Telegram fields (architecture.md § 9.7). */
function TelegramHelp() {
  const { t } = useTranslation();
  return (
    <details className="rounded-lg bg-chip px-4 py-2.5 text-xs text-ink-muted">
      <summary className="cursor-pointer select-none font-medium text-ink">
        {t('telegram.helpTitle')}
      </summary>
      <ol className="mt-2 list-decimal space-y-1 ps-5">
        <li>
          <Tx k="telegram.help1" />
        </li>
        <li>{t('telegram.help2')}</li>
        <li>
          <Tx k="telegram.help3" />
          <code
            dir="ltr"
            className="mt-1 block break-all rounded bg-surface px-1.5 py-0.5 text-left"
          >
            https://api.telegram.org/bot&lt;TOKEN&gt;/getUpdates
          </code>
        </li>
        <li>
          <Tx k="telegram.help4" />
        </li>
      </ol>
    </details>
  );
}

export function ChannelModal({
  open,
  onClose,
  channel,
  offerDefaultRule = false,
  onRuleCreated,
}: {
  open: boolean;
  onClose: () => void;
  channel?: NotificationChannel;
  /** no alert rule exists yet: offer to create the default rule with this (new) channel */
  offerDefaultRule?: boolean;
  /** [existing] the default rule was created: offer what to do about existing problems */
  onRuleCreated?: (rule: AlertRule) => void;
}) {
  const { t } = useTranslation();
  const qc = useQueryClient();
  const toast = useToast();
  const [name, setName] = useState('');
  const [type, setType] = useState<NotificationType>('email');
  const [enabled, setEnabled] = useState(true);
  const [to, setTo] = useState('');
  const [url, setUrl] = useState('');
  const [headers, setHeaders] = useState('');
  const [verifyTls, setVerifyTls] = useState(true);
  const [timeout, setTimeoutS] = useState('10');
  const [botToken, setBotToken] = useState('');
  const [chatId, setChatId] = useState('');
  const [parseMode, setParseMode] = useState<'HTML' | ''>('HTML');
  const [silent, setSilent] = useState(false);
  const [touched, setTouched] = useState(false);
  const [testResult, setTestResult] = useState<TestResult | null>(null);
  const [teamsUrl, setTeamsUrl] = useState('');
  // [3] chat acknowledge
  const [ackButtons, setAckButtons] = useState(false);
  const [ackLink, setAckLink] = useState(false);
  // [3b] Telegram /ask and the email AI-note reply
  const chatAskOn = useAiFeature('ai_chat_ask');
  const notesOn = useAiFeature('ai_alert_notes');
  const [aiAsk, setAiAsk] = useState(false);
  const [aiNoteEmail, setAiNoteEmail] = useState(true);
  const [withDefaultRule, setWithDefaultRule] = useState(true);
  const showDefaultRule = !channel && offerDefaultRule;

  useEffect(() => {
    if (!open) return;
    setName(channel?.name ?? '');
    setType(channel?.type ?? 'email');
    setEnabled(channel?.enabled ?? true);
    const ec = channel?.type === 'email' ? (channel.config as EmailChannelConfig) : null;
    const wc = channel?.type === 'webhook' ? (channel.config as WebhookChannelConfig) : null;
    setTo(ec?.to.join('\n') ?? '');
    setUrl('');
    setHeaders(storedHeadersText(wc?.headers));
    setVerifyTls(wc?.verify_tls ?? true);
    setTimeoutS(String(wc?.timeout_s ?? 10));
    const tc = channel?.type === 'telegram' ? (channel.config as TelegramChannelConfig) : null;
    setBotToken('');
    setChatId(tc?.chat_id ?? '');
    setParseMode(tc ? (tc.parse_mode ?? '') : 'HTML');
    setSilent(tc?.disable_notification ?? false);
    setTeamsUrl('');
    // [3] defaults (data-model § Channel config additions): teams ack_link true, others false
    const cfg = (channel?.config ?? {}) as { ack_buttons?: boolean; ack_link?: boolean };
    setAckButtons(cfg.ack_buttons ?? false);
    setAckLink(cfg.ack_link ?? (channel ? channel.type === 'teams' : false));
    const c3b = (channel?.config ?? {}) as { ai_ask?: boolean; ai_note_email?: boolean };
    setAiAsk(c3b.ai_ask ?? false);
    setAiNoteEmail(c3b.ai_note_email ?? true);
    setWithDefaultRule(true);
    setTouched(false);
    setTestResult(null);
    test.reset();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [open, channel]);

  const tokenSet =
    channel?.type === 'telegram' && (channel.config as TelegramChannelConfig).bot_token_set;
  const tokenErr =
    type !== 'telegram'
      ? null
      : botToken.trim()
        ? isTelegramToken(botToken.trim())
          ? null
          : t('telegram.tokenInvalid')
        : tokenSet
          ? null
          : t('validation.required');
  const chatErr =
    type !== 'telegram'
      ? null
      : !chatId.trim()
        ? t('validation.required')
        : isTelegramChatId(chatId.trim())
          ? null
          : t('telegram.chatIdInvalid');

  // [2b-3] Teams: the URL is write-only (url_set / url_host / legacy in responses).
  const teamsCfg = channel?.type === 'teams' ? (channel.config as TeamsChannelConfig) : null;
  const teamsErr = type === 'teams' ? teamsUrlError(teamsUrl, !teamsCfg?.url_set) : null;
  const teamsLegacy = teamsUrl.trim() ? isLegacyTeamsHost(urlHost(teamsUrl)) : !!teamsCfg?.legacy;

  // [1.8.1] webhook: the URL and header values are write-only too
  const webhookCfg = channel?.type === 'webhook' ? (channel.config as WebhookChannelConfig) : null;
  const webhookUrlErr = type === 'webhook' ? webhookUrlError(url, !webhookCfg?.url_set) : null;
  const webhookHeaders =
    type === 'webhook' ? webhookHeadersInput(headers, webhookCfg?.headers) : null;
  const webhookHeadersErr = !!webhookHeaders?.missing.length;

  const test = useMutation({
    mutationFn: () => endpoints.testChannel(channel!.id),
    onSuccess: setTestResult,
    onMutate: () => setTestResult(null),
  });

  const m = useMutation({
    mutationFn: async (
      body: ChannelInput,
    ): Promise<{ ruleMade: AlertRule | null; ruleError: unknown }> => {
      if (channel) {
        await endpoints.updateChannel(channel.id, body);
        return { ruleMade: null, ruleError: null };
      }
      const created = await endpoints.createChannel(body);
      if (!(showDefaultRule && withDefaultRule)) return { ruleMade: null, ruleError: null };
      // the channel is saved either way; a failed rule is reported, not rolled back
      try {
        const made = await endpoints.createAlertRule(defaultRuleInput(t, [created.id]));
        return { ruleMade: made, ruleError: null };
      } catch (e) {
        return { ruleMade: null, ruleError: e };
      }
    },
    onSuccess: ({ ruleMade, ruleError }) => {
      void qc.invalidateQueries({ queryKey: qk.channels });
      if (ruleMade || ruleError) void qc.invalidateQueries({ queryKey: ['alertRules'] });
      toast.push('success', t('common.saved'));
      if (ruleMade) toast.push('success', t('rules.defaultRule.created'));
      if (ruleError)
        toast.push(
          'error',
          t('rules.defaultRule.createFailed', { error: errorMessage(t, ruleError) }),
        );
      onClose();
      if (ruleMade) onRuleCreated?.(ruleMade);
    },
  });

  const submit = (e: FormEvent) => {
    e.preventDefault();
    setTouched(true);
    if (tokenErr || chatErr || teamsErr || webhookUrlErr || webhookHeadersErr) return;
    const telegram: TelegramChannelConfigInput = {
      chat_id: chatId.trim(),
      parse_mode: parseMode || null,
      disable_notification: silent,
      ack_buttons: ackButtons,
      ack_link: ackLink,
      ai_ask: aiAsk,
    };
    // Write-only secret: omitted keeps the stored token on PATCH (api.md § telegram).
    if (botToken.trim()) telegram.bot_token = botToken.trim();
    const teams: TeamsChannelConfigInput = { ack_link: ackLink };
    if (teamsUrl.trim()) teams.url = teamsUrl.trim();
    const config =
      type === 'teams'
        ? teams
        : type === 'telegram'
          ? telegram
          : type === 'email'
            ? {
                to: to
                  .split(/[\s,;]+/)
                  .map((x) => x.trim())
                  .filter(Boolean),
                ack_link: ackLink,
                ai_note_email: aiNoteEmail,
              }
            : {
                // empty keeps the stored URL (edit); a header with an empty value keeps its value
                ...(url.trim() ? { url: url.trim() } : {}),
                headers: webhookHeaders?.headers ?? {},
                verify_tls: verifyTls,
                timeout_s: Number(timeout) || 10,
              };
    const body: ChannelInput = { name: name.trim(), enabled, config };
    if (!channel) body.type = type;
    m.mutate(body);
  };

  return (
    <Modal open={open} onClose={onClose} title={channel ? t('channels.edit') : t('channels.add')}>
      <form onSubmit={submit} className="space-y-3">
        <Field label={t('common.name')} required help="help.channel.name">
          <Input
            value={name}
            onChange={(e) => setName(e.target.value)}
            required
            maxLength={128}
            autoFocus
          />
        </Field>
        <Field label={t('channels.type')} help="help.channel.type">
          <Select
            value={type}
            disabled={!!channel}
            onChange={(e) => {
              const v = e.target.value as NotificationType;
              setType(v);
              setAckLink(v === 'teams');
            }}
          >
            {NOTIFICATION_TYPES.map((nt) => (
              <option key={nt} value={nt}>
                {t(`channels.${nt}`)}
              </option>
            ))}
          </Select>
        </Field>
        {type === 'teams' ? (
          <>
            <p className="text-xs text-ink-muted">{t('teams.help')}</p>
            <Field
              label={t('teams.url')}
              help="help.channel.teamsUrl"
              required={!teamsCfg?.url_set}
              hint={
                touched && teamsErr ? (
                  <span className="text-status-down">{t(teamsErr)}</span>
                ) : teamsCfg?.url_set ? (
                  t('teams.storedHint', { host: teamsCfg.url_host ?? '' })
                ) : (
                  t('teams.urlHint')
                )
              }
            >
              <Input
                type="password"
                autoComplete="new-password"
                value={teamsUrl}
                placeholder={
                  teamsCfg?.url_set ? t('secret.stored') : 'https://…logic.azure.com/workflows/…'
                }
                onChange={(e) => setTeamsUrl(e.target.value)}
                dir="ltr"
                aria-invalid={touched && !!teamsErr}
              />
            </Field>
            {teamsLegacy && (
              <div
                role="alert"
                className="rounded-md bg-status-warning-soft px-3 py-2 text-sm text-status-warning"
                data-testid="teams-legacy"
              >
                {t('teams.legacy')}
              </div>
            )}
          </>
        ) : type === 'telegram' ? (
          <>
            <TelegramHelp />
            <Field
              label={t('telegram.botToken')}
              help="help.channel.botToken"
              required={!tokenSet}
              hint={
                touched && tokenErr ? (
                  <span className="text-status-down">{tokenErr}</span>
                ) : tokenSet ? (
                  t('secret.keepHint')
                ) : (
                  <Tx k="telegram.botTokenHint" />
                )
              }
            >
              <Input
                type="password"
                autoComplete="new-password"
                value={botToken}
                placeholder={tokenSet ? t('secret.stored') : '123456789:AAE…'}
                onChange={(e) => setBotToken(e.target.value)}
                dir="ltr"
                aria-invalid={touched && !!tokenErr}
              />
            </Field>
            <Field
              label={t('telegram.chatId')}
              help="help.channel.chatId"
              required
              hint={
                touched && chatErr ? (
                  <span className="text-status-down">{chatErr}</span>
                ) : (
                  <Tx k="telegram.chatIdHint" />
                )
              }
            >
              <Input
                value={chatId}
                placeholder="-1001234567890"
                onChange={(e) => setChatId(e.target.value)}
                dir="ltr"
                aria-invalid={touched && !!chatErr}
              />
            </Field>
            <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
              <Field label={t('telegram.parseMode')} help="help.channel.parseMode">
                <Select
                  value={parseMode}
                  onChange={(e) => setParseMode(e.target.value as 'HTML' | '')}
                >
                  <option value="HTML">{t('telegram.parseHtml')}</option>
                  <option value="">{t('telegram.parsePlain')}</option>
                </Select>
              </Field>
              <div className="flex items-end pb-1.5">
                <Checkbox
                  label={t('telegram.silent')}
                  checked={silent}
                  onChange={setSilent}
                  help="help.channel.silent"
                />
              </div>
            </div>
          </>
        ) : type === 'email' ? (
          <Field
            label={t('channels.recipients')}
            hint={t('channels.recipientsHint')}
            required
            help="help.channel.recipients"
          >
            <Textarea
              rows={3}
              value={to}
              onChange={(e) => setTo(e.target.value)}
              dir="ltr"
              required
            />
          </Field>
        ) : (
          <>
            <Field
              label={t('channels.url')}
              help="help.channel.webhookUrl"
              required={!webhookCfg?.url_set}
              hint={
                touched && webhookUrlErr ? (
                  <span className="text-status-down">{t(webhookUrlErr)}</span>
                ) : webhookCfg?.url_set ? (
                  <span data-testid="webhook-url-stored">
                    {t('webhook.storedHint', { host: webhookCfg.url_host ?? '' })}
                  </span>
                ) : (
                  t('webhook.urlHint')
                )
              }
            >
              <Input
                type="password"
                autoComplete="new-password"
                value={url}
                placeholder={
                  webhookCfg?.url_set ? t('secret.stored') : 'https://hooks.example.net/…'
                }
                onChange={(e) => setUrl(e.target.value)}
                dir="ltr"
                aria-invalid={touched && !!webhookUrlErr}
                data-testid="webhook-url"
              />
            </Field>
            <Field
              label={t('channels.headers')}
              help="help.channel.headers"
              hint={
                webhookHeadersErr ? (
                  <span className="text-status-down">
                    {t('webhook.headerNeedsValue', {
                      names: webhookHeaders!.missing.join(', '),
                    })}
                  </span>
                ) : webhookCfg?.headers_set ? (
                  t('webhook.headersStoredHint')
                ) : (
                  t('sensors.headersHint')
                )
              }
            >
              <Textarea
                rows={3}
                value={headers}
                onChange={(e) => setHeaders(e.target.value)}
                dir="ltr"
                className="font-mono"
                autoComplete="off"
                spellCheck={false}
                aria-invalid={webhookHeadersErr}
                data-testid="webhook-headers"
              />
            </Field>
            <div className="grid grid-cols-2 gap-3">
              <Field label={t('channels.timeout')} help="help.channel.timeout">
                <Input
                  type="number"
                  min={ALERT_RANGES.webhook_timeout_s.min}
                  max={ALERT_RANGES.webhook_timeout_s.max}
                  value={timeout}
                  onChange={(e) => setTimeoutS(e.target.value)}
                  dir="ltr"
                />
              </Field>
              <div className="flex items-end pb-1.5">
                <Checkbox
                  label={t('channels.verifyTls')}
                  checked={verifyTls}
                  onChange={setVerifyTls}
                  help="help.channel.verifyTls"
                />
              </div>
            </div>
          </>
        )}
        {type !== 'webhook' && (
          <ChatAckFields
            type={type}
            channel={channel}
            ackButtons={ackButtons}
            ackLink={ackLink}
            onAckButtons={setAckButtons}
            onAckLink={setAckLink}
          />
        )}
        {type === 'telegram' && chatAskOn && (
          <div>
            <Checkbox
              label={t('channels.aiAsk')}
              checked={aiAsk}
              onChange={setAiAsk}
              help="help.channel.aiAsk"
            />
            <p className="ms-6 mt-0.5 text-xs text-ink-muted">{t('channels.aiAskHint')}</p>
          </div>
        )}
        {type === 'email' && notesOn && (
          <div>
            <Checkbox
              label={t('channels.aiNoteEmail')}
              checked={aiNoteEmail}
              onChange={setAiNoteEmail}
              help="help.channel.aiNoteEmail"
            />
            <p className="ms-6 mt-0.5 text-xs text-ink-muted">{t('channels.aiNoteEmailHint')}</p>
          </div>
        )}
        <Checkbox
          label={t('common.enabled')}
          checked={enabled}
          onChange={setEnabled}
          help="help.channel.enabled"
        />
        {showDefaultRule && (
          <div data-testid="default-rule-option">
            <Checkbox
              label={t('rules.defaultRule.create')}
              checked={withDefaultRule}
              onChange={setWithDefaultRule}
              help="help.channel.defaultRule"
            />
            <p className="ms-6 mt-0.5 text-xs text-ink-muted">
              {t('rules.defaultRule.createHint')}
            </p>
          </div>
        )}
        <ErrorBox error={m.error} />
        <ErrorBox error={test.error} />
        {testResult && (
          <Notice tone={testResult.ok ? 'success' : 'info'}>
            {testResult.ok ? t('channels.testSent') : testResult.message}
          </Notice>
        )}
        <ModalActions className="flex flex-wrap justify-end gap-2">
          {channel && (
            <Button
              className="me-auto"
              busy={test.isPending}
              title={t('channels.testSavedHint')}
              onClick={() => test.mutate()}
            >
              {t('channels.test')}
            </Button>
          )}
          <Button onClick={onClose}>{t('common.cancel')}</Button>
          <Button type="submit" variant="primary" busy={m.isPending}>
            {t('common.save')}
          </Button>
        </ModalActions>
      </form>
    </Modal>
  );
}

const RULE_STATUSES = ['down', 'warning', 'up'] as const;

/** Save of the alert-rule dialog, with what its onSuccess decides on. */
type SaveRuleRequest = {
  ruleId?: number;
  body: AlertRuleInput;
  choice: ExistingChoice;
  scopeChanged: boolean;
};

export function RuleModal({
  open,
  onClose,
  rule,
  channels,
  onCreated,
  onScopeChanged,
}: {
  open: boolean;
  onClose: () => void;
  rule?: AlertRule;
  channels: NotificationChannel[];
  /** [existing] a new rule was saved with the user's choice about existing problems */
  onCreated?: (rule: AlertRule, choice: ExistingChoice) => void;
  /** [scope] an enabled rule's scope was changed and the user chose an action for the sensors it
   * newly covers that already fail */
  onScopeChanged?: (rule: AlertRule, choice: ExistingChoice) => void;
}) {
  const { t } = useTranslation();
  const qc = useQueryClient();
  const toast = useToast();
  const [name, setName] = useState('');
  // [1.8.0] the rule's sensors: all, or a chosen set (types, groups, devices, specific sensors)
  const [scope, setScope] = useState<AlertRuleScope>(ALL_SCOPE);
  const scopePreview = useScopePreview(scope, open);
  const scopeData = useScopeData();
  const [confirmEmpty, setConfirmEmpty] = useState(false);
  const [showNoChoice, setShowNoChoice] = useState(false);
  const [statuses, setStatuses] = useState<AlertRule['on_statuses']>(['down', 'up']);
  const [delay, setDelay] = useState('0');
  const [enabled, setEnabled] = useState(true);
  const [channelIds, setChannelIds] = useState<number[]>([]);
  const [esc, setEsc] = useState<EscalationForm>(escalationForm());
  const [escOpen, setEscOpen] = useState(false);
  // [3b] AI note opt-in and "describe the rule" drafts
  const aiNotes = useAiFeature('ai_alert_notes');
  const [aiNote, setAiNote] = useState(false);
  // [severity] the severities the rule applies to ([] = all), only while the feature is on
  const severityOn = useFeature('alert_severity');
  const [severities, setSeverities] = useState<Severity[]>([]);
  // [grouping] the rule's grouping mode (null = the global default)
  const [groupingMode, setGroupingMode] = useState<GroupingMode | null>(null);
  const [draft, setDraft] = useState<RuleDraft | null>(null);
  // [existing] what to do about sensors already in a problem (create only; default: nothing)
  const [existingChoice, setExistingChoice] = useState<ExistingChoice>('none');
  const applyDraft = (d: RuleDraft) => {
    const f = alertDraftToForm(d.draft ?? {});
    setDraft(d);
    if (f.name !== undefined) setName(f.name);
    if (f.scope) setScope(scopeFromRule({ sensor_id: null, scope: f.scope }));
    else if (f.sensor_id !== undefined) setScope(scopeFromRule({ sensor_id: f.sensor_id }));
    if (f.on_statuses?.length) setStatuses(f.on_statuses);
    if (f.delay_s !== undefined) setDelay(String(f.delay_s));
    if (f.enabled !== undefined) setEnabled(f.enabled);
    if (f.channel_ids)
      setChannelIds(f.channel_ids.filter((id) => channels.some((c) => c.id === id)));
    if (f.ai_note !== undefined) setAiNote(f.ai_note);
    const ef = escalationForm({
      escalation_after_s: f.escalation_after_s ?? null,
      escalation_channel_ids: f.escalation_channel_ids ?? [],
      repeat_every_s: f.repeat_every_s ?? null,
    });
    setEsc(ef);
    setEscOpen(ef.escalate || ef.remind);
  };
  const setE = <K extends keyof EscalationForm>(k: K, v: EscalationForm[K]) =>
    setEsc((x) => ({ ...x, [k]: v }));

  useEffect(() => {
    if (!open) return;
    const ef = escalationForm(rule);
    setEsc(ef);
    setEscOpen(ef.escalate || ef.remind);
    setName(rule?.name ?? '');
    setScope(rule ? scopeFromRule(rule) : ALL_SCOPE);
    setConfirmEmpty(false);
    setShowNoChoice(false);
    setStatuses(rule?.on_statuses ?? ['down', 'up']);
    setDelay(String(rule?.delay_s ?? 0));
    setEnabled(rule?.enabled ?? true);
    setChannelIds(rule?.channel_ids ?? []);
    setAiNote(rule?.ai_note ?? false);
    setSeverities(rule?.severities ?? []);
    setGroupingMode(rule?.grouping_mode ?? null);
    setDraft(null);
    setExistingChoice('none');
  }, [open, rule]);

  // The request carries everything onSuccess decides on (the rule edited, the existing-problems
  // choice, whether the scope changed), as submitted with Save: onSuccess runs when the answer
  // arrives, and the form's state may have changed by then (another choice clicked, the preview's
  // reset to "none", the dialog reopened).
  const m = useMutation({
    mutationFn: (v: SaveRuleRequest) =>
      v.ruleId !== undefined
        ? endpoints.updateAlertRule(v.ruleId, v.body)
        : endpoints.createAlertRule(v.body),
    onSuccess: (saved, v) => {
      void qc.invalidateQueries({ queryKey: ['alertRules'] });
      toast.push('success', t('common.saved'));
      onClose();
      if (v.ruleId === undefined && saved.enabled) onCreated?.(saved, v.choice);
      else if (v.ruleId !== undefined && v.scopeChanged && saved.enabled && v.choice !== 'none')
        onScopeChanged?.(saved, v.choice);
    },
  });

  const delayS = Math.max(0, Math.min(86400, Number(delay) || 0));
  const escResult = escalationToInput(esc, { delay_s: delayS, on_statuses: statuses });
  const escErrors = escResult.errors;
  const valid =
    name.trim() && statuses.length > 0 && channelIds.length > 0 && !Object.keys(escErrors).length;
  const scopeInput = scopeToInput(scope);
  const scopeChanged =
    !!rule && JSON.stringify(scopeInput) !== JSON.stringify(scopeToInput(scopeFromRule(rule)));
  // the server refuses a selected scope with nothing chosen
  const noChoice = scopeHasNoChoice(scope);
  // [1.8.0] a chosen set that matches nothing is saved only after a confirmation (the server's
  // count when it answered for this scope, else the same rule on the tree)
  const matchesNothing =
    scope.mode === 'selected' &&
    (scopePreview.currentCount ?? countMatches(scope, scopeData.sensors)) === 0;
  const save = () =>
    m.mutate({
      ruleId: rule?.id,
      choice: existingChoice,
      scopeChanged,
      body: {
        name: name.trim(),
        scope: scopeInput,
        on_statuses: statuses,
        delay_s: delayS,
        enabled,
        channel_ids: channelIds,
        ...escResult.body,
        ...(aiNotes ? { ai_note: aiNote } : {}),
        ...(severityOn ? { severities } : {}),
        grouping_mode: groupingMode,
      },
    });
  const submit = (e: FormEvent) => {
    e.preventDefault();
    if (!valid) return;
    if (noChoice) return setShowNoChoice(true);
    if (matchesNothing) setConfirmEmpty(true);
    else save();
  };
  // [existing] the draft the preview evaluates: a new, enabled rule, or ([scope]) an enabled rule
  // whose scope changes (with rule_id: only the sensors it does not handle yet)
  const existingDraft: (AlertRuleInput & { rule_id?: number }) | null =
    open && enabled && (!rule || (rule.enabled && scopeChanged))
      ? {
          ...(rule ? { rule_id: rule.id } : {}),
          scope: scopeInput,
          on_statuses: statuses,
          channel_ids: channelIds,
          ...escResult.body,
          ...(severityOn ? { severities } : {}),
          grouping_mode: groupingMode,
        }
      : null;
  const escAfterId = useHelpFieldId();
  const repeatId = useHelpFieldId();
  const EscErr = ({ k }: { k?: string }) =>
    k ? <span className="text-status-down">{t(k)}</span> : null;

  return (
    <Modal open={open} onClose={onClose} title={rule ? t('rules.edit') : t('rules.add')}>
      <form onSubmit={submit} className="space-y-3">
        {!rule && <RuleDraftBox kind="alert_rule" onDraft={applyDraft} />}
        {draft && <DraftBanner draft={draft} onDismiss={() => setDraft(null)} />}
        <Field label={t('common.name')} required help="help.alertRule.name">
          <Input
            value={name}
            onChange={(e) => setName(e.target.value)}
            required
            maxLength={128}
            autoFocus
          />
        </Field>
        <RuleScopeField value={scope} onChange={setScope} preview={scopePreview} />
        <FieldGroup
          label={t('rules.onStatuses')}
          hint={t('rules.onStatusesHint')}
          help="help.alertRule.statuses"
        >
          <div className="flex gap-4">
            {RULE_STATUSES.map((s) => (
              <Checkbox
                key={s}
                label={t(`status.${s}`)}
                checked={statuses.includes(s)}
                onChange={(v) => setStatuses((x) => (v ? [...x, s] : x.filter((y) => y !== s)))}
              />
            ))}
          </div>
        </FieldGroup>
        {/* [1.8.0] a chosen type whose problems use a status this rule does not notify */}
        <RuleTypeHints
          scope={scope}
          statuses={statuses}
          onAddStatus={(st) =>
            setStatuses((x) =>
              x.includes(st as never) ? x : [...x, st as AlertRule['on_statuses'][number]],
            )
          }
        />
        {severityOn && (
          <FieldGroup
            label={t('severity.rule.label')}
            hint={t('severity.rule.hint')}
            help="help.alertRule.severities"
          >
            <SeverityChips
              label={t('severity.rule.label')}
              testId="rule-severities"
              value={severities}
              onChange={setSeverities}
            />
          </FieldGroup>
        )}
        <Field label={t('rules.delay')} hint={t('rules.delayHint')} help="help.alertRule.delay">
          <Input
            type="number"
            min={ALERT_RANGES.delay_s.min}
            max={ALERT_RANGES.delay_s.max}
            value={delay}
            onChange={(e) => setDelay(e.target.value)}
            dir="ltr"
          />
        </Field>
        <RuleGroupingField value={groupingMode} onChange={setGroupingMode} delayS={delayS} />
        <FieldGroup label={t('rules.channels')} required help="help.alertRule.channels">
          {channels.length ? (
            <div className="flex flex-col gap-1">
              {channels.map((c) => (
                <Checkbox
                  key={c.id}
                  label={`${c.name} (${t(`channels.${c.type}`)})`}
                  checked={channelIds.includes(c.id)}
                  onChange={(v) =>
                    setChannelIds((x) => (v ? [...x, c.id] : x.filter((y) => y !== c.id)))
                  }
                />
              ))}
            </div>
          ) : (
            <p className="text-sm text-ink-muted">{t('rules.noChannels')}</p>
          )}
        </FieldGroup>
        <section className="rounded-lg border border-line">
          <button
            type="button"
            onClick={() => setEscOpen((o) => !o)}
            aria-expanded={escOpen}
            className="flex w-full items-center gap-2 px-3 py-2 text-start text-sm font-semibold"
          >
            <ChevronIcon
              size={14}
              className={
                escOpen ? 'rotate-90 transition-transform' : 'transition-transform rtl:rotate-180'
              }
            />
            <EscalateIcon size={14} />
            {t('escalation.title')}
            {(esc.escalate || esc.remind) && (
              <span className="ms-auto rounded bg-accent-soft px-1.5 text-xs font-medium text-accent-ink">
                {t('escalation.on')}
              </span>
            )}
          </button>
          {escOpen && (
            <div className="space-y-3 border-t border-line p-3">
              <p className="text-xs text-ink-muted">{t('escalation.help')}</p>
              {escErrors.statuses && (
                <p className="text-xs">
                  <EscErr k={escErrors.statuses} />
                </p>
              )}
              <Checkbox
                label={t('escalation.enable')}
                checked={esc.escalate}
                onChange={(v) => setE('escalate', v)}
                help="help.alertRule.escalate"
              />
              {esc.escalate && (
                <div className="space-y-3 ps-6">
                  <Field
                    label={t('escalation.after')}
                    help={{ key: 'help.alertRule.escalationAfter', fieldId: escAfterId }}
                    hint={
                      escErrors.escalation_after ? (
                        <EscErr k={escErrors.escalation_after} />
                      ) : (
                        t('escalation.afterHint')
                      )
                    }
                  >
                    <div className="flex items-center gap-2">
                      <Input
                        id={escAfterId}
                        type="number"
                        min={ALERT_RANGES.escalation_after_min.min}
                        max={ALERT_RANGES.escalation_after_min.max}
                        step="any"
                        value={esc.escalation_after_min}
                        onChange={(e) => setE('escalation_after_min', e.target.value)}
                        dir="ltr"
                        className="!w-28"
                        aria-invalid={!!escErrors.escalation_after}
                      />
                      <span className="text-sm text-ink-muted">{t('escalation.minutes')}</span>
                    </div>
                  </Field>
                  <FieldGroup
                    label={t('escalation.channels')}
                    help="help.alertRule.escalationChannels"
                    required
                    hint={
                      escErrors.escalation_channels ? (
                        <EscErr k={escErrors.escalation_channels} />
                      ) : (
                        t('escalation.channelsHint')
                      )
                    }
                  >
                    <div className="flex flex-col gap-1">
                      {channels.map((c) => (
                        <Checkbox
                          key={c.id}
                          label={`${c.name} (${t(`channels.${c.type}`)})`}
                          checked={esc.escalation_channel_ids.includes(c.id)}
                          onChange={(v) =>
                            setE(
                              'escalation_channel_ids',
                              v
                                ? [...esc.escalation_channel_ids, c.id]
                                : esc.escalation_channel_ids.filter((y) => y !== c.id),
                            )
                          }
                        />
                      ))}
                    </div>
                  </FieldGroup>
                </div>
              )}
              <Checkbox
                label={t('escalation.remindEnable')}
                checked={esc.remind}
                onChange={(v) => setE('remind', v)}
                help="help.alertRule.remind"
              />
              {esc.remind && (
                <div className="ps-6">
                  <Field
                    label={t('escalation.repeat')}
                    help={{ key: 'help.alertRule.repeat', fieldId: repeatId }}
                    hint={
                      escErrors.repeat_every ? (
                        <EscErr k={escErrors.repeat_every} />
                      ) : (
                        t('escalation.repeatHint')
                      )
                    }
                  >
                    <div className="flex items-center gap-2">
                      <Input
                        id={repeatId}
                        type="number"
                        min={ALERT_RANGES.repeat_every_min.min}
                        max={ALERT_RANGES.repeat_every_min.max}
                        step="any"
                        value={esc.repeat_every_min}
                        onChange={(e) => setE('repeat_every_min', e.target.value)}
                        dir="ltr"
                        className="!w-28"
                        aria-invalid={!!escErrors.repeat_every}
                      />
                      <span className="text-sm text-ink-muted">{t('escalation.minutes')}</span>
                    </div>
                  </Field>
                </div>
              )}
            </div>
          )}
        </section>
        {aiNotes && (
          <div>
            <Checkbox
              label={t('rules.aiNote')}
              checked={aiNote}
              onChange={setAiNote}
              help="help.alertRule.aiNote"
            />
            <p className="ms-6 mt-0.5 text-xs text-ink-muted">{t('rules.aiNoteHint')}</p>
          </div>
        )}
        <Checkbox
          label={t('common.enabled')}
          checked={enabled}
          onChange={setEnabled}
          help="help.alertRule.enabled"
        />
        {existingDraft && (
          <ExistingProblemsField
            draft={existingDraft}
            value={existingChoice}
            onChange={setExistingChoice}
          />
        )}
        <ErrorBox error={m.error} />
        <ModalActions className="flex flex-wrap items-center justify-end gap-2">
          {showNoChoice && noChoice && (
            <p
              role="alert"
              className="m-0 me-auto basis-full text-[13px] text-status-down sm:basis-auto"
              data-testid="scope-no-choice"
            >
              {t('ruleScope.noChoice')}
            </p>
          )}
          <Button onClick={onClose}>{t('common.cancel')}</Button>
          <Button type="submit" variant="primary" busy={m.isPending} disabled={!valid}>
            {t('common.save')}
          </Button>
        </ModalActions>
      </form>
      <Modal
        open={confirmEmpty}
        onClose={() => setConfirmEmpty(false)}
        title={t('ruleScope.confirmTitle')}
        testId="scope-confirm"
        footer={
          <>
            <Button
              variant="primary"
              onClick={() => {
                setConfirmEmpty(false);
                save();
              }}
            >
              {t('ruleScope.confirmSave')}
            </Button>
            <Button onClick={() => setConfirmEmpty(false)}>{t('ruleScope.confirmBack')}</Button>
          </>
        }
      >
        <p className="m-0 text-sm">{t('ruleScope.confirmText')}</p>
      </Modal>
    </Modal>
  );
}

const CHANNEL_ICON: Record<NotificationType, typeof BellIcon> = {
  email: BellIcon,
  telegram: BellIcon,
  teams: UsersIcon,
  webhook: LinkIcon,
};

/** Rule row subline: "Down + Warning · after 1 min · escalates after 30 min · NOC, Telegram". */
function ruleSummary(
  t: TFunction,
  r: AlertRule,
  chName: (id: number) => string,
  severityOn = false,
): string {
  const parts = [r.on_statuses.map((s) => t(`status.${s}`)).join(' + ')];
  // [severity] "Severities: Critical, Major" (nothing when the rule applies to every severity)
  if (severityOn && r.severities?.length)
    parts.push(
      t('severity.rule.summary', {
        list: r.severities.map((s) => t(`severity.level.${s}`)).join(', '),
      }),
    );
  parts.push(
    r.delay_s
      ? t('notifications.afterDelay', { d: formatDuration(r.delay_s) })
      : t('notifications.now'),
  );
  if (r.escalation_after_s != null)
    parts.push(t('notifications.escalatesAfter', { d: formatDuration(r.escalation_after_s) }));
  if (r.repeat_every_s != null)
    parts.push(t('notifications.remindsEvery', { d: formatDuration(r.repeat_every_s) }));
  // [grouping] only a rule with its own mode (the default is the global setting)
  if (r.grouping_mode)
    parts.push(
      t('groupingRule.summary', { mode: t(`groupingSettings.modeValue.${r.grouping_mode}`) }),
    );
  parts.push(r.channel_ids.map(chName).join(', '));
  return parts.join(' · ');
}

/** What happens when the rule fires (prototype "אסקלציה · …" card): a timeline from the rule. */
function RuleFlowCard({ rule, chName }: { rule: AlertRule; chName: (id: number) => string }) {
  const { t } = useTranslation();
  const bad = rule.on_statuses.filter((s) => s !== 'up');
  const startTone = bad.includes('down') ? 'down' : bad.length ? 'warning' : 'up';
  return (
    <Card
      title={t('notifications.flowTitle', { name: rule.name })}
      className="mt-[22px]"
      bodyClassName="px-[22px] pb-3 pt-1"
    >
      <div data-testid="rule-flow">
        <p className="m-0 pb-2 text-sm" data-testid="rule-flow-scope">
          <span className="text-ink-muted">{t('rules.scope')}: </span>
          <RuleScopeSummary rule={rule} />
        </p>
        <Timeline label={t('notifications.flowTitle', { name: rule.name })}>
          <TimelineEntry
            time={formatDurationCol(0)}
            tone={startTone}
            title={t('notifications.tlStart')}
          >
            {(bad.length ? bad : rule.on_statuses).map((s) => t(`status.${s}`)).join(' + ')}
          </TimelineEntry>
          <TimelineEntry
            time={formatDurationCol(rule.delay_s)}
            tone="warning"
            title={rule.channel_ids.map(chName).join(', ')}
          >
            {rule.delay_s ? t('notifications.tlNotifyStill') : t('notifications.tlNotify')}
          </TimelineEntry>
          {rule.escalation_after_s != null && (
            <TimelineEntry
              time={formatDurationCol(rule.escalation_after_s)}
              tone="warning"
              title={rule.escalation_channel_ids.map(chName).join(', ')}
            >
              {t('notifications.tlEscalate')}
            </TimelineEntry>
          )}
          {rule.repeat_every_s != null && (
            <TimelineEntry
              time={t('notifications.tlEvery', { d: formatDurationCol(rule.repeat_every_s) })}
              tone="paused"
              title={t('notifications.tlRemind')}
            >
              {rule.channel_ids.map(chName).join(', ')}
            </TimelineEntry>
          )}
          {rule.on_statuses.includes('up') && (
            <TimelineEntry time="✓" tone="up" title={t('notifications.tlRecovery')}>
              {t('notifications.tlRecoveryHint')}
            </TimelineEntry>
          )}
        </Timeline>
        {rule.escalation_after_s == null && rule.repeat_every_s == null && (
          <p className="m-0 pb-2 pt-3 text-sm text-ink-muted">{t('notifications.noEscalation')}</p>
        )}
      </div>
    </Card>
  );
}

export function NotificationsPage() {
  const { t } = useTranslation();
  const qc = useQueryClient();
  const toast = useToast();
  const channels = useQuery({ queryKey: qk.channels, queryFn: endpoints.channels });
  const rules = useQuery({ queryKey: qk.alertRules({}), queryFn: () => endpoints.alertRules() });
  const severityOn = useFeature('alert_severity'); // [severity]
  const [chEdit, setChEdit] = useState<NotificationChannel | 'new' | null>(null);
  const [ruleEdit, setRuleEdit] = useState<AlertRule | 'new' | null>(null);
  const [chDel, setChDel] = useState<NotificationChannel | null>(null);
  const [ruleDel, setRuleDel] = useState<AlertRule | null>(null);
  const [selId, setSelId] = useState<number | null>(null);
  const navigate = useNavigate();
  // [1.8.0] tabs: the URL (?tab=) wins (links, back button), else the account's last choice
  const [params, setParams] = useSearchParams();
  const [tabPref, setTabPref] = useAccountPref<NotificationTab>('notifications.tab', 'channels', {
    normalize: (v) => (isNotificationTab(v) ? v : undefined),
  });
  const tab = notificationTab(params, tabPref);
  const openTab = (k: NotificationTab) => {
    if (k === tab) return;
    const next = new URLSearchParams(params);
    next.set('tab', k);
    setParams(next); // a history entry: Back returns to the previous tab
    setTabPref(k);
  };
  const settings = useQuery({
    queryKey: qk.settings,
    queryFn: endpoints.settings,
    enabled: tab === 'grouping',
  });
  // [notif-log] "show its log": the log tab, filtered to that channel / rule
  const showLog = (by: { channel?: number; rule?: number }) => void navigate(logLink(by));
  // [existing] the dialog about sensors already in a problem (after create / before enable)
  const [existing, setExisting] = useState<{
    rule: AlertRule;
    mode: 'created' | 'enable' | 'updated';
    choice: ExistingChoice;
  } | null>(null);
  const existingCount = async (r: AlertRule): Promise<number> =>
    (
      await qc.fetchQuery({
        queryKey: qk.existingProblems(r.id),
        queryFn: () => endpoints.existingProblems(r.id),
        staleTime: 0,
      })
    ).sensor_count;
  // a default rule was created: ask only when something already fails
  const offerExisting = (r: AlertRule) => {
    existingCount(r)
      .then((n) => n > 0 && setExisting({ rule: r, mode: 'created', choice: 'none' }))
      .catch(() => undefined);
  };

  const test = useMutation({
    mutationFn: (c: NotificationChannel) => endpoints.testChannel(c.id),
    onSuccess: (r, c) =>
      toast.push(
        r.ok ? 'success' : 'error',
        `${c.name}: ${r.ok ? t('channels.testOk') : r.message}`,
      ),
    // [1.10.0] owner item 3: + the plain cause of a connection failure (the hints: the dialog)
    onError: (e) => toast.push('error', withNetCause(t, errorMessage(t, e), e)),
  });
  const delCh = useMutation({
    mutationFn: (c: NotificationChannel) => endpoints.deleteChannel(c.id),
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: qk.channels });
      void qc.invalidateQueries({ queryKey: ['alertRules'] });
      setChDel(null);
    },
  });
  const delRule = useMutation({
    mutationFn: (r: AlertRule) => endpoints.deleteAlertRule(r.id),
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: ['alertRules'] });
      setRuleDel(null);
    },
  });
  const toggleRule = useMutation({
    mutationFn: async (r: AlertRule) => {
      // [existing] enabling a rule while sensors already fail: ask first (the dialog enables)
      if (!r.enabled && (await existingCount(r)) > 0) {
        setExisting({ rule: r, mode: 'enable', choice: 'none' });
        return;
      }
      await endpoints.updateAlertRule(r.id, { enabled: !r.enabled });
    },
    onSuccess: () => void qc.invalidateQueries({ queryKey: ['alertRules'] }),
    onError: (e) => toast.push('error', errorMessage(t, e)),
  });
  const toggleCh = useMutation({
    mutationFn: (c: NotificationChannel) => endpoints.updateChannel(c.id, { enabled: !c.enabled }),
    onSuccess: () => void qc.invalidateQueries({ queryKey: qk.channels }),
    onError: (e) => toast.push('error', errorMessage(t, e)),
  });
  // channels but no enabled rule: one click creates the default rule for every enabled channel
  const enabledChannels = channels.data?.items.filter((c) => c.enabled) ?? [];
  const makeDefaultRule = useMutation({
    mutationFn: () =>
      endpoints.createAlertRule(
        defaultRuleInput(
          t,
          enabledChannels.map((c) => c.id),
        ),
      ),
    onSuccess: (made) => {
      void qc.invalidateQueries({ queryKey: ['alertRules'] });
      toast.push('success', t('rules.defaultRule.created'));
      offerExisting(made);
    },
    onError: (e) => toast.push('error', errorMessage(t, e)),
  });

  const chName = (id: number) => channels.data?.items.find((c) => c.id === id)?.name ?? `#${id}`;
  const ruleItems = rules.data?.items ?? [];
  // the card shows the chosen rule, else the first one with an escalation, else the first one
  const shown =
    ruleItems.find((r) => r.id === selId) ??
    ruleItems.find((r) => r.escalation_after_s != null || r.repeat_every_s != null) ??
    ruleItems[0];

  return (
    <div>
      <PageHeader
        title={t('notifications.title')}
        subtitle={t('notifications.subtitle')}
        actions={
          (tab === 'channels' || tab === 'rules') && (
            <>
              <Button
                variant={tab === 'channels' ? 'primary' : 'secondary'}
                onClick={() => setChEdit('new')}
              >
                <PlusIcon size={14} /> {t('channels.add')}
              </Button>
              <Button
                variant={tab === 'rules' ? 'primary' : 'secondary'}
                onClick={() => setRuleEdit('new')}
              >
                <PlusIcon size={14} /> {t('rules.add')}
              </Button>
            </>
          )
        }
      />
      <div className="mb-6 max-w-full overflow-x-auto">
        <TabBar
          tabs={[...NOTIFICATION_TABS]}
          value={tab}
          onChange={openTab}
          label={t('notifications.tabs')}
          render={(k) => t(`notifications.tab.${k}`)}
          idPrefix="nt"
          testId="notifications-tabs"
        />
      </div>
      <div
        role="tabpanel"
        id="nt-panel"
        aria-labelledby={`nt-tab-${tab}`}
        data-testid={`notifications-panel-${tab}`}
      >
        {(tab === 'channels' || tab === 'rules') &&
          noActiveRule(channels.data?.items, rules.data?.items) && (
            <Notice tone="warning" className="mb-6">
              <div
                role="status"
                data-testid="no-active-rule"
                className="flex flex-wrap items-center gap-3"
              >
                <div className="min-w-0 flex-1">
                  <p className="m-0 font-semibold">{t('rules.defaultRule.bannerTitle')}</p>
                  <p className="m-0 mt-0.5 text-[13px] text-ink-muted">
                    {ruleItems.some((r) => r.enabled) && (
                      <>{t('rules.defaultRule.bannerChannelsOff')} </>
                    )}
                    {enabledChannels.length ? (
                      <Trans
                        i18nKey="rules.defaultRule.bannerHint"
                        components={{
                          list: (
                            <span>
                              {enabledChannels.map((c, i) => (
                                <span key={c.id}>
                                  {i > 0 && ', '}
                                  <bdi>{c.name}</bdi>
                                </span>
                              ))}
                            </span>
                          ),
                        }}
                      />
                    ) : (
                      t('rules.defaultRule.bannerNoChannel')
                    )}
                  </p>
                </div>
                {enabledChannels.length > 0 && (
                  <Button
                    variant="primary"
                    busy={makeDefaultRule.isPending}
                    onClick={() => makeDefaultRule.mutate()}
                  >
                    <PlusIcon size={14} /> {t('rules.defaultRule.bannerButton')}
                  </Button>
                )}
              </div>
            </Notice>
          )}
        {tab === 'channels' && (
          <section aria-labelledby="nt-channels" data-testid="channels" className="max-w-4xl">
            <GroupTitle id="nt-channels">{t('channels.title')}</GroupTitle>
            {channels.isLoading && <Loading />}
            <ErrorBox error={channels.error} className="mb-3" />
            {channels.data && !channels.data.items.length && (
              <div className="rounded-xl bg-surface shadow-card">
                <EmptyState
                  icon={BellIcon}
                  title={t('channels.none')}
                  actions={
                    <Button variant="primary" onClick={() => setChEdit('new')}>
                      <PlusIcon size={14} /> {t('channels.addFirst')}
                    </Button>
                  }
                >
                  {t('channels.noneHint')}
                </EmptyState>
              </div>
            )}
            {channels.data && channels.data.items.length > 0 && (
              <GroupList label={t('channels.title')}>
                {channels.data.items.map((c) => {
                  const Icon = CHANNEL_ICON[c.type] ?? BellIcon;
                  const legacy = c.type === 'teams' && (c.config as TeamsChannelConfig).legacy;
                  return (
                    <ActionRow
                      key={c.id}
                      testId="channel-row"
                      wrap
                      dim={!c.enabled}
                      icon={<Icon size={17} />}
                      onClick={() => setChEdit(c)}
                      title={<bdi dir="auto">{c.name}</bdi>}
                      subtitle={
                        <>
                          {t(`channels.${c.type}`)}
                          {channelTarget(c) && (
                            <>
                              {' · '}
                              {/* [1.8.1] a long host without spaces: cut with the full text as title */}
                              <bdi
                                dir="ltr"
                                title={channelTarget(c)}
                                className="inline-block max-w-full truncate align-bottom"
                                data-testid="channel-target"
                              >
                                {channelTarget(c)}
                              </bdi>
                            </>
                          )}
                          {legacy && (
                            <span className="ms-1 text-status-warning" title={t('teams.legacy')}>
                              ({t('teams.legacyShort')})
                            </span>
                          )}
                          <ChannelLastResult channel={c} />
                        </>
                      }
                      end={
                        <>
                          <Button
                            size="sm"
                            variant="ghost"
                            aria-label={t('sendLog.showLogOf', { name: c.name })}
                            title={t('sendLog.showLogOf', { name: c.name })}
                            onClick={() => showLog({ channel: c.id })}
                            data-testid="channel-show-log"
                          >
                            {t('sendLog.showLog')}
                          </Button>
                          <Button
                            size="sm"
                            busy={test.isPending && test.variables?.id === c.id}
                            onClick={() => test.mutate(c)}
                          >
                            {t('channels.test')}
                          </Button>
                          <Button
                            size="sm"
                            variant="ghost"
                            aria-label={t('common.edit')}
                            onClick={() => setChEdit(c)}
                          >
                            <EditIcon size={14} />
                          </Button>
                          <Button
                            size="sm"
                            variant="ghost"
                            aria-label={t('common.delete')}
                            onClick={() => setChDel(c)}
                          >
                            <TrashIcon size={14} />
                          </Button>
                          <Switch
                            checked={c.enabled}
                            onChange={() => toggleCh.mutate(c)}
                            disabled={toggleCh.isPending && toggleCh.variables?.id === c.id}
                            label={t('channels.enabledLabel', { name: c.name })}
                            className="ms-1"
                          />
                        </>
                      }
                    />
                  );
                })}
              </GroupList>
            )}
          </section>
        )}

        {/* rules | the flow of the chosen rule */}
        {tab === 'rules' && (
          <div className="grid grid-cols-1 items-start gap-6 lg:grid-cols-2">
            <section aria-labelledby="nt-rules" data-testid="rules">
              <GroupTitle id="nt-rules">{t('rules.title')}</GroupTitle>
              {rules.isLoading && <Loading />}
              <ErrorBox error={rules.error} className="mb-3" />
              {rules.data && !ruleItems.length && (
                <div className="rounded-xl bg-surface shadow-card">
                  <EmptyState
                    icon={EscalateIcon}
                    title={t('rules.none')}
                    actions={
                      channels.data?.items.length ? (
                        <Button variant="primary" onClick={() => setRuleEdit('new')}>
                          <PlusIcon size={14} /> {t('rules.addFirst')}
                        </Button>
                      ) : undefined
                    }
                  >
                    {channels.data?.items.length ? t('rules.noneHint') : t('rules.noChannels')}
                  </EmptyState>
                </div>
              )}
              {ruleItems.length > 0 && (
                <GroupList label={t('rules.title')}>
                  {ruleItems.map((r) => (
                    <ActionRow
                      key={r.id}
                      testId="rule-row"
                      wrap
                      dim={!r.enabled}
                      selected={shown?.id === r.id}
                      icon={
                        r.escalation_after_s != null || r.repeat_every_s != null ? (
                          <EscalateIcon
                            size={17}
                            aria-hidden={false}
                            aria-label={t('escalation.title')}
                          />
                        ) : (
                          <BellIcon size={17} />
                        )
                      }
                      onClick={() => setSelId(r.id)}
                      title={<bdi dir="auto">{r.name}</bdi>}
                      subtitle={
                        <>
                          {/* [1.8.0] the scope on its own line, so it is never cut off */}
                          <span className="block text-ink">
                            <RuleScopeSummary rule={r} />
                          </span>
                          <span className="block">{ruleSummary(t, r, chName, severityOn)}</span>
                        </>
                      }
                      end={
                        <>
                          <Button
                            size="sm"
                            variant="ghost"
                            aria-label={t('sendLog.showLogOf', { name: r.name })}
                            title={t('sendLog.showLogOf', { name: r.name })}
                            onClick={() => showLog({ rule: r.id })}
                            data-testid="rule-show-log"
                          >
                            {t('sendLog.showLog')}
                          </Button>
                          <Button
                            size="sm"
                            variant="ghost"
                            aria-label={t('common.edit')}
                            onClick={() => setRuleEdit(r)}
                          >
                            <EditIcon size={14} />
                          </Button>
                          <Button
                            size="sm"
                            variant="ghost"
                            aria-label={t('common.delete')}
                            onClick={() => setRuleDel(r)}
                          >
                            <TrashIcon size={14} />
                          </Button>
                          <Switch
                            checked={r.enabled}
                            onChange={() => toggleRule.mutate(r)}
                            disabled={toggleRule.isPending && toggleRule.variables?.id === r.id}
                            label={t('rules.enabledLabel', { name: r.name })}
                            className="ms-1"
                          />
                        </>
                      }
                    />
                  ))}
                </GroupList>
              )}
            </section>
            {shown && <RuleFlowCard rule={shown} chName={chName} />}
          </div>
        )}

        {/* [grouping] the global alert grouping settings (moved here from Settings → Alerts) */}
        {tab === 'grouping' && (
          <div className="max-w-4xl" data-testid="grouping-tab">
            {settings.isLoading && <Loading />}
            <ErrorBox error={settings.error} />
            {settings.data && <AlertGroupingCard settings={settings.data} />}
          </div>
        )}

        {/* [notif-log] what was sent, what failed and what was not sent (and why) */}
        {tab === 'log' && (
          <SendLogSection channels={channels.data?.items ?? []} rules={ruleItems} />
        )}
      </div>

      <ChannelModal
        open={chEdit !== null}
        onClose={() => setChEdit(null)}
        channel={chEdit && chEdit !== 'new' ? chEdit : undefined}
        offerDefaultRule={offerDefaultRuleWithChannel(rules.data?.items)}
        onRuleCreated={offerExisting}
      />
      <RuleModal
        open={ruleEdit !== null}
        onClose={() => setRuleEdit(null)}
        rule={ruleEdit && ruleEdit !== 'new' ? ruleEdit : undefined}
        channels={channels.data?.items ?? []}
        onCreated={(r, choice) =>
          choice !== 'none' && setExisting({ rule: r, mode: 'created', choice })
        }
        onScopeChanged={(r, choice) => setExisting({ rule: r, mode: 'updated', choice })}
      />
      {existing && (
        <ExistingProblemsDialog
          key={`${existing.rule.id}-${existing.mode}`}
          rule={existing.rule}
          mode={existing.mode}
          initialChoice={existing.choice}
          onClose={() => setExisting(null)}
          onEnable={async () => {
            await endpoints.updateAlertRule(existing.rule.id, { enabled: true });
            await qc.invalidateQueries({ queryKey: ['alertRules'] });
          }}
        />
      )}
      <ConfirmDialog
        open={!!chDel}
        title={t('channels.deleteTitle')}
        message={t('common.deleteConfirm', { name: chDel?.name })}
        onConfirm={() => chDel && delCh.mutate(chDel)}
        onClose={() => setChDel(null)}
        busy={delCh.isPending}
        error={delCh.error}
      />
      <ConfirmDialog
        open={!!ruleDel}
        title={t('rules.deleteTitle')}
        message={t('common.deleteConfirm', { name: ruleDel?.name })}
        onConfirm={() => ruleDel && delRule.mutate(ruleDel)}
        onClose={() => setRuleDel(null)}
        busy={delRule.isPending}
        error={delRule.error}
      />
    </div>
  );
}
