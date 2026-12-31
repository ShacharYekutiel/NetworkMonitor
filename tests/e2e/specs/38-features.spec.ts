import { expect, test } from '@playwright/test';
import { createSocket } from 'node:dgram';
import { createConnection } from 'node:net';
import { Api, VIEWER, apiAs, loginViaApi, menuNav } from '../lib/helpers';
import { ensureViewer, raw } from '../lib/lab';
import {
  FEATURES, OID, SRC, SYSLOG_PORT, TRAP_PORT, expectFeatureDisabled, featureOff, featureOn, linkVarbinds, marker,
  publicFeatures, sendSyslog, sendTrap, setFeatures, shot2b3, sleep, tOr, trapPage, waitItems, waitReceivers,
} from '../lib/lab2b3';
import { storeUnknownSources } from '../lib/lab2b3';

// [2b-3] 38 — feature toggles (architecture.md §12.0, data-model § Feature toggles, api.md [2b-3]):
// fresh install: all 9 toggles OFF (Teams and API tokens are not toggles), nav hidden, endpoints 409 feature_disabled; each toggle ON/OFF without a
// restart (traps: the sender gets through only while ON; sockets closed while OFF).
test.describe.configure({ mode: 'default' });

const PHASE3_FEATURES = ['config_backup', 'flows', 'new_device_alerts', 'sso_kerberos', 'sso_oidc', 'reports', 'noc', 'chat_ack'];
// [3b] data-model § [3b] feature toggles: the assistant and its 10 AI features (own tab: Assistant)
const PHASE3B_FEATURES = [
  'assistant', 'ai_explain_alert', 'ai_correlation', 'ai_alert_notes', 'ai_config_diff', 'ai_syslog_digest',
  'ai_rule_drafts', 'ai_template_drafts', 'ai_knowledge', 'ai_chat_ask', 'ai_report_summary',
];

// [severity] alert severity (api.md "[severity] Alert severity"): switched on the Features tab
const SEVERITY_FEATURES = ['alert_severity'];
// [infra-F0] [dash-D1] [teams-T] the infrastructure line's toggles (api.md § [dash-D1] "Turning the toggles on",
// data-model § [infra-F0] Settings keys): OFF on a fresh install; switched on the Features tab in their own section
// "Dashboards, cloud and server collectors" (frontend INFRA_FEATURE_NAMES), not in the overview of the network features
const INFRA_FEATURES = [
  'dashboards', 'user_teams',
  'cloud_inventory', // [1.10] AWS inventory (not a template area; one switch, OFF on a fresh install)
  // [1.11 stage E] the server and hardware collectors: a parent and four nested switches, all OFF
  'server_collectors', 'hyperv', 'linux_ssh', 'redfish', 'ipmi',
];
// [1.11 stage D] (api.md § [1.11 stage D] "What is removed") the five area toggles and the management-cmdlets toggle
// are no longer toggles: not in GET /api/settings, not in /api/settings/public, no switch on the Features tab
const RETIRED_INFRA_FEATURES = [
  'infra_servers', 'infra_virtualization', 'infra_storage', 'infra_hardware', 'infra_applications', 'infra_mgmt_cmdlets',
];

// [1.10.0] part 2 (network line): VPC Flow Logs, OFF on a fresh install, switched on the Features tab (Network
// group, no tab of its own while OFF) and not in the read-only overview
const AWS_FEATURES = ['cloud_traffic'];

let admin: Api;
let viewer: Api;

test.beforeAll(async () => {
  admin = await apiAs();
  await ensureViewer(admin);
  viewer = await apiAs(VIEWER);
});

test.afterAll(async () => {
  // later specs enable what they need themselves; leave everything OFF like a fresh install
  await setFeatures(admin, Object.fromEntries(FEATURES.map((f) => [f, false])));
});

test('fresh install: every feature OFF in settings and /api/settings/public (also for viewers and anonymous)', async () => {
  const s = await admin.get('/api/settings');
  for (const f of FEATURES) expect.soft(s[`feature_${f}_enabled`], `settings feature_${f}_enabled`).toBe(false);
  const pub = await publicFeatures(admin);
  // [3] the 8 phase-3 toggles are listed too (api.md [3] Type changes); [3b] + the 11 assistant toggles
  expect(Object.keys(pub).sort()).toEqual([...FEATURES, ...PHASE3_FEATURES, ...PHASE3B_FEATURES, ...SEVERITY_FEATURES, ...INFRA_FEATURES, ...AWS_FEATURES].sort());
  for (const f of AWS_FEATURES) {
    expect.soft((pub as Record<string, boolean>)[f], `public features.${f}`).toBe(false);
    expect.soft(s[`feature_${f}_enabled`], `settings feature_${f}_enabled`).toBe(false);
  }
  for (const f of SEVERITY_FEATURES) expect.soft((pub as Record<string, boolean>)[f], `public features.${f}`).toBe(false);
  for (const f of INFRA_FEATURES) {
    expect.soft((pub as Record<string, boolean>)[f], `public features.${f}`).toBe(false);
    expect.soft(s[`feature_${f}_enabled`], `settings feature_${f}_enabled`).toBe(false);
  }
  expect(FEATURES).toHaveLength(9);
  for (const gone of [...RETIRED_INFRA_FEATURES, 'teams', 'api_tokens']) {
    expect.soft(pub, `public features has no ${gone}`).not.toHaveProperty(gone);
    expect.soft(s, `settings has no feature_${gone}_enabled`).not.toHaveProperty(`feature_${gone}_enabled`);
  }
  for (const f of FEATURES) expect.soft(pub[f], `public features.${f}`).toBe(false);
  expect((await viewer.get('/api/settings/public')).features).toEqual(pub);
  const anon = await fetch(`${process.env.BASE_URL}/api/settings/public`);
  expect(anon.status).toBe(200);
  const a = await anon.json();
  expect(a.features).toEqual(pub);
  expect(a.ldap ?? null).toBeNull(); // null while ldap is OFF
  // 2b-3 defaults of the other keys (data-model § Settings keys)
  expect.soft(s).toMatchObject({
    trap_retention_days: 30, syslog_retention_days: 30, audit_retention_days: 365, trap_community_check: 'any',
    trap_communities: null, trap_communities_count: 0, ingest_ignored_sources: [],
    flap_threshold: 5, flap_window_min: 10, flap_quiet_min: 15, siem_targets: [], trap_v3_users: [],
  });
  expect.soft(s.ldap).toMatchObject({ servers: [], security: 'ldaps', tls_verify: true, timeout_s: 5, bind_password: null, bind_password_set: false });
  // [1.8.1] a new installation drops messages from unknown senders (an upgraded one keeps "store": migration 0028);
  // the other 1.8.1 defaults: login slowdown after 5 failures, loopback targets blocked
  expect.soft(s).toMatchObject({ ingest_unknown_sources: 'drop', login_user_slowdown_after: 5, egress_allow_loopback: false });
});

test('OFF: endpoints answer 409 feature_disabled (with the documented exceptions)', async () => {
  const dev = (await admin.get('/api/devices?page_size=1')).items[0];
  await expectFeatureDisabled(admin, 'GET', '/api/traps', 'traps');
  await expectFeatureDisabled(admin, 'GET', '/api/traps/stats', 'traps');
  await expectFeatureDisabled(admin, 'GET', '/api/traps/1', 'traps');
  await expectFeatureDisabled(admin, 'GET', '/api/syslog', 'syslog');
  await expectFeatureDisabled(admin, 'GET', '/api/syslog/stats', 'syslog');
  await expectFeatureDisabled(viewer, 'GET', '/api/syslog', 'syslog');
  // ingest + event rules: 409 only when both traps and syslog are OFF (the detail names one of them)
  for (const p of ['/api/ingest/status', '/api/ingest/unknown-sources', '/api/event-rules']) {
    const r = await raw(admin, 'GET', p);
    expect.soft(r.status, p).toBe(409);
    expect.soft(r.body?.error?.code, p).toBe('feature_disabled');
  }
  await expectFeatureDisabled(admin, 'GET', '/api/audit', 'audit');
  await expectFeatureDisabled(admin, 'GET', '/api/audit/export.csv', 'audit');
  if (dev) await expectFeatureDisabled(admin, 'GET', `/api/devices/${dev.id}/timeline`, 'timeline');
  // not toggles: API tokens and the Teams channel type work with every feature OFF
  expect.soft((await raw(admin, 'GET', '/api/tokens')).status, 'GET /api/tokens with all OFF').toBe(200);
  const tch = await raw(admin, 'POST', '/api/notification-channels', {
    name: `qa38-teams-${Date.now()}`, type: 'teams', enabled: false, config: { url: 'https://prod-1.westeurope.logic.azure.com/workflows/x' },
  });
  expect.soft(tch.status, `teams channel with all OFF: ${tch.text.slice(0, 200)}`).toBe(201);
  if (tch.status === 201) await admin.del(`/api/notification-channels/${tch.body.id}`);
  // the removed toggle keys are accepted and ignored by PUT /api/settings
  const legacy = await raw(admin, 'PUT', '/api/settings', { feature_teams_enabled: false, feature_api_tokens_enabled: false });
  expect.soft(legacy.status, legacy.text.slice(0, 200)).toBe(200);
  expect.soft(legacy.body).not.toHaveProperty('feature_teams_enabled');
  // siem_forwarding OFF -> forwarder test 409 (ingest itself is also off here: either way 409 feature_disabled)
  const fw = await raw(admin, 'POST', '/api/ingest/forwarders/test', { target: { name: 'x', host: '127.0.0.1', port: 1, protocol: 'udp' } });
  expect.soft(fw.status).toBe(409);
  // exception: the LDAP test endpoints work while ldap is OFF (they must not answer 409)
  const lt = await raw(admin, 'POST', '/api/ldap/test', {});
  expect.soft(lt.status, `POST /api/ldap/test while OFF: ${lt.text.slice(0, 200)}`).not.toBe(409);
  // an invalid bearer token -> 401 unauthenticated (never 409)
  const ctx = (await fetch(`${process.env.BASE_URL}/api/devices`, { headers: { Authorization: 'Bearer nmt_' + 'x'.repeat(43) } }));
  expect.soft(ctx.status).toBe(401);
});

test('OFF: no listener on the trap/syslog ports; health reports receivers disabled', async () => {
  const h = await admin.get('/api/health/details');
  // [3] ingest also reports the flow receivers (api.md [3] Type changes)
  expect.soft(h.ingest).toEqual({ trap: 'disabled', syslog_udp: 'disabled', syslog_tcp: 'disabled', netflow: 'disabled', ipfix: 'disabled', sflow: 'disabled' });
  expect.soft(typeof h.trgm).toBe('boolean');
  // TCP syslog: connection refused
  const refused = await new Promise<boolean>((res) => {
    const c = createConnection({ host: '127.0.0.1', port: SYSLOG_PORT });
    c.on('connect', () => { c.destroy(); res(false); });
    c.on('error', () => res(true));
  });
  expect(refused, `TCP ${SYSLOG_PORT} must refuse while syslog is OFF`).toBe(true);
  // UDP: we can bind the trap and syslog ports ourselves, i.e. nobody holds them
  for (const port of [TRAP_PORT, SYSLOG_PORT]) {
    const free = await new Promise<boolean>((res) => {
      const s = createSocket('udp4');
      s.once('error', () => res(false));
      s.bind(port, '127.0.0.1', () => s.close(() => res(true)));
    });
    expect.soft(free, `UDP ${port} free while OFF`).toBe(true);
  }
});

test('traps: ON without restart -> received and stored; OFF -> socket closed, nothing stored; ON again -> old data visible', async () => {
  const m = marker('qa38');
  const restoreUnknown = await storeUnknownSources(admin); // [1.8.1] the trap comes from 127.0.0.99 (no device)
  try {
  await featureOn(admin, 'traps');
  expect((await publicFeatures(admin)).traps).toBe(true);
  await waitReceivers(admin, ['trap'], 'listening');
  sendTrap({ from: SRC.unknown, oid: OID.linkDown, varbinds: [...linkVarbinds(38, false), `1.3.6.1.2.1.31.1.1.1.18.38=s:${m}-on`] });
  await waitItems(admin, 'traps', { q: `${m}-on` }, (it) => it.length === 1, 15_000, 'trap sent while ON is stored');

  await featureOff(admin, 'traps');
  await expectFeatureDisabled(admin, 'GET', '/api/traps', 'traps');
  // the port is released (we can bind it), so a trap sent now cannot be received
  await expect
    .poll(async () => new Promise<boolean>((res) => {
      const s = createSocket('udp4');
      s.once('error', () => res(false));
      s.bind(TRAP_PORT, '127.0.0.1', () => s.close(() => res(true)));
    }), { timeout: 6_000, message: 'trap socket closed within 5 s' })
    .toBe(true);
  sendTrap({ from: SRC.unknown, oid: OID.linkDown, varbinds: [`1.3.6.1.2.1.31.1.1.1.18.38=s:${m}-off`] });
  await sleep(1500);

  await featureOn(admin, 'traps');
  await waitReceivers(admin, ['trap'], 'listening');
  const all = await trapPage(admin, { q: m, limit: 50 });
  expect(all.items.map((t: any) => t.summary.includes(`${m}-on`) ? 'on' : 'off')).toEqual(['on']);
  await featureOff(admin, 'traps');
  } finally {
    await restoreUnknown();
  }
});

test('syslog: ON opens UDP+TCP, OFF closes them (TCP refused), toggle broadcast reaches the SPA without reload', async ({ page }) => {
  await loginViaApi(page, VIEWER);
  await page.evaluate(() => ((window as any).__e2eNoReload = true));
  const logsNav = (await menuNav(page, { pin: true })).getByRole('link', { name: tOr('nav.logs', 'Logs') });
  await expect(logsNav).toHaveCount(0);
  await featureOn(admin, 'syslog');
  await waitReceivers(admin, ['syslog_udp', 'syslog_tcp'], 'listening');
  // features.changed -> the viewer's SPA shows the Logs nav entry without a reload
  await expect(logsNav).toBeVisible({ timeout: 10_000 });
  expect(await page.evaluate(() => (window as any).__e2eNoReload === true)).toBe(true);
  const m = marker('qa38s');
  // [1.8.1] the sender (127.0.0.1) is not a device: stored only while unknown senders are stored
  const restoreUnknown = await storeUnknownSources(admin);
  try {
    sendSyslog({ tcp: true, messages: [`<13>Nov  8 12:00:00 sw qa: ${m}`] });
    await waitItems(admin, 'syslog', { q: m }, (it) => it.length === 1 && it[0].transport === 'tcp');
  } finally {
    await restoreUnknown();
  }
  await featureOff(admin, 'syslog');
  await expect(logsNav).toHaveCount(0, { timeout: 10_000 });
  const refused = await new Promise<boolean>((res) => {
    const c = createConnection({ host: '127.0.0.1', port: SYSLOG_PORT });
    c.on('connect', () => { c.destroy(); res(false); });
    c.on('error', () => res(true));
  });
  expect(refused).toBe(true);
});

test('each feature toggles ON and OFF at runtime (settings + public + features.changed)', async () => {
  for (const f of FEATURES) {
    if (f === 'ldap') continue; // turning ldap ON validates the stored config (45-ad-login covers it)
    await featureOn(admin, f);
    expect.soft((await publicFeatures(viewer))[f], `${f} ON`).toBe(true);
    await featureOff(admin, f);
    expect.soft((await publicFeatures(viewer))[f], `${f} OFF`).toBe(false);
  }
  // ldap ON without a config -> 422 naming the missing fields, toggle stays OFF
  const r = await raw(admin, 'PUT', '/api/settings', { feature_ldap_enabled: true });
  expect.soft(r.status, r.text).toBe(422);
  expect((await publicFeatures(admin)).ldap).toBe(false);
});

test('port in use (e.g. the Windows SNMPTRAP service holds UDP 162): toggle stays ON, receiver error + system event, server keeps running', async () => {
  // architecture.md §12.0 / §12.15: a failing start leaves the toggle ON and reports the error
  const blocker = createSocket('udp4');
  await new Promise<void>((res, rej) => { blocker.once('error', rej); blocker.bind(TRAP_PORT, '127.0.0.1', () => res()); });
  try {
    await featureOn(admin, 'traps');
    expect((await publicFeatures(admin)).traps).toBe(true);
    const st = await waitReceivers(admin, ['trap'], 'error');
    const rec = st.receivers.find((r: any) => r.kind === 'trap');
    // §12.2.1: the state carries the OS message ("[Errno 98] Address already in use"; Windows: WinError 10048)
    expect.soft(rec.error, 'receiver error includes the OS reason').toMatch(/in use|Errno 98|10048/i);
    expect((await admin.get('/api/health/details')).ingest.trap).toBe('error');
    const ev = await admin.get('/api/events?kind=system&page_size=20');
    expect(ev.items.some((e: any) => /cannot listen on UDP/i.test(e.message))).toBe(true);
  } finally {
    await featureOff(admin, 'traps');
    await new Promise<void>((res) => blocker.close(() => res()));
  }
  // OFF then ON after the port is free -> listening again (no restart)
  await featureOn(admin, 'traps');
  await waitReceivers(admin, ['trap'], 'listening');
  await featureOff(admin, 'traps');
});

test('viewer cannot change toggles (403)', async () => {
  const r = await raw(viewer, 'PUT', '/api/settings', { feature_traps_enabled: true });
  expect(r.status).toBe(403);
  expect((await publicFeatures(admin)).traps).toBe(false);
});

test('UI: each feature is switched in one place (own tab, else Features); overview links; nav follows', async ({ page }) => {
  await loginViaApi(page);
  const nav = await menuNav(page, { pin: true });
  await expect(nav.getByRole('link', { name: tOr('nav.logs', 'Logs') })).toHaveCount(0);
  await expect(nav.getByRole('link', { name: tOr('nav.audit', 'Audit') })).toHaveCount(0);
  await page.goto('/settings');
  await page.getByRole('tab', { name: tOr('settings.tab.features', 'Features') }).click();
  // Features tab: only the features without a settings tab of their own have a switch here
  const own = ['lag', 'timeline', ...SEVERITY_FEATURES];
  for (const gone of [...RETIRED_INFRA_FEATURES, 'teams', 'api_tokens']) await expect(page.locator(`[data-feature="${gone}"]`)).toHaveCount(0);
  const toggles = page.getByRole('switch').or(page.getByRole('checkbox'));
  // + [infra] the infrastructure section's switches (one per INFRA_FEATURES toggle, all OFF)
  // + [1.10.0] the VPC Flow Logs switch (AWS_FEATURES)
  await expect(toggles).toHaveCount(own.length + INFRA_FEATURES.length + AWS_FEATURES.length);
  for (const f of AWS_FEATURES) {
    await expect(page.locator(`[data-feature="${f}"]`)).toHaveCount(1); // one place only
    await expect(page.locator(`[data-feature="${f}"]`).getByRole('switch')).not.toBeChecked();
    await expect(page.locator(`[data-feature-overview="${f}"]`)).toHaveCount(0);
  }
  for (const f of own) await expect(page.locator(`[data-feature="${f}"]`).getByRole('switch')).toBeVisible();
  for (const f of INFRA_FEATURES) {
    await expect(page.locator(`[data-feature="${f}"]`)).toHaveCount(1); // one place only
    await expect(page.locator(`[data-feature="${f}"]`).getByRole('switch')).not.toBeChecked();
    await expect(page.locator(`[data-feature-overview="${f}"]`)).toHaveCount(0);
  }
  // ... plus a read-only overview of the others (7 of 2b-3 + all 8 of phase 3 + the 11 of 3b), each linking to its tab
  const overview = page.getByTestId('features-overview');
  await expect(overview.locator('[data-feature-overview]')).toHaveCount(
    FEATURES.length + PHASE3_FEATURES.length + PHASE3B_FEATURES.length + SEVERITY_FEATURES.length - own.length,
  );
  await expect(overview.getByRole('switch')).toHaveCount(0);
  await shot2b3(page, '38-features-tab-off');
  // Traps & syslog tab: traps, syslog, event alerts and flapping switches in the card at the top;
  // while they are OFF the settings below are hidden, ON shows them
  await page.getByRole('tab', { name: tOr('settings.tab.ingest', 'Traps & syslog') }).click();
  const head = page.getByTestId('feature-toggles');
  for (const f of ['traps', 'syslog', 'event_alerts', 'flapping'])
    await expect(head.locator(`[data-feature="${f}"]`).getByRole('switch')).toBeVisible();
  await expect(page.getByTestId('ingest-settings')).toHaveCount(0);
  await expect(page.getByTestId('flapping-settings')).toHaveCount(0);
  await shot2b3(page, '38-ingest-tab-off');
  await head.getByRole('switch', { name: tOr('features.name.traps', 'SNMP traps') }).click();
  await expect.poll(async () => (await publicFeatures(admin)).traps, { timeout: 10_000 }).toBe(true);
  await expect(page.getByTestId('ingest-settings')).toBeVisible();
  await expect(head.locator('[data-feature="traps"]')).toContainText(/Listening on UDP|מאזין ב-UDP/);
  await expect(page.getByTestId('flapping-settings')).toHaveCount(0);
  await head.getByRole('switch', { name: tOr('features.name.traps', 'SNMP traps') }).click();
  await expect.poll(async () => (await publicFeatures(admin)).traps, { timeout: 10_000 }).toBe(false);
  await expect(page.getByTestId('ingest-settings')).toHaveCount(0);
  // the overview link takes the admin to the Audit tab, where the switch lives
  await page.getByRole('tab', { name: tOr('settings.tab.features', 'Features') }).click();
  await overview.locator('[data-feature-overview="audit"]').getByRole('link').click();
  await expect(page).toHaveURL(/tab=audit/);
  await expect(page.getByLabel(tOr('audit.retention', 'Keep audit entries (days)'))).toHaveCount(0);
  await page.getByTestId('feature-toggles').getByRole('switch', { name: tOr('features.name.audit', 'Audit log') }).click();
  await expect.poll(async () => (await publicFeatures(admin)).audit, { timeout: 10_000 }).toBe(true);
  await expect(nav.getByRole('link', { name: tOr('nav.audit', 'Audit') })).toBeVisible();
  await expect(page.getByLabel(tOr('audit.retention', 'Keep audit entries (days)'))).toBeVisible();
  await page.getByRole('tab', { name: tOr('settings.tab.features', 'Features') }).click();
  await expect(overview.locator('[data-feature-overview="audit"]')).toContainText(tOr('features.on', 'On'));
  await featureOff(admin, 'audit');
  await expect(nav.getByRole('link', { name: tOr('nav.audit', 'Audit') })).toHaveCount(0, { timeout: 10_000 });
});
