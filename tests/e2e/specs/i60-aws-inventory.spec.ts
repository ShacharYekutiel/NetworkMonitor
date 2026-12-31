// [1.10] The AWS inventory (feature `cloud_inventory`, OFF by default; architecture § 15.2, api.md § [4] "Cloud
// inventory") end to end, against the shared AWS mock ($BEDROCK_URL): the mock STS (static access key → account
// 111122223333) and the EC2 Describe* stub tests/sim/aws/mock_ec2_inventory.py (the world of
// backend/tests/cloud_fake.py, driven through $BEDROCK_URL/_inventory), reached only through the connection's
// sts / ec2 endpoint overrides:
//   OFF → no inventory card, /cloud is an unknown path, the UI calls no /api/cloud; ON → Settings › AWS › AWS
//   inventory › Add account (Test: ok + permissions step) → Save → Refresh now → OK; /cloud map (VPC by name, expand
//   → instance, resource panel), Resources search, IP lookup of a secondary address; a renamed VPC and a removed
//   subnet → Changes "updated" / "deleted"; a refused DescribeNatGateways → the card's region error and the Test's
//   "Missing permission" warning (still ok); [1.11] a site-to-site VPN connection in Resources (no key stored),
//   a refused DescribeVpnConnections names only that call; the cloud_resource_state sensor up while `available`, down with the state
//   while `modifying`; Delete account → its resources go; the stub saw only GetCallerIdentity / DescribeRegions /
//   Describe*, all SigV4-verified, nothing forbidden; OFF again. English, plus Hebrew RTL at 390 px (card, map).
// Leaves cloud_inventory OFF.
import { expect, test, type Page } from '@playwright/test';
import { apiAs, defaultGroupId, loginViaApi, type Api, uid } from '../lib/helpers';
import { horizontalOverflow, raw } from '../lib/lab';
import { tr } from '../lib/dash';
import { setFeatures } from '../lib/lab3';
import { PHASE3B, ensureAdminUser, shot3b } from '../lib/lab3b';
import {
  INV_ACCOUNT, INV_CONN, INV_REGION, accountStatus, changesOf, deleteCloudAccount, deleteInventoryConnection,
  ensureInventoryConnection, expectInventoryTrafficOnly, invMock, invWorld, lastChangeId, mockSeq, nameTag,
  refreshAndWait, resourceOf, waitRefreshed,
} from '../lib/inventory';

test.describe.configure({ mode: 'serial' });
test.skip(!PHASE3B, 'the shared AWS mock (Bedrock mock with the EC2 inventory stub) is not running');

const ADMIN_INV = { username: 'qa-inventory-admin', password: 'Inventory-admin-1' };
const ACCT_NAME = 'QA production (mock)';
const NAT_ACTION = 'ec2:DescribeNatGateways';
const ATT = 'tgw-attach-0qa1';
const TGW = 'tgw-0qa1';
const INVENTORY_ACTIONS = [
  'DescribeEgressOnlyInternetGateways', 'DescribeInstances', 'DescribeInternetGateways', 'DescribeNatGateways',
  'DescribeNetworkAcls', 'DescribeNetworkInterfaces', 'DescribeRegions', 'DescribeRouteTables',
  'DescribeSecurityGroupRules', 'DescribeSecurityGroups', 'DescribeSubnets', 'DescribeTransitGatewayAttachments',
  'DescribeTransitGateways', 'DescribeVpcPeeringConnections', 'DescribeVpcs', 'DescribeVpnConnections',
];
// [1.11] a site-to-site VPN connection (H12: VPN = router); DescribeVpnConnections also answers the tunnels'
// pre-shared keys and the customer gateway configuration, which the product never keeps
const VPN_ACTION = 'ec2:DescribeVpnConnections';
const VPN_ID = 'vpn-0qa1';
const VPN_PSK = 'QA-PSK-NEVER-STORED';
const VPN_TUNNELS = ['198.51.100.10', '198.51.100.20'];
const vpnItem = (statuses: string[]) => ({
  vpnConnectionId: VPN_ID, state: 'available', type: 'ipsec.1', customerGatewayId: 'cgw-0qa1',
  vpnGatewayId: 'vgw-0qa1', category: 'VPN', tagSet: nameTag('to-branch'),
  customerGatewayConfiguration: `<vpn_connection><pre_shared_key>${VPN_PSK}</pre_shared_key></vpn_connection>`,
  options: {
    staticRoutesOnly: false, outsideIpAddressType: 'PublicIpv4',
    tunnelOptionSet: VPN_TUNNELS.map((ip) => ({ outsideIpAddress: ip, preSharedKey: VPN_PSK })),
  },
  vgwTelemetry: VPN_TUNNELS.map((ip, i) => ({ outsideIpAddress: ip, status: statuses[i], statusMessage: '' })),
});

let admin: Api; // the run's admin (features)
let api: Api; // own admin: own Test rate-limit bucket
let seq0 = 0;

async function hebrew(page: Page, on: boolean): Promise<void> {
  await page.request.patch('/api/auth/me', { data: { language: on ? 'he' : 'en' } });
  await page.addInitScript((l) => localStorage.setItem('netmon.lang', l), on ? 'he' : 'en');
}
/** Every /api/cloud request of the inventory the page makes from now on ([1.11 stage I] the shared
 * connections and the traffic sources moved under /api/cloud too; they are not the inventory's). */
function cloudCalls(page: Page): string[] {
  const seen: string[] = [];
  page.on('request', (r) => {
    const p = new URL(r.url()).pathname;
    const shared = ['/api/cloud/connections', '/api/cloud/external-id', '/api/cloud/traffic/'].some((x) => p.startsWith(x));
    if (p.startsWith('/api/cloud') && !shared) seen.push(`${r.method()} ${r.url()}`);
  });
  return seen;
}
async function expectOffUi(page: Page): Promise<void> {
  const calls = cloudCalls(page);
  await page.goto('/settings?tab=cloud');
  await expect(page.locator('main')).toContainText(tr('settings.tab.cloud'));
  await page.waitForLoadState('networkidle');
  await expect(page.getByTestId('inv-card')).toHaveCount(0);
  await expect(page.getByText(tr('awsInventory.title'), { exact: true })).toHaveCount(0);
  await page.goto('/cloud');
  await expect(page.locator('main').getByText(tr('errors.not_found'))).toBeVisible();
  await expect(page.getByTestId('cloud-page')).toHaveCount(0);
  await page.waitForLoadState('networkidle');
  expect(calls, 'no /api/cloud call from the UI while OFF').toEqual([]);
}
function accountRow(page: Page) {
  return page.getByTestId('inv-card').locator(`tr[data-account="${INV_ACCOUNT}"]`);
}

test.beforeAll(async () => {
  test.setTimeout(120_000);
  admin = await apiAs();
  api = await ensureAdminUser(admin, ADMIN_INV);
  // a rerun starts clean: no account of this spec (its resources go with it), feature OFF
  await setFeatures(admin, { cloud_inventory: true });
  await deleteCloudAccount(admin);
  await setFeatures(admin, { cloud_inventory: false });
  await invMock({ reset: true });
  seq0 = await mockSeq();
});

test.afterAll(async () => {
  if (!admin) return;
  await setFeatures(admin, { cloud_inventory: true }).catch(() => undefined);
  await deleteCloudAccount(admin).catch(() => undefined);
  await deleteInventoryConnection(admin).catch(() => undefined);
  await setFeatures(admin, { cloud_inventory: false }).catch(() => undefined);
  await invMock({ reset: true }).catch(() => undefined);
  await api?.patch('/api/auth/me', { language: 'en' }).catch(() => undefined);
});

test('feature OFF: no AWS inventory card, /cloud is an unknown path, the UI calls no /api/cloud, the API answers 409', async ({ page }) => {
  await loginViaApi(page, ADMIN_INV, '/');
  await expectOffUi(page);
  for (const [m, p] of [['GET', '/api/cloud/status'], ['GET', '/api/cloud/accounts'], ['GET', '/api/cloud/graph']] as const) {
    const r = await raw(api, m, p);
    expect(r.status, `${m} ${p}`).toBe(409);
    expect(r.body.error.code).toBe('feature_disabled');
  }
  expect((await mockSeq()) - seq0, 'no AWS request while OFF').toBe(0);
});

test('ON: Settings › AWS › AWS inventory › Add account → Test (ok, permissions) → Save', async ({ page }) => {
  test.setTimeout(120_000);
  await setFeatures(admin, { cloud_inventory: true });
  const conn = await ensureInventoryConnection(admin);
  await loginViaApi(page, ADMIN_INV, '/settings?tab=cloud');
  const card = page.getByTestId('inv-card');
  await expect(card).toBeVisible({ timeout: 20_000 });
  await expect(page.getByText(tr('awsInventory.title'), { exact: true })).toBeVisible();
  await expect(card).toContainText(tr('awsInventory.accounts.empty'));
  await page.getByTestId('inv-add').click();
  const form = page.getByTestId('inv-account-form');
  await expect(form).toBeVisible();
  await form.getByTestId('inv-account-id').fill(INV_ACCOUNT);
  await form.getByTestId('inv-name').fill(ACCT_NAME);
  await form.getByTestId('access-connection').selectOption(String(conn.id)); // label: the name (+ "(default)")
  await expect(form.getByTestId('access-connection').locator('option:checked')).toContainText(INV_CONN);
  await form.getByTestId('inv-regions').fill(INV_REGION);
  await form.getByTestId('inv-test').click();
  const result = form.getByTestId('inv-test-result');
  await expect(result).toHaveAttribute('data-ok', 'true', { timeout: 30_000 });
  for (const step of ['identity', 'account', 'regions', `ec2:${INV_REGION}`, 'permissions'])
    await expect(result.locator(`li[data-step="${step}"]`), `step ${step}`).toHaveAttribute('data-ok', 'true');
  await expect(result.locator('li[data-step="permissions"]')).toContainText('all 15 inventory calls allowed');
  await expect(result.getByTestId('inv-test-ok')).toHaveText(tr('awsInventory.test.ok'));
  await expect(result.getByTestId('inv-test-regions')).toHaveText(INV_REGION);
  await expect(result.locator('[data-warning]')).toHaveCount(0);
  await shot3b(page, 'i60-test-ok');
  await form.getByTestId('inv-save').click();
  await expect(form).toHaveCount(0);
  await expect(accountRow(page)).toContainText(ACCT_NAME);
  await expect(accountRow(page)).toContainText(INV_REGION);
  const accts = (await api.get('/api/cloud/accounts')) as any[];
  const a = accts.find((x) => x.account_id === INV_ACCOUNT);
  expect(a, 'saved account').toBeTruthy();
  expect(a.connection_id).toBe(conn.id);
  expect(a.regions).toEqual([INV_REGION]);
});

test('Refresh now (UI) → the refresh runs → the card shows OK', async ({ page }) => {
  test.setTimeout(180_000);
  // a new account is refreshed at the collector's next tick on its own: let that one finish first, so the
  // button's request can never meet a running refresh (409)
  await waitRefreshed(api, null);
  const before = (await accountStatus(api)).last_refresh;
  await loginViaApi(page, ADMIN_INV, '/settings?tab=cloud');
  const row = accountRow(page);
  await expect(row).toBeVisible({ timeout: 20_000 });
  await row.getByTestId('inv-refresh').click();
  await expect(page.getByText(tr('awsInventory.refresh.started'))).toBeVisible();
  const st = await waitRefreshed(api, before);
  expect(st.status.error).toBeNull();
  expect(st.status.regions[INV_REGION].errors ?? {}).toEqual({});
  // the card polls the status while a refresh runs or waits (every 10 s)
  await expect(row.locator('[data-health]')).toHaveAttribute('data-health', 'ok', { timeout: 30_000 });
  await expect(row.locator('[data-health]')).toHaveText(tr('awsInventory.health.ok'));
  const counts = (await api.get('/api/cloud/status')).counts;
  for (const [t, n] of Object.entries({ vpc: 1, subnet: 2, route_table: 2, igw: 1, eni: 1, instance: 1, security_group: 1, network_acl: 1 }))
    expect(counts[t] ?? 0, `live ${t}`).toBeGreaterThanOrEqual(n);
  await shot3b(page, 'i60-card-ok');
});

test('/cloud: the map shows the VPC by name, a click expands it, the resource panel, Resources search, IP lookup', async ({ page }) => {
  test.setTimeout(120_000);
  await loginViaApi(page, ADMIN_INV, '/cloud');
  await expect(page.getByTestId('cloud-page')).toBeVisible();
  await expect(page.getByTestId('cloud-graph')).toBeVisible({ timeout: 20_000 });
  await page.getByTestId('map-account').selectOption(INV_ACCOUNT); // reruns / other specs: only this account
  const list = page.getByTestId('map-node-list');
  await list.locator('summary').click();
  const vpc = list.locator('[data-node="vpc:vpc-1"]');
  await expect(vpc).toContainText('prod (vpc-1)');
  await expect(vpc).toHaveAttribute('aria-expanded', 'false');
  await expect(list.locator('[data-node="subnet:subnet-1"]')).toContainText('web-a');
  await expect(list.locator('[data-node="instance:i-1"]')).toHaveCount(0);
  await vpc.click();
  await expect(vpc).toHaveAttribute('aria-expanded', 'true');
  const inst = list.locator('[data-node="instance:i-1"]');
  await expect(inst).toContainText('web-1 (i-1)');
  await expect(page.getByTestId('map-collapse-all')).toBeVisible();
  await shot3b(page, 'i60-map-expanded');
  await inst.click();
  const panel = page.getByTestId('cloud-resource-panel');
  await expect(panel).toBeVisible();
  await expect(panel).toContainText('web-1');
  await expect(panel).toContainText('i-1');
  await expect(panel).toContainText('running');
  await expect(panel).toContainText(INV_ACCOUNT);
  await expect(panel.getByTestId('panel-data')).toContainText('t3.small');
  await shot3b(page, 'i60-resource-panel');
  await page.keyboard.press('Escape');
  await expect(panel).toBeHidden();
  // Resources: search by name
  await page.goto('/cloud?tab=resources');
  const res = page.getByTestId('cloud-resources');
  await expect(res).toBeVisible();
  await res.getByTestId('res-q').fill('web-b');
  await expect(res.locator('tr[data-resource]')).toHaveCount(1, { timeout: 15_000 });
  const row = res.locator('tr[data-resource]').first();
  await expect(row).toContainText('subnet-2');
  await expect(row).toContainText('10.0.2.0/24');
  await row.click();
  await expect(panel).toContainText('subnet-2');
  await page.keyboard.press('Escape');
  // IP lookup of the ENI's secondary address
  const ip = await api.get('/api/cloud/ip/10.0.1.11');
  expect(ip.eni_id).toBe('eni-1');
  expect(ip.account_id).toBe(INV_ACCOUNT);
  expect(ip.vpc_id).toBe('vpc-1');
  expect((await raw(api, 'GET', '/api/cloud/ip/10.0.9.99')).status).toBe(404);
});

test('a renamed VPC and a removed subnet → Changes shows "updated" and (after two misses) "deleted"', async ({ page }) => {
  test.setTimeout(240_000);
  const after = await lastChangeId(api);
  const w = await invWorld();
  w.vpc[0].tagSet = nameTag('prod-renamed');
  await invMock({ patch: { [INV_REGION]: { vpc: w.vpc, subnet: w.subnet.filter((s: any) => s.subnetId !== 'subnet-2') } } });
  await refreshAndWait(api);
  expect((await changesOf(api, 'vpc-1', after)).map((c) => c.kind)).toEqual(['updated']);
  expect(await changesOf(api, 'subnet-2', after), 'one miss is not a deletion').toEqual([]);
  expect(await resourceOf(api, 'subnet', 'subnet-2')).toBeTruthy();
  await refreshAndWait(api);
  const upd = (await changesOf(api, 'vpc-1', after))[0];
  const del = await changesOf(api, 'subnet-2', after);
  expect(del.map((c) => c.kind)).toEqual(['deleted']);
  expect(await resourceOf(api, 'subnet', 'subnet-2')).toBeUndefined();
  expect((await resourceOf(api, 'subnet', 'subnet-2', true))?.deleted_at).toBeTruthy();
  expect((await resourceOf(api, 'vpc', 'vpc-1'))?.name).toBe('prod-renamed');
  await loginViaApi(page, ADMIN_INV, '/cloud?tab=changes');
  const chg = page.getByTestId('cloud-changes');
  await expect(chg).toBeVisible();
  const u = chg.locator(`li[data-change="${upd.id}"]`);
  await expect(u.locator('[data-kind]')).toHaveAttribute('data-kind', 'updated');
  await expect(u.locator('[data-kind]')).toHaveText(tr('cloud.kind.updated'));
  await expect(u).toContainText('vpc-1');
  await expect(u).toContainText('prod-renamed');
  const d = chg.locator(`li[data-change="${del[0].id}"]`);
  await expect(d.locator('[data-kind]')).toHaveAttribute('data-kind', 'deleted');
  await expect(d.locator('[data-kind]')).toHaveText(tr('cloud.kind.deleted'));
  await expect(d).toContainText('subnet-2');
  await chg.getByTestId('chg-kind').selectOption('deleted');
  await expect(d).toBeVisible();
  await expect(u).toHaveCount(0);
  await shot3b(page, 'i60-changes');
});

test('a refused DescribeNatGateways: the card shows the region error, the Test warns "Missing permission" and is ok', async ({ page }) => {
  test.setTimeout(180_000);
  await invMock({ modes: { DescribeNatGateways: 'denied' } });
  try {
    const st = await refreshAndWait(api);
    expect(st.status.regions[INV_REGION].errors).toEqual({ [NAT_ACTION]: 'UnauthorizedOperation' });
    // only the code is stored, never AWS's message (it can carry an encoded policy document)
    expect(JSON.stringify(await api.get('/api/cloud/accounts'))).not.toContain('Encoded authorization failure');
    await loginViaApi(page, ADMIN_INV, '/settings?tab=cloud');
    const row = accountRow(page);
    await expect(row.locator('[data-health]')).toHaveAttribute('data-health', 'errors', { timeout: 20_000 });
    const details = page.locator(`tr[data-account-details="${INV_ACCOUNT}"]`);
    await expect(details.locator(`[data-region="${INV_REGION}"] [data-region-error="${NAT_ACTION}"]`))
      .toHaveText(`${NAT_ACTION}: UnauthorizedOperation`);
    await shot3b(page, 'i60-card-denied');
    // the saved account's Test: a refused inventory action is a warning, not a failure
    await row.getByTestId('inv-row-test').click();
    const dlg = page.getByTestId('inv-test-dialog');
    await expect(dlg).toBeVisible();
    await dlg.getByTestId('inv-test-run').click();
    const result = dlg.getByTestId('inv-test-result');
    await expect(result).toHaveAttribute('data-ok', 'true', { timeout: 30_000 });
    await expect(result.locator(`[data-warning="missing:${NAT_ACTION}"]`))
      .toHaveText(`${tr('awsInventory.warning.missing')} ${NAT_ACTION}`);
    await expect(result.locator('li[data-step="permissions"]')).toHaveAttribute('data-ok', 'true');
    await expect(result.locator('li[data-step="permissions"]')).toContainText(NAT_ACTION);
    await expect(result.getByTestId('inv-test-ok')).toHaveText(tr('awsInventory.test.okWarnings'));
    await shot3b(page, 'i60-test-missing');
    await page.keyboard.press('Escape');
    await expect(dlg).toHaveCount(0);
    // the Test's result is kept on the account (last_test, with the missing action)
    await expect(page.locator(`tr[data-account-details="${INV_ACCOUNT}"]`).getByTestId('inv-last-test-missing'))
      .toContainText(NAT_ACTION);
  } finally {
    await invMock({ modes: { DescribeNatGateways: null } });
  }
});

test('[1.11] a site-to-site VPN connection: stored without its keys, listed in Resources; a refused DescribeVpnConnections names only that call', async ({ page }) => {
  test.setTimeout(240_000);
  await invMock({ patch: { [INV_REGION]: { vpn_connection: [vpnItem(['UP', 'DOWN'])] } } });
  try {
    const st = await refreshAndWait(api);
    expect(st.status.regions[INV_REGION].errors ?? {}).toEqual({});
    const vpn = await resourceOf(api, 'vpn_connection', VPN_ID);
    expect(vpn?.state).toBe('available');
    expect(vpn?.name).toBe('to-branch');
    expect(vpn?.data.tunnels).toEqual([
      { outside_ip: VPN_TUNNELS[0], status: 'UP' },
      { outside_ip: VPN_TUNNELS[1], status: 'DOWN' },
    ]);
    expect(JSON.stringify(await api.get(`/api/cloud/resources?type=vpn_connection`))).not.toContain(VPN_PSK);
    await loginViaApi(page, ADMIN_INV, '/cloud?tab=resources');
    const res = page.getByTestId('cloud-resources');
    await expect(res).toBeVisible();
    await res.getByTestId('res-type').selectOption('vpn_connection');
    await expect(res.locator('tr[data-resource]')).toHaveCount(1, { timeout: 15_000 });
    const row = res.locator('tr[data-resource]').first();
    await expect(row).toContainText(VPN_ID);
    await expect(row).toContainText('to-branch');
    await expect(row).toContainText(tr('cloud.nodeType.vpn_connection'));
    await shot3b(page, 'i60-vpn-resources');
    // refused on its own: that call's code only, everything else refreshed, the VPN row kept
    await invMock({ modes: { DescribeVpnConnections: 'denied' } });
    const st2 = await refreshAndWait(api);
    expect(st2.status.error).toBeNull();
    expect(st2.status.regions[INV_REGION].errors).toEqual({ [VPN_ACTION]: 'UnauthorizedOperation' });
    expect(st2.status.regions[INV_REGION].counts.vpc).toBe(1);
    expect((await resourceOf(api, 'vpn_connection', VPN_ID))?.deleted_at ?? null).toBeNull();
    await page.goto('/settings?tab=cloud');
    const details = page.locator(`tr[data-account-details="${INV_ACCOUNT}"]`);
    await expect(details.locator(`[data-region="${INV_REGION}"] [data-region-error="${VPN_ACTION}"]`))
      .toHaveText(`${VPN_ACTION}: UnauthorizedOperation`, { timeout: 20_000 });
    await shot3b(page, 'i60-card-vpn-denied');
  } finally {
    await invMock({ modes: { DescribeVpnConnections: null } });
  }
});

test('the cloud_resource_state sensor: up while available, down with the state while modifying', async () => {
  test.setTimeout(240_000);
  await invMock({
    patch: {
      [INV_REGION]: {
        tgw: [{ transitGatewayId: TGW, state: 'available', ownerId: INV_ACCOUNT, tagSet: nameTag('core') }],
        tgw_attachment: [{
          transitGatewayAttachmentId: ATT, transitGatewayId: TGW, transitGatewayOwnerId: INV_ACCOUNT,
          resourceType: 'vpc', resourceId: 'vpc-1', resourceOwnerId: INV_ACCOUNT, state: 'available',
          tagSet: nameTag('to-onprem'),
        }],
      },
    },
  });
  const st = await refreshAndWait(api); // also the first refresh without the refused NAT / VPN call
  expect(st.status.regions[INV_REGION].errors ?? {}).toEqual({});
  expect((await resourceOf(api, 'tgw_attachment', ATT))?.state).toBe('available');
  const types = ((await api.get('/api/sensor-types')).items as any[]).map((t) => t.type);
  expect(types).toContain('cloud_resource_state');
  const dev = await api.post('/api/devices', { group_id: await defaultGroupId(api), name: uid('qa-inv-tgw'), host: '127.0.0.1', auto_sensors: [] });
  try {
    const s = await api.post('/api/sensors', {
      device_id: dev.id, type: 'cloud_resource_state', name: 'QA TGW attachment', interval_s: 300,
      // [1.11 stage I] one cloud resource-state sensor: provider / resource_type / resource_id
      config: { provider: 'aws', resource_type: 'tgw_attachment', account_id: INV_ACCOUNT, resource_id: ATT },
    });
    let r = await api.post(`/api/sensors/${s.id}/run`);
    expect(r.status, r.message).toBe('up');
    expect(r.message).toBe(`to-onprem (${ATT}): available`);
    await invMock({
      patch: {
        [INV_REGION]: {
          tgw_attachment: [{
            transitGatewayAttachmentId: ATT, transitGatewayId: TGW, transitGatewayOwnerId: INV_ACCOUNT,
            resourceType: 'vpc', resourceId: 'vpc-1', resourceOwnerId: INV_ACCOUNT, state: 'modifying',
            tagSet: nameTag('to-onprem'),
          }],
        },
      },
    });
    await refreshAndWait(api);
    r = await api.post(`/api/sensors/${s.id}/run`);
    expect(r.status, r.message).toBe('down');
    expect(r.message).toBe(`to-onprem (${ATT}): modifying`);
    expect((await api.get(`/api/sensors/${s.id}`)).status).toBe('down');
    await api.del(`/api/sensors/${s.id}`);
  } finally {
    await raw(api, 'DELETE', `/api/devices/${dev.id}`);
  }
});

test('Hebrew, RTL, 390 px: the AWS inventory card and the cloud map — no horizontal overflow', async ({ page }) => {
  test.setTimeout(120_000);
  await page.setViewportSize({ width: 390, height: 844 });
  await loginViaApi(page, ADMIN_INV, '/');
  await hebrew(page, true);
  try {
    await page.goto('/settings?tab=cloud');
    await expect(page.locator('html')).toHaveAttribute('dir', 'rtl');
    const card = page.getByTestId('inv-card');
    await expect(card).toBeVisible({ timeout: 20_000 });
    await expect(page.getByText(tr('awsInventory.title', {}, 'he'), { exact: true })).toBeVisible();
    await expect(accountRow(page).locator('[data-health]')).toHaveText(tr('awsInventory.health.ok', {}, 'he'));
    await card.scrollIntoViewIfNeeded();
    let o = await horizontalOverflow(page);
    expect(o.scrollWidth, 'Settings › AWS (inventory card) at 390 px').toBeLessThanOrEqual(o.clientWidth + 1);
    await shot3b(page, 'i60-he-390-card');
    await page.goto('/cloud');
    await expect(page.getByTestId('cloud-graph')).toBeVisible({ timeout: 20_000 });
    await expect(page.getByRole('tab', { name: tr('cloud.tab.map', {}, 'he') })).toBeVisible();
    const list = page.getByTestId('map-node-list');
    await list.locator('summary').click();
    await expect(list.locator('[data-node="vpc:vpc-1"]')).toContainText('prod-renamed (vpc-1)');
    o = await horizontalOverflow(page);
    expect(o.scrollWidth, '/cloud map at 390 px').toBeLessThanOrEqual(o.clientWidth + 1);
    await page.getByTestId('cloud-graph').scrollIntoViewIfNeeded();
    await shot3b(page, 'i60-he-390-map');
  } finally {
    await hebrew(page, false);
  }
});

test('Delete account (UI) → its resources are gone', async ({ page }) => {
  await loginViaApi(page, ADMIN_INV, '/settings?tab=cloud');
  const row = accountRow(page);
  await expect(row).toBeVisible({ timeout: 20_000 });
  await row.getByTestId('inv-delete').click();
  const dlg = page.getByRole('dialog');
  await expect(dlg).toContainText(ACCT_NAME);
  await dlg.getByRole('button', { name: tr('common.delete'), exact: true }).click();
  await expect(row).toHaveCount(0);
  expect(((await api.get('/api/cloud/accounts')) as any[]).some((a) => a.account_id === INV_ACCOUNT)).toBe(false);
  const left = await api.get(`/api/cloud/resources?account_id=${INV_ACCOUNT}&include_deleted=true`);
  expect(left.total, 'resources of the deleted account').toBe(0);
  expect((await raw(api, 'GET', '/api/cloud/ip/10.0.1.11')).status).toBe(404);
});

test('the stubs saw only GetCallerIdentity / DescribeRegions / Describe*, all SigV4-verified, nothing forbidden', async () => {
  const seen = await expectInventoryTrafficOnly(seq0);
  expect(seen.actions).toEqual(INVENTORY_ACTIONS);
  expect(seen.sts).toBeGreaterThan(0);
  expect(seen.ec2).toBeGreaterThan(INVENTORY_ACTIONS.length);
  const inv = await invMock(undefined, seq0);
  expect(inv.requests.length).toBe(seen.ec2);
  expect(inv.requests.every((e) => e.sig?.ok && e.sig?.error === null)).toBe(true);
  expect(new Set(inv.requests.map((e) => e.region))).toEqual(new Set(['us-east-1', INV_REGION]));
});

test('turn OFF: no card, /cloud is an unknown path again, the UI calls no /api/cloud', async ({ page }) => {
  await setFeatures(admin, { cloud_inventory: false });
  await loginViaApi(page, ADMIN_INV, '/');
  await expectOffUi(page);
  expect((await raw(api, 'GET', '/api/cloud/status')).status).toBe(409);
});
