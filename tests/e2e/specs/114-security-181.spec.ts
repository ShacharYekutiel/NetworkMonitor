// [1.8.1] Security hardening UI (docs/api.md [1.8.1], docs/release-notes-1.8.1-security.md): the setup token
// after the wizard (spec 01 enters it), the per-user-name login slowdown setting, "Also revoke API tokens" end to
// end with real API tokens (password change, sign out everywhere, admin reset), the secret-required flow of the
// connection-profile test dialog, the write-only webhook form, unknown senders / loopback help, Swagger behind
// the login, and the channel / rule rows at 390 px (he + en: nothing leaves the viewport, the text never runs
// under the buttons). Every test restores what it changes.
import { mkdirSync } from 'node:fs';
import { join } from 'node:path';
import { expect, test, type Browser, type BrowserContext, type Page } from '@playwright/test';
import {
  ADMIN,
  BASE_URL,
  SCREENSHOT_DIR,
  SNMP_PORT,
  WEBHOOK_URL,
  apiAs,
  clearWebhookRecords,
  defaultGroupId,
  loginViaApi,
  uid,
  webhookRecords,
  type Api,
  lbl,
} from '../lib/helpers';
import { raw } from '../lib/lab';
import { features, setFeatures } from '../lib/lab3';

test.describe.configure({ mode: 'serial' });

const SHOTS = process.env.SEC181_SHOTS ?? join(SCREENSHOT_DIR, 'sec181');
let admin: Api;
let tag: string;

type Lang = 'en' | 'he';

async function setLang(api: Api, lang: Lang) {
  await api.patch('/api/auth/me', { language: lang });
}

/** A page of its own context: 390 or 1440 px wide, deviceScaleFactor 2 (screenshots for the owner). */
async function openCtx(
  browser: Browser,
  width = 1440,
  scheme: 'light' | 'dark' = 'light',
): Promise<{ ctx: BrowserContext; page: Page }> {
  const ctx = await browser.newContext({
    viewport: { width, height: width < 600 ? 844 : 900 },
    deviceScaleFactor: 2,
    colorScheme: scheme,
    locale: 'en-US',
    timezoneId: 'UTC',
  });
  return { ctx, page: await ctx.newPage() };
}

async function shot(page: Page, name: string) {
  mkdirSync(SHOTS, { recursive: true });
  await page.screenshot({ path: join(SHOTS, `${name}.png`) });
}

async function shotOf(page: Page, loc: ReturnType<Page['locator']>, name: string) {
  mkdirSync(SHOTS, { recursive: true });
  await loc.screenshot({ path: join(SHOTS, `${name}.png`) });
}

test.beforeAll(async () => {
  admin = await apiAs();
  await setLang(admin, 'en');
  tag = uid('s181');
});

test.afterAll(async () => {
  if (admin) await setLang(admin, 'en').catch(() => undefined);
});

// ------------------------------------------------------------------------------------------------ setup token
test('1: after the setup the token is no longer asked for; the endpoint is closed before the token is checked', async ({ request }) => {
  const st = await (await request.get('/api/setup/status')).json();
  expect(st).toEqual({ setup_required: false, setup_token_required: false });
  // 409 setup_already_done comes first, whatever the token
  for (const token of [undefined, 'wrong', process.env.E2E_SETUP_TOKEN]) {
    const r = await request.post('/api/setup', { data: { username: 'x-admin', password: 'Whatever-123', setup_token: token } });
    expect(r.status()).toBe(409);
    expect((await r.json()).error.code).toBe('setup_already_done');
  }
});

// ------------------------------------------------------------------------------------------- login slowdown
test('2: Settings › Security: "slow down logins for a user name" saves (0 = off), says it never locks; he + en', async ({ browser }) => {
  const before = (await admin.get('/api/settings')).login_user_slowdown_after;
  expect(before).toBe(5); // the default
  try {
    for (const lang of ['en', 'he'] as Lang[]) {
      await setLang(admin, lang);
      for (const width of [1440, 390]) {
        const { ctx, page } = await openCtx(browser, width);
        try {
          await loginViaApi(page, ADMIN, '/settings');
          const card = page.getByTestId('security-settings');
          const field = card.getByTestId('security-login-user-slowdown');
          await field.scrollIntoViewIfNeeded();
          await expect(field).toHaveValue('5');
          await expect(card).toContainText(
            lang === 'en' ? 'Slow down logins for a user name after N failed attempts (0 = off)' : 'האטת התחברות לשם משתמש אחרי N ניסיונות כושלים (0 = כבוי)',
          );
          await expect(card).toContainText(lang === 'en' ? 'never locks an account' : 'החשבון אף פעם לא ננעל');
          // the loopback help names the new targets
          await expect(card).toContainText(lang === 'en' ? 'the mail (SMTP) server, Active Directory servers, SIEM forwarding targets and the Telegram API' : 'שרת הדואר (SMTP), שרתי Active Directory, יעדי העברה ל-SIEM וה-API של Telegram');
          const hscroll = await page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth);
          expect(hscroll, 'no horizontal page scroll').toBeLessThanOrEqual(1);
          if (width === 390) await shotOf(page, card, `security-settings-${lang}-390`);
          else await shotOf(page, card, `security-settings-${lang}`);
          if (lang === 'en' && width === 1440) {
            // out of range: the field says so and nothing is sent
            await field.fill('1001');
            await expect(card).toContainText('Enter 0–1000.');
            await expect(card.getByRole('button', { name: 'Save' })).toBeDisabled();
            await field.fill('0');
            const put = page.waitForRequest((r) => r.url().endsWith('/api/settings') && r.method() === 'PUT');
            await card.getByRole('button', { name: 'Save' }).click();
            expect((await put).postDataJSON().login_user_slowdown_after).toBe(0);
            await expect.poll(async () => (await admin.get('/api/settings')).login_user_slowdown_after).toBe(0);
            await page.reload();
            await expect(page.getByTestId('security-login-user-slowdown')).toHaveValue('0');
            await page.getByTestId('security-login-user-slowdown').fill('5');
            await page.getByTestId('security-settings').getByRole('button', { name: 'Save' }).click();
            await expect.poll(async () => (await admin.get('/api/settings')).login_user_slowdown_after).toBe(5);
          }
        } finally {
          await ctx.close();
        }
      }
    }
  } finally {
    await setLang(admin, 'en');
    await admin.put('/api/settings', { login_user_slowdown_after: before });
  }
});

test('3: Traps & syslog: unknown senders offer Store and Drop; the help explains the new default', async ({ page, browser }) => {
  const before = (await admin.get('/api/settings')).ingest_unknown_sources;
  const featsBefore = await features(admin);
  try {
    // the ingest settings card is shown while traps or syslog is on
    await setFeatures(admin, { syslog: true });
    {
      await setLang(admin, 'he');
      const { ctx, page: he } = await openCtx(browser, 390);
      try {
        await loginViaApi(he, ADMIN, '/settings?tab=ingest');
        const card = he.getByTestId('ingest-settings');
        await expect(card.getByLabel(lbl('שולחים לא מוכרים')).locator('option')).toHaveText(['שמירה', 'זריקה']);
        await expect(card).toContainText('ברירת המחדל בהתקנה חדשה');
        await shotOf(he, card.locator('label').filter({ hasText: 'שולחים לא מוכרים' }), 'unknown-senders-he-390');
      } finally {
        await ctx.close();
        await setLang(admin, 'en');
      }
    }
    await loginViaApi(page, ADMIN, '/settings?tab=ingest');
    const card = page.getByTestId('ingest-settings');
    const sel = card.getByLabel(lbl('Unknown senders'));
    await expect(sel.locator('option')).toHaveText(['Store', 'Drop']);
    await sel.selectOption('drop');
    await expect(card).toContainText('The default for new installations');
    await sel.selectOption('store');
    await expect(card).toContainText('New installations start with Drop; an upgraded installation keeps Store.');
    const put = page.waitForRequest((r) => r.url().endsWith('/api/settings') && r.method() === 'PUT');
    await card.getByRole('button', { name: 'Save' }).click();
    expect((await put).postDataJSON().ingest_unknown_sources).toBe('store');
    await expect.poll(async () => (await admin.get('/api/settings')).ingest_unknown_sources).toBe('store');
  } finally {
    await admin.put('/api/settings', { ingest_unknown_sources: before });
    await setFeatures(admin, { syslog: !!featsBefore.syslog });
  }
});

// ------------------------------------------------------------------------------------ revoke API tokens (e2e)
test('4: "Also revoke API tokens": password change, sign out everywhere and admin reset, with real API tokens', async ({ browser }) => {
  const user = { username: `${tag}-u`, password: 'Sec181-pass-1' };
  const auditWasOn = !!(await features(admin)).audit;
  await setFeatures(admin, { audit: true }); // the revocations are audited (checked below)
  const created = await admin.post('/api/users', { ...user, role: 'viewer', language: 'en', email: null });
  const bearerOk = async (token: string) =>
    (await fetch(`${BASE_URL}/api/devices`, { headers: { Authorization: `Bearer ${token}` } })).status;
  /** a new API token of the user (session only, so through the user's own session) */
  const newToken = async (page: Page, name: string): Promise<string> => {
    const r = await page.request.post('/api/tokens', { data: { name, role: 'viewer', expires_days: 1 } });
    expect(r.status(), await r.text()).toBe(201);
    const tok = (await r.json()).token as string;
    expect(await bearerOk(tok)).toBe(200);
    return tok;
  };
  const changePw = async (page: Page, from: string, to: string) => {
    await page.getByLabel(lbl(/Current password/)).fill(from);
    await page.getByLabel(/^New password/).fill(to);
    await page.getByLabel(lbl(/Confirm new password/)).fill(to);
    const res = page.waitForResponse((r) => r.url().endsWith('/api/auth/change-password'));
    await page.getByRole('button', { name: 'Change password' }).click();
    expect((await res).status()).toBe(204);
    return (await res).request().postDataJSON();
  };
  let pw = user.password;
  try {
    // ---- password change, unchecked: the token keeps working
    {
      const { ctx, page } = await openCtx(browser, 390);
      try {
        await loginViaApi(page, user, '/account');
        const t1 = await newToken(page, 'script-1');
        await page.reload();
        const box = page.getByTestId('revoke-api-tokens').first();
        await expect(box.getByRole('checkbox')).toBeChecked();
        await expect(box).toContainText('Also revoke API tokens');
        await expect(box.getByTestId('revoke-api-tokens-count')).toHaveText('1 active API token will be revoked.');
        await box.scrollIntoViewIfNeeded();
        await shotOf(page, page.locator('form').filter({ has: box }), 'revoke-checkbox-password-en-390');
        await box.getByRole('checkbox').uncheck();
        await expect(box.getByTestId('revoke-api-tokens-count')).toHaveText('1 active API token stays valid.');
        const body = await changePw(page, pw, 'Sec181-pass-2');
        pw = 'Sec181-pass-2';
        expect(body.revoke_api_tokens).toBe(false);
        await expect(page.getByText('Password changed.', { exact: true })).toBeVisible();
        expect(await bearerOk(t1), 'unchecked keeps the token').toBe(200);
        // ---- checked (the default again): the token ends, and the toast says how many
        await expect(page.getByTestId('revoke-api-tokens').first().getByRole('checkbox')).toBeChecked();
        const body2 = await changePw(page, pw, 'Sec181-pass-3');
        pw = 'Sec181-pass-3';
        expect(body2.revoke_api_tokens).toBe(true);
        await expect(page.getByText('Password changed. 1 API token was revoked.')).toBeVisible();
        expect(await bearerOk(t1), 'checked revokes the token').toBe(401);
        // audited per token with the reason
        const audit = await admin.get(`/api/audit?action=api_token.revoke&page_size=50`);
        const rows = (audit.items ?? []).filter((a: any) => a.entity_name === 'script-1');
        expect(rows.length, JSON.stringify(audit.items?.slice(0, 2))).toBe(1);
        expect(JSON.stringify(rows[0].changes)).toContain('password_change');
      } finally {
        await ctx.close();
      }
    }
    // ---- sign out everywhere (Hebrew): checkbox in the confirmation, default on
    await raw(admin, 'PATCH', `/api/users/${created.id}`, { language: 'he' });
    {
      const { ctx, page } = await openCtx(browser, 390);
      try {
        await loginViaApi(page, { username: user.username, password: pw }, '/account');
        const t2 = await newToken(page, 'script-2');
        await page.reload();
        await page.getByTestId('logout-everywhere').click();
        const dlg = page.getByRole('dialog');
        const box = dlg.getByTestId('revoke-api-tokens');
        await expect(box).toContainText('בטל גם את אסימוני ה-API');
        await expect(box.getByRole('checkbox')).toBeChecked();
        await expect(box.getByTestId('revoke-api-tokens-count')).toHaveText('אסימון API פעיל אחד יבוטל.');
        await shotOf(page, dlg, 'revoke-checkbox-logout-everywhere-he-390');
        const req = page.waitForRequest((r) => r.url().endsWith('/api/auth/logout'));
        await dlg.getByTestId('logout-everywhere-confirm').click();
        expect((await req).postDataJSON()).toEqual({ everywhere: true, revoke_api_tokens: true });
        await expect(page).toHaveURL(/\/login$/);
        expect(await bearerOk(t2), 'sign out everywhere revokes the token').toBe(401);
      } finally {
        await ctx.close();
      }
    }
    // ---- admin reset from the Users page: unchecked keeps, checked revokes
    {
      const { ctx: uctx, page: upage } = await openCtx(browser, 1440);
      const { ctx, page } = await openCtx(browser, 1440);
      try {
        await loginViaApi(upage, { username: user.username, password: pw }, '/account');
        const t3 = await newToken(upage, 'script-3');
        await loginViaApi(page, ADMIN, '/users');
        const reset = async (to: string, revoke: boolean) => {
          const row = page.getByTestId('user-row').filter({ hasText: user.username });
          await row.getByRole('button', { name: 'Edit' }).click();
          const dlg = page.getByRole('dialog');
          await expect(dlg.getByTestId('revoke-api-tokens')).toHaveCount(0); // only with a new password
          await dlg.getByLabel(lbl(/New password/)).fill(to);
          const box = dlg.getByTestId('revoke-api-tokens');
          await expect(box.getByRole('checkbox')).toBeChecked();
          await expect(box.getByTestId('revoke-api-tokens-count')).toHaveText('1 active API token will be revoked.');
          if (!revoke) {
            await box.getByRole('checkbox').uncheck();
            await shotOf(page, dlg, 'revoke-checkbox-admin-reset-en');
          }
          const req = page.waitForRequest((r) => r.url().includes(`/api/users/${created.id}`) && r.method() === 'PATCH');
          await dlg.getByRole('button', { name: 'Save' }).click();
          const sent = (await req).postDataJSON();
          expect(sent.password).toBe(to);
          expect(sent.revoke_api_tokens).toBe(revoke);
          await expect(dlg).toBeHidden();
        };
        await reset('Sec181-pass-4', false);
        expect(await bearerOk(t3), 'admin reset, unchecked: the token stays').toBe(200);
        await reset('Sec181-pass-5', true);
        expect(await bearerOk(t3), 'admin reset, checked: the token ends').toBe(401);
      } finally {
        await uctx.close();
        await ctx.close();
      }
    }
  } finally {
    await raw(admin, 'DELETE', `/api/users/${created.id}`);
    await setFeatures(admin, { audit: auditWasOn });
  }
});

// ------------------------------------------------------------------------- connection-profile test: secrets
test('5: profile test: a device that uses the profile works with the stored secret; a typed address or another device asks for it (he + en)', async ({ browser }) => {
  const gid = await defaultGroupId(admin);
  const prof = await admin.post('/api/connection-profiles', {
    kind: 'snmp',
    name: `${tag}-snmp`,
    credentials: { version: 'v2c', community: 'public', port: SNMP_PORT, timeout_s: 2, retries: 0 },
  });
  const using = await admin.post('/api/devices', {
    group_id: gid, name: `${tag}-uses`, host: '127.0.0.1', auto_sensors: [], snmp_profile_id: prof.id,
  });
  const other = await admin.post('/api/devices', { group_id: gid, name: `${tag}-other`, host: '127.0.0.1', auto_sensors: [] });
  try {
    for (const lang of ['en', 'he'] as Lang[]) {
      await setLang(admin, lang);
      const L = lang === 'en'
        ? { test: `Test ${prof.name}`, run: 'Run test', address: 'An address', close: 'Close',
          modeDevice: 'is tested with the stored secret', modeHost: 'never sent to a typed address',
          devMsg: 'This device does not use this profile', missing: 'Required for this target.' }
        : { test: `בדיקת ${prof.name}`, run: 'הרצת בדיקה', address: 'כתובת', close: 'סגירה',
          modeDevice: 'נבדק עם הסוד השמור', modeHost: 'אף פעם לא נשלח לכתובת שהוקלדה',
          devMsg: 'ההתקן הזה אינו משתמש בפרופיל', missing: 'נדרש עבור היעד הזה.' };
      for (const width of lang === 'he' ? [1440, 390] : [1440]) {
        const { ctx, page } = await openCtx(browser, width);
        try {
          await loginViaApi(page, ADMIN, '/settings?tab=connectionProfiles');
          const dlg = page.getByTestId('profile-test-dialog');
          const run = async (status: number) => {
            const res = page.waitForResponse((r) => /\/api\/connection-profiles\/\d+\/test$/.test(r.url()));
            await dlg.getByRole('button', { name: L.run }).click();
            const r = await res;
            expect(r.status(), await r.text()).toBe(status);
            return r.request().postDataJSON();
          };
          const pickDevice = async (name: string) => {
            const sel = dlg.locator('select').first();
            await sel.selectOption((await sel.locator('option').filter({ hasText: name }).getAttribute('value'))!);
          };
          await page.getByRole('button', { name: L.test }).first().click();
          // mode 1: a device that uses the profile -> the stored secret, nothing to enter
          await expect(dlg.getByTestId('profile-test-mode')).toContainText(L.modeDevice);
          await pickDevice(`${tag}-uses`);
          await expect(dlg.getByTestId('profile-test-secrets')).toHaveCount(0);
          const b1 = await run(200);
          expect(b1).toEqual({ device_id: using.id });
          await expect(dlg.getByTestId('profile-test-result')).toBeVisible();
          if (width === 1440) await shotOf(page, page.getByRole('dialog'), `profile-test-device-mode-${lang}`);
          // another device: the server answers 422 secret_required; the dialog asks and highlights the field
          await pickDevice(`${tag}-other`);
          await run(422);
          await expect(dlg.getByTestId('profile-test-secret-required')).toContainText(L.devMsg);
          const community = dlg.getByTestId('profile-test-secret-community');
          await expect(community).toHaveAttribute('aria-invalid', 'true');
          await expect(dlg.getByTestId('profile-test-secrets')).toContainText(L.missing);
          await expect(dlg.getByRole('alert')).toHaveCount(0);
          if (width === 1440) await shotOf(page, page.getByRole('dialog'), `profile-test-secret-required-${lang}`);
          await community.fill('public');
          const b2 = await run(200);
          expect(b2).toEqual({ device_id: other.id, credentials: { community: 'public' } });
          // mode 2: a typed address -> the secret is asked for up front
          await dlg.getByText(L.address, { exact: true }).click();
          await expect(dlg.getByTestId('profile-test-mode')).toContainText(L.modeHost);
          await dlg.getByPlaceholder('10.0.0.5').fill('127.0.0.1');
          await expect(dlg.getByTestId('profile-test-secret-community')).toBeVisible();
          if (width === 390) {
            const hscroll = await page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth);
            expect(hscroll).toBeLessThanOrEqual(1);
          }
          await shotOf(page, page.getByRole('dialog'), `profile-test-address-mode-${lang}-${width}`);
          // without it: 422, nothing sent to the target; with it: 200
          await run(422);
          await dlg.getByTestId('profile-test-secret-community').fill('public');
          const b3 = await run(200);
          expect(b3).toEqual({ host: '127.0.0.1', credentials: { community: 'public' } });
          await dlg.getByRole('button', { name: L.close }).last().click();
        } finally {
          await ctx.close();
        }
      }
    }
  } finally {
    await setLang(admin, 'en');
    await raw(admin, 'DELETE', `/api/devices/${using.id}`);
    await raw(admin, 'DELETE', `/api/devices/${other.id}`);
    await raw(admin, 'DELETE', `/api/connection-profiles/${prof.id}`);
  }
});

// ------------------------------------------------------------------------------------- write-only webhook
test('6: webhook channel: URL and header values are write-only; empty fields keep them; the list shows the host only', async ({ browser }) => {
  const name = `${tag}-hook`;
  const path = `/s181-${Date.now()}?token=Secret181Token`;
  let id: number | null = null;
  const { ctx, page } = await openCtx(browser, 1440);
  try {
    await loginViaApi(page, ADMIN, '/notifications?tab=channels');
    await page.getByRole('button', { name: 'Add channel' }).first().click();
    const dlg = page.getByRole('dialog');
    await dlg.getByLabel(/^Name/).fill(name);
    await dlg.getByLabel(/^Type/).selectOption('webhook');
    await expect(dlg.getByText('After saving it is never shown again (only its host).')).toBeVisible();
    await dlg.getByTestId('webhook-url').fill(`${WEBHOOK_URL}${path}`);
    await dlg.getByTestId('webhook-headers').fill('X-S181-Key: header-secret-181');
    const created = page.waitForResponse((r) => r.url().endsWith('/api/notification-channels') && r.request().method() === 'POST');
    await dlg.getByRole('button', { name: 'Save' }).click();
    const cr = await created;
    expect(cr.status()).toBe(201);
    const out = await cr.json();
    id = out.id;
    // the response never carries the URL or a header value
    expect(out.config).toMatchObject({ url: null, url_set: true, url_host: '127.0.0.1', headers: { 'X-S181-Key': null }, headers_set: true });
    expect(JSON.stringify(out)).not.toContain('Secret181Token');
    expect(JSON.stringify(out)).not.toContain('header-secret-181');
    // the list row: host only
    const row = page.getByTestId('channel-row').filter({ hasText: name });
    await expect(row.getByTestId('channel-target')).toHaveText('127.0.0.1');
    await expect(row).not.toContainText('Secret181Token');
    await expect(row).not.toContainText(path.split('?')[0]); // the URL path
    // edit: nothing stored is displayed; saved (hidden) + host
    await row.getByRole('button', { name: 'Edit' }).click();
    await expect(dlg.getByTestId('webhook-url')).toHaveValue('');
    await expect(dlg.getByTestId('webhook-url')).toHaveAttribute('type', 'password');
    await expect(dlg.getByTestId('webhook-url-stored')).toHaveText('Saved (hidden) · host 127.0.0.1. Leave empty to keep it; enter a new URL to replace it.');
    await expect(dlg.getByTestId('webhook-headers')).toHaveValue('X-S181-Key:');
    expect(await page.content()).not.toContain('Secret181Token');
    expect(await page.content()).not.toContain('header-secret-181');
    await shotOf(page, dlg, 'webhook-form-stored-en');
    // a NEW header without a value is refused in the form
    await dlg.getByTestId('webhook-headers').fill('X-S181-Key:\nX-New:');
    await expect(dlg).toContainText('A new header needs a value: X-New.');
    await dlg.getByTestId('webhook-headers').fill('X-S181-Key:');
    // save with both empty: the stored URL and header value are kept
    const patched = page.waitForRequest((r) => r.url().endsWith(`/api/notification-channels/${id}`) && r.method() === 'PATCH');
    await dlg.getByLabel(/^Name/).fill(`${name}-2`);
    await dlg.getByRole('button', { name: 'Save' }).click();
    const sent = (await patched).postDataJSON();
    expect(sent.config.url).toBeUndefined();
    expect(sent.config.headers).toEqual({ 'X-S181-Key': null });
    await expect(dlg).toBeHidden();
    await clearWebhookRecords();
    await admin.post(`/api/notification-channels/${id}/test`);
    await expect.poll(async () => (await webhookRecords()).filter((r) => r.path === path).length).toBe(1);
    const rec = (await webhookRecords()).find((r) => r.path === path);
    const hdr = Object.fromEntries(Object.entries(rec.headers as Record<string, string>).map(([k, v]) => [k.toLowerCase(), v]));
    expect(hdr['x-s181-key']).toBe('header-secret-181');
  } finally {
    await ctx.close();
    if (id) await raw(admin, 'DELETE', `/api/notification-channels/${id}`);
  }
});

// ---------------------------------------------------------------------------------- Swagger behind login
test('7: Swagger needs a login; the link on the API tokens page opens it signed in', async ({ page, request }) => {
  expect((await request.get('/api/docs')).status()).toBe(401);
  expect((await request.get('/api/openapi.json')).status()).toBe(401);
  await loginViaApi(page, ADMIN, '/tokens');
  const link = page.getByTestId('api-docs-link');
  await expect(link).toHaveAttribute('href', '/api/docs');
  const [tab] = await Promise.all([page.context().waitForEvent('page'), link.click()]);
  const res = await tab.waitForLoadState('domcontentloaded').then(() => tab.request.get('/api/openapi.json'));
  expect(res.status()).toBe(200);
  await expect(tab).toHaveURL(/\/api\/docs$/);
  await expect(tab.locator('body')).not.toContainText('unauthenticated');
  await tab.close();
  // not offered on pages without a session
  await page.context().clearCookies();
  await page.goto('/login');
  await expect(page.getByTestId('api-docs-link')).toHaveCount(0);
});

// --------------------------------------------------------------------- channel / rule rows at 390 px (B1)
/** Every element of the row inside the viewport, and the text block never under the buttons. */
async function rowFits(page: Page, testId: string) {
  return page.evaluate((tid) => {
    const vw = window.innerWidth;
    const bad: string[] = [];
    /** the part of the element that can be seen: clipped by every ancestor that hides overflow
     * (a `truncate` text is wider than its box, but only the box shows) */
    const visible = (el: Element) => {
      const r = el.getBoundingClientRect();
      let left = r.left, right = r.right, top = r.top, bottom = r.bottom;
      for (let a = el.parentElement; a; a = a.parentElement) {
        const cs = getComputedStyle(a);
        if (cs.overflowX !== 'visible' || cs.overflowY !== 'visible') {
          const c = a.getBoundingClientRect();
          left = Math.max(left, c.left); right = Math.min(right, c.right);
          top = Math.max(top, c.top); bottom = Math.min(bottom, c.bottom);
        }
        if (a.tagName === 'BODY') break;
      }
      return { left, right, top, bottom, width: Math.max(0, right - left), height: Math.max(0, bottom - top) };
    };
    for (const row of Array.from(document.querySelectorAll(`[data-testid="${tid}"]`))) {
      for (const el of Array.from(row.querySelectorAll('*')).concat([row])) {
        const r = visible(el);
        if (!r.width || !r.height) continue;
        if (r.left < -0.5 || r.right > vw + 0.5)
          bad.push(`${(row.textContent ?? '').slice(0, 40)} | <${el.tagName.toLowerCase()}> ${Math.round(r.left)}..${Math.round(r.right)} of ${vw}`);
      }
      const text = row.querySelector(':scope > button, :scope > a, :scope > div:first-child') as HTMLElement | null;
      const end = row.querySelector(`[data-testid="${tid}-end"]`) as HTMLElement | null;
      if (text && end) {
        // the text spans inside the main block vs. the controls
        for (const s of Array.from(text.querySelectorAll('b, span, bdi'))) {
          const a = visible(s);
          if (!a.width) continue;
          for (const c of Array.from(end.children)) {
            const b = c.getBoundingClientRect();
            const overlap = a.left < b.right - 0.5 && b.left < a.right - 0.5 && a.top < b.bottom - 0.5 && b.top < a.bottom - 0.5;
            if (overlap) bad.push(`overlap: "${(s.textContent ?? '').slice(0, 30)}" with a control`);
          }
        }
      }
    }
    return bad;
  }, testId);
}

test('8: Notifications at 390 px (he + en, light + dark): channel rows with a long host and rule rows stay in the viewport', async ({ browser }) => {
  const longHost = 'prod-1234567890abcdefghijklmnopqrstuvwxyz0123456789.westeurope.logic.azure.com';
  const ids: number[] = [];
  const mk = async (type: string, config: Record<string, unknown>) =>
    ids.push((await admin.post('/api/notification-channels', { name: `${tag}-${type}-long-name-without-spaces-0123456789`, type, enabled: true, config })).id);
  let ruleId: number | null = null;
  try {
    await mk('teams', { url: `https://${longHost}:443/workflows/0123456789abcdef/triggers/manual/paths/invoke?api-version=1&sig=x` });
    await mk('webhook', { url: `http://${longHost.replace('logic.azure.com', 'example.net')}/hook` });
    await mk('email', { to: ['averyveryveryverylongmailboxnamewithoutanyspaces@a-very-long-domain-name.example.net', 'b@example.net'] });
    await mk('telegram', { bot_token: '123456789:AAEexampleexampleexampleexample00000', chat_id: '-1001234567890' });
    ruleId = (await admin.post('/api/alert-rules', {
      name: `${tag}-rule-with-a-very-long-name-without-spaces-0123456789abcdef`,
      sensor_id: null,
      on_statuses: ['down'],
      enabled: false,
      channel_ids: ids,
    })).id;
    for (const lang of ['en', 'he'] as Lang[]) {
      await setLang(admin, lang);
      for (const scheme of ['light', 'dark'] as const) {
        for (const width of [390, 510]) {
          const { ctx, page } = await openCtx(browser, width, scheme);
          try {
            await loginViaApi(page, ADMIN, '/notifications?tab=channels');
            await expect(page.getByTestId('channel-row').first()).toBeVisible();
            expect(await rowFits(page, 'channel-row'), `${lang} ${scheme} ${width} channels`).toEqual([]);
            const teamsRow = page.getByTestId('channel-row').filter({ hasText: `${tag}-teams` });
            await expect(teamsRow.getByTestId('channel-target')).toHaveAttribute('title', longHost);
            if (width === 390) {
              await teamsRow.scrollIntoViewIfNeeded();
              await shot(page, `channel-rows-after-${lang}-${scheme}-390`);
            }
            await page.goto('/notifications?tab=rules');
            await expect(page.getByTestId('rule-row').first()).toBeVisible();
            expect(await rowFits(page, 'rule-row'), `${lang} ${scheme} ${width} rules`).toEqual([]);
            const hscroll = await page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth);
            expect(hscroll).toBeLessThanOrEqual(1);
          } finally {
            await ctx.close();
          }
        }
      }
    }
  } finally {
    await setLang(admin, 'en');
    if (ruleId) await raw(admin, 'DELETE', `/api/alert-rules/${ruleId}`);
    for (const id of ids) await raw(admin, 'DELETE', `/api/notification-channels/${id}`);
  }
});
