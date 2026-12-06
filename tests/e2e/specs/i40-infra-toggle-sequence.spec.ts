// i40 — Settings › Features › "Infrastructure and dashboards": several infra switches turned ON one after
// another, with no reload, keep the page rendered (owner defect on release-infra bef8545: with one infra
// area ON, turning on a second one, e.g. virtualization, blanked the whole page until a reload —
// "TypeError: Cannot read properties of undefined (reading 'trim')" in InfraLimits, whose fields were
// seeded once from the first settings answer, so the rows a later area adds had no value).
// In he and en (and one sequence at phone width): each sequence starts with every infra toggle OFF, then
// clicks the switches through the UI; after each click the switch reads ON, the section and its
// "Limits and tuning" are rendered, no section shows a contained error, and the page raised no pageerror.
// Real backend, no simulators. Restores every toggle and the account language it changes.
import { expect, test, type Page } from '@playwright/test';
import { apiAs, loginViaApi, type Api } from '../lib/helpers';
import { INFRA_FEATURES, publicFeatures, restoreAccount, saveAccount, setFeatures, tr, type AccountState } from '../lib/dash';

// not serial: every case starts from all-OFF on its own, so one failure does not hide the others
type Lang = 'en' | 'he';
const SEQUENCES: string[][] = [
  ['infra_servers', 'infra_virtualization'],
  ['infra_virtualization', 'infra_servers'],
  ['infra_storage', 'infra_virtualization'],
  ['infra_hardware', 'infra_virtualization'],
  ['infra_applications', 'infra_virtualization', 'infra_storage', 'infra_servers'],
  ['dashboards', 'infra_virtualization', 'infra_applications'],
];
/** A "Limits and tuning" row each area adds (hardware adds none). */
const AREA_ROW: Record<string, string> = {
  infra_servers: 'infra_collect_threads_winrm',
  infra_virtualization: 'infra_vsphere_update_interval_s',
  infra_storage: 'infra_rest_page_size',
  infra_applications: 'infra_sql_statement_timeout_s',
};

let admin: Api;
let was: Record<string, boolean> = {};
let known: string[] = [];

test.beforeAll(async () => {
  admin = await apiAs();
  const f = await publicFeatures(admin);
  known = INFRA_FEATURES.filter((n) => n in f);
  was = Object.fromEntries(known.map((n) => [n, !!f[n]]));
});
test.afterAll(async () => {
  if (admin) await setFeatures(admin, was);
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

async function expectRendered(page: Page, on: string[], errors: string[]) {
  await expect(page.getByTestId('infra-features')).toBeVisible();
  await expect(page.getByTestId('menu-button')).toBeVisible();
  if (on.some((n) => n.startsWith('infra_'))) {
    await expect(page.getByTestId('infra-protections')).toBeVisible();
    await expect(page.getByTestId('infra-limits')).toBeVisible();
  }
  for (const n of on) if (AREA_ROW[n]) await expect(page.locator(`[data-limit="${AREA_ROW[n]}"]`)).toHaveCount(1);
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

    const seqs = width < 640 ? SEQUENCES.slice(0, 2) : SEQUENCES;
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
        const on: string[] = [];
        for (const n of seq) {
          await turnOn(page, n, lang, errors);
          on.push(n);
          await expectRendered(page, on, errors);
        }
        // a later refetch of the settings (as a window focus does) keeps it rendered too
        await page.evaluate(() => window.dispatchEvent(new Event('focus')));
        await page.waitForLoadState('networkidle');
        await expectRendered(page, on, errors);
        await allOff();
      });
    }
  });
}
