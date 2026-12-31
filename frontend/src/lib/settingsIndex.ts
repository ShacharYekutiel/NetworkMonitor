// [1.3.1] Settings search (architecture.md, Settings page): a declarative index of the settings
// of every Settings tab. Entries hold i18n keys only; the texts are resolved in the UI language
// (plus English) at search time. Cards and some fields carry `data-anchor` attributes in the DOM
// so a result can be scrolled to without rendering hidden tabs.
import type { FeatureName, Features } from '../api/types';
import { AI_FEATURES, FEATURE_NAMES } from '../api/types';
import { featureTab, type MovedSettingsTab, type SettingsTab } from './features';
import { allFlowLogLimits, SOURCE_LIMIT_KEYS } from './flowLogs';
import { INVENTORY_LIMITS } from './awsInventory';
import type { InfraFeatureName } from './infraFeatures';

export type SettingsFieldDef = {
  labelKey: string;
  hintKey?: string;
  /** More i18n texts that should match (option names, a section heading, …). */
  extraKeys?: string[];
  /** Language-neutral search terms (technical words people type in English). */
  terms?: string[];
  /** `data-anchor` of the field, when it has one; else the card is scrolled to. */
  anchor?: string;
};

export type SettingsCardDef = {
  /** `data-anchor="settings-<id>"` on the card. */
  id: string;
  /** a Settings tab, or a setting that moved to another page */
  tab: SettingsTab | MovedSettingsTab;
  titleKey: string;
  hintKey?: string;
  /** The card is rendered only while one of these features is on. */
  feature?: FeatureName[];
  /**
   * [1.10] The card exists only while this infrastructure-line switch is on: while it is off
   * the card is not in the index at all (the index is then exactly what it was without it).
   */
  infraFeature?: InfraFeatureName;
  terms?: string[];
  fields: SettingsFieldDef[];
  /** [4] a card shown only on demand (an open editor): scroll to this card when it is absent */
  fallback?: string;
};

// [ops] the keys of the three cards of Settings → Operations and exports (same order as the cards)
const OPS_SETTINGS_KEYS = {
  operations: [
    'operations_retention_days',
    'operations_flush_interval_s',
    'operations_frame_interval_ms',
    'operations_failure_details_max',
    'operations_result_details_max',
    'operations_active_max_per_user',
  ],
  large: [
    'operations_sensor_batch_size',
    'sensor_bulk_sync_max',
    'tree_move_sync_max_devices',
    'tree_move_sync_max_groups',
    'discovery_import_sync_max_items',
    'discovery_keep_scans',
    'existing_problems_notify_max',
  ],
  exports: [
    'audit_export_direct_max_rows',
    'config_export_direct_max_devices',
    'assistant_export_direct_max_rows',
    'exports_retention_hours',
    'exports_max_total_mb',
    'exports_min_free_mb',
    'exports_concurrency',
    'exports_assistant_max_rows',
    'exports_assistant_timeout_s',
  ],
} as const;
const OPS_TERMS = {
  operations: ['operations', 'my operations', 'progress', 'retention', 'failures'],
  large: ['bulk', 'batch', 'ceiling', 'limit', 'tree move', 'import', 'scans', 'existing problems'],
  exports: ['export', 'download', 'csv', 'zip', 'xlsx', 'disk', 'space', 'background'],
};

const SEVERITY_LEVEL_KEYS = ['critical', 'major', 'minor', 'warning', 'info'].map(
  (s) => `severity.level.${s}`,
);

export function cardAnchor(id: string): string {
  return `settings-${id}`;
}

export const SETTINGS_CARDS: SettingsCardDef[] = [
  // --- General
  {
    id: 'general',
    tab: 'general',
    titleKey: 'settings.general',
    fields: [
      { labelKey: 'settings.retentionDays', hintKey: 'settings.retentionHint' },
      { labelKey: 'settings.eventRetentionDays' },
      { labelKey: 'settings.defaultInterval', hintKey: 'settings.defaultIntervalHint' },
      { labelKey: 'settings.defaultLanguage', hintKey: 'settings.defaultLanguageHint' },
      { labelKey: 'settings.publicBaseUrl', hintKey: 'settings.publicBaseUrlHint', terms: ['url'] },
      { labelKey: 'settings.timezone', hintKey: 'settings.timezoneHint' },
      {
        labelKey: 'settings.topologyRefresh',
        hintKey: 'settings.topologyRefreshHint',
        terms: ['lldp', 'cdp'],
      },
    ],
  },
  {
    id: 'ports',
    tab: 'general',
    titleKey: 'settings.ports.title',
    hintKey: 'settings.ports.intro',
    fields: [
      { labelKey: 'settings.ports.interval', hintKey: 'settings.ports.intervalHint' },
      {
        labelKey: 'settings.ports.threshold',
        hintKey: 'settings.ports.thresholdHint',
        terms: ['uplink', 'mac'],
      },
      { labelKey: 'settings.ports.retention', hintKey: 'settings.ports.retentionHint' },
      {
        labelKey: 'settings.ports.reverseDns',
        hintKey: 'settings.ports.reverseDnsHint',
        terms: ['dns', 'ptr'],
      },
    ],
  },
  // [grouping] Notifications → Grouping → Alert grouping (core, always rendered; moved from
  // Settings → Alerts in 1.8.0: the search opens the notifications page)
  {
    id: 'alertGrouping',
    tab: 'notificationsGrouping',
    titleKey: 'groupingSettings.title',
    hintKey: 'groupingSettings.intro',
    terms: ['grouping', 'group alerts', 'incident', 'window', 'held', 'pending', 'device down'],
    fields: [
      { labelKey: 'groupingSettings.switch', hintKey: 'groupingSettings.switchHint' },
      { labelKey: 'groupingSettings.minSensors', hintKey: 'groupingSettings.minHint' },
      { labelKey: 'groupingSettings.window', hintKey: 'groupingSettings.windowHelp' },
      { labelKey: 'groupingSettings.joinMaxAge', hintKey: 'groupingSettings.joinHint' },
      {
        labelKey: 'groupingSettings.mode',
        extraKeys: ['groupingSettings.modeValue.wait', 'groupingSettings.modeValue.immediate'],
      },
      { labelKey: 'groupingSettings.holdEvents', hintKey: 'groupingSettings.holdEventsHint' },
    ],
  },
  // [if-noise] sensor event noise and the important-port criteria (core, always rendered)
  {
    id: 'sensorNoise',
    tab: 'general',
    titleKey: 'noise.title',
    hintKey: 'noise.intro',
    terms: ['flap', 'debounce', 'noise', 'event log', 'interface', 'hold'],
    fields: [
      { labelKey: 'noise.debounce', hintKey: 'noise.debounceHint', terms: ['debounce'] },
      { labelKey: 'noise.polls', hintKey: 'noise.pollsHint' },
      { labelKey: 'noise.minS', hintKey: 'noise.minSHint' },
      { labelKey: 'noise.flap', terms: ['flap', 'flapping'] },
      { labelKey: 'flapping.threshold' },
      { labelKey: 'flapping.window' },
      { labelKey: 'flapping.quiet' },
    ],
  },
  {
    id: 'importantPorts',
    tab: 'general',
    titleKey: 'importantPorts.title',
    hintKey: 'importantPorts.intro',
    terms: ['uplink', 'trunk', 'lag', 'irf', 'important', 'access port', 'ifalias'],
    fields: [
      {
        labelKey: 'importantPorts.criterion.critical_sensor',
        hintKey: 'importantPorts.hint.critical_sensor',
      },
      { labelKey: 'importantPorts.pattern', hintKey: 'importantPorts.patternHint' },
      {
        // [1.8.1] an interface sensor when a port becomes important
        labelKey: 'importantPorts.autoSensor',
        hintKey: 'importantPorts.autoSensorHint',
        terms: ['sensor', 'interface sensor', 'automatic', 'auto sensor'],
        anchor: 'important-auto-sensor',
      },
    ],
  },
  {
    id: 'smtp',
    tab: 'general',
    titleKey: 'settings.smtp',
    terms: ['smtp', 'email', 'mail'],
    fields: [
      { labelKey: 'settings.smtpHost' },
      { labelKey: 'settings.smtpPort' },
      { labelKey: 'settings.smtpSecurity', terms: ['tls', 'ssl', 'starttls'] },
      { labelKey: 'settings.smtpUsername' },
      { labelKey: 'settings.smtpPassword' },
      { labelKey: 'settings.fromAddress' },
      { labelKey: 'settings.fromName' },
      { labelKey: 'settings.smtpTest', hintKey: 'settings.smtpTestHint' },
    ],
  },
  // [severity] the severity mapping (rendered while alert_severity is on)
  {
    id: 'severity',
    tab: 'general',
    titleKey: 'severity.mapping.title',
    hintKey: 'severity.mapping.intro',
    feature: ['alert_severity'],
    terms: ['severity', 'critical', 'major', 'minor', 'classification', 'mapping', 'nms'],
    fields: [
      { labelKey: 'severity.mapping.severity', extraKeys: SEVERITY_LEVEL_KEYS },
      { labelKey: 'severity.mapping.reset' },
      { labelKey: 'severity.mapping.reclassify' },
      {
        labelKey: 'severity.mapping.subject',
        hintKey: 'severity.mapping.subjectHint',
        terms: ['email', 'subject', 'mail'],
        anchor: 'severity-subject',
      },
    ],
  },
  // [1.4.1] security hardening
  {
    id: 'security',
    tab: 'general',
    titleKey: 'settings.security.title',
    hintKey: 'settings.security.intro',
    terms: ['security', 'hardening', 'ssrf', 'csp', 'session', 'login'],
    fields: [
      {
        labelKey: 'settings.security.sessionMaxAge',
        hintKey: 'settings.security.sessionMaxAgeHint',
        terms: ['session', 'timeout', 'logout', 'cookie'],
        anchor: 'security-session-max-age',
      },
      {
        labelKey: 'settings.security.loginIpCap',
        hintKey: 'settings.security.loginIpCapHint',
        terms: ['throttle', 'rate limit', 'brute force', 'password spraying', 'lockout'],
        anchor: 'security-login-ip-cap',
      },
      {
        labelKey: 'settings.security.loginUserSlowdown',
        hintKey: 'settings.security.loginUserSlowdownHint',
        terms: [
          'throttle',
          'slow down',
          'slowdown',
          'user name',
          'brute force',
          'lockout',
          'failed login',
        ],
        anchor: 'security-login-user-slowdown',
      },
      {
        labelKey: 'settings.security.allowLoopback',
        hintKey: 'settings.security.allowLoopbackHint',
        // [1.8.1] the targets it now covers, and the notice of an automatic enable by the upgrade
        extraKeys: ['settings.security.loopbackAutoHint'],
        terms: [
          'loopback',
          'localhost',
          '127.0.0.1',
          'ssrf',
          'webhook',
          'http',
          'smtp',
          'mail',
          'active directory',
          'ldap',
          'siem',
          'telegram',
          'egress',
          'upgrade',
          'שדרוג',
        ],
        anchor: 'security-allow-loopback',
      },
      {
        labelKey: 'settings.security.frameAncestors',
        hintKey: 'settings.security.frameAncestorsHint',
        terms: ['iframe', 'frame', 'embed', 'clickjacking', 'csp', 'frame-ancestors', 'kiosk'],
        anchor: 'security-frame-ancestors',
      },
    ],
  },
  // [1.10.0] owner item 8: new-version check (OFF by default)
  {
    id: 'updateCheck',
    tab: 'general',
    titleKey: 'settings.updateCheck.title',
    hintKey: 'settings.updateCheck.intro',
    terms: ['update', 'upgrade', 'version', 'release', 'new version', 'עדכון', 'גרסה'],
    fields: [
      {
        labelKey: 'settings.updateCheck.enabled',
        hintKey: 'settings.updateCheck.enabledHint',
        anchor: 'update-check-enabled',
      },
      {
        labelKey: 'settings.updateCheck.interval',
        hintKey: 'settings.updateCheck.intervalHint',
        anchor: 'update-check-interval',
      },
      {
        labelKey: 'settings.updateCheck.url',
        hintKey: 'settings.updateCheck.urlHint',
        terms: ['mirror', 'air-gapped', 'proxy'],
        anchor: 'update-check-url',
      },
    ],
  },
  // --- Traps & syslog
  {
    id: 'ingest',
    tab: 'ingest',
    titleKey: 'ingestSettings.title',
    feature: ['traps', 'syslog'],
    terms: ['trap', 'syslog'],
    fields: [
      { labelKey: 'ingestSettings.trapRetention' },
      { labelKey: 'ingestSettings.syslogRetention' },
      {
        labelKey: 'ingestSettings.unknownPolicy',
        extraKeys: [
          'ingestSettings.unknown.store',
          'ingestSettings.unknown.drop',
          'ingestSettings.unknownHint.store',
          'ingestSettings.unknownHint.drop',
        ],
        terms: ['unknown sources', 'unknown senders', 'drop', 'store'],
      },
      {
        // [1.8.1] dropped senders listed under Unknown sources (bounded)
        labelKey: 'ingestSettings.droppedMax',
        hintKey: 'ingestSettings.droppedMaxHint',
        terms: ['dropped', 'unknown senders', 'spoofed'],
        anchor: 'ingest-dropped-max',
      },
      {
        labelKey: 'ingestSettings.communityCheck',
        extraKeys: [
          'ingestSettings.trapAuth',
          'ingestSettings.check.any',
          'ingestSettings.check.known',
        ],
        terms: ['community', 'snmp'],
      },
      { labelKey: 'ingestSettings.communities', terms: ['community', 'snmp'] },
      {
        labelKey: 'ingestSettings.v3.title',
        hintKey: 'ingestSettings.v3.hint',
        terms: ['snmpv3', 'snmp', 'v3'],
      },
      { labelKey: 'ingestSettings.ignored', hintKey: 'ingestSettings.ignoredHint' },
      {
        labelKey: 'ingestSettings.linkScope.label',
        extraKeys: [
          'ingestSettings.linkScope.title',
          'ingestSettings.linkScope.important',
          'ingestSettings.linkScope.importantHint',
          'ingestSettings.linkScope.all',
          'ingestSettings.linkScope.allHint',
        ],
        terms: ['link down', 'linkdown', 'link alerts', 'uplink', 'lag'],
        anchor: 'setting-link-scope',
      },
      {
        labelKey: 'ingestSettings.trunks.include',
        hintKey: 'ingestSettings.trunks.includeHint',
        extraKeys: ['ingestSettings.linkScope.title'],
        terms: ['trunk', 'link down', 'link alerts'],
        anchor: 'setting-trunk-scope',
      },
      {
        labelKey: 'ingestSettings.trunks.minTagged',
        hintKey: 'ingestSettings.trunks.minTaggedHint',
        extraKeys: ['ingestSettings.linkScope.title'],
        terms: ['trunk', 'vlan', 'tagged'],
        anchor: 'setting-trunk-scope',
      },
    ],
  },
  {
    id: 'trapCollapse',
    tab: 'ingest',
    titleKey: 'trapCollapse.title',
    hintKey: 'trapCollapse.intro',
    feature: ['traps'],
    fields: [
      { labelKey: 'trapCollapse.enabled' },
      { labelKey: 'trapCollapse.keep' },
      { labelKey: 'trapCollapse.oids', hintKey: 'trapCollapse.oidsHint', terms: ['oid'] },
    ],
  },
  {
    id: 'syslogProtection',
    tab: 'ingest',
    titleKey: 'syslogProtection.title',
    hintKey: 'syslogProtection.intro',
    feature: ['syslog'],
    terms: ['syslog', 'flood', 'dedup', 'duplicate', 'rate limit', 'noisy'],
    fields: [
      { labelKey: 'syslogProtection.dedup', terms: ['dedup', 'duplicate'] },
      { labelKey: 'syslogProtection.window' },
      { labelKey: 'syslogProtection.rate', terms: ['rate limit', 'storm'] },
      { labelKey: 'syslogProtection.perMin' },
    ],
  },
  {
    id: 'flapping',
    tab: 'ingest',
    titleKey: 'flapping.title',
    feature: ['flapping'],
    terms: ['flap'],
    fields: [
      { labelKey: 'flapping.threshold' },
      { labelKey: 'flapping.window' },
      { labelKey: 'flapping.quiet' },
    ],
  },
  // --- SIEM forwarding
  {
    id: 'siem',
    tab: 'siem',
    titleKey: 'siem.title',
    hintKey: 'siem.intro',
    feature: ['siem_forwarding'],
    terms: ['siem', 'syslog', 'rfc 5424'],
    fields: [
      { labelKey: 'siem.add' },
      { labelKey: 'siem.protocol', terms: ['udp', 'tcp', 'tls'] },
      { labelKey: 'siem.host' },
      { labelKey: 'siem.kinds' },
      { labelKey: 'siem.minSeverity', hintKey: 'siem.minSeverityHint' },
      { labelKey: 'siem.sources', hintKey: 'siem.sourcesHint' },
      { labelKey: 'siem.tlsVerify', terms: ['tls', 'certificate'] },
      { labelKey: 'siem.includeUnknown' },
    ],
  },
  // --- Active Directory
  {
    id: 'ldap',
    tab: 'ldap',
    titleKey: 'ldap.title',
    hintKey: 'ldap.intro',
    terms: ['ldap', 'ad', 'active directory'],
    fields: [
      { labelKey: 'ldap.domain', hintKey: 'ldap.domainHint' },
      { labelKey: 'ldap.netbios', hintKey: 'ldap.netbiosHint' },
      { labelKey: 'ldap.servers', hintKey: 'ldap.serversHint', terms: ['dc'] },
      { labelKey: 'ldap.security', terms: ['ldaps', 'starttls', 'tls'] },
      { labelKey: 'ldap.tlsVerify', terms: ['certificate'] },
      { labelKey: 'ldap.timeout' },
      { labelKey: 'ldap.baseDn', terms: ['dn'] },
      { labelKey: 'ldap.bindDn', hintKey: 'ldap.bindDnHint', terms: ['bind'] },
      { labelKey: 'ldap.bindPassword', hintKey: 'ldap.bindPasswordHint' },
      { labelKey: 'ldap.adminGroup', hintKey: 'ldap.groupsHint' },
      { labelKey: 'ldap.viewerGroup', hintKey: 'ldap.groupsHint' },
      { labelKey: 'ldap.testConnection', hintKey: 'ldap.testHint' },
    ],
  },
  {
    id: 'ldapTest',
    tab: 'ldap',
    titleKey: 'ldap.testUserTitle',
    terms: ['ldap'],
    fields: [{ labelKey: 'ldap.testUser', hintKey: 'ldap.testUserHint' }],
  },
  // --- Single sign-on (configure-first: the cards are always shown)
  {
    id: 'kerberos',
    tab: 'sso',
    titleKey: 'kerberos.title',
    hintKey: 'kerberos.intro',
    terms: ['kerberos', 'sso', 'spnego'],
    fields: [
      { labelKey: 'kerberos.realms', hintKey: 'kerberos.realmsHint' },
      { labelKey: 'kerberos.autoLogin' },
      { labelKey: 'kerberos.keytab', extraKeys: ['kerberos.upload'], terms: ['keytab'] },
    ],
  },
  {
    id: 'oidc',
    tab: 'sso',
    titleKey: 'oidc.title',
    hintKey: 'oidc.intro',
    terms: ['oidc', 'openid', 'entra', 'azure', 'sso', 'microsoft'],
    fields: [
      { labelKey: 'oidc.tenant' },
      { labelKey: 'oidc.client' },
      { labelKey: 'oidc.secret' },
      { labelKey: 'oidc.secretExpires', hintKey: 'oidc.secretExpiresHint' },
      { labelKey: 'oidc.roleSource' },
      { labelKey: 'oidc.buttonLabel', hintKey: 'oidc.buttonLabelHint' },
      { labelKey: 'oidc.adminValues' },
      { labelKey: 'oidc.viewerValues' },
      { labelKey: 'oidc.redirectUri', hintKey: 'oidc.redirectUriHint' },
      { labelKey: 'oidc.test' },
    ],
  },
  // --- Backups
  // --- [profiles] Connection profiles (no feature toggle)
  {
    id: 'connectionProfiles',
    tab: 'connectionProfiles',
    titleKey: 'profiles.title',
    hintKey: 'profiles.intro',
    terms: ['snmp', 'ssh', 'credentials', 'community', 'v3', 'password', 'profile'],
    fields: [
      { labelKey: 'profiles.add' },
      { labelKey: 'profiles.test', hintKey: 'profiles.snmpTestHint' },
      { labelKey: 'profiles.usedBy' },
    ],
  },
  {
    id: 'backup',
    tab: 'backup',
    titleKey: 'settings3.backupTitle',
    feature: ['config_backup'],
    terms: ['backup', 'config', 'ssh'],
    fields: [
      {
        labelKey: 'settings3.config_backup_time',
        hintKey: 'settings3.config_backup_timeHint',
      },
      { labelKey: 'settings3.config_backup_window_min' },
      { labelKey: 'settings3.config_backup_concurrency' },
      { labelKey: 'settings3.config_backup_timeout_s' },
      { labelKey: 'settings3.config_backup_max_versions' },
      { labelKey: 'settings3.config_backup_min_versions' },
      { labelKey: 'settings3.config_backup_retention_days' },
      { labelKey: 'settings3.config_backup_fail_threshold' },
      {
        labelKey: 'settings3.config_backup_run_report',
        hintKey: 'settings3.config_backup_run_reportHint',
        terms: ['report', 'run', 'summary'],
      },
      { labelKey: 'settings3.config_change_clear_min' },
      { labelKey: 'settings3.config_backup_mask_secrets' },
      { labelKey: 'settings3.config_change_alert' },
    ],
  },
  // --- Flows
  {
    id: 'flows',
    tab: 'flows',
    titleKey: 'settings3.flowsTitle',
    feature: ['flows'],
    terms: ['netflow', 'sflow', 'ipfix', 'flow'],
    fields: [
      { labelKey: 'settings3.flow_max_records_per_s' },
      { labelKey: 'settings3.flow_top_conversations' },
      { labelKey: 'settings3.flow_top_hosts' },
      { labelKey: 'settings3.flow_top_apps' },
      { labelKey: 'settings3.flow_raw_retention_hours' },
      { labelKey: 'settings3.flow_minute_retention_hours' },
      { labelKey: 'settings3.flow_rollup_retention_days' },
      { labelKey: 'settings3.flow_top_limit_max' },
      { labelKey: 'settings3.flow_app_overrides', hintKey: 'settings3.overridesHint' },
      {
        labelKey: 'settings3.flows_device_search_enabled',
        hintKey: 'settings3.flows_device_search_enabledHint',
      },
    ],
  },
  // --- [1.11 stage I, H11] Flows → raw flow records (the device source of the search)
  {
    id: 'flowRecords',
    tab: 'flows',
    titleKey: 'settings3.flowRecordsTitle',
    feature: ['flows'],
    terms: ['netflow', 'sflow', 'ipfix', 'raw', 'records', 'search'],
    fields: [
      {
        labelKey: 'settings3.flow_records_enabled',
        hintKey: 'settings3.flow_records_enabledHint',
        terms: ['flow_records_enabled'],
      },
      {
        labelKey: 'settings3.flow_records_retention_hours',
        terms: ['flow_records_retention_hours'],
      },
      { labelKey: 'settings3.flow_records_max_per_day', terms: ['flow_records_max_per_day'] },
    ],
  },
  // --- New devices
  {
    id: 'newDevices',
    tab: 'newDevices',
    titleKey: 'settings3.newdevTitle',
    feature: ['new_device_alerts'],
    terms: ['mac'],
    fields: [
      { labelKey: 'settings3.newdev_learning_days' },
      { labelKey: 'settings3.newdev_condition_clear_min' },
      { labelKey: 'settings3.newdev_forget_after_days' },
      { labelKey: 'settings3.newdev_ignore_random_macs', terms: ['mac', 'random'] },
      { labelKey: 'newDevices.scope', hintKey: 'newDevices.scopeHint' },
    ],
  },
  // --- Reports
  {
    id: 'reports',
    tab: 'reports',
    titleKey: 'settings3.reportsTitle',
    feature: ['reports'],
    fields: [{ labelKey: 'settings3.report_retention_days' }],
  },
  // --- NOC screens
  {
    id: 'noc',
    tab: 'noc',
    titleKey: 'kiosk.title',
    hintKey: 'kiosk.intro',
    feature: ['noc'],
    terms: ['noc', 'kiosk', 'wall'],
    fields: [
      { labelKey: 'kiosk.add' },
      { labelKey: 'kiosk.sources', hintKey: 'kiosk.sourcesHint' },
      { labelKey: 'kiosk.widgets', hintKey: 'kiosk.widgetsHint' },
      { labelKey: 'kiosk.refresh', hintKey: 'kiosk.refreshHint' },
      { labelKey: 'kiosk.showAddresses' },
      { labelKey: 'kiosk.regenerate' },
    ],
  },
  // --- Chat acknowledge
  {
    id: 'chatAck',
    tab: 'chatAck',
    titleKey: 'settings3.chatAckTitle',
    feature: ['chat_ack'],
    terms: ['telegram', 'teams', 'ack'],
    fields: [
      { labelKey: 'settings3.chat_ack_ttl_h' },
      { labelKey: 'settings3.telegram_poll_timeout_s', terms: ['telegram'] },
    ],
  },
  {
    id: 'chatAckPollers',
    tab: 'chatAck',
    titleKey: 'chatAck.pollers',
    feature: ['chat_ack'],
    terms: ['telegram'],
    fields: [],
  },
  {
    id: 'chatAckLinks',
    tab: 'chatAck',
    titleKey: 'chatAck.allLinks',
    feature: ['chat_ack'],
    terms: ['telegram'],
    fields: [],
  },
  // --- Audit
  {
    id: 'audit',
    tab: 'audit',
    titleKey: 'audit.settingsTitle',
    feature: ['audit'],
    fields: [{ labelKey: 'audit.retention', hintKey: 'audit.retentionHint' }],
  },
  // --- [ops] Operations and exports (always rendered, admin)
  ...(['operations', 'large', 'exports'] as const).map((card): SettingsCardDef => ({
    id: { operations: 'opsOperations', large: 'opsLarge', exports: 'opsExports' }[card],
    tab: 'operations',
    titleKey: `opsSettings.card.${card}.title`,
    hintKey: `opsSettings.card.${card}.intro`,
    terms: OPS_TERMS[card],
    fields: OPS_SETTINGS_KEYS[card].map((k) => ({
      labelKey: `opsSettings.key.${k}.label`,
      hintKey: `opsSettings.key.${k}.reason`,
    })),
  })),
  // --- [4] Settings → AWS: shared AWS connections (always shown; no feature). The editor, the
  // certificate card and the policies panel exist while a connection is open: their results
  // fall back to the list.
  {
    id: 'awsConnections',
    tab: 'cloud',
    titleKey: 'aws.connections.title',
    hintKey: 'aws.tabIntro',
    terms: ['aws', 'iam', 'connection', 'default', 'account', 'arn'],
    fields: [
      { labelKey: 'aws.connections.connections', extraKeys: ['aws.connections.add'] },
      {
        labelKey: 'aws.connections.defaultConnection',
        extraKeys: ['aws.connections.setDefault'],
      },
    ],
  },
  {
    id: 'awsConnection',
    tab: 'cloud',
    titleKey: 'aws.form.titleNew',
    fallback: 'awsConnections',
    terms: [
      'roles anywhere',
      'trust anchor',
      'profile',
      'role',
      'arn',
      'access key',
      'session token',
      'default chain',
      'imds',
      'proxy',
      'vpc endpoint',
      'sts',
      'endpoint override',
      'region',
    ],
    fields: [
      {
        labelKey: 'aws.form.authMode',
        extraKeys: ['aws.auth.roles_anywhere', 'aws.auth.access_key', 'aws.auth.default_chain'],
        terms: ['credentials', 'iam'],
      },
      { labelKey: 'aws.form.region', hintKey: 'aws.form.regionHint' },
      { labelKey: 'aws.form.raTrustAnchor', terms: ['trust anchor', 'arn'] },
      { labelKey: 'aws.form.raProfile', terms: ['arn'] },
      { labelKey: 'aws.form.raRole', terms: ['arn'] },
      { labelKey: 'aws.form.raRegion', hintKey: 'aws.form.raRegionHint' },
      { labelKey: 'aws.form.raSession', hintKey: 'aws.form.raSessionHint' },
      { labelKey: 'aws.form.accessKeyId', terms: ['akia', 'asia'] },
      { labelKey: 'aws.form.secretKey' },
      { labelKey: 'aws.form.sessionToken', hintKey: 'aws.form.sessionTokenHint' },
      { labelKey: 'aws.form.proxyMode', extraKeys: ['aws.form.proxyUrl'] },
      {
        labelKey: 'aws.form.overrides',
        hintKey: 'aws.form.overridesHint',
        terms: ['vpce', 'privatelink'],
      },
    ],
  },
  {
    id: 'awsCertificate',
    tab: 'cloud',
    titleKey: 'aws.cert.title',
    fallback: 'awsConnections',
    terms: [
      'certificate',
      'csr',
      'pkcs12',
      'pfx',
      'p7b',
      'pem',
      'x509',
      'cn',
      'certreq',
      'template',
      'pki',
    ],
    fields: [
      { labelKey: 'aws.cert.mode.upload', extraKeys: ['aws.cert.upload'] },
      { labelKey: 'aws.cert.mode.csr', extraKeys: ['aws.cert.templateName'] },
      { labelKey: 'aws.cert.copyFrom' },
    ],
  },
  {
    id: 'awsPolicies',
    tab: 'cloud',
    titleKey: 'aws.policies.title',
    hintKey: 'aws.policies.intro',
    fallback: 'awsConnections',
    terms: [
      'trust policy',
      'iam policy',
      'source identity',
      'sourcearn',
      'setsourceidentity',
      'tagsession',
      'external id',
    ],
    fields: [],
  },
  // --- [1.10] Settings → AWS → AWS inventory: in the index only while `cloud_inventory` is ON
  {
    id: 'awsInventory',
    tab: 'cloud',
    titleKey: 'awsInventory.title',
    hintKey: 'awsInventory.intro',
    infraFeature: 'cloud_inventory',
    terms: ['aws', 'inventory', 'account', 'region', 'vpc', 'describe', 'cloud map'],
    fields: [
      { labelKey: 'awsInventory.accounts.add', terms: ['account id', 'externalid'] },
      {
        labelKey: 'awsInventory.limits.tagKeys',
        terms: ['tag', 'cloud_inventory_tag_keys'],
        anchor: 'inv-limits',
      },
      ...INVENTORY_LIMITS.map(({ key: k }) => ({
        labelKey: `awsInventory.limit.${k}.label`,
        hintKey: `awsInventory.limit.${k}.reason`,
        terms: [k],
        anchor: 'inv-limits',
      })),
    ],
  },
  // --- [1.11 stage I, H12] Settings → Cloud → Cloud devices (only while cloud_inventory is ON)
  {
    id: 'cloudDevices',
    tab: 'cloud',
    titleKey: 'cloudDevices.title',
    hintKey: 'cloudDevices.intro',
    infraFeature: 'cloud_inventory',
    terms: ['cloud', 'instance', 'vm', 'gateway', 'nat', 'transit', 'device list', 'approve'],
    fields: [
      {
        labelKey: 'cloudDevices.settingLabel',
        terms: ['cloud_inventory_devices_enabled'],
        anchor: 'setting-cloud_inventory_devices_enabled',
      },
      { labelKey: 'cloudDevices.pendingTitle' },
    ],
  },
  // --- [1.10.0] Settings → AWS → VPC Flow Logs (only while cloud_traffic is ON). The source form
  // is a drawer opened on demand: its results fall back to the card.
  {
    id: 'awsFlowLogs',
    tab: 'cloud',
    titleKey: 'awsFlow.title',
    hintKey: 'awsFlow.intro',
    feature: ['cloud_traffic'],
    terms: [
      'vpc',
      'flow logs',
      's3',
      'cloudwatch',
      'eni',
      'subnet',
      'reject',
      'bucket',
      'log group',
      'aws',
    ],
    fields: [
      { labelKey: 'awsFlow.sources.add' },
      { labelKey: 'awsFlow.sources.discover', terms: ['describeflowlogs'] },
      {
        labelKey: 'awsFlow.limits.requireTest',
        hintKey: 'awsFlow.limits.requireTestHint',
        anchor: 'flowlog-limits',
      },
      // [1.10.0 search] the per-source toggle lives in the source drawer; found here too
      { labelKey: 'awsFlow.raw.toggle', terms: ['record store', 'search', 'raw'] },
      {
        labelKey: 'awsFlow.limits.cidrBlocks',
        hintKey: 'awsFlow.limits.cidrBlocksHint',
        terms: ['cidr', 'prefix'],
        anchor: 'flowlog-limits',
      },
      // [1.10.0 search, exposure] the Internet exposure view's toggle and sensitive ports
      {
        labelKey: 'awsFlow.limits.exposureOn',
        hintKey: 'awsFlow.limits.exposureOnHint',
        terms: ['exposure', 'internet', 'public', 'flows_exposure_enabled'],
        anchor: 'flowlog-limits',
      },
      {
        labelKey: 'awsFlow.limits.exposurePorts',
        hintKey: 'awsFlow.limits.exposurePortsHint',
        terms: ['sensitive', 'ports', 'cloud_traffic_exposure_sensitive_ports'],
        anchor: 'flowlog-limits',
      },
      ...allFlowLogLimits().map(({ key: k }) => ({
        labelKey: `awsFlow.limit.${k}.label`,
        hintKey: `awsFlow.limit.${k}.reason`,
        terms: [k],
        anchor: 'flowlog-limits',
      })),
    ],
  },
  {
    id: 'awsFlowLogSource',
    tab: 'cloud',
    titleKey: 'awsFlow.form.titleNew',
    fallback: 'awsFlowLogs',
    feature: ['cloud_traffic'],
    terms: ['vpc', 'flow logs', 's3', 'cloudwatch', 'bucket', 'log group', 'prefix', 'hive'],
    fields: [
      {
        labelKey: 'awsFlow.form.destination',
        extraKeys: ['awsFlow.destination.s3', 'awsFlow.destination.cwl'],
      },
      { labelKey: 'awsFlow.form.bucket' },
      { labelKey: 'awsFlow.form.bucketOwner', hintKey: 'awsFlow.form.bucketOwnerHint' },
      { labelKey: 'awsFlow.form.prefix', hintKey: 'awsFlow.form.prefixHint', terms: ['awslogs'] },
      { labelKey: 'awsFlow.form.layout', terms: ['hive'] },
      { labelKey: 'awsFlow.form.hourly' },
      { labelKey: 'awsFlow.form.logAccounts' },
      { labelKey: 'awsFlow.form.logRegions' },
      { labelKey: 'awsFlow.form.flowLogIds' },
      { labelKey: 'awsFlow.form.logGroup', hintKey: 'awsFlow.form.logGroupHint' },
      { labelKey: 'awsFlow.form.streamPrefix' },
      {
        labelKey: 'awsFlow.form.fields',
        hintKey: 'awsFlow.form.fieldsHint',
        terms: ['log format'],
      },
      { labelKey: 'awsFlow.form.kms', terms: ['kms', 'sse-kms'] },
      ...SOURCE_LIMIT_KEYS.map((k) => ({
        labelKey: `awsFlow.form.limit.${k}.label`,
        hintKey: `awsFlow.form.limit.${k}.reason`,
      })),
      { labelKey: 'awsFlow.policies.title', terms: ['iam policy', 'bucket policy'] },
    ],
  },
  // --- [3b] Assistant (AI). Configure-first: the cards are always shown; the per-feature
  // settings of Capabilities are rendered only while that AI feature is on.
  {
    id: 'assistantConnection',
    tab: 'assistant',
    titleKey: 'assistant.settings.connection',
    hintKey: 'assistant.settings.connectionIntro',
    // [1.10] the authentication moved to Settings → AWS (cards aws*); its old terms ("roles
    // anywhere", "access key", "certificate") now find those cards
    terms: ['bedrock', 'aws', 'ai', 'assistant', 'claude', 'llm'],
    fields: [
      { labelKey: 'assistant.settings.region', hintKey: 'assistant.settings.regionHint' },
      {
        labelKey: 'assistant.settings.modelId',
        hintKey: 'assistant.settings.modelHint',
        extraKeys: ['assistant.settings.listModels'],
        terms: ['model', 'main model', 'inference profile'],
      },
      {
        labelKey: 'assistant.settings.modelLight',
        hintKey: 'assistant.settings.modelLightHint',
        terms: ['model', 'light model', 'haiku'],
      },
      {
        labelKey: 'assistant.settings.endpoint',
        hintKey: 'assistant.settings.endpointHint',
        terms: ['privatelink', 'vpc'],
      },
      {
        labelKey: 'assistant.settings.controlEndpoint',
        hintKey: 'assistant.settings.controlEndpointHint',
      },
      {
        labelKey: 'assistant.settings.promptCaching',
        hintKey: 'assistant.settings.promptCachingHint',
        terms: ['cache'],
      },
      { labelKey: 'assistant.settings.test', terms: ['test'] },
    ],
  },
  // [1.10] the assistant's AWS connection and access (architecture § 15.1.10)
  {
    id: 'assistantAwsAccess',
    tab: 'assistant',
    titleKey: 'aws.access.title',
    hintKey: 'aws.access.intro',
    terms: ['aws', 'assume role', 'external id', 'role arn', 'connection', 'bedrock'],
    fields: [
      { labelKey: 'aws.access.connection', extraKeys: ['aws.access.manage'] },
      {
        labelKey: 'aws.access.assistant.how',
        extraKeys: [
          'aws.access.mode.direct',
          'aws.access.mode.assume_role',
          'aws.access.mode.ra_role',
        ],
        terms: ['sts', 'cross-account', 'hop'],
      },
      { labelKey: 'aws.access.roleArn', terms: ['arn', 'iam'] },
      {
        labelKey: 'aws.access.externalId',
        hintKey: 'aws.access.externalIdHint',
        terms: ['externalid', 'confused deputy'],
      },
    ],
  },
  {
    id: 'assistantChatModels',
    tab: 'assistant',
    titleKey: 'assistant.chatModels.title',
    hintKey: 'assistant.chatModels.hint',
    terms: ['bedrock', 'ai', 'model'],
    fields: [{ labelKey: 'assistant.chatModels.id' }, { labelKey: 'assistant.chatModels.label' }],
  },
  {
    id: 'assistantData',
    tab: 'assistant',
    titleKey: 'assistant.settings.dataSharing',
    terms: ['bedrock', 'ai', 'privacy'],
    fields: [
      {
        labelKey: 'assistant.settings.sendConfig',
        hintKey: 'assistant.settings.sendConfigHint',
        terms: ['config', 'backup'],
      },
      {
        labelKey: 'assistant.settings.redactIps',
        hintKey: 'assistant.settings.redactTradeoff',
        terms: ['ip', 'redact'],
      },
      {
        labelKey: 'assistant.settings.internalCidrs',
        hintKey: 'assistant.settings.internalCidrsHint',
        terms: ['cidr', 'ip'],
      },
      {
        labelKey: 'assistant.settings.chatRedact',
        hintKey: 'assistant.settings.chatRedactHint',
        terms: ['telegram', 'ip'],
      },
    ],
  },
  {
    id: 'assistantLimits',
    tab: 'assistant',
    titleKey: 'assistant.settings.limits',
    terms: ['bedrock', 'ai', 'usage', 'cost', 'tokens', 'quota', 'limit'],
    fields: [
      { labelKey: 'assistant.key.assistant_daily_questions_per_user' },
      { labelKey: 'assistant.key.assistant_monthly_token_cap', hintKey: 'assistant.hint.tokenCap' },
      { labelKey: 'assistant.key.assistant_monthly_cost_cap', hintKey: 'assistant.hint.costCap' },
      {
        labelKey: 'assistant.key.assistant_background_stop_pct',
        hintKey: 'assistant.hint.backgroundStop',
      },
      { labelKey: 'assistant.key.assistant_max_model_calls' },
      { labelKey: 'assistant.key.assistant_max_tool_calls' },
      { labelKey: 'assistant.key.assistant_max_output_tokens' },
      { labelKey: 'assistant.key.assistant_question_timeout_s' },
      { labelKey: 'assistant.key.assistant_max_concurrent' },
      { labelKey: 'assistant.key.assistant_context_budget_tokens' },
      {
        labelKey: 'assistant.prices.title',
        hintKey: 'assistant.prices.hint',
        extraKeys: ['assistant.prices.currency'],
        terms: ['price', 'pricing'],
      },
    ],
  },
  {
    id: 'assistantConversations',
    tab: 'assistant',
    titleKey: 'assistant.settings.conversations',
    terms: ['ai', 'retention', 'history'],
    fields: [
      { labelKey: 'assistant.key.assistant_retention_days' },
      { labelKey: 'assistant.key.assistant_artifact_retention_days' },
    ],
  },
  {
    id: 'assistantCapabilities',
    tab: 'assistant',
    titleKey: 'assistant.settings.capabilities',
    hintKey: 'assistant.settings.capabilitiesIntro',
    terms: ['ai', 'bedrock', 'features'],
    fields: [],
  },
  {
    id: 'aiCorrelation',
    tab: 'assistant',
    titleKey: 'features.name.ai_correlation',
    feature: ['ai_correlation'],
    terms: ['ai', 'incident'],
    fields: [
      { labelKey: 'assistant.key.correlation_window_min' },
      { labelKey: 'assistant.key.correlation_min_alerts' },
      { labelKey: 'assistant.key.correlation_daily_summaries' },
      { labelKey: 'assistant.key.correlation_attach_to_alert', hintKey: 'assistant.hint.attach' },
    ],
  },
  {
    id: 'aiAlertNotes',
    tab: 'assistant',
    titleKey: 'features.name.ai_alert_notes',
    hintKey: 'assistant.hint.notesWhere',
    feature: ['ai_alert_notes'],
    terms: ['ai', 'alert', 'note'],
    fields: [
      { labelKey: 'assistant.key.alert_note_timeout_s' },
      { labelKey: 'assistant.key.alert_notes_daily_cap' },
    ],
  },
  {
    id: 'aiConfigDiff',
    tab: 'assistant',
    titleKey: 'features.name.ai_config_diff',
    feature: ['ai_config_diff'],
    terms: ['ai', 'config', 'diff'],
    fields: [
      { labelKey: 'assistant.key.config_diff_daily_cap' },
      { labelKey: 'assistant.key.config_diff_auto', hintKey: 'assistant.hint.diffAuto' },
    ],
  },
  {
    id: 'aiSyslogDigest',
    tab: 'assistant',
    titleKey: 'features.name.ai_syslog_digest',
    feature: ['ai_syslog_digest'],
    terms: ['ai', 'syslog', 'digest'],
    fields: [
      { labelKey: 'assistant.key.digest_time' },
      { labelKey: 'assistant.key.digest_language' },
      {
        labelKey: 'assistant.key.digest_email_to',
        hintKey: 'assistant.settings.emailsHint',
        terms: ['email'],
      },
      { labelKey: 'assistant.key.digest_channel_ids', terms: ['telegram', 'teams'] },
    ],
  },
  {
    id: 'aiChatAsk',
    tab: 'assistant',
    titleKey: 'features.name.ai_chat_ask',
    feature: ['ai_chat_ask'],
    terms: ['ai', 'telegram', '/ask'],
    fields: [{ labelKey: 'assistant.key.chat_ask_per_user_hour' }],
  },
  {
    id: 'assistantKb',
    tab: 'assistant',
    titleKey: 'assistant.kb.title',
    hintKey: 'assistant.kb.intro',
    terms: ['bedrock', 'ai', 'knowledge base', 'kb', 'runbook', 'rag'],
    fields: [
      { labelKey: 'assistant.kb.id', hintKey: 'assistant.kb.idHint' },
      { labelKey: 'assistant.kb.region', hintKey: 'assistant.kb.regionHint' },
      { labelKey: 'assistant.kb.endpoint', hintKey: 'assistant.kb.endpointHint' },
      { labelKey: 'assistant.kb.results' },
      { labelKey: 'assistant.kb.minScore' },
      { labelKey: 'assistant.kb.description', hintKey: 'assistant.kb.descriptionHint' },
      { labelKey: 'assistant.kb.test' },
    ],
  },
];

/** Card title of the place where a feature's switch is (see FeatureToggleCard / inline switches). */
export function toggleCardTitleKey(name: FeatureName): string {
  switch (name) {
    case 'ldap':
      return 'ldap.title';
    case 'sso_kerberos':
      return 'kerberos.title';
    case 'sso_oidc':
      return 'oidc.title';
    // [3b] the assistant switch is at the bottom of the connection card, the KB switch at the
    // bottom of the Knowledge Base card, the other AI switches in Capabilities.
    case 'assistant':
      return 'assistant.settings.connection';
    case 'ai_knowledge':
      return 'assistant.kb.title';
  }
  if ((AI_FEATURES as readonly string[]).includes(name)) return 'assistant.settings.capabilities';
  const tab = featureTab(name);
  if (tab === 'features') return 'features.title';
  return FEATURE_NAMES.filter((n) => featureTab(n) === tab).length > 1
    ? 'features.toggleMany'
    : 'features.toggleOne';
}

export type SettingsEntry = {
  id: string;
  tab: SettingsTab | MovedSettingsTab;
  cardTitleKey: string;
  labelKey: string;
  hintKey?: string;
  extraKeys: string[];
  terms: string[];
  feature?: FeatureName[];
  /** `data-anchor` / `data-feature` selectors to try in order. */
  selectors: string[];
};

const anchorSel = (a: string) => `[data-anchor="${a}"]`;
export const featureSel = (n: FeatureName) => `[data-feature="${n}"]`;

/**
 * All searchable entries: every card, its fields, and every feature switch. [1.10] A card tied to
 * an infrastructure-line switch (`infraFeature`) is included only while `infra` has it on.
 */
export function settingsEntries(
  infra?: Partial<Record<InfraFeatureName, boolean>>,
): SettingsEntry[] {
  const out: SettingsEntry[] = [];
  for (const c of SETTINGS_CARDS) {
    if (c.infraFeature && !infra?.[c.infraFeature]) continue;
    const card = anchorSel(cardAnchor(c.id));
    const fb = c.fallback ? [anchorSel(cardAnchor(c.fallback))] : [];
    out.push({
      id: `${c.id}`,
      tab: c.tab,
      cardTitleKey: c.titleKey,
      labelKey: c.titleKey,
      hintKey: c.hintKey,
      extraKeys: [],
      terms: c.terms ?? [],
      feature: c.feature,
      selectors: [card, ...fb],
    });
    c.fields.forEach((f, i) =>
      out.push({
        id: `${c.id}.${i}`,
        tab: c.tab,
        cardTitleKey: c.titleKey,
        labelKey: f.labelKey,
        hintKey: f.hintKey,
        extraKeys: f.extraKeys ?? [],
        terms: [...(f.terms ?? []), ...(c.terms ?? [])],
        feature: c.feature,
        selectors: f.anchor ? [anchorSel(f.anchor), card, ...fb] : [card, ...fb],
      }),
    );
  }
  for (const n of FEATURE_NAMES)
    out.push({
      id: `feature.${n}`,
      tab: featureTab(n),
      cardTitleKey: toggleCardTitleKey(n),
      labelKey: `features.name.${n}`,
      hintKey: `features.desc.${n}`,
      extraKeys: [],
      terms: [n.replace(/_/g, ' ')],
      selectors: [featureSel(n)],
    });
  return out;
}

/** Every i18n key the index uses (for the drift test). */
export function settingsIndexKeys(): string[] {
  const keys = new Set<string>();
  for (const e of settingsEntries()) {
    keys.add(e.cardTitleKey);
    keys.add(e.labelKey);
    if (e.hintKey) keys.add(e.hintKey);
    e.extraKeys.forEach((k) => keys.add(k));
    keys.add(`settings.tab.${e.tab}`);
  }
  return [...keys];
}

// ---------------------------------------------------------------- matching

type T = (key: string) => string;

export type SettingsDoc = {
  entry: SettingsEntry;
  tab: string;
  card: string;
  label: string;
  /** Lower-cased texts by weight: label, extra, hint, card, tab (current language + English). */
  hay: { text: string; w: number }[];
};

const norm = (s: string) => s.toLocaleLowerCase();

/** Resolves the entries' texts with `t` (UI language) and, when given, `en` (English). */
export function buildDocs(entries: SettingsEntry[], t: T, en?: T): SettingsDoc[] {
  const ts = en ? [t, en] : [t];
  return entries.map((e) => {
    const hay: SettingsDoc['hay'] = [];
    const add = (key: string | undefined, w: number) => {
      if (!key) return;
      for (const f of ts) hay.push({ text: norm(f(key)), w });
    };
    add(e.labelKey, 8);
    e.extraKeys.forEach((k) => add(k, 4));
    e.terms.forEach((x) => hay.push({ text: norm(x), w: 4 }));
    add(e.hintKey, 2);
    add(e.cardTitleKey, 1.5);
    add(`settings.tab.${e.tab}`, 1);
    return {
      entry: e,
      tab: t(`settings.tab.${e.tab}`),
      card: t(e.cardTitleKey),
      label: t(e.labelKey),
      hay,
    };
  });
}

/**
 * Case-insensitive search: every word of the query must occur in one of the entry's texts.
 * Results are ranked by where the words matched (label first), then by index order.
 */
export function searchSettings(docs: SettingsDoc[], query: string, limit = 30): SettingsDoc[] {
  const words = norm(query).trim().split(/\s+/).filter(Boolean);
  if (!words.length) return [];
  const scored: { d: SettingsDoc; s: number; i: number }[] = [];
  docs.forEach((d, i) => {
    let s = 0;
    for (const w of words) {
      let best = 0;
      for (const h of d.hay) if (h.w > best && h.text.includes(w)) best = h.w;
      if (!best) return;
      s += best;
    }
    if (norm(d.label).startsWith(words[0])) s += 1;
    scored.push({ d, s, i });
  });
  scored.sort((a, b) => b.s - a.s || a.i - b.i);
  return scored.slice(0, limit).map((x) => x.d);
}

/** Whether the entry's card is rendered with these features. */
export function entryAvailable(e: SettingsEntry, f: Features): boolean {
  return !e.feature || e.feature.some((n) => f[n]);
}
