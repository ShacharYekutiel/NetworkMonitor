// [1.11 cloud fixes] The cloud layer's fixes from the read-only AWS test, end to end against the shared AWS mock
// ($BEDROCK_URL: mock STS + the EC2 Describe* stub tests/sim/aws/mock_ec2_inventory.py, as i60):
//   C  turning *Add cloud machines and gateways to the device list* ON refreshes the inventory at once (no Refresh
//      now, no 15-minute wait): the card says so, then the cloud devices are there;
//   B  a name-only match with its one candidate says "Only the name matches", not "Several devices match";
//   D  the page of a device created for a NAT gateway shows the linked cloud resource;
//   A  the NAT gateway is deleted (the stub lists it `deleted`) → after the next refresh its resource-state sensor is
//      down with "deleted …", its device stays active, the top bar's island shows the problem;
//   E  in Hebrew: the cloud event in the event list and the account Test's step details.
// Read-only towards AWS (the stub records every call; i60 checks the traffic rule). Leaves every switch OFF.
import { expect, test, type Page } from '@playwright/test';
import { apiAs, defaultGroupId, loginViaApi, type Api } from '../lib/helpers';
import { raw } from '../lib/lab';
import { tr } from '../lib/dash';
import { setFeatures } from '../lib/lab3';
import { PHASE3B, ensureAdminUser, shot3b } from '../lib/lab3b';
import {
  INV_ACCOUNT, INV_REGION, accountStatus, deleteCloudAccount, deleteInventoryConnection, ensureInventoryConnection,
  invMock, nameTag, refreshAndWait, waitRefreshed,
} from '../lib/inventory';

test.describe.configure({ mode: 'serial' });
test.skip(!PHASE3B, 'the shared AWS mock (Bedrock mock with the EC2 inventory stub) is not running');
test.use({ deviceScaleFactor: 2 });

const ADMIN = { username: 'qa-cloudfix-admin', password: 'Cloudfix-admin-1' };
const NAT = 'nat-0qa9';
const NAT_NAME = 'egress-qa';
const SETTING = 'cloud_inventory_devices_enabled';
const natItem = (state: string) => ({
  natGatewayId: NAT, state, subnetId: 'subnet-1', vpcId: 'vpc-1', connectivityType: 'public',
  natGatewayAddressSet: [{ networkInterfaceId: 'eni-nat9', privateIp: '10.0.0.9', publicIp: '198.51.100.9' }],
  tagSet: nameTag(NAT_NAME),
});

let admin: Api;
let api: Api;
let nameTwin = 0; // a device named like the instance "web-1", another address: a name-only match
let sensorId = 0;
let natDevice = 0;

async function hebrew(page: Page, on: boolean): Promise<void> {
  await page.request.patch('/api/auth/me', { data: { language: on ? 'he' : 'en' } });
  await page.addInitScript((l) => localStorage.setItem('netmon.lang', l), on ? 'he' : 'en');
}
async function cloudDevices(): Promise<any[]> {
  return (await api.get('/api/cloud/devices?page_size=200')).items;
}

test.beforeAll(async () => {
  test.setTimeout(180_000);
  admin = await apiAs();
  api = await ensureAdminUser(admin, ADMIN);
  await setFeatures(admin, { cloud_inventory: true });
  await deleteCloudAccount(admin);
  await raw(admin, 'PUT', '/api/settings', { [SETTING]: false });
  await invMock({ reset: true });
  await invMock({ patch: { [INV_REGION]: { nat_gateway: [natItem('available')] } } });
  const conn = await ensureInventoryConnection(admin);
  const r = await raw(api, 'POST', '/api/cloud/accounts', {
    account_id: INV_ACCOUNT, name: 'QA cloud fixes (mock)', connection_id: conn.id, regions: [INV_REGION],
  });
  expect(r.status, r.text).toBe(201);
  await waitRefreshed(api, null, INV_ACCOUNT, 120_000); // a new account is refreshed at once by the timed pass
  nameTwin = (
    await api.post('/api/devices', { group_id: await defaultGroupId(api), name: 'web-1', host: '192.0.2.77', auto_sensors: [] })
  ).id;
});

test.afterAll(async () => {
  if (!admin) return;
  await api?.patch('/api/auth/me', { language: 'en' }).catch(() => undefined);
  if (sensorId) await raw(admin, 'DELETE', `/api/sensors/${sensorId}`).catch(() => undefined);
  const linked = await cloudDevices().catch(() => [] as any[]);
  for (const d of linked) if (d.device_id && d.link === 'created') await raw(admin, 'DELETE', `/api/devices/${d.device_id}`);
  if (nameTwin) await raw(admin, 'DELETE', `/api/devices/${nameTwin}`).catch(() => undefined);
  await raw(admin, 'PUT', '/api/settings', { [SETTING]: false }).catch(() => undefined);
  await deleteCloudAccount(admin).catch(() => undefined);
  await deleteInventoryConnection(admin).catch(() => undefined);
  await setFeatures(admin, { cloud_inventory: false }).catch(() => undefined);
  await invMock({ reset: true }).catch(() => undefined);
});

test('C: turning the cloud devices setting ON refreshes now; the card says so; the devices appear', async ({ page }) => {
  test.setTimeout(180_000);
  expect(await cloudDevices()).toEqual([]);
  const before = (await accountStatus(api)).last_refresh;
  await loginViaApi(page, ADMIN, '/settings?tab=cloud');
  const card = page.getByTestId('cloud-devices-card');
  await expect(card).toBeVisible({ timeout: 20_000 });
  await card.scrollIntoViewIfNeeded();
  await card.getByRole('checkbox').check();
  await card.getByRole('button', { name: tr('common.save') }).click();
  const line = card.getByTestId('cloud-devices-refresh');
  await expect(line).toBeVisible({ timeout: 15_000 });
  await shot3b(page, 'after-C-card-refresh-line');
  // no Refresh now pressed: the setting's own refresh ran (well before the 15-minute interval)
  await waitRefreshed(api, before, INV_ACCOUNT, 60_000);
  await expect(line).toHaveAttribute('data-state', 'idle', { timeout: 30_000 });
  await expect(line).toContainText('Next inventory refresh');
  const rows = await cloudDevices();
  expect(rows.map((d) => d.resource_id).sort()).toEqual(['i-1', NAT]);
  await expect(card.getByTestId('cloud-devices-total')).toContainText('1', { timeout: 20_000 });
  await shot3b(page, 'after-C-card-done');
});

test('B: a name-only match with one candidate says "Only the name matches"', async ({ page }) => {
  const pending = (await cloudDevices()).find((d) => d.resource_id === 'i-1');
  expect(pending.link).toBe('pending');
  expect(pending.reason).toBe('ambiguous');
  expect(pending.candidates.map((c: any) => c.id)).toEqual([nameTwin]);
  await loginViaApi(page, ADMIN, '/settings?tab=cloud');
  const row = page.getByTestId(`cloud-device-pending-${pending.id}`);
  await expect(row).toBeVisible({ timeout: 20_000 });
  await expect(row.locator('[data-reason]')).toHaveText(tr('cloudDevices.reason.name_only'));
  await expect(row).not.toContainText(tr('cloudDevices.reason.ambiguous'));
  await row.scrollIntoViewIfNeeded();
  await shot3b(page, 'after-B-name-only');
});

test('D: the NAT gateway\'s device page shows the linked cloud resource', async ({ page }) => {
  const nat = (await cloudDevices()).find((d) => d.resource_id === NAT);
  expect(nat.link).toBe('created');
  natDevice = nat.device_id;
  await loginViaApi(page, ADMIN, `/devices/${natDevice}`);
  const card = page.getByTestId('device-cloud-link');
  await expect(card).toBeVisible({ timeout: 20_000 });
  await expect(card).toContainText(NAT_NAME);
  await expect(card).toContainText(`AWS · ${tr('cloudDevices.type.nat_gateway')} · ${NAT}`);
  await expect(card).toContainText(`${INV_ACCOUNT} · ${INV_REGION}`);
  await expect(card.getByTestId('device-cloud-link-gone')).toHaveCount(0);
  await card.scrollIntoViewIfNeeded();
  await shot3b(page, 'after-D-device-page-link');
});

test('A: the NAT gateway is deleted → its sensor is down, the device stays active, the top bar shows it', async ({ page }) => {
  test.setTimeout(180_000);
  const s = await api.post('/api/sensors', {
    device_id: natDevice, type: 'cloud_resource_state', name: 'NAT state', interval_s: 3600,
    config: { provider: 'aws', resource_type: 'nat_gateway', account_id: INV_ACCOUNT, resource_id: NAT },
  });
  sensorId = s.id;
  const r = await api.post(`/api/sensors/${s.id}/run`);
  expect(r.status, r.message).toBe('up');
  await loginViaApi(page, ADMIN, `/devices/${natDevice}`);
  await expect(page.getByTestId('island')).toHaveAttribute('data-state', 'ok', { timeout: 20_000 });
  await invMock({ patch: { [INV_REGION]: { nat_gateway: [natItem('deleted')] } } });
  await refreshAndWait(api);
  // the refresh itself checked the sensor (its interval is an hour)
  await expect.poll(async () => (await api.get(`/api/sensors/${s.id}`)).status, { timeout: 30_000 }).toBe('down');
  const got = await api.get(`/api/sensors/${s.id}`);
  expect(got.status_message).toBe(`${NAT_NAME} (${NAT}): deleted (deleted or being deleted in cloud account ${INV_ACCOUNT})`);
  expect((await api.get(`/api/devices/${natDevice}`)).enabled).toBe(true);
  await page.reload();
  await expect(page.getByTestId('island')).toHaveAttribute('data-state', 'alert', { timeout: 20_000 });
  await expect(page.getByTestId('device-cloud-link-gone')).toBeVisible();
  await shot3b(page, 'after-A-device-page-down');
});

test('E: Hebrew — the cloud event and the account Test\'s step details', async ({ page }) => {
  test.setTimeout(120_000);
  await loginViaApi(page, ADMIN, '/');
  await hebrew(page, true);
  try {
    await page.goto('/events');
    await expect(page.locator('html')).toHaveAttribute('dir', 'rtl');
    // [1.11 F] the event reads from its message code: in Hebrew the Latin id sits in first-strong
    // isolates (U+2068 / U+2069, invisible), as every Latin name in a right-to-left system text
    const heEvent = page.getByText(new RegExp(`שער NAT \u2068?${NAT}\u2069? בענן כבר לא במלאי`)).first();
    await expect(heEvent).toBeVisible({ timeout: 20_000 });
    await heEvent.scrollIntoViewIfNeeded();
    // the resource-state sensor's down (its status change) carries a message code, so it reads in
    // Hebrew as well (statusMessages.cloud_deleting). The event-noise debounce (ON by default) writes
    // the up -> down row as `pending` and shows it in the log once the next check confirms the down.
    // With an hourly interval that next check is whichever comes first: the scheduler's first run
    // of the new sensor (0.5-2 s after it was created, so it may land before or after the refresh
    // took the sensor down) or the next hour. So the row is read with noise=include (it is there
    // either way), then one more check confirms it and the default list shows it.
    type Ev = { kind: string; old_status: string; new_status: string; noise: string | null; message_code?: { code: string } };
    const downs = async (q: string): Promise<Ev[]> =>
      ((await api.get(`/api/events?sensor_id=${sensorId}${q}`)) as { items: Ev[] }).items.filter(
        (e) => e.kind === 'status_change' && e.old_status === 'up' && e.new_status === 'down',
      );
    const held = await downs('&noise=include');
    expect(held.map((e) => [e.message_code?.code, e.noise === null || e.noise === 'pending'])).toEqual([['cloud_deleting', true]]);
    const again = await api.post(`/api/sensors/${sensorId}/run`);
    expect(again.status, again.message).toBe('down');
    expect((await downs('')).map((e) => [e.message_code?.code, e.noise])).toEqual([['cloud_deleting', null]]);
    await shot3b(page, 'after-E-he-event');
    await page.goto('/settings?tab=cloud');
    const row = page.getByTestId('inv-card').locator(`tr[data-account="${INV_ACCOUNT}"]`);
    await expect(row).toBeVisible({ timeout: 20_000 });
    await row.getByTestId('inv-row-test').click();
    const dlg = page.getByTestId('inv-test-dialog');
    await dlg.getByTestId('inv-test-run').click();
    const result = dlg.getByTestId('inv-test-result');
    await expect(result).toHaveAttribute('data-ok', 'true', { timeout: 30_000 });
    await expect(result.locator('li[data-step="regions"]')).toContainText(`אזורים (1): ${INV_REGION}`);
    await expect(result.locator('li[data-step="permissions"]')).toContainText('קריאות המלאי מותרות');
    await expect(result.locator('li[data-step="identity"]')).toContainText(`חשבון ${INV_ACCOUNT}`);
    await shot3b(page, 'after-E-he-test-steps');
  } finally {
    await hebrew(page, false);
  }
});
