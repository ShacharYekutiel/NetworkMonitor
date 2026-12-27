// [infra-S5] i29 — SQL Server: network-only is today (plan S5-Q2; data-model § [infra-S5] "OFF is today"; api.md
// § [infra-S5] "Feature", Endpoints). [1.11 stage D] There is no area toggle any more and H1 removed the SQL Server card
// (api.md § [1.11 stage D] "What is removed"): the 1.10 "every infra toggle OFF" state is now "infrastructure not in
// use". Then nothing of S5 is visible, he / en at 1280 / 390:
// - the H1 card reads answer 404; the kept setup routes never answer feature_disabled;
// - Settings › Features: no applications switch (removed), no S5 protection / limit / settings rows; Connection
//   profiles offer no "SQL Server" kind; the device editor has no SQL Server credential section;
// - a server device's page shows no SQL Server instance card;
// - no page makes an /api/infra/sql request.
// [1.11 stage D] removed: the 409 / `db`-kind / template refusals (see API below), the "servers ON, applications OFF"
// case, and "the Templates page lists no SQL Server template" (service templates are listed on every install, i01
// STAGE_D_ADDITIONS templates-service).
// Real backend, no simulator. Restores every preference it changes and deletes what it creates.
import { expect, test, type Browser, type Page } from '@playwright/test';
import { ADMIN, Api, BASE_URL, apiAs, defaultGroupId, loginViaApi, uid } from '../lib/helpers';
import { infraInUse, restoreAccount, saveAccount, setLook, tr, type AccountState } from '../lib/dash';

test.describe.configure({ mode: 'serial' });

type Lang = 'en' | 'he';
const COMBOS: [Lang, number][] = [['en', 1280], ['he', 390], ['he', 1280], ['en', 390]];
// [1.11 stage D] the merged protection (was infra_sql_block_excess_privileges)
const S5_PROTECTIONS = ['infra_block_excess_privileges'];
const S5_LIMITS = [
  'infra_sql_statement_timeout_s',
  'infra_sql_lock_timeout_ms',
  'infra_sql_privilege_check_interval_s',
  'infra_sql_privilege_db_batch',
  'infra_sql_browser_timeout_ms',
  'infra_sql_backup_full_warning_h',
  'infra_sql_backup_full_down_h',
  'infra_sql_backup_log_warning_h',
  'infra_sql_backup_log_down_h',
  'infra_sql_database_sensor_max',
];
// the shipped SQL Server templates' names (templates/library/microsoft/mssql_*.yaml), both languages
const SQL_TEMPLATES = /SQL Server instance|מופע SQL Server|availability group|קבוצת זמינות/i;

let admin: Api;
let state: AccountState | null = null;
let srv = 0;

test.beforeAll(async () => {
  admin = await apiAs();
  expect(await infraInUse(admin), 'precondition: network-only (no schema-2 link left by another spec)').toBe(false);
  const g = await defaultGroupId(admin);
  srv = (await admin.post('/api/devices', { group_id: g, name: uid('qa-i29-sql'), host: '192.0.2.90', auto_sensors: [], infra_kind: 'server' })).id;
});

test.afterAll(async ({ browser }) => {
  if (srv) await admin.call('DELETE', `/api/devices/${srv}`, undefined, [204, 404]);
  if (state) {
    const ctx = await browser.newContext({ baseURL: BASE_URL });
    const p = await ctx.newPage();
    await loginViaApi(p, ADMIN, '/', { keepPrefs: true });
    await restoreAccount(p, state);
    await ctx.close();
  }
});

// ------------------------------------------------------------------------------------------------ API
// [1.11 stage D] H1 (api.md § [1.11 stage D] "What is removed"): the SQL Server card / page reads are gone (404); the
// setup routes are kept and, like every infra route, never answer 409 feature_disabled any more.
const H1_REMOVED: [string, string][] = [
  ['GET', '/api/infra/sql'],
  ['GET', '/api/infra/sql/999999'],
];
const S5_KEPT: [string, string, unknown?][] = [
  ['POST', '/api/infra/sql/999999/privileges/check'],
  ['POST', '/api/infra/sql/999999/privileges/accept', { digest: 'a'.repeat(64), confirm: 'accept_risk' }],
  ['DELETE', '/api/infra/sql/999999/privileges/accept'],
  ['POST', '/api/infra/sql/999999/ag/QA-AG1/device', { group_id: 1 }],
];

// [1.11 stage D] removed (behaviour that no longer exists by decision): "every [infra-S5] endpoint 409
// (infra_applications), db kind refused, templates not listed / bindable" with every area OFF / with servers ON — no
// endpoint answers 409 with a removed area toggle; the `db` kind and the schema-2 templates are always available.
test('API: H1 card reads 404; the kept setup routes answer without feature_disabled (unknown link → 404)', async () => {
  expect(await infraInUse(admin), 'network-only').toBe(false);
  for (const [method, path] of H1_REMOVED) {
    const r = await admin.ctx.fetch(path, { method });
    expect.soft(r.status(), `${method} ${path} (removed by H1)`).toBe(404);
  }
  for (const [method, path, data] of S5_KEPT) {
    const r = await admin.ctx.fetch(path, { method, data });
    const body = await r.text();
    expect.soft(r.status(), `${method} ${path}`).not.toBe(409);
    expect.soft(body, `${method} ${path}`).not.toContain('feature_disabled');
  }
  // the server device has no link
  expect((await admin.get(`/api/devices/${srv}/bindings`)).items ?? []).toEqual([]);
});

// ------------------------------------------------------------------------------------------------ UI
async function open(browser: Browser, lang: Lang, width: number): Promise<{ page: Page; s5: string[]; errors: string[] }> {
  const ctx = await browser.newContext({ baseURL: BASE_URL, viewport: { width, height: 900 }, locale: 'en-US', timezoneId: 'UTC' });
  const page = await ctx.newPage();
  const s5: string[] = [];
  const errors: string[] = [];
  page.on('pageerror', (e) => errors.push(e.message));
  page.on('request', (r) => {
    const u = new URL(r.url());
    if (u.pathname.startsWith('/api/infra/sql') || /node-credentials\/db$/.test(u.pathname)) s5.push(`${r.method()} ${u.pathname}`);
  });
  await loginViaApi(page, ADMIN, '/', { keepPrefs: true });
  if (!state) state = await saveAccount(page);
  await setLook(page, lang, 'light');
  return { page, s5, errors };
}

async function noSqlAnywhere(page: Page, lang: Lang): Promise<void> {
  // Settings › Features: no applications switch ([1.11 stage D] removed), no S5 rows
  await page.goto('/settings?tab=features');
  await expect(page.getByTestId('infra-features')).toBeVisible();
  await expect(page.locator('[data-feature="infra_applications"]')).toHaveCount(0);
  await expect(page.getByTestId('infra-protections')).toHaveCount(0);
  for (const k of S5_PROTECTIONS) await expect(page.locator(`[data-protection="${k}"]`), k).toHaveCount(0);
  for (const k of S5_LIMITS) await expect(page.locator(`[data-limit="${k}"]`), k).toHaveCount(0);
  await expect(page.getByTestId('sql-settings')).toHaveCount(0);
  // Connection profiles: no SQL Server kind, neither as a filter nor in the form
  await page.goto('/settings?tab=connectionProfiles');
  await expect(page.getByRole('button', { name: tr('profiles.add', {}, lang) })).toBeVisible();
  await page.getByRole('button', { name: tr('profiles.add', {}, lang) }).click();
  await expect(page.getByTestId('profile-kind')).not.toContainText(tr('profiles.kind.db', {}, lang));
  await expect(page.getByTestId('db-fields')).toHaveCount(0);
  await page.keyboard.press('Escape');
  // the server device: no instance card; its editor has no SQL Server credential section
  await page.goto(`/devices/${srv}`);
  await expect(page.locator('main h1')).toBeVisible();
  await page.waitForLoadState('networkidle');
  await expect(page.getByTestId('sql-card')).toHaveCount(0);
  await page.locator('main').getByRole('button', { name: tr('common.edit', {}, lang), exact: true }).first().click();
  const dlg = page.getByRole('dialog');
  await expect(dlg).toBeVisible();
  await expect(dlg.getByTestId('db-fields')).toHaveCount(0);
  await expect(dlg).not.toContainText(tr('infra.s5.cred.title', {}, lang));
  await page.keyboard.press('Escape');
  // the bind dialog (when the bindings tab exists): no SQL Server template
  await page.goto(`/devices/${srv}?tab=bindings`);
  await page.waitForLoadState('networkidle');
  const bindOpen = page.getByTestId('bind-open');
  if (await bindOpen.count()) {
    await bindOpen.click();
    const d = page.getByRole('dialog');
    await expect(d.getByTestId('bind-template')).toBeVisible();
    await expect(d.getByTestId('bind-template')).not.toContainText(SQL_TEMPLATES);
    await expect(d.getByTestId('sql-bind')).toHaveCount(0);
    await page.keyboard.press('Escape');
  }
}

for (const [lang, width] of COMBOS) {
  test(`UI: no S5 entry point anywhere — ${lang}, ${width} px`, async ({ browser }) => {
    const { page, s5, errors } = await open(browser, lang, width);
    await noSqlAnywhere(page, lang);
    expect(s5, 'no SQL Server request from any page while not in use').toEqual([]);
    expect(errors).toEqual([]);
    await page.context().close();
  });
}

// [1.11 stage D] removed: "servers ON, applications OFF: S3 visible, nothing of S5" — there is no per-area switch any
// more; once infrastructure is in use every area is shown.
