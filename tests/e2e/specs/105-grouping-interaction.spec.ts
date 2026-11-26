// [grouping] 1.8.0 acceptance tests 26-31 (docs/alert-grouping.md § "Interaction with existing mechanisms"):
// maintenance holds and "(after maintenance)", the parent-dependency hold shown as a pending notification then the
// window, a down parent (children unreachable -> nothing), port flapping held as "port flapping" and the
// "(after flapping)" label in webhook / email / Telegram / Teams (en and he), a rule with on_statuses [down] (a
// warning sensor is "also in a problem", no recovery to a rule without "up"), and two rules on two channels with
// Wait and Immediate.
import { expect, test } from '@playwright/test';
import { spawn, type ChildProcess } from 'node:child_process';
import { existsSync } from 'node:fs';
import { join } from 'node:path';
import { apiAs, defaultGroupId, loginViaApi, type Api } from '../lib/helpers';
import { PY, SIM_DIR, raw } from '../lib/lab';
import { OID, linkVarbinds, sendTrap } from '../lib/lab2b3';
import {
  IP, PORT, SMTP_SINK_URL, TEAMS_CONTROL_URL, breakPort, checkNow, haveIptables, hooksFor, incidentHooks, incidents,
  kill, killHost, revive, reviveHost, sensorHooks, sleep, smtpFor, suiteDevice, suiteRule, suiteSetup, suiteTeardown,
  teamsChannel, teamsFor, testCleanup, tgFor, tgText, waitStatuses, webhookChannel, type LabDevice, type Suite,
} from '../lib/labGrouping';
import { spawnSync } from 'node:child_process';

test.skip(!haveIptables(), 'iptables (root) needed for the killable lab target');

let api: Api;
let s: Suite;

test.beforeAll(async () => {
  api = await apiAs();
  s = await suiteSetup(api, 'grp105', await defaultGroupId(api));
});
test.afterEach(async () => {
  if (s) await testCleanup(s);
});
test.afterAll(async () => {
  await suiteTeardown(s);
});

async function waitHooks(d: LabDevice, n: number, timeout = 60_000, quietMs = 3000, path = s.hook): Promise<any[]> {
  await expect.poll(async () => (await hooksFor(path, d.device.id)).length, { timeout, message: `${n} webhook(s)` }).toBeGreaterThanOrEqual(n);
  await sleep(quietMs);
  return hooksFor(path, d.device.id);
}
/** The pending line of a sensor row (device page). */
const pendingOf = (page: any, sensorName: string) =>
  page.getByRole('row').filter({ hasText: sensorName }).getByTestId('pending-notification').first();

test('26 maintenance: nothing sent, sensors show the maintenance hold; window ends -> one grouped message "(after maintenance)"', async ({ page }) => {
  test.setTimeout(180_000);
  const d = await suiteDevice(s, { ip: IP.sw, grouping: { window_s: 10 } });
  await suiteRule(s);
  const w = await api.post('/api/maintenance-windows', {
    name: `qa26-${Date.now().toString(36)}`, scope: 'device', device_id: d.device.id, kind: 'once',
    starts_at: new Date(Date.now() - 60_000).toISOString(), ends_at: new Date(Date.now() + 45_000).toISOString(),
  });
  try {
    await expect.poll(async () => (await api.get(`/api/devices/${d.device.id}`)).in_maintenance, { timeout: 15_000 }).toBe(true);
    await kill(s, d);
    await waitStatuses(api, d.ids, 'down');
    await expect
      .poll(async () => (await api.get(`/api/sensors/${d.s.http.id}`)).pending_notification, { timeout: 15_000 })
      .toMatchObject({ reason: 'maintenance', maintenance_window: { id: w.id }, until_exact: true });
    const pn = (await api.get(`/api/sensors/${d.s.http.id}`)).pending_notification;
    expect(Date.parse(pn.until)).toBe(Date.parse(w.ends_at));
    await loginViaApi(page, undefined, `/devices/${d.device.id}`);
    const line = pendingOf(page, 'HTTP');
    await expect(line).toHaveAttribute('data-reason', 'maintenance');
    await expect(line).toContainText('Notification held (maintenance window) — ');
    const held = (await api.get(`/api/events?device_id=${d.device.id}&kind=notification_held&hold_reason=maintenance&noise=include`)).items;
    expect(held.length).toBe(4);
    expect(held[0].message).toMatch(/^Notification held: device in maintenance \("qa26-/);
    await sleep(5000);
    expect(await hooksFor(s.hook, d.device.id), 'nothing during maintenance').toEqual([]);
    // the window ends -> re-armed -> window W -> one grouped message
    const recs = await waitHooks(d, 1, 90_000);
    const p = incidentHooks(recs, 'incident_problem');
    expect(p).toHaveLength(1);
    expect(p[0].body.after_maintenance).toBe(true);
    expect(p[0].time * 1000 - Date.parse(w.ends_at)).toBeGreaterThanOrEqual(9_000);
    expect(sensorHooks(recs)).toEqual([]);
    await expect.poll(async () => (await tgFor(d.name)).length, { timeout: 15_000 }).toBe(1);
    expect(tgText((await tgFor(d.name))[0])).toContain(`[NetworkMonitor] DEVICE PROBABLY DOWN (after maintenance): ${d.name} (4 sensors)`);
    // the maintenance incident released, the new one notified
    const inc = await incidents(api, d.device.id);
    expect(inc.find((i) => i.state === 'notified')).toBeTruthy();
  } finally {
    await raw(api, 'DELETE', `/api/maintenance-windows/${w.id}`);
  }
});

test('27 dependency: child of an up parent -> "waiting for the parent device" until the re-check, then the window, one grouped message', async ({ page }) => {
  test.setTimeout(180_000);
  const parent = await suiteDevice(s, { ip: IP.parent, sensors: ['ping'], name: `qa27-parent-${Date.now().toString(36)}` });
  // the hold lasts the parent's dependency-sensor interval + its timeout (= the interval up to 120 s): 2 x 15 s
  await api.patch(`/api/sensors/${parent.s.ping.id}`, { interval_s: 15 });
  const d = await suiteDevice(s, {
    ip: IP.sw, grouping: { window_s: 10 },
    extra: { dependency: { mode: 'device', device_id: parent.device.id, sensor_id: parent.s.ping.id } },
  });
  await suiteRule(s);
  expect((await api.get(`/api/devices/${d.device.id}`)).effective_dependency).toMatchObject({ device_id: parent.device.id, parent_down: false });
  await loginViaApi(page, undefined, `/devices/${d.device.id}`);
  const t0 = Date.now() / 1000;
  await kill(s, d);
  await waitStatuses(api, d.ids, 'down');
  await expect
    .poll(async () => (await api.get(`/api/sensors/${d.s.http.id}`)).pending_notification?.reason ?? null, { timeout: 10_000 })
    .toBe('dependency');
  const pn = (await api.get(`/api/sensors/${d.s.http.id}`)).pending_notification;
  expect(pn).toMatchObject({ next: 'grouping_window', until_exact: true });
  expect(secs(pn.until, pn.expected_send_at)).toBe(10);
  const line = pendingOf(page, 'HTTP');
  await expect(line).toHaveAttribute('data-reason', 'dependency');
  await expect(line).toContainText(/Notification held \(waiting for the parent device\) — will be sent in \d+ s \(including a 10 s collection window\)/);
  const dep = (await api.get(`/api/events?sensor_id=${d.s.http.id}&kind=notification_held&hold_reason=dependency&noise=include`)).items;
  expect(dep).toHaveLength(1);
  expect(dep[0].message).toMatch(new RegExp(`^Notification held: waiting for parent device "${parent.name}" to be re-checked, due `));
  // then the window
  await expect(line).toHaveAttribute('data-reason', 'grouping_window', { timeout: 90_000 });
  await expect(line).toContainText(/Notification held \(collecting other failing sensors of this device\) — will be sent in \d+ s/);
  const recs = await waitHooks(d, 1, 60_000);
  const p = incidentHooks(recs, 'incident_problem');
  expect(p).toHaveLength(1);
  expect(sensorHooks(recs)).toEqual([]);
  expect(p[0].time - t0).toBeGreaterThanOrEqual(2 * 15 + 10 - 2);
  await expect(page.getByTestId('pending-notification')).toHaveCount(0, { timeout: 15_000 });
});

test('28 parent down: kill the parent too -> children unreachable -> no message about lab-sw', async () => {
  test.setTimeout(150_000);
  const parent = await suiteDevice(s, { ip: IP.parent, sensors: ['ping'], name: `qa28-parent-${Date.now().toString(36)}` });
  const d = await suiteDevice(s, {
    ip: IP.sw, grouping: { window_s: 10 },
    extra: { dependency: { mode: 'device', device_id: parent.device.id, sensor_id: parent.s.ping.id } },
  });
  await suiteRule(s);
  killHost(parent.ip);
  await checkNow(api, parent);
  await waitStatuses(api, parent.ids, 'down');
  await expect.poll(async () => (await api.get(`/api/devices/${d.device.id}`)).effective_dependency?.parent_down, { timeout: 15_000 }).toBe(true);
  await kill(s, d);
  await waitStatuses(api, d.ids, 'unreachable');
  await sleep(20_000);
  expect(await hooksFor(s.hook, d.device.id), 'no message about the child').toEqual([]);
  expect(await incidents(api, d.device.id)).toEqual([]);
  expect((await tgFor(d.name)).length).toBe(0);
  reviveHost(parent.ip);
});

test('29 port flapping: the interface sensor shows "port flapping"; its message carries "(after flapping)" in every channel (en, he)', async ({ page }) => {
  test.setTimeout(300_000);
  const FLAP_IP = '127.0.0.185';
  const st0 = await api.get('/api/settings');
  const keep = {
    feature_traps_enabled: st0.feature_traps_enabled, feature_event_alerts_enabled: st0.feature_event_alerts_enabled,
    feature_flapping_enabled: st0.feature_flapping_enabled, event_linkdown_scope: st0.event_linkdown_scope,
    flap_threshold: st0.flap_threshold, flap_window_min: st0.flap_window_min, flap_quiet_min: st0.flap_quiet_min,
    default_language: st0.default_language,
  };
  const py = existsSync(PY) ? PY : 'python3';
  const agent: ChildProcess = spawn(py, [join(SIM_DIR, 'snmp_agent.py'), '--host', FLAP_IP, '--port', '1161', '--data', join(SIM_DIR, 'ports', 'arubaos')], { stdio: ['ignore', 'pipe', 'ignore'] });
  let agentOut = '';
  agent.stdout?.on('data', (b) => (agentOut += String(b)));
  // snmpsim indexes its records before it answers (slow on a loaded runner): wait for READY like run.sh
  await expect.poll(() => agentOut.includes('READY'), { timeout: 90_000, message: 'snmp agent 127.0.0.185 READY' }).toBe(true);
  const teams = await teamsChannel(api);
  const hook = await webhookChannel(api, `${s.hook}-flap`);
  const block = (op: '-I' | '-D') =>
    spawnSync('iptables', ['-w', op, 'OUTPUT', '-d', FLAP_IP, '-p', 'udp', '--dport', '1161', '-m', 'comment', '--comment', 'netmon-e2e-grp', '-j', 'DROP']);
  try {
    await api.put('/api/settings', {
      feature_traps_enabled: true, feature_event_alerts_enabled: true, feature_flapping_enabled: true,
      event_linkdown_scope: 'all', flap_threshold: 5, flap_window_min: 10, flap_quiet_min: 1,
    });
    const dev = await api.post('/api/devices', {
      group_id: s.gid, name: `qa29-flap-${Date.now().toString(36)}`, host: FLAP_IP, auto_sensors: [],
      snmp_credentials: { version: 'v2c', port: 1161, community: 'public', timeout_s: 1, retries: 0 },
      alert_grouping: { window_s: 5 },
    });
    s.devices.push({ device: dev, s: {} as any, ids: [], ip: FLAP_IP, name: dev.name });
    for (const [lang, ifIndex, label] of [['en', 1, '(after flapping)'], ['he', 2, '(לאחר ריפרוף)']] as const) {
      await api.put('/api/settings', { default_language: lang });
      const sen = await api.post('/api/sensors', { device_id: dev.id, type: 'snmp_interface', name: `Port ${ifIndex}`, interval_s: 60, config: { if_index: ifIndex } });
      const r = await api.post('/api/alert-rules', {
        name: `qa29-${lang}-${Date.now().toString(36)}`, sensor_id: sen.id, on_statuses: ['down', 'up'], delay_s: 0, enabled: true,
        channel_ids: [hook, s.tg, ...(s.mail ? [s.mail] : []), ...(teams ? [teams] : [])],
      });
      s.rules.push(r);
      block('-D');
      await checkNow(api, [sen.id]);
      await waitStatuses(api, [sen.id], 'up', 60_000);
      for (let i = 0; i < 6; i++) {
        sendTrap({ from: FLAP_IP, oid: OID.linkDown, varbinds: linkVarbinds(ifIndex, false) });
        sendTrap({ from: FLAP_IP, oid: OID.linkUp, varbinds: linkVarbinds(ifIndex, true) });
      }
      // the port is flapping now (port_flap event sensor in warning with this port's condition)
      await expect
        .poll(async () => {
          const ss = (await api.get(`/api/sensors?device_id=${dev.id}&page_size=50`)).items;
          return ss.some((x: any) => x.type === 'port_flap' && x.status === 'warning');
        }, { timeout: 30_000, message: 'port flapping' })
        .toBe(true);
      // the interface sensor goes down while its port flaps -> held "port flapping"
      block('-I');
      await checkNow(api, [sen.id]);
      await waitStatuses(api, [sen.id], 'down', 30_000);
      await expect
        .poll(async () => (await api.get(`/api/sensors/${sen.id}`)).pending_notification?.reason ?? null, { timeout: 15_000 })
        .toBe('flapping');
      const pn = (await api.get(`/api/sensors/${sen.id}`)).pending_notification;
      expect(pn.until_exact).toBe(false);
      const ev = (await api.get(`/api/events?sensor_id=${sen.id}&kind=notification_held&hold_reason=flapping&noise=include`)).items;
      expect(ev).toHaveLength(1);
      expect(ev[0].message).toBe('Notification held: port is flapping; sent when it stops (2b-3 flap suppression)');
      await api.patch('/api/auth/me', { language: lang }); // the UI follows the user's language
      await loginViaApi(page, undefined, `/sensors/${sen.id}`);
      const pl = page.getByTestId('pending-notification').first();
      await expect(pl).toHaveAttribute('data-reason', 'flapping');
      await expect(pl).toContainText(lang === 'en' ? 'Notification held (port flapping)' : 'ההודעה מושהית (ריפרוף פורט)');
      await expect(page.getByTestId('pending-notifications')).toBeVisible();
      expect((await hooksFor(`${s.hook}-flap`, dev.id)).filter((h) => h.body.sensor?.id === sen.id)).toEqual([]);
      // quiet period (1 min) ends -> re-armed -> sent with the label in every channel
      await expect
        .poll(async () => (await hooksFor(`${s.hook}-flap`, dev.id)).filter((h) => h.body.sensor?.id === sen.id).length, { timeout: 150_000, message: 'message after flapping' })
        .toBe(1);
      const h = (await hooksFor(`${s.hook}-flap`, dev.id)).find((x) => x.body.sensor?.id === sen.id)!;
      expect(h.body).toMatchObject({ event: 'sensor.status_changed', stage: 'problem', after_flapping: true });
      await expect.poll(async () => (await tgFor(`${dev.name} / Port ${ifIndex}`)).length, { timeout: 15_000 }).toBeGreaterThanOrEqual(1);
      const tg = tgText((await tgFor(`${dev.name} / Port ${ifIndex}`))[0]);
      expect(tg, tg).toContain(label);
      if (s.mail) {
        await expect.poll(async () => (await smtpFor(`${dev.name} / Port ${ifIndex}`)).length, { timeout: 15_000 }).toBeGreaterThanOrEqual(1);
        const m = (await smtpFor(`${dev.name} / Port ${ifIndex}`))[0];
        expect(m.subject).toContain(label);
        expect(m.subject.startsWith(lang === 'en' ? `[NetworkMonitor] DOWN ${label}: ` : '[NetworkMonitor] ')).toBe(true);
      }
      if (teams && TEAMS_CONTROL_URL) {
        await expect.poll(async () => (await teamsFor(`Port ${ifIndex}`)).filter((x) => JSON.stringify(x.body).includes(dev.name)).length, { timeout: 15_000 }).toBeGreaterThanOrEqual(1);
        const card = JSON.stringify((await teamsFor(`Port ${ifIndex}`)).filter((x) => JSON.stringify(x.body).includes(dev.name))[0].body);
        expect(card).toContain(label);
      }
    }
  } finally {
    block('-D');
    await raw(api, 'PATCH', '/api/auth/me', { language: 'en' });
    await raw(api, 'PUT', '/api/settings', keep);
    if (teams) await raw(api, 'PATCH', `/api/notification-channels/${teams}`, { enabled: false });
    agent.kill('SIGTERM');
  }
});

test('30 rule on_statuses [down]: a warning sensor is "also in a problem", not a member; no recovery to a rule without up', async () => {
  test.setTimeout(150_000);
  const d = await suiteDevice(s, { ip: IP.sw, grouping: { window_s: 10 } });
  // a fifth sensor permanently in warning (another target, response-time warning threshold)
  const slow = await api.post('/api/sensors', {
    device_id: d.device.id, name: 'Slow', type: 'http', interval_s: 10,
    config: { url: `http://${IP.sw2}:8080/`, keyword: 'sim OK', timeout_s: 3 },
    channels: [{ key: 'response_time_ms', warning_max: 0.001 }],
  });
  await checkNow(api, [slow.id]);
  await waitStatuses(api, [slow.id], 'warning');
  await suiteRule(s, { on_statuses: ['down'] });
  await kill(s, d);
  await waitStatuses(api, d.ids, 'down');
  const recs = await waitHooks(d, 1, 40_000);
  const [p] = incidentHooks(recs, 'incident_problem');
  expect(p.body.incident.sensors.map((x: any) => x.id).sort()).toEqual([...d.ids].sort());
  expect(p.body.incident.other_problems).toEqual([{ id: slow.id, name: 'Slow', type: 'http', status: 'warning' }]);
  expect(p.body.incident).toMatchObject({ device_sensor_count: 5, device_problem_count: 5, sensor_count: 4 });
  await expect.poll(async () => (await tgFor(d.name)).length, { timeout: 15_000 }).toBe(1);
  expect(tgText((await tgFor(d.name))[0])).toContain('Also in a problem on this device: Slow (WARNING)');
  await revive(s, d);
  await waitStatuses(api, d.ids, 'up');
  await sleep(15_000);
  expect((await hooksFor(s.hook, d.device.id)).map((r) => r.body.stage), 'no recovery message to a rule without up').toEqual(['incident_problem']);
  const [inc] = await incidents(api, d.device.id);
  expect(inc.state).toBe('recovered');
});

test('31 two rules, two channels: webhook (Wait) gets one incident_problem; Telegram sensor rule on Ping (Immediate) gets Ping only', async () => {
  test.setTimeout(150_000);
  const d = await suiteDevice(s, { ip: IP.sw, grouping: { window_s: 10 } });
  await suiteRule(s, { grouping_mode: 'wait' }, [s.hookId]);
  const tgRule = await api.post('/api/alert-rules', {
    name: `qa31-ping-${Date.now().toString(36)}`, sensor_id: d.s.ping.id, on_statuses: ['down', 'up'], delay_s: 0,
    enabled: true, channel_ids: [s.tg], grouping_mode: 'immediate',
  });
  s.rules.push(tgRule);
  await kill(s, d);
  await waitStatuses(api, d.ids, 'down');
  await expect.poll(async () => (await tgFor(d.name)).length, { timeout: 10_000 }).toBe(1);
  expect(tgText((await tgFor(d.name))[0])).toMatch(new RegExp(`^\\[NetworkMonitor\\] DOWN: ${d.name} / Ping`));
  const recs = await waitHooks(d, 1, 40_000, 5000);
  expect(recs.map((r) => r.body.stage)).toEqual(['incident_problem']);
  expect(recs[0].body.incident.sensors).toHaveLength(4);
  expect((await tgFor(d.name)).length, 'Telegram: nothing more (its only member was announced individually)').toBe(1);
  await revive(s, d);
  await waitStatuses(api, d.ids, 'up');
  const fin = await waitHooks(d, 2, 40_000, 6000);
  expect(fin.map((r) => r.body.stage)).toEqual(['incident_problem', 'incident_recovery']);
  await expect.poll(async () => (await tgFor(d.name)).length, { timeout: 15_000 }).toBe(2);
  expect(tgText((await tgFor(d.name))[1])).toMatch(new RegExp(`^\\[NetworkMonitor\\] UP: ${d.name} / Ping`));
});

function secs(a: string, b: string) {
  return (Date.parse(b) - Date.parse(a)) / 1000;
}
void breakPort;
void PORT;
