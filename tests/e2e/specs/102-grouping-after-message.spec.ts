// [grouping] 1.8.0 acceptance tests 13-16 (docs/alert-grouping.md § "After the grouped message"): a later failure
// joins silently (alert_grouped line on the events page), the silent-join age limit (A = 1 h, test clock + 61 min:
// a new failure gets its own message, the first incident "no longer accepts new sensors"), exactly one update
// "the device no longer answers at all" when ping fails after a "multiple problems" message (never a second one),
// and no update while the incident is acknowledged.
import { expect, test } from '@playwright/test';
import { apiAs, defaultGroupId, loginViaApi, type Api } from '../lib/helpers';
import { setClock } from '../lib/lab2b';
import {
  IP, PORT, breakPort, checkNow, haveIptables, hooksFor, incidentDetail, incidentHooks, incidents, killPing, revivePing,
  sensorHooks, sleep, suiteDevice, suiteRule, suiteSetup, suiteTeardown, testCleanup, tgFor, tgText, waitIncident,
  waitStatuses, type LabDevice, type Suite,
} from '../lib/labGrouping';

test.skip(!haveIptables(), 'iptables (root) needed for the killable lab target');

let api: Api;
let s: Suite;

test.beforeAll(async () => {
  api = await apiAs();
  s = await suiteSetup(api, 'grp102', await defaultGroupId(api));
});
test.afterEach(async () => {
  if (s) await testCleanup(s);
});
test.afterAll(async () => {
  await suiteTeardown(s);
});

async function waitHooks(d: LabDevice, n: number, timeout = 60_000, quietMs = 3000): Promise<any[]> {
  await expect.poll(async () => (await hooksFor(s.hook, d.device.id)).length, { timeout, message: `${n} webhook(s)` }).toBeGreaterThanOrEqual(n);
  await sleep(quietMs);
  return hooksFor(s.hook, d.device.id);
}
/** Ping, HTTP and TCP fail (the host stops answering ICMP, two services refuse); TCP2 stays up. */
async function failThree(d: LabDevice) {
  killPing(d.ip);
  breakPort(d.ip, PORT.http);
  breakPort(d.ip, PORT.tcp);
  await checkNow(api, [d.s.ping.id, d.s.http.id, d.s.tcp.id]);
  await waitStatuses(api, [d.s.ping.id, d.s.http.id, d.s.tcp.id], 'down');
}
/** HTTP, TCP and TCP2 refuse connections while the host still answers ping. */
async function failServices(d: LabDevice) {
  for (const k of ['http', 'tcp', 'tcp2'] as const) breakPort(d.ip, PORT[k]);
  await checkNow(api, [d.s.http.id, d.s.tcp.id, d.s.tcp2.id]);
  await waitStatuses(api, [d.s.http.id, d.s.tcp.id, d.s.tcp2.id], 'down');
}

test('13 silent join: TCP2 fails after the grouped message -> no webhook; events page "Grouped into device incident #…"', async ({ page }) => {
  test.setTimeout(120_000);
  const d = await suiteDevice(s, { ip: IP.sw, grouping: { window_s: 10 } });
  await suiteRule(s);
  await failThree(d);
  const recs = await waitHooks(d, 1, 40_000);
  const [p] = incidentHooks(recs, 'incident_problem');
  const id = p.body.incident.id;
  expect(p.body.incident.sensors).toHaveLength(3);
  breakPort(d.ip, PORT.tcp2);
  await checkNow(api, [d.s.tcp2.id]);
  await waitStatuses(api, [d.s.tcp2.id], 'down');
  await sleep(15_000); // longer than W: nothing is sent for the joiner
  expect(await hooksFor(s.hook, d.device.id)).toHaveLength(1);
  expect((await tgFor(d.name)).length).toBe(1);
  const det = await incidentDetail(api, id);
  const tcp2 = det.members.find((m: any) => m.sensor_id === d.s.tcp2.id);
  expect(tcp2).toMatchObject({ role: 'joined', problem_status: 'down' });
  expect(det.member_count).toBe(4);
  const grouped = (await api.get(`/api/events?sensor_id=${d.s.tcp2.id}&kind=alert_grouped&noise=include`)).items;
  expect(grouped).toHaveLength(1);
  expect(grouped[0]).toMatchObject({ incident_id: id, new_status: 'down' });
  expect(grouped[0].message).toMatch(new RegExp(`^Grouped into device incident #${id}: no separate notification \\(rule "All-`));
  await loginViaApi(page, undefined, `/events?sensor_id=${d.s.tcp2.id}`);
  await expect(page.getByText(`Grouped into device incident #${id}: no separate notification`).first()).toBeVisible();
  await expect(page.getByTestId('grouping-kind-tag').filter({ hasText: 'Grouped alert' }).first()).toBeVisible();
  // the sensor page says it is covered by the incident
  await page.goto(`/sensors/${d.s.tcp2.id}`);
  await expect(page.getByTestId('sensor-incident').first()).toContainText(`Covered by device incident #${id}`);
});

test('14 join age limit: A = 1 h, clock + 61 min, a new failure -> its own message; first incident no longer accepts', async ({ page }) => {
  test.setTimeout(150_000);
  const d = await suiteDevice(s, { ip: IP.sw, grouping: { window_s: 10, join_max_age_h: 1 } });
  await suiteRule(s);
  await failThree(d);
  const recs = await waitHooks(d, 1, 40_000);
  const first = incidentHooks(recs, 'incident_problem')[0].body.incident;
  expect((await incidentDetail(api, first.id)).joins_until).not.toBeNull();
  await setClock(api, 61 * 60);
  breakPort(d.ip, PORT.tcp2);
  await checkNow(api, [d.s.tcp2.id]);
  await waitStatuses(api, [d.s.tcp2.id], 'down');
  const after = await waitHooks(d, 2, 40_000);
  const ind = sensorHooks(after, 'problem');
  expect(ind, 'TCP2 individually (1 < N)').toHaveLength(1);
  expect(ind[0].body.sensor.id).toBe(d.s.tcp2.id);
  expect(incidentHooks(after)).toHaveLength(1);
  const all = await incidents(api, d.device.id);
  expect(all).toHaveLength(2);
  const old = all.find((i) => i.id === first.id)!;
  const neu = all.find((i) => i.id !== first.id)!;
  expect(old).toMatchObject({ state: 'notified', accepting: false, joins_until: null });
  expect(neu).toMatchObject({ state: 'released', close_reason: 'below_threshold' });
  expect(neu.id).toBeGreaterThan(old.id);
  // incidents page: two incidents of this device; the first "no longer accepts new sensors"
  await loginViaApi(page, undefined, `/device-incidents?device_id=${d.device.id}`);
  await expect(page.getByTestId('incident-link')).toHaveCount(2);
  await page.getByTestId('incident-link').filter({ hasText: `#${old.id}` }).click();
  await expect(page.getByTestId('incident-joins')).toHaveText('no longer accepts new sensors');
});

test('15 update once: "multiple problems", then ping fails -> exactly one incident_update; ping flaps -> no second', async () => {
  test.setTimeout(150_000);
  const d = await suiteDevice(s, { ip: IP.sw, grouping: { window_s: 10 } });
  await suiteRule(s);
  await failServices(d);
  const recs = await waitHooks(d, 1, 40_000);
  const [p] = incidentHooks(recs, 'incident_problem');
  expect(p.body.incident.kind).toBe('multiple_problems');
  expect(p.body.message).toBe('Multiple problems: 3 sensors in a problem');
  await expect.poll(async () => (await tgFor(d.name)).length, { timeout: 15_000 }).toBe(1);
  expect(tgText((await tgFor(d.name))[0]).startsWith(`[NetworkMonitor] MULTIPLE PROBLEMS: ${d.name} (3 sensors)`)).toBe(true);
  // the ping sensor fails: one update after its due time + W
  killPing(d.ip);
  await checkNow(api, [d.s.ping.id]);
  await waitStatuses(api, [d.s.ping.id], 'down');
  const pingDown = Date.now() / 1000;
  const r2 = await waitHooks(d, 2, 40_000);
  const upd = incidentHooks(r2, 'incident_update');
  expect(upd).toHaveLength(1);
  const u = upd[0].body;
  expect(u.incident).toMatchObject({ id: p.body.incident.id, kind: 'probably_down', previous_kind: 'multiple_problems', sensor_count: 4, failing_count: 4 });
  expect(u.incident.sensors.map((x: any) => x.id).sort()).toEqual([...d.ids].sort());
  expect(u.message).toBe('Update: device probably down, it no longer answers at all: 4 sensors in a problem');
  expect(upd[0].time - pingDown).toBeGreaterThanOrEqual(8.5);
  await expect.poll(async () => (await tgFor(d.name)).length, { timeout: 15_000 }).toBe(2);
  const tu = tgText((await tgFor(d.name))[1]);
  expect(tu.startsWith(`[NetworkMonitor] UPDATE DEVICE PROBABLY DOWN: ${d.name} (4 sensors)`), tu).toBe(true);
  expect(tu).toContain('The device no longer answers at all (Ping is down).');
  expect(tu).toContain('4 sensors of this device are in a problem:');
  // ping answers briefly, then fails again: no second update
  revivePing(d.ip);
  await checkNow(api, [d.s.ping.id]);
  await waitStatuses(api, [d.s.ping.id], 'up');
  killPing(d.ip);
  await checkNow(api, [d.s.ping.id]);
  await waitStatuses(api, [d.s.ping.id], 'down');
  await sleep(15_000);
  expect(incidentHooks(await hooksFor(s.hook, d.device.id), 'incident_update')).toHaveLength(1);
  expect(sensorHooks(await hooksFor(s.hook, d.device.id))).toEqual([]);
  const [row] = await incidents(api, d.device.id);
  expect(row.update_sent_at).not.toBeNull();
});

test('16 update suppressed by acknowledge: incident acknowledged before ping fails -> no update', async () => {
  test.setTimeout(120_000);
  const d = await suiteDevice(s, { ip: IP.sw, grouping: { window_s: 10 } });
  await suiteRule(s);
  await failServices(d);
  const recs = await waitHooks(d, 1, 40_000);
  const id = incidentHooks(recs, 'incident_problem')[0].body.incident.id;
  const acked = await api.post(`/api/device-incidents/${id}/acknowledge`, { comment: 'qa16 power work' });
  expect(acked.acknowledgement).toMatchObject({ by: 'admin', comment: 'qa16 power work' });
  killPing(d.ip);
  await checkNow(api, [d.s.ping.id]);
  await waitStatuses(api, [d.s.ping.id], 'down');
  await sleep(16_000);
  const after = await hooksFor(s.hook, d.device.id);
  expect(after, 'no update, no individual alert for the joiner').toHaveLength(1);
  const [row] = await incidents(api, d.device.id);
  expect(row.update_sent_at).toBeNull();
  expect(row.kind).toBe('multiple_problems');
  // the ping sensor joined silently, covered by the incident acknowledgement
  const ping = await api.get(`/api/sensors/${d.s.ping.id}`);
  expect(ping.device_incident_id).toBe(id);
  expect(ping.pending_notification).toBeNull();
  await waitIncident(api, d.device.id, (i) => i.id === id && i.acknowledgement !== null);
});
