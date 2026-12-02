// [grouping] 1.8.0 acceptance tests 20-25 (docs/alert-grouping.md § "Escalation, reminders, acknowledge"): one
// combined escalation per escalation channel, one combined reminder per channel and interval (test clock), the
// incident acknowledge from the UI (no reminder, recovery still sent), unacknowledge (reminders resume), the
// Telegram Acknowledge button (linked admin acknowledges the incident, linked viewer is refused) and the
// /ack#token page of an incident.
import { expect, test } from '@playwright/test';
import { BASE_URL, apiAs, defaultGroupId, loginViaApi, type Api } from '../lib/helpers';
import { ensureViewer, raw } from '../lib/lab';
import { setClock } from '../lib/lab2b';
import { tgCalls, tgInject } from '../lib/lab3';
import {
  IP, SMTP_SINK_URL, haveIptables, hooksFor, incidentDetail, incidentHooks, kill, revive, sensorHooks, sleep, smtpFor,
  suiteDevice, suiteRule, suiteSetup, suiteTeardown, telegramChannel, testCleanup, tgFor, waitStatuses, webhookChannel,
  type LabDevice, type Suite,
} from '../lib/labGrouping';
import { VIEWER } from '../lib/helpers';

test.skip(!haveIptables(), 'iptables (root) needed for the killable lab target');

let api: Api;
let s: Suite;
let chatAckBefore = false;
let baseBefore: string | null = null;

test.beforeAll(async () => {
  api = await apiAs();
  s = await suiteSetup(api, 'grp104', await defaultGroupId(api));
  const st = await api.get('/api/settings');
  chatAckBefore = !!st.feature_chat_ack_enabled;
  baseBefore = st.public_base_url ?? null;
});
test.afterEach(async () => {
  if (s) await testCleanup(s);
});
test.afterAll(async () => {
  // unlink the Telegram accounts test 24 linked (spec 60 expects the admin to have exactly its own link)
  const links = await raw(api, 'GET', '/api/chat-links?all=true');
  for (const l of links.body?.items ?? []) {
    if (['@qa_grp_admin', '@qa_grp_viewer'].includes(l.display)) await raw(api, 'DELETE', `/api/chat-links/${l.id}`);
  }
  await raw(api, 'PUT', '/api/settings', { feature_chat_ack_enabled: chatAckBefore, public_base_url: baseBefore });
  await suiteTeardown(s);
});

async function waitPath(path: string, deviceId: number, n: number, timeout = 40_000, quietMs = 3000): Promise<any[]> {
  await expect.poll(async () => (await hooksFor(path, deviceId)).length, { timeout, message: `${n} webhook(s) on ${path}` }).toBeGreaterThanOrEqual(n);
  await sleep(quietMs);
  return hooksFor(path, deviceId);
}
async function grouped(d: LabDevice, path = s.hook): Promise<any> {
  await kill(s, d);
  await waitStatuses(api, d.ids, 'down');
  const recs = await waitPath(path, d.device.id, 1);
  const p = incidentHooks(recs, 'incident_problem');
  expect(p).toHaveLength(1);
  return p[0].body;
}

test('20 combined escalation: escalation_after_s 120 to a second webhook -> one incident_escalation (test clock)', async () => {
  test.setTimeout(120_000);
  const escPath = `${s.hook}-esc`;
  const esc = await webhookChannel(api, escPath);
  const d = await suiteDevice(s, { ip: IP.sw, grouping: { window_s: 10 } });
  await suiteRule(s, { escalation_after_s: 120, escalation_channel_ids: [esc] }, [s.hookId]);
  const p = await grouped(d);
  expect(await hooksFor(escPath, d.device.id)).toEqual([]);
  await setClock(api, 130);
  const e = await waitPath(escPath, d.device.id, 1, 30_000, 6000);
  expect(e).toHaveLength(1);
  expect(e[0].body).toMatchObject({ event: 'device.incident', stage: 'incident_escalation' });
  expect(e[0].body.incident).toMatchObject({ id: p.incident.id, sensor_count: 4, failing_count: 4 });
  expect(e[0].body.incident.sensors).toHaveLength(4);
  expect(sensorHooks(e)).toEqual([]);
  // the primary channel got nothing more; later ticks escalate nothing more
  await setClock(api, 300);
  await sleep(5000);
  expect(await hooksFor(escPath, d.device.id)).toHaveLength(1);
  expect(await hooksFor(s.hook, d.device.id)).toHaveLength(1);
  await raw(api, 'DELETE', `/api/notification-channels/${esc}`);
});

test('21 combined reminder: repeat_every_s 300 -> one incident_reminder per channel per interval', async () => {
  test.setTimeout(120_000);
  const d = await suiteDevice(s, { ip: IP.sw, grouping: { window_s: 10 } });
  await suiteRule(s, { repeat_every_s: 300 }, [s.hookId, s.tg]);
  await grouped(d);
  await expect.poll(async () => (await tgFor(d.name)).length, { timeout: 15_000 }).toBe(1);
  await setClock(api, 310);
  const r1 = await waitPath(s.hook, d.device.id, 2, 30_000, 5000);
  expect(r1.map((r) => r.body.stage)).toEqual(['incident_problem', 'incident_reminder']);
  expect(r1[1].body.incident.sensors).toHaveLength(4);
  await expect.poll(async () => (await tgFor(d.name)).length, { timeout: 15_000 }).toBe(2);
  expect((await tgFor(d.name))[1].body.text).toContain(`REMINDER DEVICE PROBABLY DOWN: ${d.name} (4 sensors)`);
  await setClock(api, 620);
  const r2 = await waitPath(s.hook, d.device.id, 3, 30_000, 5000);
  expect(r2.map((r) => r.body.stage)).toEqual(['incident_problem', 'incident_reminder', 'incident_reminder']);
  await expect.poll(async () => (await tgFor(d.name)).length, { timeout: 15_000 }).toBe(3);
});

test('22 acknowledge from the UI with a comment: members acknowledged; no reminder; recovery still sent', async ({ page }) => {
  test.setTimeout(150_000);
  const d = await suiteDevice(s, { ip: IP.sw, grouping: { window_s: 10 } });
  await suiteRule(s, { repeat_every_s: 300 }, [s.hookId]);
  const p = await grouped(d);
  const id = p.incident.id;
  await loginViaApi(page, undefined, `/device-incidents/${id}`);
  await expect(page.getByTestId('device-incident')).toHaveAttribute('data-state', 'notified');
  await page.getByTestId('incident-ack').click();
  await page.getByTestId('incident-ack-comment').fill('qa22 rack 3 power work');
  await page.getByTestId('incident-ack-confirm').click();
  await expect(page.getByTestId('incident-acknowledgement')).toContainText('qa22 rack 3 power work');
  await expect(page.getByTestId('member-acked')).toHaveCount(4);
  await expect(page.getByTestId('incident-ack')).toHaveCount(0);
  await expect(page.getByTestId('incident-unack')).toBeVisible();
  for (const sid of d.ids) {
    const sn = await api.get(`/api/sensors/${sid}`);
    expect(sn.acknowledgement).toMatchObject({ by: 'admin' });
  }
  const acks = (await api.get(`/api/events?device_id=${d.device.id}&kind=acknowledge`)).items;
  expect(acks).toHaveLength(4);
  expect(acks.every((e: any) => e.incident_id === id)).toBe(true);
  await setClock(api, 320);
  await sleep(6000);
  expect((await hooksFor(s.hook, d.device.id)).map((r) => r.body.stage)).toEqual(['incident_problem']);
  await revive(s, d);
  await waitStatuses(api, d.ids, 'up');
  const fin = await waitPath(s.hook, d.device.id, 2, 30_000);
  expect(fin.map((r) => r.body.stage)).toEqual(['incident_problem', 'incident_recovery']);
  // (the members' sensor acknowledgements auto-clear when they go up, as in 2b-1, so the final lists no
  // "(acknowledged)" marker)
  expect(fin[1].body.incident.sensors).toHaveLength(4);
});

test('23 unacknowledge from the UI -> reminders resume', async ({ page }) => {
  test.setTimeout(150_000);
  const d = await suiteDevice(s, { ip: IP.sw, grouping: { window_s: 10 } });
  await suiteRule(s, { repeat_every_s: 300 }, [s.hookId]);
  const p = await grouped(d);
  const id = p.incident.id;
  await api.post(`/api/device-incidents/${id}/acknowledge`, { comment: 'qa23' });
  await setClock(api, 320);
  await sleep(5000);
  expect(await hooksFor(s.hook, d.device.id)).toHaveLength(1);
  await loginViaApi(page, undefined, `/device-incidents/${id}`);
  await page.getByTestId('incident-unack').click();
  await expect(page.getByTestId('incident-ack')).toBeVisible();
  await expect(page.getByTestId('member-acked')).toHaveCount(0);
  expect((await incidentDetail(api, id)).acknowledgement).toBeNull();
  await setClock(api, 640);
  const r = await waitPath(s.hook, d.device.id, 2, 30_000, 4000);
  expect(r.map((x) => x.body.stage)).toEqual(['incident_problem', 'incident_reminder']);
});

test('24 Telegram button: incident message has Acknowledge; linked viewer refused, linked admin acknowledges the incident', async ({ browser }) => {
  test.setTimeout(180_000);
  await raw(api, 'PUT', '/api/settings', { feature_chat_ack_enabled: true, public_base_url: BASE_URL });
  await expect.poll(async () => (await api.get('/api/settings/public')).features?.chat_ack, { timeout: 15_000 }).toBe(true);
  const tgAck = await telegramChannel(api, { ack_buttons: true });
  await ensureViewer(api);
  const viewer = await apiAs(VIEWER);
  const ADMIN_TG = 5180181;
  const VIEWER_TG = 5180182;
  const link = async (who: Api, fromId: number, username: string, user: string) => {
    const mine = (await who.get('/api/chat-links')).items.filter((x: any) => x.provider === 'telegram' && x.display === `@${username}`);
    if (mine.length) return;
    const code = await who.post('/api/chat-links/codes', { provider: 'telegram' });
    await tgInject({ type: 'link', text: `/link ${code.code}`, from_id: fromId, username });
    await expect
      .poll(async () => (await who.get('/api/chat-links')).items.some((x: any) => x.display === `@${username}` && x.username === user), { timeout: 40_000, message: `${user} linked` })
      .toBe(true);
  };
  await link(api, ADMIN_TG, 'qa_grp_admin', 'admin');
  await link(viewer, VIEWER_TG, 'qa_grp_viewer', VIEWER.username);
  const d = await suiteDevice(s, { ip: IP.sw, grouping: { window_s: 10 } });
  await suiteRule(s, {}, [s.hookId, tgAck]);
  const p = await grouped(d);
  const id = p.incident.id;
  await expect.poll(async () => (await tgFor(d.name)).length, { timeout: 15_000 }).toBe(1);
  const msg = (await tgFor(d.name))[0];
  const mk = typeof msg.body.reply_markup === 'string' ? JSON.parse(msg.body.reply_markup) : msg.body.reply_markup;
  const btn = mk.inline_keyboard[0][0];
  expect(btn.text).toBe('Acknowledge');
  expect(btn.callback_data).toMatch(/^a1\.[A-Za-z0-9_-]{38}$/);
  const answers = async () => (await tgCalls('answerCallbackQuery')).filter((c) => String(c.body.callback_query_id ?? '').length > 0);
  const n0 = (await answers()).length;
  await tgInject({ type: 'press', from_id: VIEWER_TG, username: 'qa_grp_viewer', data: btn.callback_data, message_id: msg.response.result.message_id });
  await expect.poll(async () => (await answers()).length, { timeout: 30_000 }).toBe(n0 + 1);
  expect((await answers())[n0].body.text).toBe('Only administrators can acknowledge');
  expect((await incidentDetail(api, id)).acknowledgement).toBeNull();
  const e0 = (await tgCalls('editMessageReplyMarkup')).length;
  await tgInject({ type: 'press', from_id: ADMIN_TG, username: 'qa_grp_admin', data: btn.callback_data, message_id: msg.response.result.message_id });
  await expect.poll(async () => (await answers()).length, { timeout: 30_000 }).toBe(n0 + 2);
  expect((await answers())[n0 + 1].body.text).toBe('Acknowledged');
  await expect.poll(async () => (await tgCalls('editMessageReplyMarkup')).length, { timeout: 20_000 }).toBe(e0 + 1);
  const ed = (await tgCalls('editMessageReplyMarkup'))[e0].body;
  const edMk = typeof ed.reply_markup === 'string' ? JSON.parse(ed.reply_markup) : ed.reply_markup;
  expect(edMk.inline_keyboard[0][0].text).toMatch(/^✓ admin \d\d:\d\d$/);
  const det = await incidentDetail(api, id);
  expect(det.acknowledgement).toMatchObject({ by: 'admin', comment: 'Acknowledged from Telegram' });
  expect(det.members.filter((m: any) => m.acked_via_incident)).toHaveLength(4);
  await raw(api, 'PATCH', `/api/notification-channels/${tgAck}`, { enabled: false });
  void browser;
});

test('25 ack link page: the email\'s Acknowledge link -> /ack shows the device incident, its members and the button', async ({ page }) => {
  test.setTimeout(150_000);
  await raw(api, 'PUT', '/api/settings', { feature_chat_ack_enabled: true, public_base_url: BASE_URL });
  let mail: number | null = null;
  if (SMTP_SINK_URL) {
    mail = (await api.post('/api/notification-channels', { name: `qa-grp-mail-ack-${Date.now().toString(36)}`, type: 'email', enabled: true, config: { to: ['ack@example.test'], ack_link: true } })).id;
  }
  const d = await suiteDevice(s, { ip: IP.sw, grouping: { window_s: 10 } });
  await suiteRule(s, {}, [s.hookId, ...(mail ? [mail] : [])]);
  const p = await grouped(d);
  let url: string = p.ack_url;
  expect(url).toMatch(new RegExp(`/ack#a1\\.[A-Za-z0-9_-]{38}$`));
  if (mail) {
    await expect.poll(async () => (await smtpFor(d.name)).length, { timeout: 20_000 }).toBe(1);
    const m = (await smtpFor(d.name))[0];
    const body = String(m.text ?? m.body ?? '');
    const found = body.match(/Acknowledge: (\S+\/ack#a1\.[A-Za-z0-9_-]{38})/);
    expect(found, body).not.toBeNull();
    url = found![1];
    expect(url).toBe(p.ack_url);
  } else {
    test.info().annotations.push({ type: 'warning', description: 'no SMTP sink: the webhook ack_url (same token) is used' });
  }
  await loginViaApi(page, undefined, '/');
  await page.goto(url.replace(/^https?:\/\/[^/]+/, ''));
  const box = page.getByTestId('ack-incident');
  await expect(box).toBeVisible();
  await expect(box).toContainText(d.name);
  await expect(box.getByTestId('ack-incident-members').locator('li')).toHaveCount(4);
  for (const n of ['Ping', 'HTTP', 'TCP', 'TCP2']) await expect(box.getByTestId('ack-incident-members')).toContainText(n);
  await page.getByRole('button', { name: 'Acknowledge' }).click();
  await expect.poll(async () => (await incidentDetail(api, p.incident.id)).acknowledgement?.by ?? null, { timeout: 15_000 }).toBe('admin');
  if (mail) await raw(api, 'PATCH', `/api/notification-channels/${mail}`, { enabled: false });
});
