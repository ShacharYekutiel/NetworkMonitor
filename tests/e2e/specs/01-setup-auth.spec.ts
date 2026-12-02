import { expect, test, type Browser } from '@playwright/test';
import { mkdirSync } from 'node:fs';
import { join } from 'node:path';
import { ADMIN, SETUP_TOKEN, loginViaUi, showTree } from '../lib/helpers';

// Scenario (a): setup wizard creates the admin and lands on the dashboard; logout/login; wrong password.
test.describe.configure({ mode: 'serial' });

/** [1.8.1] screenshots of the setup-token field for the owner (only when SEC181_SHOTS is set) */
async function setupTokenShots(browser: Browser, dir: string) {
  mkdirSync(dir, { recursive: true });
  for (const lang of ['en', 'he'] as const) {
    const ctx = await browser.newContext({ viewport: { width: 390, height: 844 }, deviceScaleFactor: 2, locale: 'en-US' });
    const p = await ctx.newPage();
    try {
      await p.goto('/setup');
      if (lang === 'he') await p.getByRole('combobox').selectOption('he');
      await p.getByRole('button', { name: lang === 'en' ? 'Next' : 'הבא' }).click();
      await p.getByTestId('setup-token').fill('example-only');
      await p.screenshot({ path: join(dir, `setup-token-${lang}-390.png`), fullPage: true });
    } finally {
      await ctx.close();
    }
  }
}

test('setup wizard creates the admin and lands on the dashboard', async ({ page, request, browser }) => {
  const status = await (await request.get('/api/setup/status')).json();
  test.skip(!status.setup_required, 'needs a fresh database (run via tests/e2e/run.sh)');
  if (process.env.SEC181_SHOTS) await setupTokenShots(browser, process.env.SEC181_SHOTS);

  await page.goto('/');
  await expect(page).toHaveURL(/\/setup$/);
  await expect(page.getByRole('heading', { name: 'Welcome to NetworkMonitor' })).toBeVisible();

  // Step 1: language
  await expect(page.getByLabel(/Interface and notification language/)).toHaveValue('en');
  await page.getByRole('button', { name: 'Next' }).click();

  // Step 2: admin account. The submit button stays disabled until the passwords match.
  // [1.8.1] run.sh presets the one-time setup token: the wizard asks for it (real path)
  expect(status.setup_token_required, 'run.sh turns the setup token on').toBe(true);
  const token = page.getByLabel(/Setup token/);
  await expect(token).toBeVisible();
  await expect(page.getByText(/printed once in the server log/)).toBeVisible();
  await page.getByLabel(/Administrator username/).fill(ADMIN.username);
  await page.getByLabel(/^Password/).fill(ADMIN.password);
  await page.getByLabel(/Confirm password/).fill('mismatch-123');
  await expect(page.getByText('The passwords do not match.')).toBeVisible();
  await expect(page.getByRole('button', { name: 'Create administrator' })).toBeDisabled();
  await page.getByLabel(/Confirm password/).fill(ADMIN.password);
  // without the token the button waits; a wrong token is a field error (403 setup_token_invalid)
  await expect(page.getByRole('button', { name: 'Create administrator' })).toBeDisabled();
  await token.fill('not-the-setup-token');
  const wrong = page.waitForResponse((r) => r.url().endsWith('/api/setup') && r.request().method() === 'POST');
  await page.getByRole('button', { name: 'Create administrator' }).click();
  const wrongRes = await wrong;
  expect(wrongRes.status()).toBe(403);
  expect((await wrongRes.json()).error.code).toBe('setup_token_invalid');
  await expect(page.getByTestId('setup-token-error')).toHaveText(/setup token is missing or wrong/);
  await expect(token).toHaveAttribute('aria-invalid', 'true');
  expect((await (await request.get('/api/setup/status')).json()).setup_required).toBe(true);
  await token.fill(SETUP_TOKEN ?? '');
  await page.getByRole('button', { name: 'Create administrator' }).click();

  await expect(page).toHaveURL(/\/$/);
  await expect(page.getByRole('heading', { name: 'Dashboard' })).toBeVisible();
  // The Default group is created by setup and shows in the tree (menu, Inventory tab).
  await showTree(page);
  await expect(page.locator('aside').getByText('Default', { exact: true })).toBeVisible();
  // Live connection indicator turns "Live" once the WebSocket is open.
  await expect(page.getByTestId('ws-indicator')).toContainText('Live');

  // The setup endpoint is closed now (and the token is no longer asked for).
  const st = await (await request.get('/api/setup/status')).json();
  expect(st).toEqual({ setup_required: false, setup_token_required: false });
  const again = await request.post('/api/setup', {
    data: { username: 'x-admin', password: 'whatever-123' },
  });
  expect(again.status()).toBe(409);
  expect((await again.json()).error.code).toBe('setup_already_done');
  // And the wizard route redirects into the app.
  await page.goto('/setup');
  await expect(page).toHaveURL(/\/$/);
});

test('logout, then login again', async ({ page }) => {
  await loginViaUi(page);
  await expect(page.getByRole('heading', { name: 'Dashboard' })).toBeVisible();

  await page.getByRole('button', { name: new RegExp(ADMIN.username) }).click();
  await page.getByRole('menuitem', { name: 'Sign out' }).click();
  await expect(page).toHaveURL(/\/login$/);
  await expect(page.getByRole('heading', { name: 'Sign in' })).toBeVisible();

  // The session cookie is really gone: the API says 401 and a deep link goes back to login.
  const me = await page.request.get('/api/auth/me');
  expect(me.status()).toBe(401);
  await page.goto('/events');
  await expect(page).toHaveURL(/\/login$/);

  // After login the SPA returns to the deep link it came from.
  await page.getByLabel('Username').fill(ADMIN.username);
  await page.getByLabel('Password').fill(ADMIN.password);
  await page.getByRole('button', { name: 'Sign in' }).click();
  await expect(page).toHaveURL(/\/events$/);
  await expect(page.getByRole('heading', { name: 'Events' })).toBeVisible();
});

test('wrong password shows an error and stays on login', async ({ page }) => {
  await page.goto('/login');
  await page.getByLabel('Username').fill(ADMIN.username);
  await page.getByLabel('Password').fill('definitely-wrong');
  await page.getByRole('button', { name: 'Sign in' }).click();
  await expect(page.getByRole('alert')).toContainText('Wrong username or password.');
  await expect(page).toHaveURL(/\/login$/);
  const me = await page.request.get('/api/auth/me');
  expect(me.status()).toBe(401);
});
