import { useEffect, useState, type FormEvent } from 'react';
import { Link } from 'react-router';
import { useTranslation } from 'react-i18next';
import type {
  Settings,
  SettingsInput,
  SnmpAuthProtocol,
  SnmpPrivProtocol,
  SnmpSecurityLevel,
} from '../../api/types';
import {
  intInRange,
  newV3Row,
  parseSources,
  v3Input,
  v3RowError,
  v3Rows,
  type V3Row,
} from '../../lib/ingestSettings';
import { PlusIcon, TrashIcon } from '../icons';
import {
  Button,
  Card,
  Checkbox,
  ErrorBox,
  Field,
  FieldGroup,
  Input,
  Notice,
  Select,
  Textarea,
} from '../ui';
import { FeatureSection, useSaveSettings } from './common';
import { IngestStatusCard } from './IngestStatus';
import { FeatureToggleCard } from './FeatureToggle';
import { featuresFromSettings, featuresOfTab, ingestOn } from '../../lib/features';
import { cardAnchor } from '../../lib/settingsIndex';

const LEVELS: SnmpSecurityLevel[] = ['noAuthNoPriv', 'authNoPriv', 'authPriv'];
const AUTH: SnmpAuthProtocol[] = ['MD5', 'SHA', 'SHA224', 'SHA256', 'SHA384', 'SHA512'];
const PRIV: SnmpPrivProtocol[] = ['DES', 'AES128', 'AES192', 'AES256'];

function V3UsersEditor({ rows, onChange }: { rows: V3Row[]; onChange: (r: V3Row[]) => void }) {
  const { t } = useTranslation();
  const set = (i: number, p: Partial<V3Row>) =>
    onChange(rows.map((r, j) => (j === i ? { ...r, ...p } : r)));
  return (
    <FieldGroup label={t('ingestSettings.v3.title')} hint={t('ingestSettings.v3.hint')}>
      <div className="space-y-2">
        {rows.map((r, i) => {
          const err = v3RowError(r, rows);
          const keep = r.storedName === r.username.trim();
          return (
            <div key={i} className="rounded-md border border-line p-2" data-testid="v3-row">
              <div className="grid grid-cols-2 gap-2 sm:grid-cols-6">
                <Input
                  value={r.username}
                  onChange={(e) => set(i, { username: e.target.value })}
                  placeholder={t('users.username')}
                  aria-label={t('users.username')}
                  dir="ltr"
                  className="sm:col-span-2"
                />
                <Select
                  value={r.security_level}
                  onChange={(e) => set(i, { security_level: e.target.value as SnmpSecurityLevel })}
                  aria-label={t('snmp.securityLevel')}
                  className="sm:col-span-2"
                >
                  {LEVELS.map((l) => (
                    <option key={l} value={l}>
                      {l}
                    </option>
                  ))}
                </Select>
                <div className="col-span-2 flex justify-end">
                  <Button
                    size="sm"
                    variant="ghost"
                    aria-label={t('common.delete')}
                    onClick={() => onChange(rows.filter((_, j) => j !== i))}
                  >
                    <TrashIcon size={13} />
                  </Button>
                </div>
                {r.security_level !== 'noAuthNoPriv' && (
                  <>
                    <Select
                      value={r.auth_protocol}
                      onChange={(e) =>
                        set(i, { auth_protocol: e.target.value as SnmpAuthProtocol })
                      }
                      aria-label={t('snmp.authProtocol')}
                    >
                      {AUTH.map((a) => (
                        <option key={a}>{a}</option>
                      ))}
                    </Select>
                    <Input
                      type="password"
                      autoComplete="new-password"
                      value={r.authKey}
                      onChange={(e) => set(i, { authKey: e.target.value })}
                      placeholder={keep && r.authSet ? t('secret.stored') : t('snmp.authKey')}
                      aria-label={t('snmp.authKey')}
                      dir="ltr"
                      className="sm:col-span-2"
                    />
                  </>
                )}
                {r.security_level === 'authPriv' && (
                  <>
                    <Select
                      value={r.priv_protocol}
                      onChange={(e) =>
                        set(i, { priv_protocol: e.target.value as SnmpPrivProtocol })
                      }
                      aria-label={t('snmp.privProtocol')}
                    >
                      {PRIV.map((a) => (
                        <option key={a}>{a}</option>
                      ))}
                    </Select>
                    <Input
                      type="password"
                      autoComplete="new-password"
                      value={r.privKey}
                      onChange={(e) => set(i, { privKey: e.target.value })}
                      placeholder={keep && r.privSet ? t('secret.stored') : t('snmp.privKey')}
                      aria-label={t('snmp.privKey')}
                      dir="ltr"
                      className="sm:col-span-2"
                    />
                  </>
                )}
              </div>
              {err && <p className="mt-1 text-xs text-status-down">{t(err)}</p>}
            </div>
          );
        })}
        {rows.length < 32 && (
          <Button size="sm" onClick={() => onChange([...rows, newV3Row()])}>
            <PlusIcon size={12} /> {t('ingestSettings.v3.add')}
          </Button>
        )}
      </div>
    </FieldGroup>
  );
}

/** Owner decision: link-down/up and flapping alerts for important ports only, or for all ports. */
export function LinkScopeRadio({
  value,
  onChange,
}: {
  value: 'important' | 'all';
  onChange: (v: 'important' | 'all') => void;
}) {
  const { t } = useTranslation();
  return (
    <FieldGroup label={t('ingestSettings.linkScope.label')}>
      <div className="space-y-1.5" data-testid="linkdown-scope" data-anchor="setting-link-scope">
        {(['important', 'all'] as const).map((v) => (
          <label key={v} className="flex cursor-pointer items-start gap-2 text-sm">
            <input
              type="radio"
              name="event_linkdown_scope"
              value={v}
              checked={value === v}
              onChange={() => onChange(v)}
              className="mt-0.5 h-4 w-4 border-line-strong text-accent-ink"
            />
            <span>
              <span className="font-medium">{t(`ingestSettings.linkScope.${v}`)}</span>
              <span className="block text-xs text-ink-muted">
                {t(`ingestSettings.linkScope.${v}Hint`)}
              </span>
            </span>
          </label>
        ))}
      </div>
    </FieldGroup>
  );
}

/** [1.3] Trunk ports: always alert on them, and what counts as a trunk. */
export function TrunkScopeFields({
  includeTrunks,
  onIncludeTrunks,
  minTagged,
  onMinTagged,
  invalid,
}: {
  includeTrunks: boolean;
  onIncludeTrunks: (v: boolean) => void;
  minTagged: string;
  onMinTagged: (v: string) => void;
  invalid: boolean;
}) {
  const { t } = useTranslation();
  return (
    <div
      className="grid grid-cols-1 gap-3 sm:grid-cols-2"
      data-testid="trunk-scope"
      data-anchor="setting-trunk-scope"
    >
      <div className="space-y-1">
        <Checkbox
          label={t('ingestSettings.trunks.include')}
          checked={includeTrunks}
          onChange={onIncludeTrunks}
        />
        <p className="text-xs text-ink-muted">{t('ingestSettings.trunks.includeHint')}</p>
      </div>
      <Field
        label={t('ingestSettings.trunks.minTagged')}
        hint={
          invalid ? (
            <span className="text-status-down">{t('ingestSettings.trunks.minTaggedErr')}</span>
          ) : (
            t('ingestSettings.trunks.minTaggedHint')
          )
        }
      >
        <Input
          type="number"
          min={1}
          max={100}
          value={minTagged}
          onChange={(e) => onMinTagged(e.target.value)}
          dir="ltr"
          className="max-w-[8rem]"
          data-testid="trunk-min-tagged"
        />
      </Field>
    </div>
  );
}

export function IngestSettingsCard({ settings }: { settings: Settings }) {
  const { t } = useTranslation();
  const [trapDays, setTrapDays] = useState('30');
  const [syslogDays, setSyslogDays] = useState('30');
  const [check, setCheck] = useState<'any' | 'known'>('any');
  const [replaceComm, setReplaceComm] = useState(false);
  const [communities, setCommunities] = useState('');
  const [unknown, setUnknown] = useState<'store' | 'drop'>('store');
  const [droppedMax, setDroppedMax] = useState('1000');
  const [ignored, setIgnored] = useState('');
  const [v3, setV3] = useState<V3Row[]>([]);
  const [linkScope, setLinkScope] = useState<'important' | 'all'>('important');
  const [includeTrunks, setIncludeTrunks] = useState(true);
  const [minTagged, setMinTagged] = useState('2');
  useEffect(() => {
    setLinkScope(settings.event_linkdown_scope ?? 'important');
    setIncludeTrunks(settings.event_linkdown_include_trunks ?? true);
    setMinTagged(String(settings.trunk_min_tagged_vlans ?? 2));
    setTrapDays(String(settings.trap_retention_days ?? 30));
    setSyslogDays(String(settings.syslog_retention_days ?? 30));
    setCheck(settings.trap_community_check ?? 'any');
    setReplaceComm(false);
    setCommunities('');
    setUnknown(settings.ingest_unknown_sources ?? 'store');
    setDroppedMax(String(settings.ingest_dropped_sources_max ?? 1000));
    setIgnored((settings.ingest_ignored_sources ?? []).join('\n'));
    setV3(v3Rows(settings.trap_v3_users));
  }, [settings]);
  const save = useSaveSettings();
  const savedCheck = settings.trap_community_check ?? 'any';
  const ign = parseSources(ignored);
  const comm = communities
    .split(/[\s,]+/)
    .map((x) => x.trim())
    .filter(Boolean);
  const commBad = replaceComm && (comm.length > 32 || comm.some((c) => c.length > 64));
  const errs = {
    trapDays: !intInRange(trapDays, 1, 3650),
    syslogDays: !intInRange(syslogDays, 1, 3650),
    ignored: ign.invalid.length > 0 || ign.tooMany,
    v3: v3.some((r) => v3RowError(r, v3) !== null),
    known: check === 'known' && !(replaceComm ? comm.length : settings.trap_communities_count),
    minTagged: !intInRange(minTagged, 1, 100),
    droppedMax: !intInRange(droppedMax, 0, 10000),
  };
  const invalid = Object.values(errs).some(Boolean) || commBad;
  const submit = (e: FormEvent) => {
    e.preventDefault();
    if (invalid) return;
    const body: SettingsInput = {
      trap_retention_days: Number(trapDays),
      syslog_retention_days: Number(syslogDays),
      trap_community_check: check,
      ingest_unknown_sources: unknown,
      ...(settings.ingest_dropped_sources_max !== undefined || droppedMax !== '1000'
        ? { ingest_dropped_sources_max: Number(droppedMax) }
        : {}),
      ingest_ignored_sources: ign.list,
      trap_v3_users: v3Input(v3),
      event_linkdown_scope: linkScope,
      event_linkdown_include_trunks: includeTrunks,
      trunk_min_tagged_vlans: Number(minTagged),
    };
    if (replaceComm) body.trap_communities = comm;
    save.mutate(body);
  };
  const bad = (on: boolean, key: string, ok?: string) =>
    on ? <span className="text-status-down">{t(key)}</span> : ok;
  return (
    <Card title={t('ingestSettings.title')} anchor={cardAnchor('ingest')}>
      <form onSubmit={submit} className="space-y-4" data-testid="ingest-settings">
        <div className="grid grid-cols-1 gap-3 sm:grid-cols-3">
          <Field
            label={t('ingestSettings.trapRetention')}
            hint={bad(errs.trapDays, 'ingestSettings.retentionErr')}
          >
            <Input
              type="number"
              min={1}
              max={3650}
              value={trapDays}
              onChange={(e) => setTrapDays(e.target.value)}
              dir="ltr"
            />
          </Field>
          <Field
            label={t('ingestSettings.syslogRetention')}
            hint={bad(errs.syslogDays, 'ingestSettings.retentionErr')}
          >
            <Input
              type="number"
              min={1}
              max={3650}
              value={syslogDays}
              onChange={(e) => setSyslogDays(e.target.value)}
              dir="ltr"
            />
          </Field>
          <Field
            label={t('ingestSettings.unknownPolicy')}
            hint={t(`ingestSettings.unknownHint.${unknown}`)}
          >
            <Select
              value={unknown}
              onChange={(e) => setUnknown(e.target.value as 'store' | 'drop')}
            >
              <option value="store">{t('ingestSettings.unknown.store')}</option>
              <option value="drop">{t('ingestSettings.unknown.drop')}</option>
            </Select>
          </Field>
        </div>
        {/* [1.8.1] dropped senders are still listed (bounded: anyone can spoof a UDP sender) */}
        <Field
          label={t('ingestSettings.droppedMax')}
          hint={bad(
            errs.droppedMax,
            'ingestSettings.droppedMaxErr',
            t('ingestSettings.droppedMaxHint'),
          )}
          className="sm:max-w-md"
        >
          <Input
            type="number"
            min={0}
            max={10000}
            value={droppedMax}
            onChange={(e) => setDroppedMax(e.target.value)}
            dir="ltr"
            aria-invalid={errs.droppedMax}
            data-testid="ingest-dropped-max"
            data-anchor="ingest-dropped-max"
          />
        </Field>
        <fieldset className="space-y-3 rounded-lg border border-line px-4 py-3.5">
          <legend className="px-1 text-xs font-semibold text-ink-muted">
            {t('ingestSettings.trapAuth')}
          </legend>
          {/* [security] warnings about the SAVED mode (what the receiver applies now) */}
          {savedCheck === 'any' && (
            <div data-testid="trap-any-warning">
              <Notice tone="warning" className="text-sm">
                <p className="font-medium">{t('ingestSettings.anyWarning')}</p>
                <p className="mt-1 text-ink-muted">{t('ingestSettings.anyHowTo')}</p>
              </Notice>
            </div>
          )}
          {savedCheck === 'known' && !settings.trap_communities_count && (
            <div data-testid="trap-known-empty-warning">
              <Notice tone="warning" className="text-sm">
                {t('ingestSettings.knownEmptyWarning')}
              </Notice>
            </div>
          )}
          <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
            <Field
              label={t('ingestSettings.communityCheck')}
              hint={bad(
                errs.known,
                'ingestSettings.knownNeedsList',
                t(`ingestSettings.checkHint.${check}`),
              )}
            >
              <Select value={check} onChange={(e) => setCheck(e.target.value as 'any' | 'known')}>
                <option value="any">{t('ingestSettings.check.any')}</option>
                <option value="known">{t('ingestSettings.check.known')}</option>
              </Select>
            </Field>
            <div className="space-y-1.5">
              <div className="text-xs font-medium text-ink-muted">
                {t('ingestSettings.communities')}
              </div>
              <p className="text-xs text-ink-muted">
                {t('ingestSettings.communitiesStored', { n: settings.trap_communities_count ?? 0 })}
              </p>
              <Checkbox
                label={t('ingestSettings.replaceCommunities')}
                checked={replaceComm}
                onChange={setReplaceComm}
              />
              {replaceComm && (
                <Textarea
                  rows={2}
                  value={communities}
                  onChange={(e) => setCommunities(e.target.value)}
                  placeholder={t('ingestSettings.communitiesPlaceholder')}
                  aria-label={t('ingestSettings.communities')}
                  dir="ltr"
                  autoComplete="off"
                  className="font-mono"
                />
              )}
              {commBad && (
                <p className="text-xs text-status-down">{t('ingestSettings.communitiesErr')}</p>
              )}
            </div>
          </div>
          <V3UsersEditor rows={v3} onChange={setV3} />
        </fieldset>
        <LinkScopeRadio value={linkScope} onChange={setLinkScope} />
        <TrunkScopeFields
          includeTrunks={includeTrunks}
          onIncludeTrunks={setIncludeTrunks}
          minTagged={minTagged}
          onMinTagged={setMinTagged}
          invalid={errs.minTagged}
        />
        <Field
          label={t('ingestSettings.ignored')}
          hint={
            errs.ignored ? (
              <span className="text-status-down">
                {ign.tooMany
                  ? t('ingestSettings.ignoredTooMany')
                  : t('ingestSettings.ignoredInvalid', { list: ign.invalid.join(', ') })}
              </span>
            ) : (
              t('ingestSettings.ignoredHint')
            )
          }
        >
          <Textarea
            rows={3}
            value={ignored}
            onChange={(e) => setIgnored(e.target.value)}
            dir="ltr"
            className="font-mono"
          />
        </Field>
        <ErrorBox error={save.error} />
        <div className="flex justify-end">
          <Button type="submit" variant="primary" busy={save.isPending} disabled={invalid}>
            {t('common.save')}
          </Button>
        </div>
      </form>
    </Card>
  );
}

export function FlappingCard({ settings }: { settings: Settings }) {
  const { t } = useTranslation();
  const [threshold, setThreshold] = useState('5');
  const [windowMin, setWindowMin] = useState('10');
  const [quiet, setQuiet] = useState('15');
  useEffect(() => {
    setThreshold(String(settings.flap_threshold ?? 5));
    setWindowMin(String(settings.flap_window_min ?? 10));
    setQuiet(String(settings.flap_quiet_min ?? 15));
  }, [settings]);
  const save = useSaveSettings();
  const e = {
    threshold: !intInRange(threshold, 3, 50),
    window: !intInRange(windowMin, 1, 120),
    quiet: !intInRange(quiet, 1, 1440),
  };
  const invalid = e.threshold || e.window || e.quiet;
  return (
    <Card title={t('flapping.title')} anchor={cardAnchor('flapping')}>
      <form
        className="space-y-4"
        data-testid="flapping-settings"
        onSubmit={(ev) => {
          ev.preventDefault();
          if (!invalid)
            save.mutate({
              flap_threshold: Number(threshold),
              flap_window_min: Number(windowMin),
              flap_quiet_min: Number(quiet),
            });
        }}
      >
        <p className="text-xs text-ink-muted">
          {t('flapping.intro', { n: threshold || '?', w: windowMin || '?', q: quiet || '?' })}
        </p>
        <div className="grid grid-cols-1 gap-3 sm:grid-cols-3">
          <Field
            label={t('flapping.threshold')}
            hint={
              e.threshold ? (
                <span className="text-status-down">{t('flapping.thresholdErr')}</span>
              ) : (
                t('flapping.thresholdHint')
              )
            }
          >
            <Input
              type="number"
              min={3}
              max={50}
              value={threshold}
              onChange={(x) => setThreshold(x.target.value)}
              dir="ltr"
            />
          </Field>
          <Field
            label={t('flapping.window')}
            hint={
              e.window ? (
                <span className="text-status-down">{t('flapping.windowErr')}</span>
              ) : undefined
            }
          >
            <Input
              type="number"
              min={1}
              max={120}
              value={windowMin}
              onChange={(x) => setWindowMin(x.target.value)}
              dir="ltr"
            />
          </Field>
          <Field
            label={t('flapping.quiet')}
            hint={
              e.quiet ? (
                <span className="text-status-down">{t('flapping.quietErr')}</span>
              ) : (
                t('flapping.quietHint')
              )
            }
          >
            <Input
              type="number"
              min={1}
              max={1440}
              value={quiet}
              onChange={(x) => setQuiet(x.target.value)}
              dir="ltr"
            />
          </Field>
        </div>
        <ErrorBox error={save.error} />
        <div className="flex justify-end">
          <Button type="submit" variant="primary" busy={save.isPending} disabled={invalid}>
            {t('common.save')}
          </Button>
        </div>
      </form>
    </Card>
  );
}

export function AuditRetentionCard({ settings }: { settings: Settings }) {
  const { t } = useTranslation();
  const [days, setDays] = useState('365');
  useEffect(() => setDays(String(settings.audit_retention_days ?? 365)), [settings]);
  const save = useSaveSettings();
  const bad = !intInRange(days, 30, 3650);
  return (
    <Card title={t('audit.settingsTitle')} anchor={cardAnchor('audit')}>
      <form
        className="flex flex-wrap items-end gap-3"
        onSubmit={(e) => {
          e.preventDefault();
          if (!bad) save.mutate({ audit_retention_days: Number(days) });
        }}
      >
        <Field
          label={t('audit.retention')}
          hint={
            bad ? (
              <span className="text-status-down">{t('audit.retentionErr')}</span>
            ) : (
              t('audit.retentionHint')
            )
          }
          className="w-64"
        >
          <Input
            type="number"
            min={30}
            max={3650}
            value={days}
            onChange={(e) => setDays(e.target.value)}
            dir="ltr"
          />
        </Field>
        <Button type="submit" variant="primary" busy={save.isPending} disabled={bad}>
          {t('common.save')}
        </Button>
        <ErrorBox error={save.error} className="w-full" />
      </form>
    </Card>
  );
}

const KNOWN_REPETITIVE: Record<string, string> = {
  '1.3.6.1.4.1.25506.2.38.1.6.3.0.1': 'hh3cPeriodicalTrap',
  '1.3.6.1.2.1.192.0.1': 'syslogMsgNotification',
};
const OID_RE = /^\.?[0-9]+(\.[0-9]+){1,127}$/;

/** [1.2.1] Repetitive traps (heartbeats, syslog sent as traps): keep only the newest N. */
export function TrapCollapseCard({ settings }: { settings: Settings }) {
  const { t } = useTranslation();
  const [on, setOn] = useState(false);
  const [keep, setKeep] = useState('10');
  const [oids, setOids] = useState('');
  useEffect(() => {
    setOn(settings.trap_collapse_enabled ?? false);
    setKeep(String(settings.trap_collapse_keep ?? 10));
    setOids((settings.trap_collapse_oids ?? []).join('\n'));
  }, [settings]);
  const save = useSaveSettings();
  const list = oids
    .split(/[\s,]+/)
    .map((x) => x.trim())
    .filter(Boolean);
  const badOids = list.filter((o) => !OID_RE.test(o));
  const e = { keep: !intInRange(keep, 1, 1000), oids: badOids.length > 0 || list.length > 64 };
  const invalid = e.keep || e.oids;
  return (
    <Card title={t('trapCollapse.title')} anchor={cardAnchor('trapCollapse')}>
      <form
        className="space-y-4"
        data-testid="trap-collapse-settings"
        onSubmit={(ev) => {
          ev.preventDefault();
          if (!invalid)
            save.mutate({
              trap_collapse_enabled: on,
              trap_collapse_keep: Number(keep),
              trap_collapse_oids: list,
            });
        }}
      >
        <p className="text-xs text-ink-muted">{t('trapCollapse.intro')}</p>
        <Checkbox label={t('trapCollapse.enabled')} checked={on} onChange={setOn} />
        <div className="grid grid-cols-1 gap-3 sm:grid-cols-3">
          <Field
            label={t('trapCollapse.keep')}
            hint={
              e.keep ? (
                <span className="text-status-down">{t('trapCollapse.keepErr')}</span>
              ) : (
                t('trapCollapse.keepHint')
              )
            }
          >
            <Input
              type="number"
              min={1}
              max={1000}
              value={keep}
              onChange={(x) => setKeep(x.target.value)}
              dir="ltr"
            />
          </Field>
          <div className="sm:col-span-2">
            <Field
              label={t('trapCollapse.oids')}
              hint={
                e.oids ? (
                  <span className="text-status-down">
                    {t('trapCollapse.oidsErr', { list: badOids.join(', ') })}
                  </span>
                ) : (
                  t('trapCollapse.oidsHint')
                )
              }
            >
              <Textarea
                rows={3}
                value={oids}
                onChange={(x) => setOids(x.target.value)}
                dir="ltr"
                className="font-mono"
              />
            </Field>
            <ul className="mt-1 space-y-0.5 text-xs text-ink-muted">
              {list
                .filter((o) => KNOWN_REPETITIVE[o.replace(/^\./, '')])
                .map((o) => (
                  <li key={o}>
                    <bdi dir="ltr" className="font-mono">
                      {KNOWN_REPETITIVE[o.replace(/^\./, '')]}
                    </bdi>{' '}
                    — {t(`trapCollapse.known.${KNOWN_REPETITIVE[o.replace(/^\./, '')]}`)}
                  </li>
                ))}
            </ul>
          </div>
        </div>
        <div className="flex justify-end">
          <Button type="submit" variant="primary" busy={save.isPending} disabled={invalid}>
            {t('common.save')}
          </Button>
        </div>
        <ErrorBox error={save.error} />
      </form>
    </Card>
  );
}

/**
 * [syslog-protection] Deduplication and the per-source rate limit (both ON by default; an upgrade
 * turns them on, so their current values and a plain explanation are shown here). The filter
 * rules live on the Logs page (Flood protection tab).
 */
export function SyslogProtectionCard({ settings }: { settings: Settings }) {
  const { t } = useTranslation();
  const [dedup, setDedup] = useState(true);
  const [windowS, setWindowS] = useState('60');
  const [rate, setRate] = useState(true);
  const [perMin, setPerMin] = useState('3000');
  useEffect(() => {
    setDedup(settings.syslog_dedup_enabled ?? true);
    setWindowS(String(settings.syslog_dedup_window_s ?? 60));
    setRate(settings.syslog_rate_limit_enabled ?? true);
    setPerMin(String(settings.syslog_rate_limit_per_min ?? 3000));
  }, [settings]);
  const save = useSaveSettings();
  const e = { window: !intInRange(windowS, 5, 3600), rate: !intInRange(perMin, 10, 100000) };
  const invalid = e.window || e.rate;
  return (
    <Card title={t('syslogProtection.title')} anchor={cardAnchor('syslogProtection')}>
      <form
        className="space-y-4"
        data-testid="syslog-protection-settings"
        onSubmit={(ev) => {
          ev.preventDefault();
          if (!invalid)
            save.mutate({
              syslog_dedup_enabled: dedup,
              syslog_dedup_window_s: Number(windowS),
              syslog_rate_limit_enabled: rate,
              syslog_rate_limit_per_min: Number(perMin),
            });
        }}
      >
        <p className="text-xs text-ink-muted">{t('syslogProtection.intro')}</p>
        <div className="grid grid-cols-1 gap-4 sm:grid-cols-2">
          <div className="space-y-2 rounded-lg border border-line px-4 py-3.5">
            <Checkbox label={t('syslogProtection.dedup')} checked={dedup} onChange={setDedup} />
            <p className="text-xs text-ink-muted">
              {t('syslogProtection.dedupHint', { n: windowS || '?' })}
            </p>
            <Field
              label={t('syslogProtection.window')}
              hint={
                e.window ? (
                  <span className="text-status-down">{t('syslogProtection.windowErr')}</span>
                ) : (
                  t('syslogProtection.windowHint')
                )
              }
            >
              <Input
                type="number"
                min={5}
                max={3600}
                value={windowS}
                disabled={!dedup}
                onChange={(x) => setWindowS(x.target.value)}
                dir="ltr"
                className="max-w-[8rem]"
                data-testid="dedup-window"
              />
            </Field>
          </div>
          <div className="space-y-2 rounded-lg border border-line px-4 py-3.5">
            <Checkbox label={t('syslogProtection.rate')} checked={rate} onChange={setRate} />
            <p className="text-xs text-ink-muted">
              {t('syslogProtection.rateHint', { n: perMin || '?' })}
            </p>
            <Field
              label={t('syslogProtection.perMin')}
              hint={
                e.rate ? (
                  <span className="text-status-down">{t('syslogProtection.perMinErr')}</span>
                ) : (
                  t('syslogProtection.perMinHint')
                )
              }
            >
              <Input
                type="number"
                min={10}
                max={100000}
                value={perMin}
                disabled={!rate}
                onChange={(x) => setPerMin(x.target.value)}
                dir="ltr"
                className="max-w-[8rem]"
                data-testid="rate-per-min"
              />
            </Field>
          </div>
        </div>
        <p className="text-xs text-ink-muted">
          {t('syslogProtection.rulesHint')}{' '}
          <Link to="/logs?tab=protection" className="font-medium text-accent-ink hover:underline">
            {t('syslogProtection.rulesLink')}
          </Link>
        </p>
        <div className="flex justify-end">
          <Button type="submit" variant="primary" busy={save.isPending} disabled={invalid}>
            {t('common.save')}
          </Button>
        </div>
        <ErrorBox error={save.error} />
      </form>
    </Card>
  );
}

/** Settings tab "Traps & syslog": switches at the top; settings, status and flapping while on. */
export function IngestTab({ settings }: { settings: Settings }) {
  const f = featuresFromSettings(settings);
  return (
    <div className="space-y-6">
      <FeatureToggleCard names={featuresOfTab('ingest')} settings={settings} />
      <FeatureSection feature={['traps', 'syslog']} settings={settings}>
        <IngestSettingsCard settings={settings} />
      </FeatureSection>
      <FeatureSection feature="traps" settings={settings}>
        <TrapCollapseCard settings={settings} />
      </FeatureSection>
      <FeatureSection feature="syslog" settings={settings}>
        <SyslogProtectionCard settings={settings} />
      </FeatureSection>
      {ingestOn(f) && <IngestStatusCard />}
      <FeatureSection feature="flapping" settings={settings}>
        <FlappingCard settings={settings} />
      </FeatureSection>
    </div>
  );
}
