// [grouping] 1.8.0 acceptance tests 17-19 (docs/alert-grouping.md § Recovery): full recovery -> one
// "DEVICE RECOVERED" and no individual recovery; one member stays down -> exactly one partial recovery naming it,
// silent member blips afterwards, then the final; everything recovering together -> only the final (also with a
// recovery delay and members coming up seconds apart: the case fixed in b555488), repeated to catch races.
import { expect, test } from '@playwright/test';
import { apiAs, defaultGroupId, type Api } from '../lib/helpers';
import {
  IP, PORT, breakPort, checkNow, fixPort, haveIptables, hooksFor, incidentHooks, incidents, kill, killHost, revive,
  revivePing, reviveHost, sensorHooks, sleep, smtpFor, suiteDevice, suiteRule, suiteSetup, suiteTeardown,
  testCleanup, tgFor, tgText, waitIncident, waitStatuses, type LabDevice, type Suite,
} from '../lib/labGrouping';

test.skip(!haveIptables(), 'iptables (root) needed for the killable lab target');

let api: Api;
let s: Suite;

test.beforeAll(async () => {
  api = await apiAs();
  s = await suiteSetup(api, 'grp103', await defaultGroupId(api));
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
async function grouped(d: LabDevice): Promise<any> {
  await kill(s, d);
  await waitStatuses(api, d.ids, 'down');
  const recs = await waitHooks(d, 1, 40_000);
  const [p] = incidentHooks(recs, 'incident_problem');
  expect(p.body.incident.kind).toBe('probably_down');
  return p.body.incident;
}

test('17 full recovery: revive -> one incident_recovery "DEVICE RECOVERED" listing all sensors, no individual recovery', async () => {
  test.setTimeout(120_000);
  const d = await suiteDevice(s, { ip: IP.sw, grouping: { window_s: 10 } });
  await suiteRule(s);
  const inc = await grouped(d);
  await revive(s, d);
  await waitStatuses(api, d.ids, 'up');
  const recs = await waitHooks(d, 2, 30_000, 8000);
  expect(sensorHooks(recs), 'no individual sensor webhook at all').toEqual([]);
  const fin = incidentHooks(recs, 'incident_recovery');
  expect(fin).toHaveLength(1);
  expect(incidentHooks(recs, 'incident_partial_recovery')).toEqual([]);
  const b = fin[0].body;
  expect(b).toMatchObject({ new_status: 'up', message: 'Device recovered: 4 sensors' });
  expect(b.incident).toMatchObject({ id: inc.id, state: 'recovered', sensor_count: 4, failing_count: 0, recovered_count: 4, reachable_again: false });
  expect(b.incident.sensors.every((x: any) => x.recovered_at !== null)).toBe(true);
  await expect.poll(async () => (await tgFor(d.name)).length, { timeout: 15_000 }).toBe(2);
  const t = tgText((await tgFor(d.name))[1]);
  expect(t.startsWith(`[NetworkMonitor] DEVICE RECOVERED: ${d.name} (4 sensors)`), t).toBe(true);
  expect(t).toContain('All 4 sensors recovered:');
  if (s.mail) {
    await expect.poll(async () => (await smtpFor(d.name)).length, { timeout: 15_000 }).toBe(2);
    expect((await smtpFor(d.name)).map((m) => m.subject)).toContain(`[NetworkMonitor] DEVICE RECOVERED: ${d.name} (4 sensors)`);
  }
  const [row] = await incidents(api, d.device.id);
  expect(row).toMatchObject({ state: 'recovered', close_reason: 'recovered', active: false });
  // and nothing arrives later (e.g. a member's recovery row claimed after the incident closed)
  await sleep(12_000);
  expect(await hooksFor(s.hook, d.device.id)).toHaveLength(2);
  expect((await tgFor(d.name)).length).toBe(2);
});

test('18 partial recovery once: HTTP stays broken -> one partial naming HTTP; TCP blips silently; HTTP fixed -> final', async () => {
  test.setTimeout(180_000);
  const d = await suiteDevice(s, { ip: IP.sw, grouping: { window_s: 10 } });
  await suiteRule(s);
  breakPort(d.ip, PORT.http);
  const inc = await grouped(d);
  expect(inc.sensors).toHaveLength(4);
  reviveHost(d.ip); // HTTP stays refused
  await checkNow(api, d);
  await waitStatuses(api, [d.s.ping.id, d.s.tcp.id, d.s.tcp2.id], 'up');
  const recs = await waitHooks(d, 2, 40_000, 5000);
  const part = incidentHooks(recs, 'incident_partial_recovery');
  expect(part).toHaveLength(1);
  const b = part[0].body;
  expect(b.message).toBe('Partially recovered: 1 of 4 sensors still failing');
  expect(b.incident).toMatchObject({ state: 'partially_recovered', failing_count: 1, recovered_count: 3, sensor_count: 4, reachable_again: true });
  const still = b.incident.sensors.filter((x: any) => x.recovered_at === null);
  expect(still.map((x: any) => x.id)).toEqual([d.s.http.id]);
  await expect.poll(async () => (await tgFor(d.name)).length, { timeout: 15_000 }).toBe(2);
  const t = tgText((await tgFor(d.name))[1]);
  expect(t.startsWith(`[NetworkMonitor] PARTIALLY RECOVERED: ${d.name} (1 of 4 sensors still failing)`), t).toBe(true);
  expect(t).toContain('The device is reachable again.');
  expect(t).toMatch(/Still failing:\s*\n• HTTP — DOWN/);
  // TCP fails and recovers again (within A): silent
  breakPort(d.ip, PORT.tcp);
  await checkNow(api, [d.s.tcp.id]);
  await waitStatuses(api, [d.s.tcp.id], 'down');
  await sleep(4000);
  fixPort(d.ip, PORT.tcp);
  await checkNow(api, [d.s.tcp.id]);
  await waitStatuses(api, [d.s.tcp.id], 'up');
  await sleep(14_000);
  expect(await hooksFor(s.hook, d.device.id)).toHaveLength(2);
  // HTTP fixed -> the final message
  fixPort(d.ip, PORT.http);
  await checkNow(api, [d.s.http.id]);
  await waitStatuses(api, [d.s.http.id], 'up');
  const fin = await waitHooks(d, 3, 40_000, 8000);
  expect(fin).toHaveLength(3);
  expect(fin[2].body).toMatchObject({ event: 'device.incident', stage: 'incident_recovery', message: 'Device recovered: 4 sensors' });
  expect(sensorHooks(fin), 'no per-sensor recovery webhook at any point').toEqual([]);
  expect((await incidents(api, d.device.id))[0]).toMatchObject({ id: inc.id, state: 'recovered' });
});

test('19 all recover together -> only the final message, no partial (3 rounds)', async () => {
  test.setTimeout(300_000);
  const d = await suiteDevice(s, { ip: IP.sw, grouping: { window_s: 10 } });
  await suiteRule(s);
  for (let round = 1; round <= 3; round++) {
    const before = (await hooksFor(s.hook, d.device.id)).length;
    const inc = await (async () => {
      killHost(d.ip);
      await checkNow(api, d);
      await waitStatuses(api, d.ids, 'down');
      await expect.poll(async () => (await hooksFor(s.hook, d.device.id)).length, { timeout: 40_000 }).toBe(before + 1);
      return (await hooksFor(s.hook, d.device.id))[before].body.incident;
    })();
    expect(inc.state).toBe('notified');
    await revive(s, d);
    await waitStatuses(api, d.ids, 'up');
    await waitIncident(api, d.device.id, (i) => i.id === inc.id && !i.active, 40_000, `round ${round}: incident closed`);
    await sleep(12_000);
    const recs = (await hooksFor(s.hook, d.device.id)).slice(before);
    expect(recs.map((r) => r.body.stage), `round ${round}`).toEqual(['incident_problem', 'incident_recovery']);
  }
});

test('19b recovery delay 8 s, members up seconds apart -> only the final, after the last member\'s delay', async () => {
  test.setTimeout(180_000);
  const d = await suiteDevice(s, { ip: IP.sw, grouping: { window_s: 10 } });
  await suiteRule(s, { delay_s: 8 });
  await kill(s, d);
  await waitStatuses(api, d.ids, 'down');
  const p = (await waitHooks(d, 1, 60_000))[0];
  expect(p.body.stage).toBe('incident_problem');
  // Ping first, then the services one by one, 2 s apart
  revivePing(d.ip);
  await checkNow(api, [d.s.ping.id]);
  await sleep(2000);
  reviveHost(d.ip); // removes the remaining TCP reject (ICMP rule already gone: the delete is a no-op)
  for (const k of ['http', 'tcp', 'tcp2'] as const) {
    await checkNow(api, [d.s[k].id]);
    await sleep(2000);
  }
  await waitStatuses(api, d.ids, 'up');
  const lastUp = Date.now() / 1000;
  const recs = await waitHooks(d, 2, 60_000, 15_000);
  expect(recs.map((r) => r.body.stage)).toEqual(['incident_problem', 'incident_recovery']);
  expect(recs[1].time - lastUp, 'after the last member\'s recovery delay').toBeGreaterThanOrEqual(5);
});
