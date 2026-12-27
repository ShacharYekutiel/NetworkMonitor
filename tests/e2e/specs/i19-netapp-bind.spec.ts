// [infra-S2] i19 — NetApp credential, connection test and bind dialog (plan S2-Q2; api.md § [infra-S2]
// Endpoints: connection test, bind dry run `storage: StoragePreview`, apply body `storage.accept_risk_digest`;
// architecture § IT.7.6). Real backend + the ONTAP REST mock (tests/sim/ontap, release 9.12.1), he / en at
// 1280 / 390:
// - a storage_api profile is saved (write-only password) and tested: steps connect / tls / auth / about /
//   privileges ok, ONTAP 9.12.1, cluster name, privileges read_only with the `broad_read` information line;
// - the same test with verify off and the mock's certificate pinned works; a wrong pin fails at `tls` and the
//   mock's request log stays empty (the password never reaches an unpinned server);
// - bind dialog with the `ro` account: about, account scope cluster, privilege report read-only, set counts
//   (2 nodes, 4 aggregates, 40 volumes, …), apply → bound, collecting;
// - bind dialog with the `admin` account: excess (role admin (predefined)), the explicit "I accept the risk" step;
//   applied without it → bound **blocked** (only the role GETs reach the mock); accepted on the device card →
//   collects; withdrawn → blocked again;
// - an SVM-scoped account (`svm_ro`): the partial-data line, cluster-level queries `denied`.
// SKELETON until the S2 backend lands (S2-07 storage routes, S2-08 template, S2-09 bind block): the specs skip in
// beforeAll with the missing piece named; every step below is written against the contract.
import { expect, test, type Browser, type Page } from '@playwright/test';
import { ADMIN, Api, BASE_URL, apiAs, defaultGroupId, loginViaApi, uid, openServiceBind } from '../lib/helpers';
import { restoreAccount, saveAccount, setLook, tr, type AccountState } from '../lib/dash';
import {
  clearMockLog,
  clusterDevice,
  mockLog,
  startOntapMock,
  storageBackendMissing,
  storageCredentials,
  type OntapMock,
} from '../lib/ontapMock';

test.describe.configure({ mode: 'serial' });

type Lang = 'en' | 'he';
let admin: Api;
let mock: OntapMock | null = null;
let root = 0;
let state: AccountState | null = null;
const cleanup: (() => Promise<unknown>)[] = [];

test.beforeAll(async () => {
  test.setTimeout(120_000);
  admin = await apiAs();
  // [1.11 stage D] no area toggle any more (api.md § [1.11 stage D] "What is removed"): nothing to turn on
  const missing = await storageBackendMissing(admin);
  test.skip(!!missing, `S2 backend not complete: ${missing}`);
  mock = await startOntapMock({ release: '9.12.1' });
  root = await defaultGroupId(admin);
});

test.afterAll(async ({ browser }) => {
  for (const c of cleanup.reverse()) await c().catch(() => undefined);
  if (state) {
    const ctx = await browser.newContext({ baseURL: BASE_URL });
    const p = await ctx.newPage();
    await loginViaApi(p, ADMIN, '/', { keepPrefs: true });
    await restoreAccount(p, state);
    await ctx.close();
  }
  mock?.stop();
});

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

async function device(profile: string): Promise<number> {
  const d = await clusterDevice(admin, mock!, root, profile, `qa-i19-${profile}`);
  cleanup.push(async () => {
    const bs = await admin.get(`/api/devices/${d.id}/bindings`);
    for (const b of bs.items ?? bs) await admin.call('DELETE', `/api/bindings/${b.id}?sensors=delete&devices=delete`, undefined, [204, 404]);
    await admin.call('DELETE', `/api/devices/${d.id}`, undefined, [204, 404]);
  });
  return d.id;
}

/** The bind dialog of `deviceId` with netapp_ontap previewed (the storage block shown). */
async function preview(page: Page, deviceId: number) {
  await page.goto(`/devices/${deviceId}?tab=bindings`);
  await openServiceBind(page, 'netapp_ontap'); // [1.11 stage B] the one Templates entry point
  const dlg = page.getByRole('dialog');
  await dlg.getByTestId('bind-template').selectOption('netapp_ontap');
  await dlg.getByTestId('bind-preview-run').click();
  await expect(dlg.getByTestId('sto-bind')).toBeVisible({ timeout: 60_000 });
  return dlg;
}

// ------------------------------------------------------------------------------------------------ credential
test('API: connection test with the test CA, with a pin, and a wrong pin sends nothing', async () => {
  const prof = await admin.post('/api/connection-profiles', { kind: 'storage_api', name: uid('qa-i19'), credentials: storageCredentials(mock!) });
  cleanup.push(() => admin.call('DELETE', `/api/connection-profiles/${prof.id}`, undefined, [204, 404]));
  expect(JSON.stringify(prof)).not.toContain(mock!.password);
  expect(prof.credentials.password_set).toBe(true);
  // a typed host does not use the profile: its stored secret is typed again (api.md stored-secret rule)
  const again = { host: 'localhost', credentials: { password: mock!.password } };
  const t = await admin.post(`/api/connection-profiles/${prof.id}/test`, again);
  expect(t.ok).toBe(true);
  expect(t.steps.map((s: any) => [s.step, s.ok])).toEqual([
    ['connect', true], ['tls', true], ['auth', true], ['about', true], ['privileges', true],
  ]);
  expect(t.about).toMatchObject({ product: 'ONTAP', version: expect.stringMatching(/^9\.12\.1/), cluster_name: 'qa-cluster-01' });
  expect(t.privileges.state).toBe('read_only');
  expect(t.privileges.notes).toEqual(['broad_read']);
  // pinned (verify off): ok; wrong pin: fails at tls and the mock never sees an HTTP request
  const pinned = { ...storageCredentials(mock!), verify_tls: false, ca_pem: null, pinned_sha256: mock!.ready.cert_sha256 };
  const p2 = await admin.post('/api/connection-profiles', { kind: 'storage_api', name: uid('qa-i19-pin'), credentials: pinned });
  cleanup.push(() => admin.call('DELETE', `/api/connection-profiles/${p2.id}`, undefined, [204, 404]));
  expect((await admin.post(`/api/connection-profiles/${p2.id}/test`, again)).ok).toBe(true);
  await admin.call('PATCH', `/api/connection-profiles/${p2.id}`, { credentials: { ...pinned, password: undefined, pinned_sha256: 'f'.repeat(64) } });
  await clearMockLog(mock!);
  const bad = await admin.ctx.post(`/api/connection-profiles/${p2.id}/test`, { data: again });
  expect(bad.status()).toBe(502);
  const e = (await bad.json()).error;
  expect(e.code).toBe('storage_api_error');
  expect(e.details[0].step).toBe('tls');
  expect(await mockLog(mock!), 'no HTTP request after a pin mismatch').toEqual([]);
});

// ------------------------------------------------------------------------------------------------ bind: read-only
for (const [lang, width] of [['en', 1280], ['he', 390], ['he', 1280], ['en', 390]] as const) {
  test(`bind dialog, read-only account: about, privileges, set counts, apply — ${lang}, ${width} px`, async ({ browser }) => {
    const dev = await device('ro');
    const { page, errors } = await open(browser, lang, width);
    const dlg = await preview(page, dev);
    const api = await admin.post(`/api/devices/${dev}/bindings`, { template_id: 'netapp_ontap', dry_run: true });
    expect(api.storage.about).toMatchObject({ product: 'ONTAP', version: expect.stringMatching(/^9\.12\.1/), cluster_name: 'qa-cluster-01' });
    expect(api.storage.account.scope).toBe('cluster');
    await expect(dlg.getByTestId('sto-bind-about')).toContainText('9.12.1');
    await expect(dlg.getByTestId('sto-bind-about')).toContainText('qa-cluster-01');
    await expect(dlg.getByTestId('vs-priv-state').or(dlg.getByTestId('sto-priv-state')).first()).toBeVisible();
    await expect(dlg.getByTestId('sto-bind-accept')).toHaveCount(0);
    await expect(dlg).toContainText(tr('infra.s2.priv.note.broad_read.title', {}, lang));
    // set counts = the dry run's
    // (one and two are words in the text — "שניים", "one found" — so only larger counts are compared as digits)
    for (const [set, c] of Object.entries(api.storage.counts as Record<string, { rows: number }>)) {
      const row = dlg.locator(`[data-testid="sto-bind-set"][data-set="${set}"]`);
      await expect(row, set).toBeVisible();
      if (c.rows > 2) await expect(row, set).toContainText(c.rows.toLocaleString(lang === 'he' ? 'he-IL' : 'en-US'));
    }
    expect(api.storage.counts.volumes.rows).toBe(40);
    await dlg.getByTestId('bind-apply').click();
    await expect(dlg).toHaveCount(0, { timeout: 30_000 });
    const b = (await admin.get(`/api/devices/${dev}/bindings`)).items[0];
    await expect.poll(async () => (await admin.get(`/api/infra/storage/${b.id}`)).collection?.state ?? null, { timeout: 120_000 }).toBe('ok');
    expect(errors).toEqual([]);
    await page.context().close();
  });
}

// ------------------------------------------------------------------------------------------------ bind: excess
for (const [lang, width] of [['en', 1280], ['he', 390]] as const) {
  test(`bind dialog, admin account: accept step; applied without it → bound blocked; accept / withdraw on the card — ${lang}, ${width} px`, async ({ browser }) => {
    test.setTimeout(240_000);
    const dev = await device('admin');
    const { page, errors } = await open(browser, lang, width);
    const dlg = await preview(page, dev);
    await expect(dlg.getByTestId('sto-bind-accept')).toBeVisible();
    await expect(dlg.getByTestId('sto-bind-blocked-note')).toBeVisible();
    await expect(dlg).toContainText('admin');
    await dlg.getByTestId('bind-apply').click();
    await expect(dlg).toHaveCount(0, { timeout: 30_000 });
    const b = (await admin.get(`/api/devices/${dev}/bindings`)).items[0];
    await expect.poll(async () => (await admin.get(`/api/infra/storage/${b.id}`)).collection?.state ?? null, { timeout: 120_000 }).toBe('blocked');
    // blocked: only the privilege check reaches the array — the cluster document (whose uuid tells a
    // cluster account from an SVM account) and the security GETs; no inventory read
    // (by this binding's account: the read-only bindings of the tests above share the mock and keep collecting)
    await clearMockLog(mock!);
    await admin.post(`/api/infra/storage/${b.id}/privileges/check`);
    const log = await mockLog(mock!);
    const sent = log.filter((e) => e.user === mock!.user('admin')).map((e) => `${e.method} ${e.path}`);
    test.info().annotations.push({ type: 'mock requests of other accounts meanwhile', description: log.filter((e) => e.user !== mock!.user('admin')).map((e) => `${e.user} ${e.method} ${e.path}`).join(', ') });
    const other = sent.filter((x) => x !== 'GET /api/cluster' && !x.startsWith('GET /api/security/'));
    expect(other, `only the privilege GETs: ${sent.join(', ')}`).toEqual([]);
    expect(sent).toContain('GET /api/security/accounts');
    // the device card: accept (confirm dialog) → collecting; withdraw → blocked
    await page.goto(`/devices/${dev}`);
    const card = page.getByTestId('sto-card');
    await expect(card.getByTestId('sto-blocked')).toBeVisible();
    await card.getByTestId('sto-accept').click();
    await page.getByRole('dialog').getByRole('checkbox').check();
    await page.getByTestId('sto-accept-do').click();
    await expect.poll(async () => (await admin.get(`/api/infra/storage/${b.id}`)).collection?.state ?? null, { timeout: 120_000 }).toBe('ok');
    // the card follows the collection state (after a reload here; without one: the test below)
    await page.reload();
    // the card renders once its source is fetched: wait for it (the acceptance it shows) before
    // asserting what it lacks — a count of 0 also passes while nothing is rendered yet
    await expect(card.getByTestId('sto-withdraw')).toBeVisible();
    await expect(card.getByTestId('sto-blocked')).toHaveCount(0);
    await card.getByTestId('sto-withdraw').click();
    await page.getByTestId('sto-withdraw-do').click();
    await expect.poll(async () => (await admin.get(`/api/infra/storage/${b.id}`)).collection?.state ?? null, { timeout: 60_000 }).toBe('blocked');
    blockedCase = { dev, binding: b.id };
    expect(errors).toEqual([]);
    await page.context().close();
  });
}

let blockedCase: { dev: number; binding: number } | null = null;

test('device card: after "Accept the risk" the blocked note goes once collection runs, without a reload', async ({ browser }) => {
  // QA defect S2-F3 (fixed in cfff260): the card follows the later infra.collection frame
  test.setTimeout(180_000);
  test.skip(!blockedCase, 'needs the admin-account binding of the test above');
  const { dev, binding } = blockedCase!;
  const { page } = await open(browser, 'en', 1280);
  await page.goto(`/devices/${dev}`);
  const card = page.getByTestId('sto-card');
  await expect(card.getByTestId('sto-blocked')).toBeVisible();
  await card.getByTestId('sto-accept').click();
  await page.getByRole('dialog').getByRole('checkbox').check();
  await page.getByTestId('sto-accept-do').click();
  await expect.poll(async () => (await admin.get(`/api/infra/storage/${binding}`)).collection?.state ?? null, { timeout: 120_000 }).toBe('ok');
  await expect(card.getByTestId('sto-blocked')).toHaveCount(0, { timeout: 15_000 });
  await page.context().close();
});

test('SVM-scoped account: partial binding, cluster-level queries denied', async ({ browser }) => {
  const dev = await device('svm_ro');
  const api = await admin.post(`/api/devices/${dev}/bindings`, { template_id: 'netapp_ontap', dry_run: true });
  expect(api.storage.account).toMatchObject({ scope: 'svm', svm: 'svm1' });
  expect(api.storage.account.partial_text).not.toBeNull();
  const denied = api.queries.filter((q: any) => q.status === 'denied').map((q: any) => q.id);
  expect(denied).toEqual(expect.arrayContaining(['nodes', 'aggregates', 'disks', 'ports']));
  const { page, errors } = await open(browser, 'en', 1280);
  const dlg = await preview(page, dev);
  await expect(dlg.getByTestId('sto-bind-partial')).toBeVisible();
  expect(errors).toEqual([]);
  await page.context().close();
});
