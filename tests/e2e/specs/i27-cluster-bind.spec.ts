// [infra-S4] i27 — binding a Windows failover cluster (plan S4-Q2; api.md § [infra-S4] bind body `cluster`,
// `BindingPreview.cluster`, `ClusterSource`; architecture § IT.9.1 / IT.9.4). Real backend + the multi-node WS-Man
// simulator (tests/sim/winrm/cluster: three nodes of a 2022 cluster on their own 127.0.0.x addresses, the account
// `cluster_read`, Basic over HTTPS with the test CA), he / en at 1280 / 390:
// - the bind dialog of the cluster's service device offers `windows_failover_cluster` with the seed picker (server
//   devices with a WinRM binding); the dry run reads the cluster through the seed only: name (the device's:
//   MSCluster_Cluster is denied to read-only access), node count, quorum from the witness, the three nodes with their state and their match by name — the two existing node devices
//   proposed `link`, the missing one `create` —, the group, the optional `windows_server` binding, the set counts;
// - apply with the node choice → after the first collection the existing devices are linked and the missing node is
//   created in the chosen group (a per-node override `skip` is honoured); the cluster card lists the nodes;
// - a seed that is not a member of the cluster (an evicted node) → "not a cluster node" in the dialog, nothing bound;
// - at every step: no connection to the cluster's own address, only read-only operations on the nodes, and the run's
//   password is in no answer.
// Restores every toggle / preference it changes and deletes what it creates.
import { expect, test, type Browser, type Page } from '@playwright/test';
import { randomBytes } from 'node:crypto';
import { ADMIN, Api, BASE_URL, apiAs, defaultGroupId, loginViaApi, openServiceBind } from '../lib/helpers';
import { publicFeatures, restoreAccount, saveAccount, setFeatures, setLook, type AccountState } from '../lib/dash';
import { bindServer, clusterNodeDevice, clusterScenario, expectClusterReadOnly, startWinrmCluster, type WinrmCluster } from '../lib/winrmSim';

test.describe.configure({ mode: 'serial' });

type Lang = 'en' | 'he';
let admin: Api;
let was: boolean | undefined;
let cl: WinrmCluster | null = null;
let root = 0;
let group = 0;
let state: AccountState | null = null;
const dev: Record<string, number> = {};
let clu = 0;
const cleanup: (() => Promise<unknown>)[] = [];
const N = (i: number) => `${cl!.name.replace(/-01$/, '')}-N${i}`;

test.beforeAll(async () => {
  test.setTimeout(300_000);
  admin = await apiAs();
  const f = await publicFeatures(admin);
  test.skip(!('infra_servers' in f), 'the backend does not register infra_servers');
  was = !!f.infra_servers;
  await setFeatures(admin, { infra_servers: true });
  // four nodes, the fourth evicted from the cluster (a seed that is not a member); a name prefix of this run
  cl = await startWinrmCluster({ prefix: `Q27${randomBytes(2).toString('hex')}`, nodes: 4, base: '127.0.0.150' });
  await clusterScenario(cl, 'evict', { node: N(4) });
  root = await defaultGroupId(admin);
  group = (await admin.post('/api/groups', { name: `${cl.name}-nodes`, parent_id: root })).id;
  cleanup.push(() => admin.call('DELETE', `/api/groups/${group}`, undefined, [204, 404, 409]));
  for (const i of [1, 2, 4]) {
    dev[N(i)] = await clusterNodeDevice(admin, cl, N(i), root);
    cleanup.push(() => deleteDevice(dev[N(i)]));
  }
  // the seed candidates: server devices with a WinRM binding
  for (const i of [1, 4]) await bindServer(admin, dev[N(i)]);
  clu = (await admin.post('/api/devices', { group_id: root, name: cl.name, host: cl.address, auto_sensors: [], infra_kind: 'service' })).id;
  cleanup.push(() => deleteDevice(clu));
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

/** Unbinds the cluster (deleting only the node device it created) so the next combination starts afresh. */
async function unbindCluster(): Promise<void> {
  const bs = await admin.get(`/api/devices/${clu}/bindings`);
  for (const b of bs.items ?? bs) await admin.call('DELETE', `/api/bindings/${b.id}?sensors=delete&devices=delete`, undefined, [204, 404]);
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

/** The bind dialog of the cluster device with the cluster template and `seed` previewed. */
async function preview(page: Page, seed: number) {
  await page.goto(`/devices/${clu}?tab=bindings`);
  await openServiceBind(page, 'windows_failover_cluster'); // [1.11 stage B] the one Templates entry point
  const dlg = page.getByRole('dialog');
  await dlg.getByTestId('bind-template').selectOption('windows_failover_cluster');
  await expect(dlg.getByTestId('cluster-seed')).toBeVisible();
  await dlg.getByTestId('cluster-seed-select').selectOption(String(seed));
  await dlg.getByTestId('bind-preview-run').click();
  return dlg;
}

// ------------------------------------------------------------------------------------------------ seed not a member
test('a seed that is not a member of the cluster: "not a cluster node", nothing bound — en, 1280 px', async ({ browser }) => {
  test.setTimeout(180_000);
  const r = await admin.ctx.fetch(`/api/devices/${clu}/bindings`, {
    method: 'POST',
    data: { template_id: 'windows_failover_cluster', dry_run: true, cluster: { seed_device_id: dev[N(4)] } },
  });
  expect(r.status()).toBe(422);
  expect((await r.json()).error.code).toBe('seed_not_cluster_node');
  const { page, errors } = await open(browser, 'en', 1280);
  const dlg = await preview(page, dev[N(4)]);
  await expect(dlg.getByTestId('cluster-seed-error')).toBeVisible({ timeout: 60_000 });
  await expect(dlg.getByTestId('cluster-bind')).toHaveCount(0);
  await expect(dlg.getByTestId('bind-apply')).toHaveCount(0);
  expect((await admin.get(`/api/devices/${clu}/bindings`)).items ?? []).toEqual([]);
  await expectClusterReadOnly(cl!);
  expect(errors).toEqual([]);
  await page.context().close();
});

// ------------------------------------------------------------------------------------------------ bind through the seed
for (const [lang, width, skipN2] of [['en', 1280, true], ['he', 390, false]] as const) {
  test(`bind through a seed: about, nodes link / create${skipN2 ? ' / skip' : ''}, group, apply → nodes set up — ${lang}, ${width} px`, async ({ browser }) => {
    test.setTimeout(400_000);
    // the API's dry run first: what the dialog must show
    const api = await admin.post(`/api/devices/${clu}/bindings`, {
      template_id: 'windows_failover_cluster',
      dry_run: true,
      cluster: { seed_device_id: dev[N(1)] },
    });
    expect(api.cluster.seed_device_id).toBe(dev[N(1)]);
    // MSCluster_Cluster is denied to the read-only account (owner's DAG preview, finding 1): the name is the cluster
    // device's, no FQDN / functional level, the quorum from the witness resource; the "Cluster" query is denied
    expect(api.cluster.about).toMatchObject({ name: cl!.name, fqdn: null, functional_level: null, quorum_type: 'File Share Witness', node_count: 3, os_version: '10.0.20348' });
    expect(api.queries.find((q: any) => q.id === 'cluster').status).toBe('denied');
    expect(api.warnings.some((w: string) => w.includes('MSCluster_Cluster'))).toBe(true);
    const proposed = Object.fromEntries(api.cluster.nodes.map((n: any) => [n.name, [n.proposed, n.match?.device_id ?? null]]));
    expect(proposed).toEqual({ [N(1)]: ['link', dev[N(1)]], [N(2)]: ['link', dev[N(2)]], [N(3)]: ['create', null] });
    expect((await admin.get(`/api/devices/${clu}/bindings`)).items ?? []).toEqual([]);

    const { page, errors } = await open(browser, lang, width);
    const dlg = await preview(page, dev[N(1)]);
    const block = dlg.getByTestId('cluster-bind');
    await expect(block).toBeVisible({ timeout: 60_000 });
    await expect(block.getByTestId('cluster-bind-about')).toContainText(cl!.name);
    await expect(block.getByTestId('cluster-bind-about')).toContainText('10.0.20348');
    for (const [name, [prop]] of Object.entries(proposed) as [string, [string, number | null]][]) {
      const row = block.locator(`[data-testid="cluster-node"][data-name="${name}"]`);
      await expect(row, name).toHaveAttribute('data-proposed', prop);
      await expect(row.getByTestId('cluster-node-state')).toHaveAttribute('data-state', 'up');
      if (prop === 'link') await expect(row.getByTestId('cluster-node-match')).toBeVisible();
    }
    for (const set of Object.keys(api.cluster.counts)) {
      await expect(block.locator(`[data-testid="cluster-bind-set"][data-set="${set}"]`), set).toBeVisible();
    }
    // the node devices' group (required with "confirm now"); optionally skip N2
    await block.getByTestId('cluster-nodes-group').locator('select').selectOption(String(group));
    if (skipN2) {
      const row = block.locator(`[data-testid="cluster-node"][data-name="${N(2)}"]`);
      await row.getByTestId('cluster-node-action').selectOption('skip');
      await expect(row).toHaveAttribute('data-choice', 'skip');
    }
    await dlg.getByTestId('bind-apply').click();
    await expect(dlg).toHaveCount(0, { timeout: 60_000 });
    const bid = (await admin.get(`/api/devices/${clu}/bindings`)).items[0].id;
    // the bind-time choice is applied after the first collection: N1 (and N2) linked, N3 created in the group
    const want = { [N(1)]: dev[N(1)], [N(2)]: skipN2 ? null : dev[N(2)] };
    await expect
      .poll(
        async () => {
          const s = await admin.get(`/api/infra/clusters/${bid}`);
          return Object.fromEntries(s.nodes.map((n: any) => [n.name, n.device_id !== null]));
        },
        { timeout: 240_000, intervals: [3000], message: 'the nodes linked / created after the first collection' },
      )
      .toEqual({ [N(1)]: true, [N(2)]: !skipN2, [N(3)]: true });
    const s = await admin.get(`/api/infra/clusters/${bid}`);
    for (const [name, id] of Object.entries(want)) {
      const n = s.nodes.find((x: any) => x.name === name);
      if (id === null) expect(n.device_id, name).toBeNull();
      else expect(n.device_id, name).toBe(id);
    }
    const n3 = s.nodes.find((x: any) => x.name === N(3)).device_id;
    const created = await admin.get(`/api/devices/${n3}`);
    expect(created.group_id).toBe(group);
    expect(created.infra_kind).toBe('server');
    // no cluster FQDN read, and the seed and the cluster device were added by address: no DNS suffix to give it
    expect(String(created.host).toLowerCase()).toBe(N(3).toLowerCase());
    // the cluster card on the cluster device's page lists the nodes
    await page.goto(`/devices/${clu}`);
    const card = page.getByTestId('cluster-card');
    await expect(card).toBeVisible({ timeout: 30_000 });
    for (const name of [N(1), N(2), N(3)]) await expect(card.locator(`[data-testid="cluster-card-node"][data-name="${name}"]`), name).toBeVisible();
    await expect(card.locator(`[data-testid="cluster-card-node"][data-name="${N(2)}"]`).getByTestId(skipN2 ? 'cluster-node-not-device' : 'cluster-node-collecting')).toBeVisible();
    if (skipN2) await expect(card.getByTestId('cluster-new-nodes')).toBeVisible();
    await expectClusterReadOnly(cl!);
    expect(JSON.stringify(s)).not.toContain(cl!.password);
    expect(errors).toEqual([]);
    await page.context().close();
    // unbind: only the created node device is deleted; the linked ones stay
    await unbindCluster();
    await expect.poll(async () => (await admin.ctx.fetch(`/api/devices/${n3}`)).status(), { timeout: 30_000 }).toBe(404);
    for (const i of [1, 2]) expect((await admin.ctx.fetch(`/api/devices/${dev[N(i)]}`)).status(), N(i)).toBe(200);
  });
}
