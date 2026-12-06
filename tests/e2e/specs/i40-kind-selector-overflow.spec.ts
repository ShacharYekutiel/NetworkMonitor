// [infra] Owner test round (release-infra bef8545): Settings > Connection profiles > "Add profile". The "Kind"
// segmented control sat in one half of a two-column row and scrolled sideways with a hidden scrollbar, so
// with the infra areas ON the later kinds ("Storage API" cut in half, WinRM, SQL Server, LDAP (Exchange),
// Exchange PowerShell) could not be seen or reached. The control now wraps (ModeRadios) and the kind row
// spans the dialog. This spec checks, with every infra feature ON, in he (RTL) and en (LTR), at a 1280px
// viewport and at the narrowest viewport where the dialog uses its two-column grid (640px, Tailwind `sm`;
// the dialog is then 592px wide, its minimum in that layout):
// - every kind radio of the new-profile dialog is visible, lies inside the dialog's box and is the element
//   hit at its own centre without any scrolling (nothing is clipped by an overflow container);
// - a real mouse click on the last kind selects it; the arrow keys move the selection in reading order;
// - the same for the kind filter above the profiles list (one more option: "All").
// The account language and the features are restored afterwards.
import { mkdirSync } from 'node:fs';
import { join } from 'node:path';
import { expect, test, type Locator, type Page } from '@playwright/test';
import { SCREENSHOT_DIR, apiAs, loginViaApi, type Api } from '../lib/helpers';
import { publicFeatures } from '../lib/dash';
import { setFeatures } from '../lib/lab3';

test.use({ deviceScaleFactor: 1 });

const SHOTS = process.env.KIND_OVERFLOW_SHOTS ?? join(SCREENSHOT_DIR, 'kind-overflow');
// every switch that adds a profile kind (useProfileKinds); infra_hardware is ON too ("all infra features")
const ON = {
  infra_servers: true,
  infra_virtualization: true,
  infra_storage: true,
  infra_hardware: true,
  infra_applications: true,
  infra_mgmt_cmdlets: true,
};
const KINDS = {
  en: ['SNMP', 'SSH', 'HTTPS API', 'vSphere', 'Storage API', 'WinRM', 'SQL Server', 'LDAP (Exchange)', 'Exchange PowerShell'],
  he: ['SNMP', 'SSH', 'API ב-HTTPS', 'vSphere', 'API אחסון', 'WinRM', 'SQL Server', 'LDAP ‏(Exchange)', 'PowerShell של Exchange'],
} as const;
const ALL = { en: 'All', he: 'הכול' } as const;
const ADD = { en: 'Add profile', he: 'הוספת פרופיל' } as const;
// 1280: the owner's case (dialog at its 760px cap). 640: the narrowest viewport with the two-column grid.
const WIDTHS = [1280, 640] as const;

let admin: Api;
let was: Record<string, boolean> = {};
let language: string | undefined;

test.beforeAll(async () => {
  admin = await apiAs();
  const f = await publicFeatures(admin);
  for (const k of Object.keys(ON)) test.skip(!(k in f), `the backend does not register ${k}`);
  was = Object.fromEntries(Object.keys(ON).map((k) => [k, !!f[k]]));
  language = (await admin.get('/api/auth/me')).user.language;
  await setFeatures(admin, ON);
});

test.afterAll(async () => {
  if (Object.keys(was).length) {
    // the dependent switch first (infra_mgmt_cmdlets needs infra_applications)
    await setFeatures(admin, { infra_mgmt_cmdlets: was.infra_mgmt_cmdlets }).catch(() => undefined);
    await setFeatures(admin, was).catch(() => undefined);
  }
  if (language) await admin.patch('/api/auth/me', { language }).catch(() => undefined);
});

type Box = { x: number; y: number; width: number; height: number };
const inside = (inner: Box, outer: Box) =>
  inner.x >= outer.x - 0.5 &&
  inner.y >= outer.y - 0.5 &&
  inner.x + inner.width <= outer.x + outer.width + 0.5 &&
  inner.y + inner.height <= outer.y + outer.height + 0.5;

/** The element at a point is the radio itself (or inside it): it is not clipped or covered. */
async function hitAt(page: Page, el: Locator, b: Box): Promise<boolean> {
  const handle = await el.elementHandle();
  return page.evaluate(
    ([node, x, y]) => {
      const hit = document.elementFromPoint(x as number, y as number);
      return !!hit && (node as Element).contains(hit);
    },
    [handle, b.x + b.width / 2, b.y + b.height / 2] as const,
  );
}

/**
 * Every radio of `group` is visible, inside `container`'s box and hit at its centre (checked before any
 * click or focus, so no scrolling into view helps). Returns the radios.
 */
async function expectAllReachable(page: Page, group: Locator, container: Locator, labels: readonly string[]) {
  const radios = group.getByRole('radio');
  await expect(radios).toHaveCount(labels.length);
  await expect(radios).toHaveText([...labels]);
  const outer = (await container.boundingBox())!;
  const track = (await group.boundingBox())!;
  const problems: string[] = [];
  for (let i = 0; i < labels.length; i++) {
    const r = radios.nth(i);
    if (!(await r.isVisible())) {
      problems.push(`${labels[i]}: not visible`);
      continue;
    }
    const b = (await r.boundingBox())!;
    const where = `x=${b.x.toFixed(0)}..${(b.x + b.width).toFixed(0)} in ${outer.x.toFixed(0)}..${(outer.x + outer.width).toFixed(0)}`;
    if (!inside(b, outer)) problems.push(`${labels[i]}: box outside the container (${where})`);
    else if (!inside(b, track)) problems.push(`${labels[i]}: clipped by its own group (x=${track.x.toFixed(0)}..${(track.x + track.width).toFixed(0)})`);
    else if (!(await hitAt(page, r, b))) problems.push(`${labels[i]}: clipped or covered at its centre (${where})`);
  }
  expect(problems, problems.join('\n')).toEqual([]);
  return radios;
}

/** Clicks the last radio with the real mouse at its centre (no auto-scroll) and expects it checked. */
async function clickLast(page: Page, radios: Locator) {
  const last = radios.last();
  const b = (await last.boundingBox())!;
  await page.mouse.click(b.x + b.width / 2, b.y + b.height / 2);
  await expect(last).toHaveAttribute('aria-checked', 'true');
  await expect(radios.and(page.locator('[aria-checked="true"]'))).toHaveCount(1);
}

for (const lang of ['he', 'en'] as const) {
  for (const width of WIDTHS) {
    test(`${lang} ${width}px: every profile kind in the new-profile dialog is visible, reachable and selectable`, async ({ page }) => {
      await page.setViewportSize({ width, height: 900 });
      await loginViaApi(page, undefined, '/', { keepPrefs: true });
      await page.request.patch('/api/auth/me', { data: { language: lang } });
      await page.goto('/settings?tab=connectionProfiles');
      await expect(page.locator('html')).toHaveAttribute('dir', lang === 'he' ? 'rtl' : 'ltr');
      await page.getByRole('button', { name: ADD[lang] }).click();
      const dialog = page.getByTestId('profile-form');
      await expect(dialog).toBeVisible();
      // the open animation scales the card: measure once it has settled
      await page.waitForTimeout(600);
      const group = dialog.getByTestId('profile-kind');
      const radios = await expectAllReachable(page, group, dialog, KINDS[lang]);
      mkdirSync(SHOTS, { recursive: true });
      await page.screenshot({ path: join(SHOTS, `profile-kind-${lang}-${width}.png`) });

      // keyboard: the selected radio is the tab stop; the "next" arrow follows the reading direction
      await radios.first().click();
      await expect(radios.first()).toHaveAttribute('aria-checked', 'true');
      await expect(radios.first()).toBeFocused();
      await page.keyboard.press(lang === 'he' ? 'ArrowLeft' : 'ArrowRight');
      await expect(radios.nth(1)).toHaveAttribute('aria-checked', 'true');
      await expect(radios.nth(1)).toBeFocused();
      await page.keyboard.press('ArrowUp');
      await expect(radios.first()).toHaveAttribute('aria-checked', 'true');

      await clickLast(page, radios);
      await expect(group.getByRole('radio', { checked: true })).toHaveText(KINDS[lang][KINDS[lang].length - 1]);
    });

    test(`${lang} ${width}px: every option of the profiles list's kind filter is visible, reachable and selectable`, async ({ page }) => {
      await page.setViewportSize({ width, height: 900 });
      await loginViaApi(page, undefined, '/', { keepPrefs: true });
      await page.request.patch('/api/auth/me', { data: { language: lang } });
      await page.goto('/settings?tab=connectionProfiles');
      const group = page.getByTestId('profiles-kind-filter');
      await expect(group).toBeVisible();
      // the card that holds the filter (the settings section)
      const card = group.locator('xpath=ancestor::section[1]');
      const radios = await expectAllReachable(page, group, (await card.count()) ? card : page.locator('main'), [ALL[lang], ...KINDS[lang]]);
      await clickLast(page, radios);
    });
  }
}
