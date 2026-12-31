// i42 — Settings › Features › "Dashboards, cloud and server collectors": several infra switches turned ON one after
// another, with no reload, keep the page rendered (owner defect on release-infra bef8545: with one infra
// area ON, turning on a second one, e.g. virtualization, blanked the whole page until a reload —
// "TypeError: Cannot read properties of undefined (reading 'trim')" in InfraLimits, whose fields were
// seeded once from the first settings answer, so the rows a later area adds had no value).
// [1.11 stage D] The five area switches are removed (api.md § [1.11 stage D] "What is removed"): once infrastructure
// is in use (a scratch link, lib/dash.ts useInfra) the protections card shows the 8 protections and "Limits and
// tuning" every area's rows at once. The sequences now click the remaining switches of the section (dashboards,
// teams) with infrastructure in use; after each click the switch reads ON, the section, its 8 protections and its
// "Limits and tuning" with every area's rows are rendered, no section shows a contained error,
// and the page raised no pageerror. Removed with the area switches (behaviour that no longer exists by decision):
// the sequences through infra_servers / _virtualization / _storage / _hardware / _applications.
// In he and en (and one sequence at phone width). Real backend, no simulators. Restores every toggle and the account
// language it changes; removes the scratch link.
import { expect, test, type Page } from '@playwright/test';
import { apiAs, loginViaApi, type Api } from '../lib/helpers';
import { INFRA_FEATURES, publicFeatures, restoreAccount, saveAccount, setFeatures, tr, useInfra, type AccountState, type InfraUse } from '../lib/dash';

// not serial: every case starts from all-OFF on its own, so one failure does not hide the others
type Lang = 'en' | 'he';
const SEQUENCES: string[][] = [
  ['dashboards', 'user_teams'],
  ['user_teams', 'dashboards'],
];
/** A "Limits and tuning" row of each area (1.10: added by its switch; [1.11 stage D] all shown while in use; the SQL
 *  Server / Exchange / SharePoint rows are no longer shown, H1 — their keys stay settings). */
const AREA_ROWS = ['infra_collect_threads_winrm', 'infra_vsphere_update_interval_s', 'infra_rest_page_size', 'infra_each_member_requests_max'];
const H1_HIDDEN_ROWS = ['infra_sql_statement_timeout_s', 'infra_exchange_queue_warning', 'infra_sharepoint_cert_warning_days'];
/** [1.11 stage D] the 8 protections (api.md § [1.11 stage D] Protections), in the order of the table. */
const PROTECTIONS = [
  'infra_user_sql_allowed',
  'templates_auto_upgrade',
  'infra_auth_backoff_enabled',
  'infra_unknown_on_collection_failure',
  'infra_maintenance_follows_host',
  'infra_block_excess_privileges',
  'infra_encrypted_transport_only',
  'infra_ntlm_allowed',
];

let admin: Api;
let was: Record<string, boolean> = {};
let known: string[] = [];
let inUse: InfraUse | null = null;

test.beforeAll(async () => {
  admin = await apiAs();
  const f = await publicFeatures(admin);
  known = INFRA_FEATURES.filter((n) => n in f);
  was = Object.fromEntries(known.map((n) => [n, !!f[n]]));
  inUse = await useInfra(admin, 'qa-i42-inuse');
});
test.afterAll(async () => {
  if (admin) await setFeatures(admin, was);
  await inUse?.cleanup();
});

async function allOff() {
  await setFeatures(admin, Object.fromEntries(known.map((n) => [n, false])));
}

function watchErrors(page: Page): string[] {
  const errors: string[] = [];
  page.on('pageerror', (e) => errors.push(`pageerror: ${e.stack ?? e.message}`));
  page.on('console', (m) => {
    if (m.type() === 'error' && /SectionBoundary|Uncaught|above error/.test(m.text())) errors.push(`console: ${m.text()}`);
  });
  return errors;
}

async function turnOn(page: Page, name: string, lang: Lang, errors: string[]) {
  const row = page.locator(`[data-testid="infra-features"] li[data-feature="${name}"]`);
  const sw = row.getByRole('switch', { name: tr(`infra.features.name.${name}`, {}, lang), exact: true });
  await expect(sw).toHaveAttribute('aria-checked', 'false');
  const put = page.waitForResponse((r) => r.url().endsWith('/api/settings') && r.request().method() === 'PUT');
  await sw.click();
  expect((await put).status()).toBe(200);
  try {
    await expect(sw).toHaveAttribute('aria-checked', 'true');
    await expect(sw).toBeEnabled(); // the save settled
  } catch (e) {
    // the page went away: say why (the uncaught error), not only that the switch is gone
    const body = (await page.locator('body').innerText().catch(() => '')).length;
    throw new Error(`after turning on ${name}: body text ${body} chars; errors: ${JSON.stringify(errors)}\n${e}`);
  }
}

async function expectRendered(page: Page, errors: string[]) {
  await expect(page.getByTestId('infra-features')).toBeVisible();
  await expect(page.getByTestId('menu-button')).toBeVisible();
  // infrastructure in use: the 8 protections and every area's limits rows
  await expect(page.getByTestId('infra-protections')).toBeVisible();
  await expect(page.getByTestId('infra-protections').locator('[data-protection]')).toHaveCount(PROTECTIONS.length);
  for (const k of PROTECTIONS) await expect(page.locator(`[data-protection="${k}"]`), k).toHaveCount(1);
  await expect(page.getByTestId('infra-limits')).toBeVisible();
  for (const k of AREA_ROWS) await expect(page.locator(`[data-limit="${k}"]`), k).toHaveCount(1);
  for (const k of H1_HIDDEN_ROWS) await expect(page.locator(`[data-limit="${k}"]`), k).toHaveCount(0);
  await expect(page.getByTestId('section-error')).toHaveCount(0);
  expect(errors).toEqual([]);
}

for (const [lang, width] of [['he', 1280], ['en', 1280], ['he', 390]] as [Lang, number][]) {
  test.describe(`${lang} ${width}px`, () => {
    let account: AccountState | null = null;
    test.afterEach(async ({ page }) => {
      if (account) await restoreAccount(page, account);
      account = null;
    });

    const seqs = width < 640 ? SEQUENCES.slice(0, 1) : SEQUENCES;
    for (const seq of seqs) {
      test(`${seq.join(' → ')}: no reload, the page stays rendered`, async ({ page }) => {
        await page.setViewportSize({ width, height: 900 });
        await allOff();
        await loginViaApi(page);
        account = await saveAccount(page);
        const r = await page.request.patch('/api/auth/me', { data: { language: lang } });
        expect(r.status(), await r.text()).toBe(200);
        const errors = watchErrors(page);
        await page.goto('/settings?tab=features');
        await expect(page.locator('html')).toHaveAttribute('dir', lang === 'he' ? 'rtl' : 'ltr');
        await expect(page.getByTestId('infra-features')).toBeVisible();
        await expectRendered(page, errors);
        for (const n of seq) {
          await turnOn(page, n, lang, errors);
          await expectRendered(page, errors);
        }
        // a later refetch of the settings (as a window focus does) keeps it rendered too
        await page.evaluate(() => window.dispatchEvent(new Event('focus')));
        await page.waitForLoadState('networkidle');
        await expectRendered(page, errors);
        await allOff();
      });
    }
  });
}
