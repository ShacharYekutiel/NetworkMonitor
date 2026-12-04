// [infra-S5] i29 — SQL Server OFF is today (plan S5-Q2; data-model § [infra-S5] "OFF is today"; api.md § [infra-S5]
// "Feature", Endpoints). With `infra_applications` OFF (the default; every other infra toggle OFF too, then with
// `infra_servers` ON) nothing of S5 is visible or reachable, he / en at 1280 / 390:
// - every [infra-S5] endpoint answers 409 feature_disabled naming infra_applications; the `db` credential kind and the
//   `db` connection test are refused; `mssql_instance` / `mssql_ag` can be neither listed nor bound;
// - Settings › Features: the applications switch OFF, no S5 protection / limit / settings rows; Connection profiles
//   offer no "SQL Server" kind; the device editor has no SQL Server credential section;
// - a server device's page shows no SQL Server instance card; the Templates page lists no SQL Server template;
// - no page makes an /api/infra/sql request.
// Real backend, no simulator. Restores every toggle / preference it changes and deletes what it creates.
import { expect, test, type Browser, type Page } from '@playwright/test';
import { ADMIN, Api, BASE_URL, apiAs, defaultGroupId, loginViaApi, uid } from '../lib/helpers';
import { INFRA_FEATURES, publicFeatures, restoreAccount, saveAccount, setFeatures, setLook, tr, type AccountState } from '../lib/dash';

test.describe.configure({ mode: 'serial' });

type Lang = 'en' | 'he';
const COMBOS: [Lang, number][] = [['en', 1280], ['he', 390], ['he', 1280], ['en', 390]];
const S5_PROTECTIONS = ['infra_sql_block_excess_privileges'];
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
let was: Record<string, boolean> = {};
let state: AccountState | null = null;
let srv = 0;

test.beforeAll(async () => {
  admin = await apiAs();
  const f = await publicFeatures(admin);
  test.skip(!('infra_applications' in f), 'the backend does not register infra_applications');
  was = Object.fromEntries(INFRA_FEATURES.filter((n) => n in f).map((n) => [n, !!f[n]]));
  if ('infra_applications' in f) was.infra_applications = !!f.infra_applications;
  await setFeatures(admin, Object.fromEntries(Object.keys(was).map((n) => [n, false])));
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
  if (Object.keys(was).length) await setFeatures(admin, was);
});

// ------------------------------------------------------------------------------------------------ API
const S5_ENDPOINTS: [string, string, unknown?][] = [
  ['GET', '/api/infra/sql'],
  ['GET', '/api/infra/sql/999999'],
  ['POST', '/api/infra/sql/999999/privileges/check'],
  ['POST', '/api/infra/sql/999999/privileges/accept', { digest: 'a'.repeat(64), confirm: 'accept_risk' }],
  ['DELETE', '/api/infra/sql/999999/privileges/accept'],
  ['POST', '/api/infra/sql/999999/ag/QA-AG1/device', { group_id: 1 }],
];

for (const othersOn of [false, true]) {
  test(`API: every [infra-S5] endpoint 409 (infra_applications), db kind refused, templates not bindable — ${othersOn ? 'servers ON' : 'every area OFF'}`, async () => {
    if (othersOn) await setFeatures(admin, { infra_servers: true });
    try {
      for (const [method, path, data] of S5_ENDPOINTS) {
        const r = await admin.ctx.fetch(path, { method, data });
        expect.soft(r.status(), `${method} ${path}`).toBe(409);
        if (r.status() === 409) {
          const e = (await r.json()).error;
          expect.soft(e.code, path).toBe('feature_disabled');
          expect.soft(e.details, path).toEqual([{ feature: 'infra_applications' }]);
        }
      }
      // the credential kind db and its connection test
      const pw = `qa-${uid('pw')}`;
      const c = await admin.ctx.fetch(`/api/devices/${srv}/node-credentials/db`, {
        method: 'PUT',
        data: { credentials: { auth: 'sql', username: 'qa-reader', password: pw, port: 1433, encrypt: 'mandatory', verify_tls: true } },
      });
      expect(c.status(), 'PUT node-credentials/db').toBe(409);
      expect(JSON.stringify(await c.json())).toContain('infra_applications');
      const t = await admin.ctx.fetch('/api/connection-profiles/test', { method: 'POST', data: { kind: 'db', device_id: srv } });
      expect([409, 422], `db connection test → ${t.status()}`).toContain(t.status());
      // the templates: not listed, not bindable (with or without the `sql` body)
      const tl = await admin.get('/api/device-templates');
      const ids = JSON.stringify(tl.items ?? tl);
      expect(ids).not.toContain('"mssql_instance"');
      expect(ids).not.toContain('"mssql_ag"');
      for (const dry of [true, false]) {
        for (const extra of [{ sql: { accept_risk_digest: 'a'.repeat(64) } }, {}]) {
          const b = await admin.ctx.fetch(`/api/devices/${srv}/bindings`, { method: 'POST', data: { template_id: 'mssql_instance', dry_run: dry, ...extra } });
          expect([404, 409, 422], `bind (dry_run ${dry}) → ${b.status()}`).toContain(b.status());
        }
      }
      // no db credential kind in the kinds' capabilities
      const k = await admin.ctx.fetch('/api/infra/kinds');
      if (k.status() === 200) expect(JSON.stringify(await k.json())).not.toContain('db_service_identity');
    } finally {
      if (othersOn) await setFeatures(admin, { infra_servers: false });
    }
  });
}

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
  // Settings › Features: the applications switch OFF, no S5 rows
  await page.goto('/settings?tab=features');
  const row = page.getByTestId('infra-features').locator('[data-feature="infra_applications"]');
  await expect(row.getByRole('switch')).not.toBeChecked();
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
  // Templates: no SQL Server template
  await page.goto('/templates');
  await expect(page.locator('main h1')).toBeVisible();
  await page.waitForLoadState('networkidle');
  await expect(page.locator('main')).not.toContainText(SQL_TEMPLATES);
}

for (const [lang, width] of COMBOS) {
  test(`UI: no S5 entry point anywhere — ${lang}, ${width} px`, async ({ browser }) => {
    const { page, s5, errors } = await open(browser, lang, width);
    await noSqlAnywhere(page, lang);
    expect(s5, 'no SQL Server request from any page while OFF').toEqual([]);
    expect(errors).toEqual([]);
    await page.context().close();
  });
}

for (const [lang, width] of [['en', 1280], ['he', 390]] as const) {
  test(`servers ON, applications OFF: S3 visible, nothing of S5 — ${lang}, ${width} px`, async ({ browser }) => {
    await setFeatures(admin, { infra_servers: true });
    try {
      const { page, s5, errors } = await open(browser, lang, width);
      await page.goto('/settings?tab=features');
      await expect(page.getByTestId('infra-protections')).toBeVisible();
      await expect(page.locator('[data-protection="infra_winrm_block_excess_privileges"]')).toHaveCount(1);
      await noSqlAnywhere(page, lang);
      expect(s5).toEqual([]);
      expect(errors).toEqual([]);
      await page.context().close();
    } finally {
      await setFeatures(admin, { infra_servers: false });
    }
  });
}
