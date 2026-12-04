// [infra-S5] i31 — the SQL Server instance card, the availability-group device dialog and the S5 settings rows (plan
// S5-Q2; api.md § [infra-S5] `SqlSource`, privileges accept / withdraw, `POST …/ag/{ag}/device`; data-model
// § [infra-S5] Settings keys). Real backend + the TDS stub (synthetic fixtures, the shipped statements only), he / en
// at 1280 / 390:
// - a bound instance's card on the server device's page: version and support, topology, the login's rights, the
//   summary (overdue backups name the database, failed jobs counted, blocked sessions);
// - a sysadmin login: "collection waits", accept the risk in the dialog → accepted and collecting; withdraw → waits
//   again (the API agrees at each step);
// - Express: no SQL Server Agent; an FCI without a cluster binding: "owner node unknown";
// - an Always On replica: "Create device…" opens the dialog (host = the listener, the replica's group) → the device;
// - Settings: the S5 rows (skip list, failed-job status, AG device automatic) — changing the failed-job status is
//   saved and shows on the card after the next collection; restored afterwards;
// - at every step: only shipped catalog statements reached the stub, and the run's password is in no answer.
// Restores every toggle / preference / setting it changes and deletes what it creates.
import { expect, test, type Browser, type Page } from '@playwright/test';
import { ADMIN, Api, BASE_URL, apiAs, defaultGroupId, loginViaApi } from '../lib/helpers';
import { publicFeatures, restoreAccount, saveAccount, setFeatures, setLook, tr, type AccountState } from '../lib/dash';
import { bindSql, deleteSqlDevice, expectSqlReadOnly, sqlDevice, startTdsStub, type StubOptions, type TdsStub } from '../lib/tdsSim';

test.describe.configure({ mode: 'serial' });

type Lang = 'en' | 'he';
let admin: Api;
let was: boolean | undefined;
let root = 0;
let state: AccountState | null = null;
let settingsBefore: Record<string, unknown> = {};
const stubs: TdsStub[] = [];
const devices: number[] = [];
const SQL_SETTING_KEYS = ['infra_sql_job_failed_status', 'infra_sql_backup_skip_databases', 'infra_sql_ag_device_auto'];

test.beforeAll(async () => {
  admin = await apiAs();
  const f = await publicFeatures(admin);
  test.skip(!('infra_applications' in f), 'the backend does not register infra_applications');
  was = !!f.infra_applications;
  await setFeatures(admin, { infra_applications: true });
  root = await defaultGroupId(admin);
  const s = await admin.get('/api/settings');
  settingsBefore = Object.fromEntries(SQL_SETTING_KEYS.filter((k) => k in s).map((k) => [k, s[k]]));
});

test.afterAll(async ({ browser }) => {
  for (const d of devices) await deleteSqlDevice(admin, d).catch(() => undefined);
  for (const s of stubs) s.stop();
  if (Object.keys(settingsBefore).length) await admin.put('/api/settings', settingsBefore).catch(() => undefined);
  if (was !== undefined) await setFeatures(admin, { infra_applications: was });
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

/** The device page with its instance card, once the card shows a read instance. */
async function card(page: Page, dev: number, bid: number) {
  await page.goto(`/devices/${dev}`);
  const c = page.locator(`[data-testid="sql-card"][data-binding="${bid}"]`);
  await expect(c).toBeVisible({ timeout: 60_000 });
  return c;
}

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
  test(`the card: version, topology, rights, summary — ${lang}, ${width} px`, async ({ browser }) => {
    test.setTimeout(720_000);
    const { s, dev, bid } = await bound();
    await rollupsWritten(dev);
    const { page, errors, answers } = await open(browser, lang, width);
    const c = await card(page, dev, bid);
    await expect(c.getByTestId('sql-header')).toContainText('16.0.4185.3');
    await expect(c.getByTestId('sql-topology')).toHaveAttribute('data-topology', 'standalone');
    await expect(c.getByTestId('sql-privileges')).toHaveAttribute('data-state', 'read_only');
    await expect(c.getByTestId('sql-accept')).toHaveCount(0);
    await expect(c.getByTestId('sql-blocked')).toHaveCount(0);
    const sum = c.getByTestId('sql-summary');
    await expect(sum.getByTestId('sql-sum-backups')).toContainText('qa_app'); // the 200 h full backup (item 19: 168 h)
    await expect(sum.getByTestId('sql-sum-jobs')).toContainText(tr('infra.s5.card.sum.jobsN', { count: 1, n: '1' }, lang));
    await expect(sum.getByTestId('sql-sum-blocked')).toBeVisible();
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
    const c = await card(page, dev, bid);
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
    await expect.poll(async () => (await admin.get(`/api/infra/sql/${bid}`)).risk.accepted).toBe(true);
    await expect
      .poll(async () => ((await admin.get(`/api/devices/${dev}/infra/collection`)).items ?? []).find((x: any) => x.source === 'db')?.state, {
        timeout: 120_000,
        intervals: [3000],
      })
      .toBe('ok');
    await c.getByTestId('sql-withdraw').click();
    await page.getByTestId('sql-withdraw-do').click();
    await expect(c.getByTestId('sql-accepted')).toHaveCount(0, { timeout: 30_000 });
    await expect.poll(async () => (await admin.get(`/api/infra/sql/${bid}`)).risk.accepted).toBe(false);
    await expectSqlReadOnly(s);
    expect(errors).toEqual([]);
    await page.context().close();
  });
}

// ------------------------------------------------------------------------------------------------ Express, FCI
test('Express: no SQL Server Agent, no jobs read — en, 390 px', async ({ browser }) => {
  test.setTimeout(240_000);
  const { s, dev, bid } = await bound({ version: 'express' });
  const { page, errors } = await open(browser, 'en', 390);
  const c = await card(page, dev, bid);
  await expect(c.getByTestId('sql-express')).toBeVisible();
  await expect(c.getByTestId('sql-sum-jobs')).toContainText(tr('infra.s5.card.sum.noAgent', {}, 'en'));
  await expectSqlReadOnly(s);
  expect(errors).toEqual([]);
  await page.context().close();
});

test('an FCI without a cluster binding: "owner node unknown" — he, 1280 px', async ({ browser }) => {
  test.setTimeout(240_000);
  const { s, dev, bid } = await bound({ topology: 'fci' });
  const { page, errors } = await open(browser, 'he', 1280);
  const c = await card(page, dev, bid);
  await expect(c.getByTestId('sql-topology')).toHaveAttribute('data-topology', 'fci');
  await expect(c.getByTestId('sql-fci-owner')).toContainText(tr('infra.s5.card.ownerUnknown', {}, 'he'));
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
    const c = await card(page, dev, bid);
    await expect(c.getByTestId('sql-topology')).toHaveAttribute('data-topology', 'ag_replica');
    await expect(c.getByTestId('sql-ag-offer')).toBeVisible({ timeout: 30_000 });
    await c.getByTestId('sql-ag-offer').click();
    const dlg = page.getByRole('dialog');
    await expect(dlg.getByTestId('sql-ag-host')).toContainText('qa-ag1-listener.example.test');
    await dlg.getByTestId('sql-ag-create').click();
    await expect.poll(async () => (await admin.get(`/api/infra/sql/${bid}`)).ag[0]?.device_id ?? null, { timeout: 30_000 }).not.toBeNull();
    const agd = (await admin.get(`/api/infra/sql/${bid}`)).ag[0].device_id;
    expect((await admin.get(`/api/devices/${agd}`)).host).toBe('qa-ag1-listener.example.test');
    await expectSqlReadOnly(s);
    expect(errors).toEqual([]);
    await page.context().close();
    // the next combination starts afresh: an existing AG device would be joined, not offered (item 22)
    await deleteSqlDevice(admin, agd);
    await deleteSqlDevice(admin, dev);
  });
}

// ------------------------------------------------------------------------------------------------ settings rows
for (const [lang, width] of [['en', 1280], ['he', 390]] as const) {
  test(`Settings: the S5 rows; the failed-job status saved and shown on the card — ${lang}, ${width} px`, async ({ browser }) => {
    test.setTimeout(720_000);
    const { s, dev, bid } = await bound();
    await rollupsWritten(dev);
    const { page, errors } = await open(browser, lang, width);
    try {
      await page.goto('/settings?tab=features');
      const limits = page.getByTestId('infra-limits');
      await expect(limits).toBeVisible();
      await limits.locator('summary').first().click();
      const rows = page.getByTestId('sql-settings');
      await expect(rows).toBeVisible();
      await expect(rows.getByTestId('sql-skip')).toHaveValue(/model[\s\S]*tempdb|tempdb[\s\S]*model/);
      await expect(rows.getByTestId('sql-ag-auto')).toHaveAttribute('data-on', 'false');
      for (const k of ['infra_sql_backup_full_warning_h', 'infra_sql_backup_full_down_h', 'infra_sql_database_sensor_max']) {
        await expect(page.locator(`[data-limit="${k}"]`), k).toHaveCount(1);
      }
      await expect(page.locator('[data-protection="infra_sql_block_excess_privileges"]')).toHaveCount(1);
      await rows.getByTestId('sql-job-status').selectOption('down');
      await rows.getByTestId('sql-settings-save').click();
      await expect.poll(async () => (await admin.get('/api/settings')).infra_sql_job_failed_status).toBe('down');
      // the next collection evaluates the rollup with the new status (no rebind)
      await expect
        .poll(
          async () => {
            await admin.call('POST', `/api/devices/${dev}/infra/collection/db/retry`, undefined, [202]);
            return jobsRollupStatus(dev);
          },
          { timeout: 420_000, intervals: [10_000], message: 'the failed-jobs rollup turns down' },
        )
        .toBe('down');
      const c = await card(page, dev, bid);
      await expect(c.getByTestId('sql-sum-jobs')).toBeVisible();
      await expectSqlReadOnly(s);
      expect(errors).toEqual([]);
    } finally {
      await admin.put('/api/settings', { infra_sql_job_failed_status: settingsBefore.infra_sql_job_failed_status ?? 'warning' });
      await page.context().close();
    }
  });
}
