import { expect, test, type Page } from '@playwright/test';
import {
  Api,
  apiAs,
  clearWebhookRecords,
  defaultGroupId,
  loginViaApi,
  pickRuleSensor,
  uid,
  waitForSensor,
  webhookRecords,
  WEBHOOK_URL,
  lbl,
} from '../lib/helpers';
import { T } from '../lib/lab2b2';
import { mkdirSync } from 'node:fs';
import { join } from 'node:path';

const SHOT_DIR = process.env.SENDLOG_SHOT_DIR ?? join(__dirname, '..', 'test-results', 'screenshots', 'existing');

// [existing] 109 — existing problems when an alert rule is created (release 1.8.0,
// docs/alert-existing-problems.md): sensors already down when a rule is created are shown in the rule
// form ("X sensors on Y devices are already in a problem state this rule covers") with three choices:
// (a) do nothing (default) → nothing reaches the webhook sink;
// (b) one summary per channel → exactly one `rule.existing_problems` webhook per channel;
// (c) notify as new problems → the normal engine path: one `device.incident` for the device with 3 failing
//     sensors (grouping, its collection window set to 0 here) and one individual message for the other device;
// and the enable switch of a disabled rule asks the same question before enabling.
// Two devices with HTTP sensors on a closed loopback port (down at their first check); two webhook channels with
// their own sink paths. Rules are global: in a full run other specs' down sensors are counted too, so the
// assertions compare against the preview API and look for this spec's devices.
test.describe.configure({ mode: 'serial' });

let api: Api;
const tag = uid('ex');
const paths = [`/existing/${tag}/a`, `/existing/${tag}/b`];
const chNames = [`ex-a-${tag}`, `ex-b-${tag}`];
const channels: number[] = [];
const devices: { id: number; name: string; sensors: number[] }[] = [];
const rules: number[] = [];

async function hooks(): Promise<any[]> {
  return (await webhookRecords()).filter((r: any) => paths.includes(r.path));
}

async function draftPreview(): Promise<any> {
  return api.post('/api/alert-rules/existing-problems/preview', {
    on_statuses: ['down', 'up'],
    channel_ids: channels,
  });
}

async function openRuleForm(page: Page, name: string) {
  await page.goto('/notifications?tab=rules');
  await expect(page.getByTestId('rules')).toBeVisible();
  await page.getByRole('button', { name: T('rules.add') }).first().click();
  const dlg = page.getByRole('dialog');
  await dlg.getByLabel(new RegExp(`^${T('common.name')}`)).fill(name);
  for (const n of chNames) await dlg.getByLabel(lbl(`${n} (${T('channels.webhook')})`)).check();
  // the preview (debounced) appears once the rule has a problem status and a channel
  await expect(dlg.getByTestId('existing-problems')).toBeVisible();
  return dlg;
}

async function ruleId(name: string): Promise<number> {
  const r = (await api.get('/api/alert-rules?page_size=1000')).items.find((x: any) => x.name === name);
  expect(r, `rule ${name}`).toBeTruthy();
  rules.push(r.id);
  return r.id;
}

async function dropRule(id: number) {
  await api.del(`/api/alert-rules/${id}`).catch(() => undefined);
}

test.beforeAll(async () => {
  api = await apiAs();
  const gid = await defaultGroupId(api);
  for (const [i, path] of paths.entries()) {
    const c = await api.post('/api/notification-channels', {
      name: chNames[i],
      type: 'webhook',
      enabled: true,
      config: { url: `${WEBHOOK_URL}${path}` },
    });
    channels.push(c.id);
  }
  for (const [name, n] of [
    [`ex-sw-${tag}`, 3],
    [`ex-edge-${tag}`, 1],
  ] as const) {
    const d = await api.post('/api/devices', {
      group_id: gid,
      name,
      host: '127.0.0.1',
      auto_sensors: [],
      // [grouping] no collection window on this device: the incident message is sent at once
      alert_grouping: { window_s: 0 },
    });
    const sensors: number[] = [];
    for (let k = 0; k < n; k++) {
      const s = await api.post('/api/sensors', {
        device_id: d.id,
        type: 'http',
        name: `closed-${k}`,
        interval_s: 10,
        config: { url: `http://127.0.0.1:${9 + k}/` },
      });
      sensors.push(s.id);
    }
    devices.push({ id: d.id, name, sensors });
  }
  for (const d of devices)
    for (const s of d.sensors) await waitForSensor(api, s, (x) => x.status === 'down', 90_000, `sensor ${s} down`);
});

test.afterAll(async () => {
  for (const id of rules) await dropRule(id);
  for (const d of devices) await api.del(`/api/devices/${d.id}`).catch(() => undefined);
  for (const id of channels) await api.del(`/api/notification-channels/${id}`).catch(() => undefined);
});

test('preview: the form shows the existing problems and the three choices, "do nothing" by default', async ({
  page,
}) => {
  await loginViaApi(page, undefined, '/notifications?tab=rules');
  const p = await draftPreview();
  expect(p.sensor_count).toBeGreaterThanOrEqual(4);
  const mine = p.devices.items.filter((d: any) => devices.some((x) => x.id === d.device_id));
  // (devices are paginated by problem count; a full run may list others first)
  if (p.devices.total <= p.devices.page_size) expect(mine.map((d: any) => d.sensor_count).sort()).toEqual([1, 3]);
  await clearWebhookRecords();
  const name = `ex-none-${tag}`;
  const dlg = await openRuleForm(page, name);
  await expect(dlg.getByTestId('existing-headline')).toHaveText(
    T('existing.headline', {
      sensors: T('existing.sensors', { count: p.sensor_count }),
      devices: T('existing.devices', { count: p.device_count }),
    }),
  );
  await expect(dlg.getByTestId('existing-choice-none')).toBeChecked();
  await expect(dlg.getByTestId('existing-choices')).toContainText(T('existing.optSummaryHint'));
  await dlg.getByRole('button', { name: T('common.save') }).click();
  await expect(page.getByRole('dialog')).toHaveCount(0);
  const id = await ruleId(name);
  await page.waitForTimeout(4000);
  expect(await hooks()).toEqual([]); // (a): nothing sent
  await dropRule(id);
});

test('custom scope (one chosen down sensor, one channel): the block shows 1 sensor and the choices, nothing sent', async ({
  page,
}) => {
  // tester round 1.8.0: "Add rule" with a custom scope, enabled, one webhook channel, over failing sensors
  await page.setViewportSize({ width: 1440, height: 900 });
  await loginViaApi(page, undefined, '/notifications?tab=rules');
  await clearWebhookRecords();
  await page.getByRole('button', { name: T('rules.add') }).first().click();
  const dlg = page.getByRole('dialog');
  const name = `ex-custom-${tag}`;
  await dlg.getByLabel(new RegExp(`^${T('common.name')}`)).fill(name);
  await pickRuleSensor(dlg, devices[1].name, 'closed-0');
  // nothing is asked before a channel is chosen (the rule could not send anything)
  await expect(dlg.getByTestId('existing-problems')).toHaveCount(0);
  await dlg.getByLabel(lbl(`${chNames[0]} (${T('channels.webhook')})`)).check();
  const block = dlg.getByTestId('existing-problems');
  await expect(block).toBeVisible();
  await expect(dlg.getByTestId('existing-headline')).toHaveText(
    T('existing.headline', {
      sensors: T('existing.sensors', { count: 1 }),
      devices: T('existing.devices', { count: 1 }),
    }),
  );
  await expect(dlg.getByTestId('existing-choice-none')).toBeChecked();
  await expect(dlg.getByTestId('existing-choice-summary')).toBeVisible();
  await expect(dlg.getByTestId('existing-choice-notify')).toBeVisible();
  await dlg.getByTestId('existing-choices').scrollIntoViewIfNeeded();
  await page.waitForTimeout(500);
  mkdirSync(SHOT_DIR, { recursive: true });
  await page.screenshot({ path: join(SHOT_DIR, 'existing-block.png') });
  await dlg.getByRole('button', { name: T('common.save') }).click();
  await expect(page.getByRole('dialog')).toHaveCount(0);
  const id = await ruleId(name);
  await page.waitForTimeout(4000);
  expect(await hooks()).toEqual([]); // "do nothing" (the default) sends nothing
  await dropRule(id);
});

test('(b) summary: one rule.existing_problems webhook per channel, after a confirmation', async ({ page }) => {
  await loginViaApi(page, undefined, '/notifications?tab=rules');
  await clearWebhookRecords();
  const p = await draftPreview();
  const name = `ex-summary-${tag}`;
  const dlg = await openRuleForm(page, name);
  await dlg.getByTestId('existing-choice-summary').check();
  await dlg.getByRole('button', { name: T('common.save') }).click();
  const modal = page.getByTestId('existing-modal');
  await expect(modal.getByTestId('existing-confirm-text')).toContainText(
    T('existing.messages', { count: 2 }),
  );
  await modal.getByTestId('existing-confirm').click();
  await expect(page.getByText(T('existing.toastSummary', { channels: chNames.join(', ') }))).toBeVisible();
  await expect.poll(async () => (await hooks()).length, { timeout: 15_000 }).toBe(2);
  const got = await hooks();
  expect(got.map((h) => h.path).sort()).toEqual([...paths].sort());
  for (const h of got) {
    expect(h.body.event).toBe('rule.existing_problems');
    expect(h.body.stage).toBe('existing_problems_summary');
    expect(h.body.rule.name).toBe(name);
    expect(h.body.existing_problems.sensor_count).toBe(p.sensor_count);
    expect(h.body.existing_problems.requested_by).toBe('admin');
  }
  const id = await ruleId(name);
  const state = await api.get(`/api/sensors?alert_rule_id=${id}&page_size=1000`);
  expect(state.total).toBe(p.sensor_count); // the problems view behind the summary's link
  await page.waitForTimeout(3000);
  expect((await hooks()).length).toBe(2); // nothing per sensor follows
  await dropRule(id);
});

test('(c) notify as new: one device incident for the grouped device, an individual alert for the other', async ({
  page,
}) => {
  test.setTimeout(180_000);
  await loginViaApi(page, undefined, '/notifications?tab=rules');
  await clearWebhookRecords();
  const name = `ex-notify-${tag}`;
  const dlg = await openRuleForm(page, name);
  await dlg.getByTestId('existing-choice-notify').check();
  await expect(dlg.getByTestId('existing-notify-numbers')).toBeVisible();
  await dlg.getByRole('button', { name: T('common.save') }).click();
  const modal = page.getByTestId('existing-modal');
  await expect(modal.getByTestId('existing-confirm-step')).toBeVisible();
  const id = await ruleId(name);
  const p = await api.get(`/api/alert-rules/${id}/existing-problems`);
  await expect(modal.getByTestId('existing-confirm-text')).toHaveText(
    T('existing.confirmNotifyText', {
      sensors: T('existing.sensors', { count: p.sensor_count }),
      messages: T('existing.messages', { count: p.notify.messages }),
    }),
  );
  if (p.notify.needs_flood_confirmation) {
    // a full run may have many other down sensors: the explicit second confirmation
    await expect(modal.getByTestId('existing-confirm')).toBeDisabled();
    await modal.getByTestId('existing-flood-tick').getByRole('checkbox').check();
  }
  await modal.getByTestId('existing-confirm').click();
  // [ops] the modal shows the alert_rule.existing_problems operation to its end, with the result text
  await expect(modal.getByTestId('op-progress')).toHaveAttribute('data-op-state', 'succeeded');
  // the line says what the operation counted (not the pre-run estimate)
  const done = (await api.get('/api/operations/history?kind=alert_rule.existing_problems&page_size=1')).items[0];
  expect(done.state).toBe('succeeded');
  const n: number = done.counters.notifications ?? 0;
  expect(n).toBeGreaterThan(0);
  await expect(modal.getByTestId('existing-result')).toContainText(
    T(`existing.toastNotifyDone_${n === 1 ? 'one' : 'other'}`).replace('{{count, number}}', n.toLocaleString('en-US')),
  );
  await modal.getByTestId('op-dialog-close').click();
  await expect(page.getByTestId('existing-modal')).toHaveCount(0);
  const [sw, edge] = devices;
  await expect
    .poll(
      async () => {
        const got = await hooks();
        const inc = got.filter((h) => h.body.event === 'device.incident' && h.body.device.id === sw.id);
        const one = got.filter(
          (h) => h.body.event === 'sensor.status_changed' && h.body.sensor?.id === edge.sensors[0],
        );
        return [inc.length, one.length];
      },
      { timeout: 30_000 },
    )
    .toEqual([2, 2]);
  const got = await hooks();
  for (const h of got.filter((x) => x.body.event === 'device.incident' && x.body.device.id === sw.id)) {
    expect(h.body.stage).toBe('incident_problem');
    expect(h.body.incident.sensors.map((s: any) => s.id).sort()).toEqual([...sw.sensors].sort());
  }
  // no individual message for the grouped device's sensors; the total is what the preview said. In a full run the
  // rule (global) also covers other specs' down devices: their incident messages come after the default 30 s
  // collection window (this spec's devices use 0), so wait for the total, then make sure nothing more follows
  expect(got.filter((h) => sw.sensors.includes(h.body.sensor?.id))).toEqual([]);
  await expect.poll(async () => (await hooks()).length, { timeout: 75_000 }).toBeGreaterThanOrEqual(p.notify.messages);
  await page.waitForTimeout(3000);
  expect((await hooks()).length).toBe(p.notify.messages);
  // the engine now handles them: a second look finds nothing left to notify
  const again = await api.get(`/api/alert-rules/${id}/existing-problems`);
  expect(again.sensor_count).toBe(0);
  expect(again.already_handled).toBe(p.sensor_count);
  await dropRule(id);
});

test('enable switch: a disabled rule asks first; "do nothing" just enables it', async ({ page }) => {
  await clearWebhookRecords();
  const name = `ex-enable-${tag}`;
  const r = await api.post('/api/alert-rules', {
    name,
    on_statuses: ['down', 'up'],
    channel_ids: channels,
    enabled: false,
  });
  rules.push(r.id);
  await loginViaApi(page, undefined, '/notifications?tab=rules');
  await page.getByRole('switch', { name: T('rules.enabledLabel', { name }) }).click();
  const modal = page.getByTestId('existing-modal');
  await expect(modal.getByTestId('existing-headline')).toBeVisible();
  await expect(modal.getByTestId('existing-choice-none')).toBeChecked();
  await modal.getByTestId('existing-done').click();
  await expect(page.getByTestId('existing-modal')).toHaveCount(0);
  await expect.poll(async () => (await api.get(`/api/alert-rules/${r.id}`)).enabled).toBe(true);
  await page.waitForTimeout(3000);
  expect(await hooks()).toEqual([]);
  await dropRule(r.id);
});
