// [infra-S5] i31 — the SQL Server instance link: its setup in the Templates tab, the availability-group device dialog
// and the S5 collection settings (plan S5-Q2; api.md § [infra-S5] `SqlSource`, privileges accept / withdraw, `POST
// …/ag/{ag}/device`; data-model § [infra-S5] Settings keys). [1.11 stage D] H1 (api.md § [1.11 stage D] "What is
// removed"): the instance card and its read (GET /api/infra/sql/{id} → 404) and the Settings section are gone; the
// sensors are on the generic device page; the setup stays on the link in the device's Templates tab ("Check now",
// whose answer is the instance as the server reads it; accept / withdraw; the AG device offer). Real backend + the
// TDS stub (synthetic fixtures, the shipped statements only), he / en at 1280 / 390:
// - a bound read-only instance: its sensors collect (the failed-jobs rollup, the per-database backup age) and are
//   listed on the device page; the link's "Check now" shows read-only rights, no accept, no "collection waits";
// - a sysadmin login: "Check now" → "collection waits", accept the risk in the dialog → accepted and collecting;
//   withdraw → waits again (the API agrees at each step, read through the kept check);
// - Express / an FCI without a cluster binding: the check answers the edition (no SQL Server Agent) / the topology;
// - an Always On replica: "Create device…" on the link opens the dialog (host = the listener) → the device;
// - the failed-job status setting (a key of GET /api/settings, no longer shown) changes the rollup at the next
//   collection; restored afterwards;
// - at every step: only shipped catalog statements reached the stub, and the run's password is in no answer.
// Removed with H1 (behaviour that no longer exists by decision): the card's version / support header, its summary
// (overdue backups, failed jobs, blocked sessions), the FCI "owner node unknown" line and the Settings S5 rows
// (skip list, failed-job status, AG device automatic).
// Restores every preference / setting it changes and deletes what it creates.
import { expect, test, type Browser, type Page } from '@playwright/test';
import { ADMIN, Api, BASE_URL, apiAs, defaultGroupId, loginViaApi } from '../lib/helpers';
import { restoreAccount, saveAccount, setLook, tr, type AccountState } from '../lib/dash';
import { bindSql, deleteSqlDevice, expectSqlReadOnly, sqlDevice, startTdsStub, type StubOptions, type TdsStub } from '../lib/tdsSim';

test.describe.configure({ mode: 'serial' });

type Lang = 'en' | 'he';
let admin: Api;
let root = 0;
let state: AccountState | null = null;
let settingsBefore: Record<string, unknown> = {};
const stubs: TdsStub[] = [];
const devices: number[] = [];
const SQL_SETTING_KEYS = ['infra_sql_job_failed_status', 'infra_sql_backup_skip_databases', 'infra_sql_ag_device_auto'];

test.beforeAll(async () => {
  admin = await apiAs();
  // [1.11 stage D] no area toggle any more (api.md § [1.11 stage D] "What is removed"): nothing to turn on
  root = await defaultGroupId(admin);
  const s = await admin.get('/api/settings');
  settingsBefore = Object.fromEntries(SQL_SETTING_KEYS.filter((k) => k in s).map((k) => [k, s[k]]));
});

test.afterAll(async ({ browser }) => {
  for (const d of devices) await deleteSqlDevice(admin, d).catch(() => undefined);
  for (const s of stubs) s.stop();
  if (Object.keys(settingsBefore).length) await admin.put('/api/settings', settingsBefore).catch(() => undefined);
  if (state) {
    const ctx = await browser.newContext({ baseURL: BASE_URL });
    const p = await ctx.newPage();
    await loginViaApi(p, ADMIN, '/', { keepPrefs: true });
    await restoreAccount(p, state);
    await ctx.close();
  }
});

async function bound(opts: StubOptions = {}, accept = false): Promise<{ s: TdsStub; dev: number; bid: number }> {
  const s = await startTdsStub(opts);
  stubs.push(s);
  const d = await sqlDevice(admin, s, root, 'qa-i31');
  devices.push(d.id);
  let extra = {};
  if (accept) {
    const p = await admin.post(`/api/devices/${d.id}/bindings`, { template_id: 'mssql_instance', dry_run: true });
    extra = { sql: { accept_risk_digest: p.sql.privileges.digest } };
  }
  const bid = await bindSql(admin, d.id, extra);
  return { s, dev: d.id, bid };
}

async function open(browser: Browser, lang: Lang, width: number): Promise<{ page: Page; errors: string[]; answers: string[] }> {
  const ctx = await browser.newContext({ baseURL: BASE_URL, viewport: { width, height: width > 640 ? 1000 : 844 } });
  const page = await ctx.newPage();
  const errors: string[] = [];
  const answers: string[] = [];
  page.on('pageerror', (e) => errors.push(e.message));
  page.on('response', async (r) => {
    if (new URL(r.url()).pathname.startsWith('/api/')) answers.push(await r.text().catch(() => ''));
  });
  await loginViaApi(page, ADMIN, '/', { keepPrefs: true });
  if (!state) state = await saveAccount(page);
  await setLook(page, lang, 'light');
  return { page, errors, answers };
}

/** [1.11 stage D] The SQL Server setup of the device's link (Templates tab), after its "Check now". */
async function setup(page: Page, dev: number) {
  await page.goto(`/devices/${dev}?tab=templates`);
  const c = page.getByTestId('link-setup-sql');
  await expect(c).toBeVisible({ timeout: 60_000 });
  const check = c.getByTestId('sql-check');
  await expect(check).toBeVisible();
  const answered = page.waitForResponse((r) => /\/api\/infra\/sql\/\d+\/privileges\/check$/.test(new URL(r.url()).pathname));
  await check.click();
  expect((await answered).status()).toBe(200);
  await expect(c.getByTestId('sql-privileges')).toBeVisible();
  return c;
}

/** [1.11 stage D] H1: no read of the instance any more; the kept check answers it (privilege reads only). */
const checked = async (bid: number): Promise<any> => admin.post(`/api/infra/sql/${bid}/privileges/check`);

/** The summary reads the binding's own sensors: the failed-jobs rollup and the per-database sensors. Database sensors are
 *  auto-added after the first set sync and get their first values at the next `databases` run (300 s): wait for the
 *  `qa_app` sensor's backup age, asking the collector to run the device meanwhile (identity, not the localised name). */
async function rollupsWritten(dev: number): Promise<void> {
  await expect
    .poll(
      async () => {
        await admin.call('POST', `/api/devices/${dev}/infra/collection/db/retry`, undefined, [202]);
        const ss: any[] = (await admin.get(`/api/sensors?device_id=${dev}`)).items ?? [];
        const jobs = ss.find((x) => x.binding?.kind === 'rollup' && x.binding?.sensor_key === 'jobs_failed');
        const db = ss.find((x) => x.binding?.sensor_key === 'databases' && x.binding?.instance_key === 'qa_app');
        const age = db?.channels?.find((c: any) => c.key === 'full_backup_age_h')?.last_value ?? null;
        return jobs?.last_check_at && age !== null ? 'read' : 'waiting';
      },
      { timeout: 420_000, intervals: [10_000], message: 'the jobs rollup and the qa_app backup age are read' },
    )
    .toBe('read');
}

const jobsRollupStatus = async (dev: number): Promise<string | null> =>
  ((await admin.get(`/api/sensors?device_id=${dev}`)).items ?? []).find(
    (x: any) => x.binding?.kind === 'rollup' && x.binding?.sensor_key === 'jobs_failed',
  )?.status ?? null;

// ------------------------------------------------------------------------------------------------ read-only instance
for (const [lang, width] of [['en', 1280], ['he', 390]] as const) {
  test(`a read-only instance: its sensors collect on the device page; the link's check shows read-only rights — ${lang}, ${width} px`, async ({ browser }) => {
    test.setTimeout(720_000);
    const { s, dev, bid } = await bound();
    await rollupsWritten(dev);
    expect((await admin.ctx.get(`/api/infra/sql/${bid}`)).status(), 'H1: the card read is removed').toBe(404);
    const src = await checked(bid);
    expect(src.about.product_version).toBe('16.0.4185.3');
    expect(src.topology).toBe('standalone');
    expect(src.privileges.state).toBe('read_only');
    const { page, errors, answers } = await open(browser, lang, width);
    // the generic device page: no card (H1), the binding's sensors listed
    await page.goto(`/devices/${dev}`);
    await expect(page.locator('main h1')).toBeVisible();
    await page.waitForLoadState('networkidle');
    await expect(page.getByTestId('sql-card')).toHaveCount(0);
    const ss: any[] = (await admin.get(`/api/sensors?device_id=${dev}`)).items ?? [];
    const db = ss.find((x) => x.binding?.sensor_key === 'databases' && x.binding?.instance_key === 'qa_app');
    expect(db, 'the qa_app database sensor').toBeTruthy();
    await expect(page.locator('main')).toContainText(db.name);
    const c = await setup(page, dev);
    await expect(c.getByTestId('sql-privileges')).toHaveAttribute('data-state', 'read_only');
    await expect(c.getByTestId('sql-accept')).toHaveCount(0);
    await expect(c.getByTestId('sql-blocked')).toHaveCount(0);
    await expectSqlReadOnly(s);
    for (const a of answers) expect(a).not.toContain(s.password);
    expect(errors).toEqual([]);
    await page.context().close();
  });
}

// ------------------------------------------------------------------------------------------------ excess rights
for (const [lang, width] of [['en', 1280], ['he', 390]] as const) {
  test(`a sysadmin login: waits; accept in the dialog → collects; withdraw → waits — ${lang}, ${width} px`, async ({ browser }) => {
    test.setTimeout(300_000);
    const { s, dev, bid } = await bound({ profile: 'sysadmin' });
    const { page, errors } = await open(browser, lang, width);
    const c = await setup(page, dev);
    await expect(c.getByTestId('sql-privileges')).toHaveAttribute('data-state', 'excess');
    await expect(c.getByTestId('sql-blocked')).toBeVisible();
    await c.getByTestId('sql-accept').click();
    const dlg = page.getByTestId('sql-accept-dialog');
    await expect(dlg).toBeVisible();
    await expect(dlg.getByTestId('sql-accept-do')).toBeDisabled();
    await dlg.getByRole('checkbox').check();
    await dlg.getByTestId('sql-accept-do').click();
    await expect(dlg).toHaveCount(0, { timeout: 30_000 });
    await expect(c.getByTestId('sql-accepted')).toBeVisible();
    await expect.poll(async () => (await checked(bid)).risk.accepted).toBe(true);
    await expect
      .poll(async () => ((await admin.get(`/api/devices/${dev}/infra/collection`)).items ?? []).find((x: any) => x.source === 'db')?.state, {
        timeout: 120_000,
        intervals: [3000],
      })
      .toBe('ok');
    await c.getByTestId('sql-withdraw').click();
    await page.getByTestId('sql-withdraw-do').click();
    await expect(c.getByTestId('sql-accepted')).toHaveCount(0, { timeout: 30_000 });
    await expect.poll(async () => (await checked(bid)).risk.accepted).toBe(false);
    await expect
      .poll(async () => ((await admin.get(`/api/devices/${dev}/infra/collection`)).items ?? []).find((x: any) => x.source === 'db')?.state, {
        timeout: 120_000,
        intervals: [3000],
      })
      .toBe('blocked');
    await expectSqlReadOnly(s);
    expect(errors).toEqual([]);
    await page.context().close();
  });
}

// ------------------------------------------------------------------------------------------------ Express, FCI
test('Express: no SQL Server Agent (engine edition 4); the link set-up renders — en, 390 px', async ({ browser }) => {
  test.setTimeout(240_000);
  const { s, dev, bid } = await bound({ version: 'express' });
  expect((await checked(bid)).about.engine_edition, 'Express').toBe(4);
  const { page, errors } = await open(browser, 'en', 390);
  const c = await setup(page, dev);
  await expect(c.getByTestId('sql-privileges')).toHaveAttribute('data-state', 'read_only');
  await expectSqlReadOnly(s);
  expect(errors).toEqual([]);
  await page.context().close();
});

test('an FCI without a cluster binding: the check answers the topology, owner node unknown — he, 1280 px', async ({ browser }) => {
  test.setTimeout(240_000);
  const { s, dev, bid } = await bound({ topology: 'fci' });
  const src = await checked(bid);
  expect(src.topology).toBe('fci');
  expect(src.fci_owner_node ?? null, 'no cluster binding: owner node unknown').toBeNull();
  const { page, errors } = await open(browser, 'he', 1280);
  const c = await setup(page, dev);
  await expect(c.getByTestId('sql-privileges')).toBeVisible();
  await expectSqlReadOnly(s);
  expect(errors).toEqual([]);
  await page.context().close();
});

// ------------------------------------------------------------------------------------------------ AG device dialog
for (const [lang, width] of [['en', 1280], ['he', 390]] as const) {
  test(`an Always On replica: "Create device…" → the AG device dialog → created — ${lang}, ${width} px`, async ({ browser }) => {
    test.setTimeout(240_000);
    const { s, dev, bid } = await bound({ topology: 'ag_replica' });
    const { page, errors } = await open(browser, lang, width);
    const c = await setup(page, dev);
    await expect(c.getByTestId('sql-topology')).toHaveAttribute('data-topology', 'ag_replica');
    await expect(c.getByTestId('sql-ag-offer')).toBeVisible({ timeout: 30_000 });
    await c.getByTestId('sql-ag-offer').click();
    const dlg = page.getByRole('dialog');
    await expect(dlg.getByTestId('sql-ag-host')).toContainText('qa-ag1-listener.example.test');
    await dlg.getByTestId('sql-ag-create').click();
    await expect.poll(async () => (await checked(bid)).ag[0]?.device_id ?? null, { timeout: 30_000 }).not.toBeNull();
    const agd = (await checked(bid)).ag[0].device_id;
    expect((await admin.get(`/api/devices/${agd}`)).host).toBe('qa-ag1-listener.example.test');
    await expectSqlReadOnly(s);
    expect(errors).toEqual([]);
    await page.context().close();
    // the next combination starts afresh: an existing AG device would be joined, not offered (item 22)
    await deleteSqlDevice(admin, agd);
    await deleteSqlDevice(admin, dev);
  });
}

// ------------------------------------------------------------------------------------------------ settings
// [1.11 stage D] H1: the S5 Settings rows are no longer shown (their keys stay settings of GET / PUT /api/settings);
// the collection still follows them: the failed-job status changes the rollup at the next collection (no rebind).
test('the failed-job status setting (API) turns the failed-jobs rollup down at the next collection; no S5 row shown — en, 1280 px', async ({ browser }) => {
  test.setTimeout(720_000);
  const { s, dev } = await bound();
  await rollupsWritten(dev);
  const { page, errors } = await open(browser, 'en', 1280);
  try {
    await page.goto('/settings?tab=features');
    const limits = page.getByTestId('infra-limits');
    await expect(limits).toBeVisible();
    await limits.locator('summary').first().click();
    await expect(page.getByTestId('sql-settings')).toHaveCount(0);
    for (const k of ['infra_sql_backup_full_warning_h', 'infra_sql_backup_full_down_h', 'infra_sql_database_sensor_max']) {
      await expect(page.locator(`[data-limit="${k}"]`), k).toHaveCount(0);
    }
    // the merged protection (was infra_sql_block_excess_privileges), area `sql`
    const prot = page.locator('[data-protection="infra_block_excess_privileges"]');
    await expect(prot).toHaveCount(1);
    await admin.put('/api/settings', { infra_sql_job_failed_status: 'down' });
    expect((await admin.get('/api/settings')).infra_sql_job_failed_status).toBe('down');
    await expect
      .poll(
        async () => {
          await admin.call('POST', `/api/devices/${dev}/infra/collection/db/retry`, undefined, [202]);
          return jobsRollupStatus(dev);
        },
        { timeout: 420_000, intervals: [10_000], message: 'the failed-jobs rollup turns down' },
      )
      .toBe('down');
    await expectSqlReadOnly(s);
    expect(errors).toEqual([]);
  } finally {
    await admin.put('/api/settings', { infra_sql_job_failed_status: settingsBefore.infra_sql_job_failed_status ?? 'warning' });
    await page.context().close();
  }
});
