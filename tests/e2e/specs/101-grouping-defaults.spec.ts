// [grouping] 1.8.0 per-device alert grouping, acceptance tests 1-12 (docs/alert-grouping.md § Acceptance tests,
// "Defaults and off switches"): defaults on a fresh install, the grouped message and its timing, a single sensor
// waiting W, a small device unaffected, the global / device / group off switches and inheritance, the window
// override (W = 10 / W = 0), an Immediate rule, a rule delay before the window and the rule-form sentence.
//
// Lab (lib/labGrouping.ts): each test creates its own device on the killable target 127.0.0.181 (Ping, HTTP,
// TCP, TCP2 = 4 sensors) or 127.0.0.182 (Ping + HTTP = 2 sensors), and a global rule "All-…" (down, warning, up,
// delay 0) to its own webhook path + Telegram (+ email when the SMTP sink runs). Other specs' global rules are
// disabled while this spec runs.
import { expect, test } from '@playwright/test';
import { apiAs, defaultGroupId, loginViaApi, type Api, lbl } from '../lib/helpers';
import { raw } from '../lib/lab';
import { T } from '../lib/lab2b2';
import {
  IP, PORT, breakPort, checkNow, haveIptables, hooksFor, incidentHooks, incidents, kill, revive, secs, sensorHooks,
  sleep, smtpFor, statusChanges, suiteDevice, teamsChannel, teamsFor, suiteRule, suiteSetup, suiteTeardown, testCleanup, tgFor, tgText,
  waitIncident, waitStatuses, type Suite,
} from '../lib/labGrouping';

test.skip(!haveIptables(), 'iptables (root) needed for the killable lab target');

let api: Api;
let s: Suite;
let initial: any;

/** Webhook records of the device, waiting until `n` arrived (and a short quiet period for extras). */
async function waitHooks(d: { device: any }, n: number, timeout = 60_000, quietMs = 3000): Promise<any[]> {
  await expect.poll(async () => (await hooksFor(s.hook, d.device.id)).length, { timeout, message: `${n} webhook(s)` }).toBeGreaterThanOrEqual(n);
  await sleep(quietMs);
  return hooksFor(s.hook, d.device.id);
}
/** Time (epoch s) of the first status change to a problem of the device. */
async function firstProblemAt(deviceId: number): Promise<number> {
  const ch = (await statusChanges(api, deviceId)).filter((e) => e.new_status === 'down' || e.new_status === 'warning');
  return Date.parse(ch[0].time) / 1000;
}
const PAYLOAD_KEYS_17 = [
  'event', 'stage', 'after_maintenance', 'after_flapping', 'problem_since', 'event_id', 'time', 'old_status',
  'new_status', 'message', 'sensor', 'device', 'group', 'rule', 'url', 'ack_url',
];
/** 1.7.0 individual payload keys (in order; `severity` last only while alert_severity is ON). */
function expectIndividualPayload(b: any) {
  const keys = Object.keys(b).filter((k) => k !== 'severity' && k !== 'ai_note');
  expect(keys).toEqual(PAYLOAD_KEYS_17);
  expect(b).not.toHaveProperty('incident');
}

test.beforeAll(async () => {
  api = await apiAs();
  // read before anything writes the keys: a fresh install has no settings row for them
  initial ??= await api.get('/api/settings');
  s = await suiteSetup(api, 'grp101', await defaultGroupId(api));
});
test.afterEach(async () => {
  if (s) await testCleanup(s);
});
test.afterAll(async () => {
  await suiteTeardown(s);
});

test('1 default on: Notifications › Grouping › Alert grouping shows on, N 3, W 30, A 24, Wait, held events on', async ({ page }) => {
  expect(initial).toMatchObject({
    alert_grouping_enabled: true, alert_grouping_min_sensors: 3, alert_grouping_window_s: 30,
    alert_grouping_join_max_age_h: 24, alert_grouping_mode: 'wait', alert_hold_events_enabled: true,
  });
  await loginViaApi(page, undefined, '/notifications?tab=grouping');
  const card = page.getByTestId('alert-grouping-settings');
  await expect(card).toBeVisible();
  await expect(card.getByTestId('alert-grouping-enabled').getByRole('checkbox')).toBeChecked();
  await expect(card.getByTestId('alert-grouping-min-sensors')).toHaveValue('3');
  await expect(card.getByTestId('alert-grouping-window')).toHaveValue('30');
  await expect(card.getByTestId('alert-grouping-join-max-age')).toHaveValue('24');
  await expect(card.getByTestId('alert-grouping-mode').getByRole('tab', { name: 'Wait' })).toHaveAttribute('aria-selected', 'true');
  await expect(card.getByTestId('alert-hold-events').getByRole('checkbox')).toBeChecked();
  await expect(card.getByTestId('alert-grouping-upgrade-notice')).toContainText(
    'Since 1.8.0 alerts are grouped per device by default: the first message about a device with 3 or more sensors is sent 30 s after the rule delay.',
  );
  await expect(card).toContainText(
    'Every first message about a grouped device — also when only one sensor fails — is sent this many seconds after the rule\'s delay.',
  );
});

test('2+3 grouped message: one device.incident webhook, Telegram "DEVICE PROBABLY DOWN", sent W = 30 s after the first due', async () => {
  test.setTimeout(150_000);
  const d = await suiteDevice(s, { ip: IP.sw });
  const teams = await teamsChannel(api);
  await suiteRule(s, {}, [s.hookId, s.tg, ...(s.mail ? [s.mail] : []), ...(teams ? [teams] : [])]);
  const eff = (await api.get(`/api/devices/${d.device.id}`)).effective_alert_grouping;
  expect(eff).toMatchObject({ effective: true, too_few_sensors: false, grouping: { value: true, source: 'global' }, window_s: { value: 30 } });
  await kill(s, d);
  await waitStatuses(api, d.ids, 'down');
  const recs = await waitHooks(d, 1, 60_000, 6000);
  expect(sensorHooks(recs, 'problem'), 'no individual problem webhook').toEqual([]);
  const inc = incidentHooks(recs);
  expect(inc).toHaveLength(1);
  const b = inc[0].body;
  expect(b).toMatchObject({ event: 'device.incident', stage: 'incident_problem', new_status: 'down', sensor: null, rule: null, old_status: null, event_id: null });
  expect(b.incident).toMatchObject({ kind: 'probably_down', previous_kind: null, state: 'notified', sensor_count: 4, failing_count: 4, recovered_count: 0, device_sensor_count: 4, device_problem_count: 4, sensors_truncated: 0, other_problems: [] });
  expect(b.incident.sensors.map((x: any) => x.id).sort()).toEqual([...d.ids].sort());
  expect(b.incident.sensors.every((x: any) => x.status === 'down' && x.already_notified === false && x.recovered_at === null)).toBe(true);
  expect(b.message).toBe('Device probably down: 4 sensors in a problem');
  // 3: timing — W after the first sensor's failure was due (delay 0: the status change), ± one loop tick
  const first = await firstProblemAt(d.device.id);
  const dt = inc[0].time - first;
  expect(dt, `webhook ${dt.toFixed(2)} s after the first failure`).toBeGreaterThanOrEqual(29.5);
  expect(dt).toBeLessThan(33);
  // notified_at is the send time: the first engine pass at or after opened_at + W (one tick late at most)
  const sentAfter30 = secs(b.incident.opened_at, b.incident.notified_at);
  expect(sentAfter30, `notified ${sentAfter30} s after opened`).toBeGreaterThanOrEqual(30);
  expect(sentAfter30).toBeLessThan(32);
  // Telegram: one message, text and counts agree with the payload
  await expect.poll(async () => (await tgFor(d.name)).length, { timeout: 15_000 }).toBe(1);
  const tg = tgText((await tgFor(d.name))[0]);
  expect(tg.startsWith(`[NetworkMonitor] DEVICE PROBABLY DOWN: ${d.name} (4 sensors)`), tg).toBe(true);
  expect(tg).toContain('4 sensors of this device are in a problem:');
  for (const n of ['Ping', 'HTTP', 'TCP', 'TCP2']) expect(tg).toMatch(new RegExp(`• ${n} — DOWN — `));
  if (s.mail) {
    await expect.poll(async () => (await smtpFor(d.name)).length, { timeout: 15_000 }).toBe(1);
    const m = (await smtpFor(d.name))[0];
    expect(m.subject).toBe(`[NetworkMonitor] DEVICE PROBABLY DOWN: ${d.name} (4 sensors)`);
    expect(m.text ?? m.body ?? JSON.stringify(m)).toContain(`Incident: #${b.incident.id}`);
  }
  if (teams) {
    // Teams card: title = subject without the prefix, Attention, one fact per listed sensor (counts agree)
    await expect.poll(async () => (await teamsFor(d.name)).length, { timeout: 15_000 }).toBe(1);
    const card = (await teamsFor(d.name))[0].body.attachments[0].content;
    const blocks = JSON.stringify(card.body);
    expect(blocks).toContain(`DEVICE PROBABLY DOWN: ${d.name} (4 sensors)`);
    expect(blocks).toContain('4 sensors of this device are in a problem');
    expect(blocks).toContain('Attention');
    for (const n of ['Ping', 'HTTP', 'TCP', 'TCP2']) expect(blocks).toContain(`"title":"${n}"`);
    await raw(api, 'PATCH', `/api/notification-channels/${teams}`, { enabled: false });
  }
  const [row] = await incidents(api, d.device.id);
  expect(row).toMatchObject({ id: b.incident.id, state: 'notified', kind: 'probably_down', member_count: 4, failing_count: 4, accepting: true });
  await revive(s, d);
  await waitIncident(api, d.device.id, (i) => i.state === 'recovered', 45_000, 'incident recovered');
  await testCleanup(s);
});

test('4 single sensor waits: only HTTP breaks -> one individual webhook 30 s after it was due, no incident message', async () => {
  test.setTimeout(120_000);
  const d = await suiteDevice(s, { ip: IP.sw });
  await suiteRule(s);
  breakPort(d.ip, PORT.http);
  await checkNow(api, [d.s.http.id]);
  await waitStatuses(api, [d.s.http.id], 'down');
  // while held: the incident is collecting, the sensor shows the window hold
  await expect
    .poll(async () => (await api.get(`/api/sensors/${d.s.http.id}`)).pending_notification, { timeout: 10_000 })
    .toMatchObject({ reason: 'grouping_window', next: 'send' });
  const recs = await waitHooks(d, 1, 60_000, 5000);
  expect(incidentHooks(recs)).toEqual([]);
  expect(recs).toHaveLength(1);
  const b = recs[0].body;
  expectIndividualPayload(b);
  expect(b).toMatchObject({ event: 'sensor.status_changed', stage: 'problem', new_status: 'down' });
  expect(b.sensor.id).toBe(d.s.http.id);
  const dt = recs[0].time - (await firstProblemAt(d.device.id));
  expect(dt, `${dt.toFixed(2)} s`).toBeGreaterThanOrEqual(29.5);
  expect(dt).toBeLessThan(33);
  const [inc] = await incidents(api, d.device.id);
  expect(inc).toMatchObject({ state: 'released', close_reason: 'below_threshold' });
  await testCleanup(s);
});

test('5 small device unaffected: 2 sensors < N -> two individual webhooks without the 30 s wait', async () => {
  const d = await suiteDevice(s, { ip: IP.two, sensors: ['ping', 'http'], name: `lab-two-${Date.now().toString(36)}` });
  await suiteRule(s);
  expect((await api.get(`/api/devices/${d.device.id}`)).effective_alert_grouping).toMatchObject({ too_few_sensors: true, effective: false });
  await kill(s, d);
  const recs = await waitHooks(d, 2, 20_000);
  expect(recs).toHaveLength(2);
  const first = await firstProblemAt(d.device.id);
  for (const r of recs) {
    expectIndividualPayload(r.body);
    expect(r.body.stage).toBe('problem');
    expect(r.time - first).toBeLessThan(5);
  }
  expect(await incidents(api, d.device.id)).toEqual([]);
  await testCleanup(s);
});

test('6 global off (Settings UI): individual webhooks at once, no incident key, no 30 s wait', async ({ page }) => {
  await loginViaApi(page, undefined, '/notifications?tab=grouping');
  const card = page.getByTestId('alert-grouping-settings');
  await card.getByTestId('alert-grouping-enabled').getByRole('checkbox').uncheck();
  await card.getByTestId('alert-grouping-save').click();
  await expect.poll(async () => (await api.get('/api/settings')).alert_grouping_enabled).toBe(false);
  const d = await suiteDevice(s, { ip: IP.sw });
  await suiteRule(s);
  expect((await api.get(`/api/devices/${d.device.id}`)).effective_alert_grouping).toMatchObject({ grouping: { value: false, source: 'global' }, effective: false });
  await kill(s, d);
  const recs = await waitHooks(d, 4, 20_000);
  expect(recs).toHaveLength(4);
  const first = await firstProblemAt(d.device.id);
  for (const r of recs) {
    expectIndividualPayload(r.body);
    expect(r.time - first).toBeLessThan(5);
  }
  expect(new Set(recs.map((r) => r.body.sensor.id))).toEqual(new Set(d.ids));
  expect(await incidents(api, d.device.id)).toEqual([]);
  // the Telegram texts are the individual ones (one per sensor)
  await expect.poll(async () => (await tgFor(d.name)).length, { timeout: 15_000 }).toBe(4);
  for (const m of await tgFor(d.name)) expect(tgText(m)).toMatch(new RegExp(`^\\[NetworkMonitor\\] DOWN: ${d.name} / `));
  await testCleanup(s);
});

test('7 device off (device form): individual webhooks at once', async ({ page }) => {
  const d = await suiteDevice(s, { ip: IP.sw });
  await suiteRule(s);
  await loginViaApi(page, undefined, `/devices/${d.device.id}`);
  // [rel-1.8.0] nothing overridden on the device: the card is one line (state + where it is inherited from),
  // every option one click away; the open / closed state is not stored (a reload starts collapsed again)
  const card = page.getByTestId('grouping-card');
  await expect(card).toHaveAttribute('data-collapsed', 'true');
  await expect(page.getByTestId('grouping-card-summary')).toHaveText(/^Alerts of this device are grouped · inherited from .*Notifications › Grouping$/);
  await expect(card.getByTestId('grouping-card-min_sensors')).toHaveCount(0);
  await page.getByTestId('grouping-card-expand').click();
  await expect(page.getByTestId('grouping-card-expand')).toHaveAttribute('aria-expanded', 'true');
  for (const k of ['grouping', 'min_sensors', 'window_s', 'join_max_age_h']) await expect(page.getByTestId(`grouping-card-${k}`)).toBeVisible();
  await expect(page.getByTestId('grouping-card-grouping')).toContainText('global setting');
  await page.reload();
  await expect(page.getByTestId('grouping-card')).toHaveAttribute('data-collapsed', 'true');
  await page.getByTestId('grouping-card-edit').click();
  const dlg = page.getByRole('dialog');
  const ov = dlg.getByTestId('grouping-override');
  await expect(ov).toContainText('inherited from Settings (On)');
  await ov.getByTestId('grouping-override-mode').selectOption('off');
  await dlg.getByRole('button', { name: 'Save' }).click();
  await expect(dlg).toBeHidden();
  const dev = await api.get(`/api/devices/${d.device.id}`);
  expect(dev.alert_grouping).toMatchObject({ grouping: 'off' });
  expect(dev.effective_alert_grouping).toMatchObject({ grouping: { value: false, source: 'device' }, effective: false });
  await expect(page.getByTestId('grouping-card')).toContainText('Not grouped: one message per sensor');
  // an own value on the device: the card shows every row, without the collapse control
  await expect(page.getByTestId('grouping-card-grouping')).toContainText('set on this device');
  await expect(page.getByTestId('grouping-card-expand')).toHaveCount(0);
  await kill(s, d);
  const recs = await waitHooks(d, 4, 20_000);
  expect(recs).toHaveLength(4);
  const first = await firstProblemAt(d.device.id);
  for (const r of recs) {
    expectIndividualPayload(r.body);
    expect(r.time - first).toBeLessThan(5);
  }
  expect(await incidents(api, d.device.id)).toEqual([]);
  await testCleanup(s);
});

test('8 group inheritance: group N = 2 -> device form "inherited from <group> (2)" -> lab-two grouped with 2 sensors', async ({ page }) => {
  test.setTimeout(120_000);
  const gname = `qa-grp8-${Date.now().toString(36)}`;
  const g = await api.post('/api/groups', { name: gname, parent_id: null, alert_grouping: { min_sensors: 2, window_s: 10 } });
  try {
    const d = await suiteDevice(s, { ip: IP.two, sensors: ['ping', 'http'], group_id: g.id, name: `lab-two-${Date.now().toString(36)}` });
    await suiteRule(s);
    const eff = (await api.get(`/api/devices/${d.device.id}`)).effective_alert_grouping;
    expect(eff).toMatchObject({ min_sensors: { value: 2, source: 'group', source_id: g.id, source_name: gname }, effective: true });
    await loginViaApi(page, undefined, `/devices/${d.device.id}`);
    await page.getByRole('button', { name: 'Edit', exact: true }).first().click();
    const dlg = page.getByRole('dialog');
    const ov = dlg.getByTestId('grouping-override');
    await expect(ov).toContainText(`Minimum failing sensors (2–50)`);
    // the name is wrapped in Unicode isolates (U+2068 … U+2069) for RTL safety
    await expect(ov).toContainText(`inherited from \u2068${gname}\u2069 (2)`);
    await dlg.getByRole('button', { name: 'Cancel' }).click();
    await kill(s, d);
    const recs = await waitHooks(d, 1, 40_000);
    expect(sensorHooks(recs)).toEqual([]);
    const [inc] = incidentHooks(recs);
    expect(inc.body.stage).toBe('incident_problem');
    expect(inc.body.incident.sensors.map((x: any) => x.id).sort()).toEqual([...d.ids].sort());
    expect(inc.body.incident.sensor_count).toBe(2);
    await testCleanup(s);
  } finally {
    await raw(api, 'DELETE', `/api/groups/${g.id}`);
  }
});

test('9 device On under an Off group -> grouped', async () => {
  test.setTimeout(120_000);
  const g = await api.post('/api/groups', { name: `qa-grp9-${Date.now().toString(36)}`, parent_id: null, alert_grouping: { grouping: 'off' } });
  try {
    const d = await suiteDevice(s, { ip: IP.sw, group_id: g.id, grouping: { grouping: 'on', window_s: 15 } });
    await suiteRule(s);
    expect((await api.get(`/api/devices/${d.device.id}`)).effective_alert_grouping).toMatchObject({ grouping: { value: true, source: 'device' }, effective: true });
    await kill(s, d);
    const recs = await waitHooks(d, 1, 40_000);
    expect(sensorHooks(recs)).toEqual([]);
    expect(incidentHooks(recs, 'incident_problem')).toHaveLength(1);
    await testCleanup(s);
  } finally {
    await raw(api, 'DELETE', `/api/groups/${g.id}`);
  }
});

test('10 window configurable: device W = 10 -> grouped 10 s after the first due; W = 0 -> each sensor at once', async () => {
  test.setTimeout(150_000);
  const d = await suiteDevice(s, { ip: IP.sw, grouping: { window_s: 10 } });
  await suiteRule(s);
  await kill(s, d);
  const recs = await waitHooks(d, 1, 40_000);
  const [inc] = incidentHooks(recs);
  expect(inc.body.stage).toBe('incident_problem');
  const dt = inc.time - (await firstProblemAt(d.device.id));
  expect(dt, `${dt.toFixed(2)} s`).toBeGreaterThanOrEqual(9.5);
  expect(dt).toBeLessThan(13);
  // notified_at is the send time: the first engine pass at or after opened_at + W (one tick late at most)
  const sentAfter10 = secs(inc.body.incident.opened_at, inc.body.incident.notified_at);
  expect(sentAfter10, `notified ${sentAfter10} s after opened`).toBeGreaterThanOrEqual(10);
  expect(sentAfter10).toBeLessThan(12);
  await testCleanup(s);

  // W = 0: sensors failing in different passes -> individual messages at their due time, no incident row
  const z = await suiteDevice(s, { ip: IP.sw, grouping: { window_s: 0 } });
  await suiteRule(s);
  const sent: number[] = [];
  for (const k of ['http', 'tcp', 'tcp2'] as const) {
    breakPort(z.ip, PORT[k]);
    await checkNow(api, [z.s[k].id]);
    await waitStatuses(api, [z.s[k].id], 'down');
    sent.push(z.s[k].id);
    await sleep(2500);
  }
  const zr = await waitHooks(z, 3, 20_000);
  expect(incidentHooks(zr)).toEqual([]);
  expect(zr.map((r) => r.body.sensor.id).sort()).toEqual(sent.sort());
  const ch = await statusChanges(api, z.device.id);
  for (const r of zr) {
    const at = Date.parse(ch.find((e) => e.sensor_id === r.body.sensor.id && e.new_status === 'down').time) / 1000;
    expect(r.time - at, 'no wait with W = 0').toBeLessThan(4);
    expectIndividualPayload(r.body);
  }
  expect(await incidents(api, z.device.id)).toEqual([]);
  await testCleanup(s);
});

test('11 Immediate rule: first sensor individually at once, then one incident_summary with already_notified', async () => {
  test.setTimeout(120_000);
  const d = await suiteDevice(s, { ip: IP.sw, grouping: { window_s: 15 } });
  const r = await suiteRule(s, { grouping_mode: 'immediate' });
  expect(r.grouping_mode).toBe('immediate');
  await kill(s, d);
  const recs = await waitHooks(d, 2, 40_000);
  const ind = sensorHooks(recs, 'problem');
  expect(ind, 'exactly one immediate individual alert').toHaveLength(1);
  const first = await firstProblemAt(d.device.id);
  expect(ind[0].time - first).toBeLessThan(4);
  const sum = incidentHooks(recs);
  expect(sum).toHaveLength(1);
  expect(sum[0].body.stage).toBe('incident_summary');
  const already = sum[0].body.incident.sensors.filter((x: any) => x.already_notified);
  expect(already.map((x: any) => x.id)).toEqual([ind[0].body.sensor.id]);
  expect(sum[0].body.incident.sensors).toHaveLength(4);
  await expect.poll(async () => (await tgFor(d.name)).length, { timeout: 15_000 }).toBe(2);
  const tgSum = (await tgFor(d.name)).map(tgText).find((x) => x.includes('SUMMARY'))!;
  expect(tgSum.startsWith(`[NetworkMonitor] SUMMARY DEVICE PROBABLY DOWN: ${d.name} (4 sensors)`), tgSum).toBe(true);
  expect(tgSum).toContain('(already notified)');
  await testCleanup(s);
});

test('12 rule delay before the window: message at delay + W; rule form "after 90 s (delay 60 s + window 30 s)"', async ({ page }) => {
  test.setTimeout(150_000);
  // the form sentence with the global window (30 s) and a 60 s delay
  await loginViaApi(page, undefined, '/notifications?tab=rules');
  await page.getByRole('button', { name: 'Add rule' }).first().click();
  const dlg = page.getByRole('dialog');
  await dlg.getByLabel(lbl('Delay (s)')).fill('60');
  await expect(dlg.getByTestId('rule-grouping-sentence')).toContainText('First message about a device: after 90 s (delay 60 s + window 30 s)');
  await expect(dlg.getByTestId('rule-grouping-mode')).toHaveValue('');
  await expect(dlg.getByTestId('rule-grouping-mode').locator('option').first()).toHaveText('Default (global: Wait)');
  await dlg.getByTestId('rule-grouping-mode').selectOption('immediate');
  await expect(dlg.getByTestId('rule-grouping-sentence')).toContainText('First alert: after the delay (60 s) as before');
  await dlg.getByRole('button', { name: 'Cancel' }).click();
  // live, shortened (delay 20 s, device W 10 s): the grouped message 30 s after the failure
  const d = await suiteDevice(s, { ip: IP.sw, grouping: { window_s: 10 } });
  await suiteRule(s, { delay_s: 20 });
  await kill(s, d);
  await waitStatuses(api, d.ids, 'down');
  let p: any = null;
  await expect
    .poll(async () => (p = (await api.get(`/api/sensors/${d.s.ping.id}`)).pending_notification), { timeout: 10_000 })
    .toMatchObject({ reason: 'rule_delay', next: 'grouping_window' });
  expect(secs(p.until, p.expected_send_at)).toBe(10);
  const recs = await waitHooks(d, 1, 60_000);
  const [inc] = incidentHooks(recs);
  expect(inc.body.stage).toBe('incident_problem');
  const dt = inc.time - (await firstProblemAt(d.device.id));
  expect(dt, `${dt.toFixed(2)} s`).toBeGreaterThanOrEqual(29.5);
  expect(dt).toBeLessThan(33);
  await testCleanup(s);
});
