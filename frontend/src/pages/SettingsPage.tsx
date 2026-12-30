import { useMemo, useState, type FormEvent } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { useTranslation } from 'react-i18next';
import { endpoints, qk } from '../api/endpoints';
import type { Language, Settings, SettingsInput, SmtpSecurity } from '../api/types';
import { SecretField } from '../components/SnmpEditor';
import {
  Button,
  Card,
  Checkbox,
  ErrorBox,
  Field,
  Input,
  Loading,
  Notice,
  PageHeader,
  Select,
} from '../components/ui';
import { errorMessage } from '../lib/errors';
import { timeZones } from '../lib/maintenance';
import { portSettingsErrors } from '../lib/ports';
import { Navigate, useSearchParams } from 'react-router';
import { FeaturesTab } from '../components/features/FeaturesTab';
import { SectionBoundary } from '../components/SectionBoundary';
import { AuditRetentionCard, IngestTab } from '../components/features/IngestSettings';
import { ImportantPortsCard, SensorEventNoiseCard } from '../components/settings/NoiseSettings';
import { LdapTab } from '../components/features/LdapSettings';
import { SiemTab } from '../components/features/SiemSettings';
import { FeatureSection, useSettingsForm } from '../components/features/common';
import { ServerChangeNotice } from '../components/ServerChangeNotice';

import { FeatureToggleCard } from '../components/features/FeatureToggle';
import {
  ALL_OFF,
  featuresFromSettings,
  LEGACY_SETTINGS_TABS,
  SETTINGS_TABS,
  type SettingsTab,
} from '../lib/features';
import { SettingsSearch } from '../components/SettingsSearch';
import { TabBar } from '../components/TabBar';
import {
  BackupSettingsTab,
  ChatAckSettingsTab,
  FlowSettingsTab,
  NewDeviceSettingsTab,
  ReportSettingsTab,
} from '../components/features/Phase3Settings';
import { SecurityCard } from '../components/settings/SecuritySettings';
import { UpdateCheckCard } from '../components/settings/UpdateCheckSettings';
import { SsoTab } from '../components/features/SsoSettings';
import { NocTab } from '../components/features/NocSettings';
import { cardAnchor } from '../lib/settingsIndex';
import { infraFeaturesFromSettings } from '../lib/infraFeatures';
import { AssistantSettingsTab } from '../components/assistant/AssistantSettingsTab';
import { CloudTab } from '../components/cloud/CloudTab';
import { SeverityMappingEditor } from '../components/severity/Severity';
import { ConnectionProfilesTab } from '../components/profiles/ConnectionProfilesTab';
import { OperationsSettingsTab } from '../components/settings/OperationsSettings';
import { rangeProps } from '../lib/settingsRanges';
import { ApiNetCause } from '../components/NetCause';

export function SmtpCard({ settings }: { settings: Settings }) {
  const { t } = useTranslation();
  const s = settings.smtp;
  const { form, save, submit: send } = useSettingsForm(settings, smtpForm);
  const [host, setHost] = form.field('host');
  const [port, setPort] = form.field('port');
  const [security, setSecurity] = form.field('security');
  const [username, setUsername] = form.field('username');
  const [password, setPassword] = form.field('password');
  const [clearPw, setClearPw] = form.field('clearPw');
  const [fromAddress, setFromAddress] = form.field('fromAddress');
  const [fromName, setFromName] = form.field('fromName');
  const [testTo, setTestTo] = useState('');
  const [testMsg, setTestMsg] = useState<string | null>(null);

  const test = useMutation({
    mutationFn: () => endpoints.testSmtp(testTo.trim()),
    onSuccess: (r) => setTestMsg(r.ok ? t('settings.smtpTestOk') : r.message),
    onError: () => setTestMsg(null),
  });

  const submit = (e: FormEvent) => {
    e.preventDefault();
    // `smtp` is merged field by field by the server: only the changed fields are sent
    send(
      (v) => {
        const smtp: NonNullable<SettingsInput['smtp']> = {
          host: v.host.trim(),
          port: Number(v.port) || 587,
          security: v.security,
          username: v.username.trim() || null,
          from_address: v.fromAddress.trim(),
          from_name: v.fromName,
        };
        if (v.clearPw) smtp.password = '';
        else if (v.password) smtp.password = v.password;
        return { smtp };
      },
      { fieldMerged: ['smtp'] },
    );
  };

  return (
    <Card title={t('settings.smtp')} anchor={cardAnchor('smtp')}>
      <form onSubmit={submit} className="space-y-4" data-testid="smtp-settings">
        <ServerChangeNotice form={form} />
        <div className="grid grid-cols-1 gap-3 sm:grid-cols-3">
          <Field label={t('settings.smtpHost')} help="help.smtp.host" className="sm:col-span-2">
            <Input value={host} onChange={(e) => setHost(e.target.value)} dir="ltr" />
          </Field>
          <Field label={t('settings.smtpPort')} help="help.smtp.port">
            <Input
              type="number"
              min={1}
              max={65535}
              value={port}
              onChange={(e) => setPort(e.target.value)}
              dir="ltr"
            />
          </Field>
          <Field label={t('settings.smtpSecurity')} help="help.smtp.security">
            <Select value={security} onChange={(e) => setSecurity(e.target.value as SmtpSecurity)}>
              <option value="none">{t('settings.security.none')}</option>
              <option value="starttls">STARTTLS</option>
              <option value="ssl">SSL/TLS</option>
            </Select>
          </Field>
          <Field label={t('settings.smtpUsername')} help="help.smtp.username">
            <Input
              value={username}
              onChange={(e) => setUsername(e.target.value)}
              dir="ltr"
              autoComplete="off"
            />
          </Field>
          <SecretField
            label={t('settings.smtpPassword')}
            value={password}
            isSet={s.password_set}
            clear={clearPw}
            onValue={setPassword}
            onClear={setClearPw}
            help="help.smtp.password"
          />
          <Field
            label={t('settings.fromAddress')}
            help="help.smtp.fromAddress"
            className="sm:col-span-2"
          >
            <Input
              type="email"
              value={fromAddress}
              onChange={(e) => setFromAddress(e.target.value)}
              dir="ltr"
            />
          </Field>
          <Field label={t('settings.fromName')} help="help.smtp.fromName">
            <Input value={fromName} onChange={(e) => setFromName(e.target.value)} />
          </Field>
        </div>
        <ErrorBox error={save.error} />
        <div className="flex justify-end">
          <Button type="submit" variant="primary" busy={save.isPending}>
            {t('common.save')}
          </Button>
        </div>
      </form>
      <div className="mt-4 border-t border-line pt-4">
        <div className="flex flex-wrap items-end gap-2">
          <Field
            label={t('settings.smtpTestTo')}
            help="help.smtp.testTo"
            className="min-w-64 flex-1"
          >
            <Input
              type="email"
              value={testTo}
              onChange={(e) => setTestTo(e.target.value)}
              dir="ltr"
            />
          </Field>
          <Button
            disabled={!testTo.trim()}
            busy={test.isPending}
            onClick={() => {
              setTestMsg(null);
              test.mutate();
            }}
          >
            {t('settings.smtpTest')}
          </Button>
        </div>
        <p className="mt-1 text-xs text-ink-muted">{t('settings.smtpTestHint')}</p>
        {testMsg && (
          <div className="mt-2">
            <Notice tone="success">{testMsg}</Notice>
          </div>
        )}
        {test.error && <ErrorBox className="mt-2" error={new Error(errorMessage(t, test.error))} />}
        {/* [1.10.0] owner item 3: the plain cause + what to check */}
        <ApiNetCause error={test.error} className="mt-2" />
      </div>
    </Card>
  );
}

const smtpForm = (settings: Settings) => ({
  host: settings.smtp.host,
  port: String(settings.smtp.port),
  security: settings.smtp.security as SmtpSecurity,
  username: settings.smtp.username ?? '',
  password: '',
  clearPw: false,
  fromAddress: settings.smtp.from_address,
  fromName: settings.smtp.from_name,
});

const generalForm = (settings: Settings) => ({
  retention: String(settings.retention_days),
  eventRetention: String(settings.event_retention_days),
  interval: String(settings.default_interval_s),
  lang: settings.default_language as Language,
  baseUrl: settings.public_base_url ?? '',
  tz: settings.timezone ?? 'UTC',
  topoMin: String(settings.topology_refresh_min ?? 30),
});

export function GeneralCard({ settings }: { settings: Settings }) {
  const { t } = useTranslation();
  const { form, save, submit: send } = useSettingsForm(settings, generalForm);
  const [retention, setRetention] = form.field('retention');
  const [eventRetention, setEventRetention] = form.field('eventRetention');
  const [interval, setInterval] = form.field('interval');
  const [lang, setLang] = form.field('lang');
  const [baseUrl, setBaseUrl] = form.field('baseUrl');
  const [tz, setTz] = form.field('tz');
  const [topoMin, setTopoMin] = form.field('topoMin');
  const zones = timeZones(settings.timezone);
  const topoN = Number(topoMin);
  const topoOk = /^\d+$/.test(topoMin.trim()) && (topoN === 0 || (topoN >= 5 && topoN <= 1440));

  const submit = (e: FormEvent) => {
    e.preventDefault();
    send((v) => ({
      retention_days: Number(v.retention),
      event_retention_days: Number(v.eventRetention),
      default_interval_s: Number(v.interval),
      default_language: v.lang,
      public_base_url: v.baseUrl.trim() || null,
      timezone: v.tz,
      topology_refresh_min: Number(v.topoMin),
    }));
  };

  return (
    <Card title={t('settings.general')} anchor={cardAnchor('general')}>
      <form onSubmit={submit} className="space-y-4" data-testid="general-settings">
        <ServerChangeNotice form={form} />
        <div className="grid grid-cols-1 gap-3 sm:grid-cols-3">
          <Field
            label={t('settings.retentionDays')}
            hint={t('settings.retentionHint')}
            help="help.settings.retention_days"
          >
            <Input
              type="number"
              {...rangeProps('retention_days')}
              value={retention}
              onChange={(e) => setRetention(e.target.value)}
              dir="ltr"
              required
            />
          </Field>
          <Field label={t('settings.eventRetentionDays')} help="help.settings.event_retention_days">
            <Input
              type="number"
              {...rangeProps('event_retention_days')}
              value={eventRetention}
              onChange={(e) => setEventRetention(e.target.value)}
              dir="ltr"
              required
            />
          </Field>
          <Field
            label={t('settings.defaultInterval')}
            hint={t('settings.defaultIntervalHint')}
            help="help.settings.default_interval_s"
          >
            <Input
              type="number"
              {...rangeProps('default_interval_s')}
              value={interval}
              onChange={(e) => setInterval(e.target.value)}
              dir="ltr"
              required
            />
          </Field>
          <Field
            label={t('settings.defaultLanguage')}
            hint={t('settings.defaultLanguageHint')}
            help="help.settings.default_language"
          >
            <Select value={lang} onChange={(e) => setLang(e.target.value as Language)}>
              <option value="en">English</option>
              <option value="he">עברית</option>
            </Select>
          </Field>
          <Field
            label={t('settings.publicBaseUrl')}
            hint={t('settings.publicBaseUrlHint')}
            help="help.settings.public_base_url"
            className="sm:col-span-2"
          >
            <Input
              type="url"
              value={baseUrl}
              placeholder="http://netmon.local:8080"
              onChange={(e) => setBaseUrl(e.target.value)}
              dir="ltr"
            />
          </Field>
          <Field
            label={t('settings.timezone')}
            hint={t('settings.timezoneHint')}
            help="help.settings.timezone"
          >
            <Select value={tz} onChange={(e) => setTz(e.target.value)} dir="ltr">
              {zones.map((z) => (
                <option key={z} value={z}>
                  {z}
                </option>
              ))}
            </Select>
          </Field>
          <Field
            label={t('settings.topologyRefresh')}
            help="help.settings.topology_refresh_min"
            hint={
              topoOk ? (
                t('settings.topologyRefreshHint')
              ) : (
                <span className="text-status-down">{t('settings.topologyRefreshErr')}</span>
              )
            }
          >
            <Input
              type="number"
              {...rangeProps('topology_refresh_min')}
              value={topoMin}
              onChange={(e) => setTopoMin(e.target.value)}
              dir="ltr"
              aria-invalid={!topoOk}
            />
          </Field>
        </div>
        <ErrorBox error={save.error} />
        <div className="flex justify-end">
          <Button type="submit" variant="primary" busy={save.isPending} disabled={!topoOk}>
            {t('common.save')}
          </Button>
        </div>
      </form>
    </Card>
  );
}

export function PortsCard({ settings }: { settings: Settings }) {
  const { t } = useTranslation();
  const qc = useQueryClient();
  const {
    form,
    save,
    submit: send,
  } = useSettingsForm(
    settings,
    (s) => ({
      interval: String(s.port_inventory_min ?? 10),
      threshold: String(s.uplink_mac_threshold ?? 5),
      retention: String(s.port_mac_retention_days ?? 30),
      rdns: s.reverse_dns ?? true,
    }),
    { onSaved: () => void qc.invalidateQueries({ queryKey: ['device-ports'] }) },
  );
  const [interval, setInterval] = form.field('interval');
  const [threshold, setThreshold] = form.field('threshold');
  const [retention, setRetention] = form.field('retention');
  const [rdns, setRdns] = form.field('rdns');
  const err = portSettingsErrors({ interval, threshold, retention });
  const invalid = err.interval || err.threshold || err.retention;
  const submit = (e: FormEvent) => {
    e.preventDefault();
    if (invalid) return;
    send((v) => ({
      port_inventory_min: Number(v.interval),
      uplink_mac_threshold: Number(v.threshold),
      port_mac_retention_days: Number(v.retention),
      reverse_dns: v.rdns,
    }));
  };
  const hint = (bad: boolean, ok: string, errKey: string) =>
    bad ? <span className="text-status-down">{t(errKey)}</span> : ok;
  return (
    <Card title={t('settings.ports.title')} anchor={cardAnchor('ports')}>
      <form onSubmit={submit} className="space-y-4" data-testid="ports-settings">
        <ServerChangeNotice form={form} />
        <p className="text-xs text-ink-muted">{t('settings.ports.intro')}</p>
        <div className="grid grid-cols-1 gap-3 sm:grid-cols-3">
          <Field
            label={t('settings.ports.interval')}
            help="help.settings.port_inventory_min"
            hint={hint(
              err.interval,
              t('settings.ports.intervalHint'),
              'settings.ports.intervalErr',
            )}
          >
            <Input
              type="number"
              {...rangeProps('port_inventory_min')}
              value={interval}
              onChange={(e) => setInterval(e.target.value)}
              dir="ltr"
              aria-invalid={err.interval}
            />
          </Field>
          <Field
            label={t('settings.ports.threshold')}
            help="help.settings.uplink_mac_threshold"
            hint={hint(
              err.threshold,
              t('settings.ports.thresholdHint'),
              'settings.ports.thresholdErr',
            )}
          >
            <Input
              type="number"
              {...rangeProps('uplink_mac_threshold')}
              value={threshold}
              onChange={(e) => setThreshold(e.target.value)}
              dir="ltr"
              aria-invalid={err.threshold}
            />
          </Field>
          <Field
            label={t('settings.ports.retention')}
            help="help.settings.port_mac_retention_days"
            hint={hint(
              err.retention,
              t('settings.ports.retentionHint'),
              'settings.ports.retentionErr',
            )}
          >
            <Input
              type="number"
              {...rangeProps('port_mac_retention_days')}
              value={retention}
              onChange={(e) => setRetention(e.target.value)}
              dir="ltr"
              aria-invalid={err.retention}
            />
          </Field>
        </div>
        <div>
          <Checkbox
            label={t('settings.ports.reverseDns')}
            checked={rdns}
            onChange={setRdns}
            help="help.settings.reverse_dns"
          />
          <p className="ms-6 mt-0.5 text-xs text-ink-muted">{t('settings.ports.reverseDnsHint')}</p>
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

export function SettingsPage() {
  const { t } = useTranslation();
  const q = useQuery({ queryKey: qk.settings, queryFn: endpoints.settings });
  const health = useQuery({ queryKey: ['health'], queryFn: endpoints.health });
  // [1.10] infrastructure-line switches whose cards are searchable only while on
  const infraOn = useMemo(() => (q.data ? infraFeaturesFromSettings(q.data) : undefined), [q.data]);
  const [params, setParams] = useSearchParams();
  const p = params.get('tab') as SettingsTab | null;
  const tab: SettingsTab = p && SETTINGS_TABS.includes(p) ? p : 'general';
  const openTab = (k: SettingsTab) =>
    setParams(k === 'general' ? {} : { tab: k }, { replace: true });
  // [1.8.0] a tab whose settings moved to another page (old links / bookmarks)
  if (p && LEGACY_SETTINGS_TABS[p]) return <Navigate to={LEGACY_SETTINGS_TABS[p]} replace />;
  return (
    <div className="space-y-6">
      <PageHeader
        title={t('settings.title')}
        subtitle={
          health.data &&
          t('settings.healthLine', {
            version: health.data.version,
            db: health.data.database,
            mode: health.data.timescale ? 'TimescaleDB' : 'PostgreSQL',
            poller: health.data.poller,
            count: health.data.sensors_scheduled,
          })
        }
      />
      <SettingsSearch
        features={q.data ? featuresFromSettings(q.data) : ALL_OFF}
        infra={infraOn}
        onTab={openTab}
      />
      <TabBar
        tabs={[...SETTINGS_TABS]}
        value={tab}
        label={t('settings.title')}
        onChange={openTab}
        render={(k) => t(`settings.tab.${k}`)}
        wrap
      />
      {q.isLoading && <Loading />}
      <ErrorBox error={q.error} />
      {q.data && tab === 'general' && (
        <>
          <SectionBoundary name="GeneralCard" resetKey={tab}>
            <GeneralCard settings={q.data} />
          </SectionBoundary>
          <SectionBoundary name="PortsCard" resetKey={tab}>
            <PortsCard settings={q.data} />
          </SectionBoundary>
          <SectionBoundary name="SensorEventNoiseCard" resetKey={tab}>
            <SensorEventNoiseCard settings={q.data} />
          </SectionBoundary>
          <SectionBoundary name="ImportantPortsCard" resetKey={tab}>
            <ImportantPortsCard settings={q.data} />
          </SectionBoundary>
          <SectionBoundary name="SmtpCard" resetKey={tab}>
            <SmtpCard settings={q.data} />
          </SectionBoundary>
          {/* [severity] only while the feature is on (its switch is in Features) */}
          {featuresFromSettings(q.data).alert_severity && (
            <SectionBoundary name="SeverityMapping" resetKey={tab}>
              <Card title={t('severity.mapping.title')} anchor={cardAnchor('severity')}>
                <SeverityMappingEditor />
              </Card>
            </SectionBoundary>
          )}
          <SectionBoundary name="SecurityCard" resetKey={tab}>
            <SecurityCard settings={q.data} />
          </SectionBoundary>
          {/* [1.10.0] owner item 8: new-version check (OFF by default) */}
          <SectionBoundary name="UpdateCheckCard" resetKey={tab}>
            <UpdateCheckCard settings={q.data} />
          </SectionBoundary>
        </>
      )}
      {q.data && tab === 'features' && (
        <SectionBoundary name="settings-features" resetKey={tab}>
          <FeaturesTab settings={q.data} />
        </SectionBoundary>
      )}
      {q.data && tab === 'ingest' && (
        <SectionBoundary name="settings-ingest" resetKey={tab}>
          <IngestTab settings={q.data} />
        </SectionBoundary>
      )}
      {q.data && tab === 'siem' && (
        <SectionBoundary name="settings-siem" resetKey={tab}>
          <SiemTab settings={q.data} />
        </SectionBoundary>
      )}
      {q.data && tab === 'ldap' && (
        <SectionBoundary name="settings-ldap" resetKey={tab}>
          <LdapTab settings={q.data} />
        </SectionBoundary>
      )}
      {q.data && tab === 'sso' && (
        <SectionBoundary name="settings-sso" resetKey={tab}>
          <SsoTab settings={q.data} />
        </SectionBoundary>
      )}
      {tab === 'connectionProfiles' && (
        <SectionBoundary name="settings-connectionProfiles" resetKey={tab}>
          <ConnectionProfilesTab />
        </SectionBoundary>
      )}
      {q.data && tab === 'backup' && (
        <SectionBoundary name="settings-backup" resetKey={tab}>
          <BackupSettingsTab settings={q.data} />
        </SectionBoundary>
      )}
      {q.data && tab === 'flows' && (
        <SectionBoundary name="settings-flows" resetKey={tab}>
          <FlowSettingsTab settings={q.data} />
        </SectionBoundary>
      )}
      {q.data && tab === 'newDevices' && (
        <SectionBoundary name="settings-newDevices" resetKey={tab}>
          <NewDeviceSettingsTab settings={q.data} />
        </SectionBoundary>
      )}
      {q.data && tab === 'reports' && (
        <SectionBoundary name="settings-reports" resetKey={tab}>
          <ReportSettingsTab settings={q.data} />
        </SectionBoundary>
      )}
      {q.data && tab === 'noc' && (
        <SectionBoundary name="settings-noc" resetKey={tab}>
          <NocTab settings={q.data} />
        </SectionBoundary>
      )}
      {q.data && tab === 'chatAck' && (
        <SectionBoundary name="settings-chatAck" resetKey={tab}>
          <ChatAckSettingsTab settings={q.data} />
        </SectionBoundary>
      )}
      {q.data && tab === 'cloud' && (
        <SectionBoundary name="settings-cloud" resetKey={tab}>
          <CloudTab settings={q.data} />
        </SectionBoundary>
      )}
      {q.data && tab === 'assistant' && (
        <SectionBoundary name="settings-assistant" resetKey={tab}>
          <AssistantSettingsTab settings={q.data} />
        </SectionBoundary>
      )}
      {q.data && tab === 'operations' && (
        <SectionBoundary name="settings-operations" resetKey={tab}>
          <OperationsSettingsTab settings={q.data} />
        </SectionBoundary>
      )}
      {q.data && tab === 'audit' && (
        <>
          <SectionBoundary name="settings-audit" resetKey={tab}>
            <FeatureToggleCard names={['audit']} settings={q.data} />
          </SectionBoundary>
          <FeatureSection feature="audit" settings={q.data}>
            <SectionBoundary name="AuditRetentionCard" resetKey={tab}>
              <AuditRetentionCard settings={q.data} />
            </SectionBoundary>
          </FeatureSection>
        </>
      )}
    </div>
  );
}
