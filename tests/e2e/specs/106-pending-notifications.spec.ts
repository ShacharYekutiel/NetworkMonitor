// [grouping] 1.8.0 acceptance tests 32-38 (docs/alert-grouping.md § "Pending notification visibility"): the
// rule-delay countdown (with the collection window that follows), the window line and its notification_held
// event with the incident link, the indicator cleared by the send / an acknowledge / a recovery inside the delay,
// "covered by device incident #…" for a later failure, the events page filters, the "Record held notifications"
// switch, and identical send times with held events on and off.
//
// Timing: the design's example uses delay 60 s + window 30 s (90 s); here delay 20 s + device window 10 s, the same
// composition at a third of the wall time.
import { expect, test, type Page } from '@playwright/test';
import { apiAs, defaultGroupId, loginViaApi, type Api } from '../lib/helpers';
import { raw } from '../lib/lab';
import {
  IP, PORT, breakPort, checkNow, fixPort, haveIptables, hooksFor, incidentHooks, killPing, secs, sensorHooks, sleep,
  statusChanges, suiteDevice, suiteRule, suiteSetup, suiteTeardown, testCleanup, waitStatuses, type LabDevice, type Suite,
} from '../lib/labGrouping';

test.skip(!haveIptables(), 'iptables (root) needed for the killable lab target');

let api: Api;
let s: Suite;
const sendDelay: Record<'on' | 'off', number[]> = { on: [], off: [] };

test.beforeAll(async () => {
  api = await apiAs();
  s = await suiteSetup(api, 'grp106', await defaultGroupId(api));
});
test.afterEach(async () => {
  if (s) await testCleanup(s);
});
test.afterAll(async () => {
  await suiteTeardown(s);
});

const pendingOf = (page: Page, sensorName: string) =>
  page.getByRole('row').filter({ has: page.getByRole('link', { name: sensorName, exact: true }) }).getByTestId('pending-notification').first();
async function waitHooks(d: LabDevice, n: number, timeout = 60_000, quietMs = 3000): Promise<any[]> {
  await expect.poll(async () => (await hooksFor(s.hook, d.device.id)).length, { timeout, message: `${n} webhook(s)` }).toBeGreaterThanOrEqual(n);
  await sleep(quietMs);
  return hooksFor(s.hook, d.device.id);
}
async function breakOne(d: LabDevice, k: 'http' | 'tcp' | 'tcp2'): Promise<number> {
  breakPort(d.ip, PORT[k]);
  await checkNow(api, [d.s[k].id]);
  await waitStatuses(api, [d.s[k].id], 'down');
  const ch = (await statusChanges(api, d.device.id)).filter((e) => e.sensor_id === d.s[k].id && e.new_status === 'down');
  return Date.parse(ch[ch.length - 1].time) / 1000;
}
const secondsIn = (text: string) => Number((/will be sent in (\d+) s/.exec(text) ?? [])[1] ?? NaN);

test('32+33 rule delay countdown, then the window line; two notification_held events (delay, window + incident link)', async ({ page }) => {
  test.setTimeout(150_000);
  const d = await suiteDevice(s, { ip: IP.sw, grouping: { window_s: 10 } });
  const rule = await suiteRule(s, { delay_s: 20 });
  await loginViaApi(page, undefined, `/devices/${d.device.id}`);
  const t0 = await breakOne(d, 'http');
  const line = pendingOf(page, 'HTTP');
  await expect(line).toHaveAttribute('data-reason', 'rule_delay');
  await expect(line).toHaveAttribute('data-next', 'grouping_window');
  await expect(line).toContainText(/^Notification held \(rule delay\) — will be sent in \d+ s \(including a 10 s collection window\)$/);
  const a = secondsIn(await line.innerText());
  expect(a).toBeGreaterThan(18);
  expect(a).toBeLessThanOrEqual(30);
  await sleep(3000);
  const b = secondsIn(await line.innerText());
  expect(b, 'counts down').toBeLessThan(a);
  const api32 = (await api.get(`/api/sensors/${d.s.http.id}`)).pending_notification;
  expect(api32).toMatchObject({ reason: 'rule_delay', next: 'grouping_window', until_exact: true, rules: [{ id: rule.id, name: rule.name }], incident_id: null });
  expect(secs(api32.since, api32.until)).toBe(20);
  expect(secs(api32.until, api32.expected_send_at)).toBe(10);
  // 33: the delay ends -> the window line
  await expect(line).toHaveAttribute('data-reason', 'grouping_window', { timeout: 30_000 });
  await expect(line).toContainText(/^Notification held \(collecting other failing sensors of this device\) — will be sent in \d+ s$/);
  // the countdown rounds up and the browser's clock is not the server's: W (10 s) + 1
  expect(secondsIn(await line.innerText())).toBeLessThanOrEqual(11);
  const held = (await api.get(`/api/events?sensor_id=${d.s.http.id}&kind=notification_held&noise=include`)).items.reverse();
  expect(held.map((e: any) => e.hold_reason)).toEqual(['rule_delay', 'grouping_window']);
  expect(held[0].message).toMatch(new RegExp(`^Notification held: rule delay of 20 s \\(rule "${rule.name}"\\), due \\d\\d:\\d\\d:\\d\\d$`));
  expect(held[1].incident_id).not.toBeNull();
  expect(held[1].message).toMatch(new RegExp(`^Notification held: collecting other failing sensors of this device for 10 s \\(device incident #${held[1].incident_id}\\), due `));
  // the events page renders both lines (once the debounced status change is confirmed by the next check)
  await page.goto(`/events?sensor_id=${d.s.http.id}&kind=notification_held&noise=include`);
  await expect(page.getByText(new RegExp(`Notification held: rule delay \\(${rule.name}\\), due `)).first()).toBeVisible();
  await expect(page.getByText(new RegExp(`Notification held: collecting other failing sensors of this device \\(incident #${held[1].incident_id}\\), due `)).first()).toBeVisible();
  await expect(page.getByTestId('event-incident-link').first()).toHaveText(`Incident #${held[1].incident_id}`);
  // 34 (first part): after the send the indicator disappears
  const recs = await waitHooks(d, 1, 30_000, 1000);
  expect(recs[0].body).toMatchObject({ event: 'sensor.status_changed', stage: 'problem' });
  sendDelay.on.push(recs[0].time - t0);
  await page.goto(`/devices/${d.device.id}`);
  await expect(page.getByRole('row').filter({ has: page.getByRole('link', { name: 'HTTP', exact: true }) }).first()).toBeVisible();
  await expect(page.getByTestId('pending-notification')).toHaveCount(0);
  expect((await api.get(`/api/sensors/${d.s.http.id}`)).pending_notification).toBeNull();
});

test('34 cleared by an acknowledge during the hold, and by a recovery inside the delay (nothing sent)', async ({ page }) => {
  test.setTimeout(120_000);
  const d = await suiteDevice(s, { ip: IP.sw, grouping: { window_s: 10 } });
  await suiteRule(s, { delay_s: 20 });
  await loginViaApi(page, undefined, `/devices/${d.device.id}`);
  await breakOne(d, 'tcp');
  await expect(pendingOf(page, 'TCP')).toHaveAttribute('data-reason', 'rule_delay');
  await api.post(`/api/sensors/${d.s.tcp.id}/acknowledge`, { comment: 'qa34' });
  await expect(pendingOf(page, 'TCP')).toHaveCount(0);
  expect((await api.get(`/api/sensors/${d.s.tcp.id}`)).pending_notification).toBeNull();
  await breakOne(d, 'tcp2');
  await expect(pendingOf(page, 'TCP2')).toHaveAttribute('data-reason', 'rule_delay');
  fixPort(d.ip, PORT.tcp2);
  await checkNow(api, [d.s.tcp2.id]);
  await waitStatuses(api, [d.s.tcp2.id], 'up');
  await expect(pendingOf(page, 'TCP2')).toHaveCount(0);
  await sleep(35_000); // past delay + window
  expect(await hooksFor(s.hook, d.device.id), 'nothing sent for the acknowledged and the recovered sensor').toEqual([]);
});

test('35 covered: a sensor failing after a grouped message shows "covered by device incident #…" during its delay', async ({ page }) => {
  test.setTimeout(150_000);
  const d = await suiteDevice(s, { ip: IP.sw, grouping: { window_s: 10 } });
  await suiteRule(s, { delay_s: 15 });
  killPing(d.ip);
  breakPort(d.ip, PORT.http);
  breakPort(d.ip, PORT.tcp);
  await checkNow(api, [d.s.ping.id, d.s.http.id, d.s.tcp.id]);
  const recs = await waitHooks(d, 1, 60_000);
  const id = incidentHooks(recs, 'incident_problem')[0].body.incident.id;
  await loginViaApi(page, undefined, `/devices/${d.device.id}`);
  await breakOne(d, 'tcp2');
  const line = pendingOf(page, 'TCP2');
  await expect(line).toHaveAttribute('data-next', 'join_incident');
  await expect(line).toHaveText(`Notification held (rule delay) — covered by device incident #${id}, no separate message`);
  expect((await api.get(`/api/sensors/${d.s.tcp2.id}`)).pending_notification).toMatchObject({ reason: 'rule_delay', next: 'join_incident', expected_send_at: null, incident_id: id });
  await expect(page.getByTestId('device-incident-banner')).toContainText(`Device incident #${id}`);
  await sleep(20_000);
  expect(sensorHooks(await hooksFor(s.hook, d.device.id))).toEqual([]);
  await expect(pendingOf(page, 'TCP2')).toHaveCount(0);
});

test('36 events page: "Held notifications" lists only notification_held; the hold-reason filter works', async ({ page }) => {
  test.setTimeout(120_000);
  const d = await suiteDevice(s, { ip: IP.sw, grouping: { window_s: 10 } });
  await suiteRule(s, { delay_s: 10 });
  await breakOne(d, 'http');
  await waitHooks(d, 1, 60_000, 12_000); // delay + window, then the next check confirms the change (1.7.0 debounce)
  await loginViaApi(page, undefined, `/events?device_id=${d.device.id}`);
  await page.getByTestId('event-kind-chips').getByRole('button', { name: 'Held notifications' }).or(page.getByTestId('event-kind-chips').getByRole('radio', { name: 'Held notifications' })).first().click();
  await expect(page).toHaveURL(/kind=notification_held/);
  const tags = page.getByTestId('grouping-kind-tag');
  await expect(tags.first()).toBeVisible();
  const kinds = await tags.evaluateAll((els) => els.map((e) => e.getAttribute('data-kind')));
  expect(new Set(kinds)).toEqual(new Set(['notification_held']));
  await expect(page.getByText(/^Notification held: /)).toHaveCount(2);
  await page.getByRole('button', { name: 'More filters' }).click();
  await page.getByTestId('event-hold-reason').selectOption('grouping_window');
  await expect(page).toHaveURL(/hold_reason=grouping_window/);
  await expect(page.getByText(/^Notification held: collecting other failing sensors/)).toHaveCount(1);
  await expect(page.getByText(/^Notification held: rule delay/)).toHaveCount(0);
  const api36 = (await api.get(`/api/events?device_id=${d.device.id}&kind=notification_held&hold_reason=rule_delay&noise=include`)).items;
  expect(api36.every((e: any) => e.hold_reason === 'rule_delay' && e.kind === 'notification_held')).toBe(true);
  const bad = await raw(api, 'GET', '/api/events?hold_reason=bogus');
  expect(bad.status).toBe(422);
});

test('37+38 "Record held notifications" off: no held events, the indicator still shows; send times identical on / off', async ({ page }) => {
  test.setTimeout(150_000);
  await loginViaApi(page, undefined, '/notifications?tab=grouping');
  const card = page.getByTestId('alert-grouping-settings');
  await card.getByTestId('alert-hold-events').getByRole('checkbox').uncheck();
  await card.getByTestId('alert-grouping-save').click();
  await expect.poll(async () => (await api.get('/api/settings')).alert_hold_events_enabled).toBe(false);
  const d = await suiteDevice(s, { ip: IP.sw, grouping: { window_s: 10 } });
  await suiteRule(s, { delay_s: 20 });
  await page.goto(`/devices/${d.device.id}`);
  const t0 = await breakOne(d, 'http');
  await expect(pendingOf(page, 'HTTP')).toHaveAttribute('data-reason', 'rule_delay');
  await expect(pendingOf(page, 'HTTP')).toHaveAttribute('data-reason', 'grouping_window', { timeout: 30_000 });
  const recs = await waitHooks(d, 1, 30_000, 1000);
  sendDelay.off.push(recs[0].time - t0);
  await sleep(11_000);
  expect((await api.get(`/api/events?device_id=${d.device.id}&kind=notification_held&noise=include`)).items).toEqual([]);
  // 38: the same scenario sent at the same moment with the events on (test 32) and off
  if (sendDelay.on.length) {
    const [on, off] = [sendDelay.on[0], sendDelay.off[0]];
    expect(Math.abs(on - off), `on ${on.toFixed(2)} s, off ${off.toFixed(2)} s after the failure`).toBeLessThan(1.5);
  }
  expect(sendDelay.off[0]).toBeGreaterThanOrEqual(29.5);
  expect(sendDelay.off[0]).toBeLessThan(33);
});
