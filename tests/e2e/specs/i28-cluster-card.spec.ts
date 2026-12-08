// [infra-S4] i28 — the "Failover cluster" card and the cluster's events (plan S4-Q2; api.md § [infra-S4]
// `ClusterSource`, node order, "Event list"; architecture § IT.9.1). Real backend + the multi-node WS-Man simulator
// (tests/sim/winrm/cluster: three nodes of a 2022 cluster, the account `cluster_read`), bound through the API (the
// dialog is i27's), he / en at 1280 / 390:
// - the card: the cluster's name (its device: MSCluster_Cluster is denied to read-only access) and quorum (the
//   witness resource), "collected via node N1", every node with its state and whether it can
//   collect, the node order;
// - the order editor: N3 moved to the top and saved → the order is stored and the next pass is collected via N3;
// - failover shown: the collection node goes down (refuses connections) → the card says "collected via" the next
//   node and lists the failed node under "Node failures", its state becomes down; a role moved to another node →
//   the "role moved" event (OwnerNode A → B);
// - the cluster's events (each node's System log, FailoverClustering) in the event list with the node's tag;
// - at every step: no connection to the cluster's own address, only read-only operations on the nodes.
// Restores every toggle / preference it changes and deletes what it creates.
import { expect, test, type Browser, type Page } from '@playwright/test';
import { randomBytes } from 'node:crypto';
import { ADMIN, Api, BASE_URL, apiAs, defaultGroupId, loginViaApi } from '../lib/helpers';
import { publicFeatures, restoreAccount, saveAccount, setFeatures, setLook, tr, type AccountState } from '../lib/dash';
import { bindServer, clusterNodeDevice, clusterScenario, expectClusterReadOnly, startWinrmCluster, type WinrmCluster } from '../lib/winrmSim';

test.describe.configure({ mode: 'serial' });

type Lang = 'en' | 'he';
let admin: Api;
let was: boolean | undefined;
let cl: WinrmCluster | null = null;
let root = 0;
let state: AccountState | null = null;
const dev: Record<string, number> = {};
let clu = 0;
let bid = 0;
const cleanup: (() => Promise<unknown>)[] = [];
const N = (i: number) => `${cl!.name.replace(/-01$/, '')}-N${i}`;
const source = () => admin.get(`/api/infra/clusters/${bid}`);

test.beforeAll(async () => {
  test.setTimeout(420_000);
  admin = await apiAs();
  const f = await publicFeatures(admin);
  test.skip(!('infra_servers' in f), 'the backend does not register infra_servers');
  was = !!f.infra_servers;
  await setFeatures(admin, { infra_servers: true });
  cl = await startWinrmCluster({ prefix: `Q28${randomBytes(2).toString('hex')}`, nodes: 3, base: '127.0.0.160' });
  root = await defaultGroupId(admin);
  for (const i of [1, 2, 3]) {
    dev[N(i)] = await clusterNodeDevice(admin, cl, N(i), root);
    cleanup.push(() => deleteDevice(dev[N(i)]));
  }
  await bindServer(admin, dev[N(1)]); // the seed
  // cluster events written now: the first read of each node's System log (the look-back) takes them
  await clusterScenario(cl, 'add_event', { node: N(2), etype: 1, code: 1069, message: `Cluster resource 'QA-FS01 File Server' failed on ${N(2)}.` });
  await clusterScenario(cl, 'add_event', { node: N(3), etype: 2, code: 1126, message: `Cluster network interface '${N(3)} - Ethernet 2' is unreachable.` });
  clu = (await admin.post('/api/devices', { group_id: root, name: cl.name, host: cl.address, auto_sensors: [], infra_kind: 'service' })).id;
  cleanup.push(() => deleteDevice(clu));
  bid = (
    await admin.post(`/api/devices/${clu}/bindings`, {
      template_id: 'windows_failover_cluster',
      dry_run: false,
      cluster: { seed_device_id: dev[N(1)], nodes: { group_id: root } },
    })
  ).id;
  // the first collection: every node linked, collected via the seed
  await expect
    .poll(
      async () => {
        const s = await source();
        return [s.nodes.filter((n: any) => n.device_id !== null).length, s.collection_device?.id ?? null];
      },
      { timeout: 300_000, intervals: [3000], message: 'the nodes linked and the first pass collected' },
    )
    .toEqual([3, dev[N(1)]]);
});

test.afterAll(async ({ browser }) => {
  for (const c of cleanup.reverse()) await c().catch(() => undefined);
  if (was !== undefined) await setFeatures(admin, { infra_servers: was });
  if (state) {
    const ctx = await browser.newContext({ baseURL: BASE_URL });
    const p = await ctx.newPage();
    await loginViaApi(p, ADMIN, '/', { keepPrefs: true });
    await restoreAccount(p, state);
    await ctx.close();
  }
  if (cl) {
    await expectClusterReadOnly(cl).catch((e) => test.info().annotations.push({ type: 'read-only proof', description: String(e) }));
    cl.stop();
  }
});

async function deleteDevice(id: number): Promise<void> {
  const bs = await admin.get(`/api/devices/${id}/bindings`).catch(() => ({ items: [] }));
  for (const b of bs.items ?? bs) await admin.call('DELETE', `/api/bindings/${b.id}?sensors=delete&devices=delete`, undefined, [204, 404, 422]);
  await admin.call('DELETE', `/api/devices/${id}`, undefined, [204, 404]);
}

async function open(browser: Browser, lang: Lang, width: number): Promise<{ page: Page; errors: string[] }> {
  const ctx = await browser.newContext({ baseURL: BASE_URL, viewport: { width, height: width > 640 ? 1000 : 844 } });
  const page = await ctx.newPage();
  const errors: string[] = [];
  page.on('pageerror', (e) => errors.push(e.message));
  await loginViaApi(page, ADMIN, '/', { keepPrefs: true });
  if (!state) state = await saveAccount(page);
  await setLook(page, lang, 'light');
  return { page, errors };
}

async function card(page: Page) {
  await page.goto(`/devices/${clu}`);
  const c = page.getByTestId('cluster-card');
  await expect(c).toBeVisible({ timeout: 30_000 });
  return c;
}
const nodeRow = (c: ReturnType<Page['getByTestId']>, name: string) => c.locator(`[data-testid="cluster-card-node"][data-name="${name}"]`);
const viaLine = (c: ReturnType<Page['getByTestId']>) => c.getByTestId('cluster-collection');

// ------------------------------------------------------------------------------------------------ the card
for (const [lang, width] of [['en', 1280], ['he', 390], ['he', 1280], ['en', 390]] as const) {
  test(`the card: facts, collected via the seed, nodes with state / collecting, the order — ${lang}, ${width} px`, async ({ browser }) => {
    test.setTimeout(120_000);
    const s = await source();
    const via = s.collection_device.name;
    const { page, errors } = await open(browser, lang, width);
    const c = await card(page);
    // MSCluster_Cluster is denied to the read-only account (owner's DAG preview, finding 1): no FQDN is read, the
    // card names the cluster by its device; the quorum comes from the witness resource
    await expect(c.getByTestId('cluster-facts')).toContainText(cl!.name);
    await expect(c.getByTestId('cluster-facts')).not.toContainText(`${cl!.name}.example.test`);
    await expect(c.getByTestId('cluster-quorum')).toContainText('File Share Witness');
    await expect(viaLine(c)).toContainText(tr('infra.s4.card.via', { node: via }, lang));
    for (const i of [1, 2, 3]) {
      const row = nodeRow(c, N(i));
      await expect(row, N(i)).toBeVisible();
      await expect(row.getByTestId('cluster-node-collecting')).toHaveAttribute('data-collecting', 'true');
    }
    const order = c.getByTestId('cluster-order-item');
    await expect(order).toHaveCount(3);
    await expect(order.first()).toContainText(s.node_order.length ? s.nodes.find((n: any) => n.device_id === s.node_order[0]).name : N(1));
    expect(errors).toEqual([]);
    await page.context().close();
  });
}

// ------------------------------------------------------------------------------------------------ the views (owner's recheck)
// v3: the MSCluster_* enumerations as words (column `map`), NodeHighestVersion as major.minor (2022: 11 << 16 | 8 →
// "11.8", never "720,904"), every role's own state (the core groups have no sensor), the networks' address columns
const WORDS = {
  en: { up: 'Up', notInit: 'Not initiated', online: 'Online', clusterGroup: 'Cluster group', vm: 'Virtual machine', netUp: 'Up', both: 'Cluster and client', none: 'None' },
  he: { up: 'פעיל', notInit: 'לא התחיל', online: 'מקוון', clusterGroup: 'קבוצת האשכול', vm: 'מכונה וירטואלית', netUp: 'פעילה', both: 'אשכול ולקוחות', none: 'ללא' },
} as const;
for (const [lang, width] of [['en', 1280], ['he', 390]] as const) {
  test(`the views: states as words, the version as major.minor, every role's state — ${lang}, ${width} px`, async ({ browser }) => {
    test.setTimeout(120_000);
    const roles = await admin.get(`/api/bindings/${bid}/views/roles`);
    expect(roles.columns.map((c: any) => c.field)).toEqual(['label', 'attr.State', 'attr.OwnerNode', 'attr.GroupType']);
    expect(roles.columns[1].map['0'].en).toBe('Online');
    const nets = await admin.get(`/api/bindings/${bid}/views/networks`);
    expect(nets.columns.filter((c: any) => c.address).map((c: any) => c.field)).toEqual(['attr.Address', 'attr.AddressMask']);
    const w = WORDS[lang];
    const { page, errors } = await open(browser, lang, width);
    await page.goto(`/devices/${clu}?tab=views`);
    const unit = width < 640 ? 'view-card' : 'view-row';
    const table = (v: string) => page.locator(`[data-testid="view-table"][data-view="${v}"]`);
    // the mapped / formatted cells of a row (each keeps its raw value in data-raw)
    const shown = (v: string, text: string) => table(v).getByTestId(unit).filter({ hasText: text }).locator('bdi[data-raw]');
    // nodes: State 0 → Up, Drain 0 → Not initiated, highest version 11 << 16 | 8 → 11.8 (not "720,904")
    for (const i of [1, 2, 3]) await expect(shown('nodes', N(i)), N(i)).toHaveText([w.up, w.notInit, '11.8'], { timeout: 30_000 });
    await expect(shown('nodes', N(1)).nth(2)).toHaveAttribute('data-raw', String((11 << 16) | 8));
    // roles: the core Cluster Group (no sensor) shows its state and type in words, not "—"
    await expect(shown('roles', 'Cluster Group')).toHaveText([w.online, w.clusterGroup]);
    await expect(shown('roles', 'QA-VM01')).toHaveText([w.online, w.vm]);
    // networks: state and role in words
    await expect(shown('networks', 'Cluster Network 1')).toHaveText([w.netUp, w.both]);
    await expect(shown('networks', 'Cluster Network 3').nth(1)).toHaveText(w.none);
    expect(errors).toEqual([]);
    await page.context().close();
  });
}

// ------------------------------------------------------------------------------------------------ the order editor
test('order editor: N3 to the top, saved → stored, the next pass collected via N3 — en, 1280 px', async ({ browser }) => {
  test.setTimeout(300_000);
  const { page, errors } = await open(browser, 'en', 1280);
  const c = await card(page);
  const item = (name: string) => c.locator('[data-testid="cluster-order-item"]', { hasText: name });
  await expect(c.getByTestId('cluster-order-save')).toBeDisabled();
  while ((await c.getByTestId('cluster-order-item').first().textContent())?.includes(N(3)) !== true) {
    await item(N(3)).getByTestId('cluster-order-up').click();
  }
  await c.getByTestId('cluster-order-save').click();
  await expect.poll(async () => (await source()).node_order[0], { timeout: 30_000 }).toBe(dev[N(3)]);
  await expect.poll(async () => (await source()).collection_device?.id, { timeout: 180_000, intervals: [3000] }).toBe(dev[N(3)]);
  await page.reload();
  await expect(viaLine(page.getByTestId('cluster-card'))).toContainText(N(3), { timeout: 30_000 });
  // back to N1, N2, N3 (API) for the next steps: the failover test expects N2 to be the next node after N1
  await admin.put(`/api/infra/clusters/${bid}/node-order`, { device_ids: [1, 2, 3].map((i) => dev[N(i)]) });
  expect((await source()).node_order).toEqual([1, 2, 3].map((i) => dev[N(i)]));
  await expect.poll(async () => (await source()).collection_device?.id, { timeout: 180_000, intervals: [3000] }).toBe(dev[N(1)]);
  await expectClusterReadOnly(cl!);
  expect(errors).toEqual([]);
  await page.context().close();
});

// ------------------------------------------------------------------------------------------------ failover shown
test('failover shown: the collection node down → via the next node, the failure listed, its state down; a role moved → event — he, 390 px', async ({ browser }) => {
  test.setTimeout(600_000);
  const before = (await source()).collection_device.id;
  expect(before).toBe(dev[N(1)]);
  await clusterScenario(cl!, 'node_down', { node: N(1) });
  try {
    await expect
      .poll(async () => (await source()).collection_device?.id, { timeout: 240_000, intervals: [3000], message: 'the pass moved to the next node' })
      .toBe(dev[N(2)]);
    const s = await source();
    const f = s.node_failures.find((x: any) => x.device_id === dev[N(1)]);
    expect(f, JSON.stringify(s.node_failures)).toBeTruthy();
    expect(f.step).toBe('connect');
    expect(['refused', 'unreachable']).toContain(f.class);
    await expect
      .poll(async () => (await source()).nodes.find((n: any) => n.name === N(1)).state, { timeout: 180_000, intervals: [3000] })
      .toBe('down');
    const { page, errors } = await open(browser, 'he', 390);
    const c = await card(page);
    await expect(viaLine(c)).toContainText(tr('infra.s4.card.via', { node: N(2) }, 'he'));
    await expect(c.locator(`[data-testid="cluster-failure"][data-device="${dev[N(1)]}"]`)).toBeVisible();
    await expect(nodeRow(c, N(1)).getByTestId('cluster-node-state')).toHaveAttribute('data-state', 'down');
    // a role moved to another node: the "role moved" event (confirmed by a second collection of the roles)
    await clusterScenario(cl!, 'failover', { group: 'QA-FS01', to: N(3) });
    const moved = async () =>
      ((await admin.get(`/api/events?device_id=${clu}&page_size=200`)).items as any[]).filter((e) => /QA-FS01: OwnerNode .+ → /.test(e.message));
    await expect.poll(async () => (await moved()).length, { timeout: 360_000, intervals: [5000], message: 'the role-moved event' }).toBe(1);
    expect((await moved())[0].message).toBe(`QA-FS01: OwnerNode ${N(2)} → ${N(3)}`);
    expect(errors).toEqual([]);
    await page.context().close();
  } finally {
    await clusterScenario(cl!, 'node_up', { node: N(1) });
  }
  await expectClusterReadOnly(cl!);
});

// ------------------------------------------------------------------------------------------------ events with the node
for (const [lang, width] of [['en', 390], ['he', 1280]] as const) {
  test(`the cluster's events in the event list, tagged with their node — ${lang}, ${width} px`, async ({ browser }) => {
    test.setTimeout(240_000);
    const vend = async () => ((await admin.get(`/api/events?device_id=${clu}&kind=infra_vendor_event&page_size=200`)).items as any[]);
    await expect.poll(async () => (await vend()).length, { timeout: 180_000, intervals: [5000] }).toBeGreaterThanOrEqual(2);
    const subjects = new Set((await vend()).map((e) => e.vendor?.subject));
    expect([...subjects]).toEqual(expect.arrayContaining([N(2), N(3)]));
    const { page, errors } = await open(browser, lang, width);
    await page.goto(`/events?device_id=${clu}`);
    await expect(page.locator('main h1')).toBeVisible();
    for (const n of [N(2), N(3)]) {
      await expect(page.getByTestId('event-cluster-node').filter({ hasText: n }).first(), n).toBeVisible({ timeout: 30_000 });
    }
    await expect(page.getByTestId('event-cluster-node').first()).toContainText(tr('infra.s4.events.node', {}, lang));
    await expectClusterReadOnly(cl!);
    expect(errors).toEqual([]);
    await page.context().close();
  });
}
