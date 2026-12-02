// [grouping] 1.8.0 acceptance tests 41-45 (docs/alert-grouping.md § "Permissions, languages, restart, upgrade"):
// a backend restart inside the collection window (exactly one grouped message), a restart during a rule-delay hold
// (indicator and send time unchanged), the upgrade from migration 0022 (release 1.7.0) with a problem already notified individually
// and others waiting for their delay (docs/production.md "[1.8.0] Upgrade and rollback"), a schema downgrade
// during a window (held rows released, nothing lost), and the ungrouped webhook payload shape of 1.7.0.
//
// Upgrade / downgrade use "$BACKEND_RESTART --to 0022" (tests/e2e/run.sh): the server stops, `netmon migrate --to
// 0022` runs the downgrades of 0024 and 0023, and the restart upgrades to the head again as an operator's upgrade does. What an
// OLDER RELEASE does with the downgraded database cannot run here (the harness has one release); that part was
// checked outside E2E with the 1.7.0 code (release integration upgrade / rollback script).
import { expect, test } from '@playwright/test';
import { spawnSync } from 'node:child_process';
import { apiAs, defaultGroupId, loginViaApi, type Api } from '../lib/helpers';
import { BACKEND_RESTART, canRestartBackend } from '../lib/lab2b';
import {
  IP, PORT, breakPort, checkNow, haveIptables, hooksFor, incidentHooks, incidents, kill, killPing, reviveHost, secs,
  sensorHooks, sleep, statusChanges, suiteDevice, suiteRule, suiteSetup, suiteTeardown, testCleanup, waitStatuses,
  type LabDevice, type Suite,
} from '../lib/labGrouping';

test.skip(!haveIptables(), 'iptables (root) needed for the killable lab target');
test.skip(!canRestartBackend(), 'BACKEND_RESTART not set (like spec 20/22)');

let api: Api;
let s: Suite;

test.beforeAll(async () => {
  api = await apiAs();
  s = await suiteSetup(api, 'grp108', await defaultGroupId(api));
});
test.afterEach(async () => {
  if (s) await testCleanup(s);
});
test.afterAll(async () => {
  await suiteTeardown(s);
});

function restart(...args: string[]) {
  const r = spawnSync('bash', [BACKEND_RESTART, ...args], { encoding: 'utf8', timeout: 120_000 });
  if (r.status !== 0) throw new Error(`backend restart ${args.join(' ')} failed: ${r.status} ${r.stdout} ${r.stderr}`);
}
async function relogin() {
  api = await apiAs();
  s.api = api;
}
async function waitHooks(d: LabDevice, n: number, timeout = 60_000, quietMs = 3000): Promise<any[]> {
  await expect.poll(async () => (await hooksFor(s.hook, d.device.id)).length, { timeout, message: `${n} webhook(s)` }).toBeGreaterThanOrEqual(n);
  await sleep(quietMs);
  return hooksFor(s.hook, d.device.id);
}
const KEYS_17 = ['event', 'stage', 'after_maintenance', 'after_flapping', 'problem_since', 'event_id', 'time', 'old_status', 'new_status', 'message', 'sensor', 'device', 'group', 'rule', 'url', 'ack_url'];

test('41 restart mid-window: kill, restart within W -> exactly one grouped message after the restart', async () => {
  test.setTimeout(150_000);
  const d = await suiteDevice(s, { ip: IP.sw, grouping: { window_s: 25 } });
  await suiteRule(s);
  await kill(s, d);
  await waitStatuses(api, d.ids, 'down');
  let inc: any = null;
  await expect.poll(async () => (inc = (await incidents(api, d.device.id))[0] ?? null)?.state ?? null, { timeout: 10_000 }).toMatch(/^(open|growing)$/);
  const decideAt = Date.parse(inc.decide_at) / 1000;
  restart();
  await relogin();
  expect(Date.now() / 1000, 'restarted inside the window').toBeLessThan(decideAt);
  const recs = await waitHooks(d, 1, 60_000, 8000);
  expect(recs).toHaveLength(1);
  expect(recs[0].body).toMatchObject({ event: 'device.incident', stage: 'incident_problem' });
  expect(recs[0].body.incident.id).toBe(inc.id);
  expect(recs[0].body.incident.sensors).toHaveLength(4);
  expect(recs[0].time - decideAt, 'at the persisted decide_at').toBeLessThan(4);
  expect(recs[0].time - decideAt).toBeGreaterThan(-0.5);
});

test('42 restart during a rule-delay hold: indicator and send time unchanged', async ({ page }) => {
  test.setTimeout(150_000);
  const d = await suiteDevice(s, { ip: IP.sw, grouping: { window_s: 10 } });
  await suiteRule(s, { delay_s: 30 });
  breakPort(d.ip, PORT.http);
  await checkNow(api, [d.s.http.id]);
  await waitStatuses(api, [d.s.http.id], 'down');
  let before: any = null;
  await expect.poll(async () => (before = (await api.get(`/api/sensors/${d.s.http.id}`)).pending_notification)?.reason ?? null, { timeout: 10_000 }).toBe('rule_delay');
  restart();
  await relogin();
  const after = (await api.get(`/api/sensors/${d.s.http.id}`)).pending_notification;
  expect(after).toMatchObject({ reason: 'rule_delay', since: before.since, until: before.until, expected_send_at: before.expected_send_at, next: 'grouping_window' });
  await loginViaApi(page, undefined, `/devices/${d.device.id}`);
  await expect(page.getByTestId('pending-notification').first()).toContainText('Notification held (rule delay) — will be sent in');
  const recs = await waitHooks(d, 1, 60_000, 1000);
  expect(recs[0].body).toMatchObject({ event: 'sensor.status_changed', stage: 'problem' });
  expect(Math.abs(recs[0].time - Date.parse(before.expected_send_at) / 1000), 'sent at the estimated time').toBeLessThan(3);
});

test('43 upgrade from 0022 (1.7.0): an already notified problem finishes individually, waiting rows are grouped; grouping on without settings rows', async () => {
  test.setTimeout(240_000);
  // "1.7.0" behaviour before the upgrade: the device sends individually (override off; the column is dropped by
  // the downgrade, so after the upgrade the device inherits the code default: on)
  const d = await suiteDevice(s, { ip: IP.sw, grouping: { grouping: 'off' } });
  const ping = await api.post('/api/alert-rules', { name: `qa43-ping-${Date.now().toString(36)}`, sensor_id: d.s.ping.id, on_statuses: ['down', 'up'], delay_s: 0, enabled: true, channel_ids: [s.hookId] });
  s.rules.push(ping);
  for (const k of ['http', 'tcp', 'tcp2'] as const) {
    s.rules.push(await api.post('/api/alert-rules', { name: `qa43-${k}-${Date.now().toString(36)}`, sensor_id: d.s[k].id, on_statuses: ['down', 'up'], delay_s: 75, enabled: true, channel_ids: [s.hookId] }));
  }
  killPing(d.ip);
  await checkNow(api, [d.s.ping.id]);
  const notified = await waitHooks(d, 1, 20_000, 1000);
  expect(notified[0].body).toMatchObject({ event: 'sensor.status_changed', stage: 'problem', sensor: { id: d.s.ping.id } });
  for (const k of ['http', 'tcp', 'tcp2'] as const) breakPort(d.ip, PORT[k]);
  await checkNow(api, [d.s.http.id, d.s.tcp.id, d.s.tcp2.id]);
  await waitStatuses(api, d.ids, 'down');
  const failedAt = Date.now() / 1000;
  // the upgrade: down to 1.7.0's head (0022), then the start migrates to the 1.8.0 head again
  restart('--to', '0022');
  await relogin();
  const st = await api.get('/api/settings');
  expect(st).toMatchObject({ alert_grouping_enabled: true, alert_grouping_min_sensors: 3, alert_grouping_window_s: 30, alert_grouping_join_max_age_h: 24, alert_grouping_mode: 'wait', alert_hold_events_enabled: true });
  const dev = await api.get(`/api/devices/${d.device.id}`);
  expect(dev.alert_grouping).toMatchObject({ grouping: 'inherit', min_sensors: null, window_s: null, join_max_age_h: null });
  expect(dev.effective_alert_grouping).toMatchObject({ effective: true, grouping: { value: true, source: 'global' } });
  expect((await api.get('/api/alert-rules?page_size=500')).items.filter((r: any) => r.name.startsWith('qa43-')).every((r: any) => r.grouping_mode === null)).toBe(true);
  // the waiting rows: due after their 75 s delay, held for W (30 s), grouped (3 >= N; Ping is not a member)
  const recs = await waitHooks(d, 2, 150_000, 5000);
  expect(recs).toHaveLength(2);
  const g = recs[1].body;
  expect(g).toMatchObject({ event: 'device.incident', stage: 'incident_problem' });
  expect(g.incident.sensors.map((x: any) => x.id).sort()).toEqual([d.s.http.id, d.s.tcp.id, d.s.tcp2.id].sort());
  expect(g.incident.other_problems.map((x: any) => x.id)).toEqual([d.s.ping.id]);
  expect(recs[1].time - failedAt).toBeGreaterThanOrEqual(75 + 30 - 3);
  // recovery: Ping individually (it was notified before the upgrade), the others in the incident's final message
  reviveHost(d.ip);
  for (const k of ['http', 'tcp', 'tcp2'] as const) spawnSync('iptables', ['-w', '-D', 'OUTPUT', '-d', d.ip, '-p', 'tcp', '--dport', String(PORT[k]), '-m', 'comment', '--comment', 'netmon-e2e-grp', '-j', 'REJECT', '--reject-with', 'tcp-reset']);
  await checkNow(api, d);
  await waitStatuses(api, d.ids, 'up');
  const upAt = Date.now() / 1000;
  // Ping's rule has no delay: its individual recovery at once; the others' rules delay 75 s, also the recovery
  const fin = await waitHooks(d, 4, 120_000, 8000);
  const rest = fin.slice(2);
  test.info().annotations.push({ type: 'timeline', description: rest.map((r) => `${r.body.stage} +${(r.time - upAt).toFixed(1)} s`).join('; ') });
  expect(sensorHooks(rest, 'recovery').map((r) => r.body.sensor.id)).toEqual([d.s.ping.id]);
  const fr = incidentHooks(rest, 'incident_recovery');
  expect(fr).toHaveLength(1);
  expect(rest).toHaveLength(2);
  expect(fr[0].time - upAt, 'the final after the members\' recovery delay (75 s)').toBeGreaterThanOrEqual(73);
});

test('44 downgrade during a window: held rows are released by the downgrade (nothing lost)', async () => {
  test.setTimeout(180_000);
  const d = await suiteDevice(s, { ip: IP.sw });
  await suiteRule(s, {}, [s.hookId]);
  await kill(s, d);
  await waitStatuses(api, d.ids, 'down');
  let inc: any = null;
  await expect.poll(async () => (inc = (await incidents(api, d.device.id))[0] ?? null)?.state ?? null, { timeout: 10_000 }).toMatch(/^(open|growing)$/);
  restart('--to', '0022');
  await relogin();
  // after the re-upgrade the released rows (due_at = now) go through grouping again: one problem message
  const recs = await waitHooks(d, 1, 90_000, 8000);
  const covered = new Set<number>();
  for (const r of recs) {
    if (r.body.event === 'device.incident') for (const x of r.body.incident.sensors) covered.add(x.id);
    else covered.add(r.body.sensor.id);
  }
  expect([...covered].sort(), 'every held sensor announced').toEqual([...d.ids].sort());
  expect(recs.filter((r) => r.body.stage === 'incident_problem' || r.body.stage === 'problem').length).toBeLessThanOrEqual(4);
  expect(incidentHooks(recs).length + sensorHooks(recs).length).toBe(recs.length);
});

test('45 webhook compatibility: an ungrouped webhook has exactly the 1.7.0 shape (keys and nested keys in order)', async () => {
  test.setTimeout(120_000);
  const d = await suiteDevice(s, { ip: IP.sw, grouping: { window_s: 5 } });
  const r = await suiteRule(s, {}, [s.hookId]);
  breakPort(d.ip, PORT.http);
  await checkNow(api, [d.s.http.id]);
  const recs = await waitHooks(d, 1, 30_000);
  const b = recs[0].body;
  const keys = Object.keys(b).filter((k) => k !== 'severity');
  expect(keys).toEqual(KEYS_17);
  expect(Object.keys(b.sensor)).toEqual(['id', 'name', 'type']);
  expect(Object.keys(b.device)).toEqual(['id', 'name', 'host']);
  expect(Object.keys(b.group)).toEqual(['id', 'name']);
  expect(Object.keys(b.rule)).toEqual(['id', 'name']);
  const ch = (await statusChanges(api, d.device.id)).find((e) => e.sensor_id === d.s.http.id && e.new_status === 'down');
  expect(b).toMatchObject({
    event: 'sensor.status_changed', stage: 'problem', after_maintenance: false, after_flapping: false, event_id: ch.id,
    old_status: 'up', new_status: 'down', sensor: { id: d.s.http.id, name: 'HTTP', type: 'http' },
    device: { id: d.device.id, name: d.name, host: d.ip }, rule: { id: r.id, name: r.name }, ack_url: null,
  });
  expect(secs(b.problem_since, ch.time)).toBe(0);
  expect(recs[0].headers['Content-Type'] ?? recs[0].headers['content-type']).toBe('application/json');
});
