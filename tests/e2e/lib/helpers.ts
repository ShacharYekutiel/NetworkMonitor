import { expect, request as pwRequest, type APIRequestContext, type Locator, type Page } from '@playwright/test';
import { randomInt } from 'node:crypto';
import { mkdirSync } from 'node:fs';
import { join } from 'node:path';

export const BASE_URL = process.env.BASE_URL ?? 'http://localhost:8080';
export const SNMP_PORT = Number(process.env.SNMP_PORT ?? 11161);
export const HTTP_TARGET_URL = process.env.HTTP_TARGET_URL ?? 'http://127.0.0.1:18081';
export const WEBHOOK_URL = process.env.WEBHOOK_URL ?? 'http://127.0.0.1:18082';
export const SCREENSHOT_DIR = process.env.SCREENSHOT_DIR ?? join(__dirname, '..', 'test-results', 'screenshots');

export const ADMIN = { username: 'admin', password: 'Admin-pass-1' };
export const VIEWER = { username: 'viewer1', password: 'Viewer-pass-1' };
/** Minimum allowed by the API (data-model: 10 <= interval_s). */
export const MIN_INTERVAL = 10;

/** A unique name for a test object. node:crypto, not Math.random: some names end up next to
 * credentials (CodeQL "insecure randomness"). */
/**
 * [help] A label lookup that finds the field, not its (i) help button: the help button's accessible name is
 * "Help: <label>" ("עזרה: …"), which a non-exact `getByLabel('X')` (substring) also matches. Anchored at the
 * start of the label, case-insensitive like Playwright's own non-exact match; a RegExp keeps its alternatives.
 */
export function lbl(text: string | RegExp): RegExp {
  if (typeof text !== 'string') {
    const src = text.source.startsWith('^') ? text.source : `^(?:${text.source})`;
    return new RegExp(src, text.flags.includes('i') ? text.flags : `${text.flags}i`);
  }
  return new RegExp(`^${text.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')}`, 'i');
}

export function uid(prefix: string): string {
  return `${prefix}-${Date.now().toString(36)}${randomInt(1000)}`;
}

// ---------------------------------------------------------------- keep-alive race
/**
 * The request methods of an APIRequestContext that go over the network. Each one is retried once by
 * withConnectionRetry when the request got no response on a reused keep-alive socket.
 */
const NETWORK_METHODS = new Set(['fetch', 'get', 'post', 'put', 'patch', 'delete', 'head']);
const CONNECTION_RETRY = Symbol('e2e.connectionRetry');

/**
 * True for "the server closed the reused keep-alive socket under us": the request got no response at
 * all (read ECONNRESET, write EPIPE, socket hang up). Never true for a timeout, an HTTP status
 * (failOnStatusCode puts the status in the first line and the body only in later lines) or anything
 * else. Only the first line is looked at: the rest is the call log / response text.
 */
export function isStaleConnectionError(e: unknown): boolean {
  if (!(e instanceof Error) || e.name === 'TimeoutError') return false;
  const first = e.message.split('\n', 1)[0];
  return (
    /^apiRequestContext\.\w+: /.test(first) && /\bECONNRESET\b|\bEPIPE\b|socket hang up/.test(first)
  );
}

/**
 * Wraps a request context so that every request is retried exactly once on a stale keep-alive socket.
 *
 * Why: uvicorn closes an idle keep-alive connection after timeout_keep_alive (5 s, netmon serve keeps
 * uvicorn's default) and Playwright's request context (a Node http.Agent with keepAlive) can write the
 * next request onto that socket at the same moment. The request never reaches the app and the call
 * fails with "read ECONNRESET" / "socket hang up" (CI run 47633117616: a cleanup DELETE after an admin
 * context was idle while the test drove the UI). Browsers retry this case themselves; Node does not.
 * Idempotent: wrapping a wrapped context returns it unchanged.
 */
export function withConnectionRetry(ctx: APIRequestContext): APIRequestContext {
  if ((ctx as any)[CONNECTION_RETRY]) return ctx;
  return new Proxy(ctx, {
    get(target, prop) {
      if (prop === CONNECTION_RETRY) return true;
      const value = Reflect.get(target, prop, target);
      if (typeof value !== 'function') return value;
      if (typeof prop !== 'string' || !NETWORK_METHODS.has(prop)) return value.bind(target);
      return async (...args: unknown[]) => {
        try {
          return await (target as any)[prop](...args);
        } catch (e) {
          if (!isStaleConnectionError(e)) throw e;
          const arg = args[0] as any;
          const url = typeof arg === 'string' ? arg : (arg?.url?.() ?? '?');
          const method =
            prop === 'fetch'
              ? ((args[1] as any)?.method ?? arg?.method?.() ?? 'GET')
              : prop.toUpperCase();
          const reason = (e as Error).message.split('\n', 1)[0];
          process.stderr.write(
            `e2e: ${method} ${url}: ${reason} (stale keep-alive socket), retrying once\n`,
          );
          return await (target as any)[prop](...args);
        }
      };
    },
  });
}

/** pwRequest.newContext with the keep-alive retry: use this for every browser-less API context. */
export async function newApiContext(
  options?: Parameters<typeof pwRequest.newContext>[0],
): Promise<APIRequestContext> {
  return withConnectionRetry(await pwRequest.newContext(options));
}

export class Api {
  readonly ctx: APIRequestContext;
  constructor(ctx: APIRequestContext) {
    this.ctx = withConnectionRetry(ctx);
  }

  async call<T = any>(method: string, path: string, body?: unknown, okStatus?: number[]): Promise<T> {
    const r = await this.ctx.fetch(path, {
      method,
      data: body === undefined ? undefined : body,
      headers: body === undefined ? undefined : { 'Content-Type': 'application/json' },
    });
    const ok = okStatus ? okStatus.includes(r.status()) : r.ok();
    const text = await r.text();
    if (!ok) throw new Error(`${method} ${path} -> ${r.status()} ${text}`);
    return (text ? JSON.parse(text) : null) as T;
  }
  get<T = any>(p: string) {
    return this.call<T>('GET', p);
  }
  post<T = any>(p: string, b?: unknown) {
    return this.call<T>('POST', p, b);
  }
  patch<T = any>(p: string, b: unknown) {
    return this.call<T>('PATCH', p, b);
  }
  put<T = any>(p: string, b: unknown) {
    return this.call<T>('PUT', p, b);
  }
  del(p: string) {
    return this.call('DELETE', p);
  }
}

/** An API client with its own cookie jar, logged in as the given user. */
export async function apiAs(user = ADMIN): Promise<Api> {
  const ctx = await newApiContext({ baseURL: BASE_URL });
  const api = new Api(ctx);
  await ensureSetup(api);
  await api.post('/api/auth/login', user);
  return api;
}

/**
 * When a spec runs on its own against a fresh DB (without 01-setup), create the admin through the
 * API so the precondition holds. In the full run the wizard in 01-setup has already done it.
 */
export async function ensureSetup(api: Api): Promise<void> {
  const s = await api.get<{ setup_required: boolean }>('/api/setup/status');
  if (s.setup_required) {
    await api.post('/api/setup', { ...ADMIN, email: null, language: 'en', setup_token: SETUP_TOKEN });
  }
}

/** [1.8.1] the one-time setup token of this run (run.sh presets NETMON_SETUP_TOKEN to it). */
export const SETUP_TOKEN = process.env.E2E_SETUP_TOKEN ?? null;

// ---------------------------------------------------------------- [prefs] account preferences
/**
 * The UI preferences live in the account (docs/api.md [prefs]), so they would carry over from
 * one test to the next (before account preferences each test's fresh browser context started with defaults, and
 * kept its choices while the test went on). `loginViaApi` on a page that has not been anywhere yet
 * therefore clears them first, so a test starts as it did; `keepPrefs` skips that.
 */
export type Prefs = Record<string, unknown>;

export async function getPrefs(req: APIRequestContext | Page): Promise<Prefs> {
  const r = await ('request' in req ? req.request : req).get('/api/auth/me');
  expect(r.status(), await r.text()).toBe(200);
  return ((await r.json()).user.preferences ?? {}) as Prefs;
}

/** Merges `prefs` into the signed-in account's preferences (null removes a key). */
export async function setPrefs(req: APIRequestContext | Page, prefs: Prefs): Promise<Prefs> {
  const r = await ('request' in req ? req.request : req).patch('/api/auth/me', { data: { preferences: prefs } });
  expect(r.status(), await r.text()).toBe(200);
  return (await r.json()).user.preferences as Prefs;
}

/** Back to "nothing chosen" (every key removed). */
export async function resetPrefs(req: APIRequestContext | Page): Promise<void> {
  const cur = await getPrefs(req);
  if (Object.keys(cur).length) await setPrefs(req, Object.fromEntries(Object.keys(cur).map((k) => [k, null])));
}

/**
 * Logs the page's browser context in through the API (shares the cookie jar), then opens `path`.
 * [prefs] On a fresh page the account's UI preferences start empty unless `keepPrefs`;
 * `prefs` are then set before the page opens.
 */
export async function loginViaApi(
  page: Page,
  user = ADMIN,
  path = '/',
  { keepPrefs = false, prefs }: { keepPrefs?: boolean; prefs?: Prefs } = {},
): Promise<void> {
  const r = await page.request.post('/api/auth/login', { data: user });
  expect(r.status(), await r.text()).toBe(200);
  if (!keepPrefs && page.url() === 'about:blank') await resetPrefs(page);
  if (prefs) await setPrefs(page, prefs);
  await page.goto(path);
  await expect(page.getByTestId('menu-button')).toBeVisible();
}

// ---------------------------------------------------------------- premium shell (☰ menu)
/**
 * The menu (sheet or pinned panel) on its Screens tab; returns its <nav>. `pin`: lock it as a side
 * panel, so the nav stays visible through later page loads of this browser context.
 */
export async function menuNav(page: Page, { pin = false }: { pin?: boolean } = {}) {
  const menu = page.locator('#nm-menu');
  await expect(page.getByTestId('menu-button')).toBeVisible();
  if (!(await menu.getAttribute('data-pinned')) && !(await menu.getAttribute('data-open'))) {
    await page.getByTestId('menu-button').click();
    await expect(menu).toHaveAttribute('data-open', 'true');
  }
  if (pin && !(await menu.getAttribute('data-pinned'))) {
    await page.getByTestId('menu-pin').click();
    await expect(page.locator('#nm-menu[data-pinned]')).toBeVisible();
  }
  const screens = menu.getByRole('tab').first();
  if ((await screens.getAttribute('aria-selected')) !== 'true') await screens.click();
  return menu.locator('nav');
}

/** Closes the menu sheet (Escape); a locked menu stays. */
export async function closeMenu(page: Page) {
  const menu = page.locator('#nm-menu');
  if ((await menu.getAttribute('data-pinned')) || !(await menu.getAttribute('data-open'))) return;
  await page.keyboard.press('Escape');
  await expect(menu).not.toHaveAttribute('data-open', 'true');
}

/** Opens a screen through the menu (by the link's accessible name). */
export async function menuGo(page: Page, name: string | RegExp) {
  await (await menuNav(page)).getByRole('link', { name, exact: typeof name === 'string' }).click();
}

/** Back to the overview through the logo (client-side navigation). */
export async function goHome(page: Page) {
  await page.getByRole('link', { name: 'NetworkMonitor' }).click();
}

/**
 * Shows the inventory tree for good: locks the menu as a side panel on its Inventory tab (the
 * choice is remembered by the browser context, so the tree stays through page loads).
 */
export async function showTree(page: Page) {
  const menu = page.locator('#nm-menu');
  await expect(page.getByTestId('menu-button')).toBeVisible();
  if (!(await menu.getAttribute('data-pinned'))) {
    if (!(await menu.getAttribute('data-open'))) await page.getByTestId('menu-button').click();
    await page.getByTestId('menu-pin').click();
    await expect(page.locator('#nm-menu[data-pinned]')).toBeVisible();
  }
  const inv = page.locator('#nm-menu').getByRole('tab').nth(1);
  if ((await inv.getAttribute('aria-selected')) !== 'true') await inv.click();
  await expect(page.locator('#nm-menu').getByRole('searchbox').or(page.locator('#nm-menu input')).first()).toBeVisible();
}

/**
 * [prefs] Unlike `loginViaApi` this does not clear the account's UI preferences (an extra
 * sign-in would show up in the audit log, the sessions list and the login throttle).
 */
export async function loginViaUi(page: Page, user = ADMIN): Promise<void> {
  await page.goto('/login');
  await page.getByLabel('Username').fill(user.username);
  await page.getByLabel('Password').fill(user.password);
  await page.getByRole('button', { name: 'Sign in' }).click();
}

/** Waits until GET /api/sensors/{id} satisfies `pred` (polling the real backend). */
export async function waitForSensor(
  api: Api,
  id: number,
  pred: (s: any) => boolean,
  timeout = 60_000,
  message = 'sensor condition',
): Promise<any> {
  let last: any = null;
  await expect
    .poll(
      async () => {
        last = await api.get(`/api/sensors/${id}`);
        return pred(last);
      },
      { timeout, intervals: [500, 1000, 2000], message },
    )
    .toBe(true);
  return last;
}

/** The tree row (<a href="/sensors/ID">) of a sensor in the side navigation. */
export function treeSensor(page: Page, id: number) {
  return page.locator(`aside a[href="/sensors/${id}"]`);
}
export function treeDevice(page: Page, id: number) {
  return page.locator(`aside a[href="/devices/${id}"]`);
}

/** Status dots carry aria-label = translated status ("Up", "Down", ...). */
export function statusDot(scope: ReturnType<Page['locator']>, label: string) {
  return scope.locator(`[aria-label="${label}"]`);
}

export async function webhookRecords(): Promise<any[]> {
  const r = await fetch(`${WEBHOOK_URL}/records`);
  return (await r.json()) as any[];
}
export async function clearWebhookRecords(): Promise<void> {
  await fetch(`${WEBHOOK_URL}/records`, { method: 'DELETE' });
}
export async function httpTarget(action: 'ok' | 'fail' | 'toggle' | 'state'): Promise<{ healthy: boolean }> {
  const r = await fetch(`${HTTP_TARGET_URL}/${action}`, { method: 'POST' });
  return (await r.json()) as { healthy: boolean };
}

export async function shot(page: Page, name: string): Promise<string> {
  mkdirSync(SCREENSHOT_DIR, { recursive: true });
  const path = join(SCREENSHOT_DIR, `${name}.png`);
  await page.screenshot({ path, fullPage: false });
  return path;
}

/** Marks the current document; if the page reloads/navigates hard, the marker is gone. */
export async function markDocument(page: Page): Promise<void> {
  await page.evaluate(() => ((window as any).__e2eNoReload = true));
}
export async function expectSameDocument(page: Page): Promise<void> {
  expect(await page.evaluate(() => (window as any).__e2eNoReload === true)).toBe(true);
}

/** Creates a group + device + sensors via the API as test preconditions. */
export async function createDevice(
  api: Api,
  body: Record<string, unknown>,
): Promise<{ id: number; group_id: number; name: string }> {
  return api.post('/api/devices', body);
}

export async function defaultGroupId(api: Api): Promise<number> {
  const tree = await api.get<{ groups: { id: number; name: string }[] }>('/api/tree');
  const g = tree.groups.find((x) => x.name === 'Default') ?? tree.groups[0];
  return g.id;
}

/** Devices are collapsed in the tree by default; expand one so its sensor rows render. */
export async function expandTreeDevice(page: Page, deviceId: number): Promise<void> {
  await showTree(page);
  const row = page.locator(`aside a[href="/devices/${deviceId}"]`).locator('xpath=..');
  await expect(row).toBeVisible();
  const toggle = row.getByRole('button', { name: /^(Expand|Collapse|הרחב|כווץ)$/ }).first();
  if ((await toggle.getAttribute('aria-expanded')) !== 'true') await toggle.click();
}

/** A Card (<section>) by its <h2> title. */
export function card(page: Page, title: string | RegExp) {
  return page.locator('section').filter({ has: page.getByRole('heading', { level: 2, name: title }) });
}

/**
 * A checkbox by its own visible label text. (Some forms nest checkbox <label>s inside a field
 * <label>, which pollutes the accessible name of the first checkbox - see 08-ui-checks.spec.ts.)
 */
export function checkboxByText(scope: ReturnType<Page['locator']>, text: string | RegExp) {
  const re = typeof text === 'string' ? new RegExp(`^${text.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')}$`) : text;
  return scope
    .locator('label')
    .filter({ has: scope.page().locator('input[type=checkbox]') })
    .filter({ has: scope.page().locator('span', { hasText: re }) })
    .last()
    .locator('input[type=checkbox]')
    .last();
}

// ---------------------------------------------------------------- [scope] alert-rule form (1.8.0)
const reEsc = (s: string) => s.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
/**
 * Rule dialog (English UI): "Applies to" → "Selected sensors" with one specific sensor, found with the
 * searchable sensors picker ("device / sensor"). Replaces the 1.7.0 single select.
 */
export async function pickRuleSensor(dlg: Locator, deviceName: string, sensorName: string): Promise<void> {
  await dlg.getByRole('radio', { name: 'Selected sensors', exact: true }).check();
  const box = dlg.getByRole('combobox', { name: 'Specific sensors', exact: true });
  await box.fill(`${deviceName} ${sensorName}`);
  await dlg.getByRole('option', { name: new RegExp(`^${reEsc(deviceName)} / ${reEsc(sensorName)}( |$)`) }).click();
  await box.press('Escape');
  await expect(dlg.getByTestId('scope-sensors-chip')).toHaveText(`${deviceName} / ${sensorName}`);
}

// ---------------------------------------------------------------- [1.11 stage B] one Templates entry point
/**
 * The bind dialog of a service template, opened the one way the device page offers it: device ›
 * Templates › "Link a template", the template chosen in the list by kind ("Show all" ticked, so a
 * template that does not fit the kind is listed too), Continue. The page must be on the device's
 * Templates tab (`?tab=templates`, or the 1.10 `?tab=bindings`). The dialog links through
 * `POST /api/devices/{id}/template-links` (`isLinkPost`).
 */
export async function openServiceBind(page: Page, templateId: string): Promise<Locator> {
  // [1.11 stage D] the device's Templates tab is shown only once it has data (a link) or infrastructure is in use
  // (`GET /api/devices/{id}/sections`); before that the same dialog opens from the header's "Apply template"
  const inTab = page.getByTestId('templates-tab').getByTestId('tpl-link-open');
  const inHeader = page
    .locator('main')
    .getByRole('button', { name: /^(Apply template|החלת תבנית)$/ })
    .filter({ visible: true });
  const pick = page.getByRole('dialog');
  // the page may switch between the two while its answers arrive (the header button is not on a server page)
  await expect(async () => {
    if (!(await pick.getByTestId('tpl-choice').isVisible())) {
      if (await inTab.isVisible()) await inTab.click({ timeout: 2_000 });
      else await inHeader.first().click({ timeout: 2_000 });
    }
    await expect(pick.getByTestId('tpl-choice')).toBeVisible({ timeout: 2_000 });
  }).toPass({ timeout: 30_000 });
  await pick.getByTestId('tpl-show-all').check();
  await pick.getByTestId('tpl-choice').selectOption(templateId);
  await pick.getByTestId('tpl-continue').click();
  const dlg = page.getByTestId('bind-dialog');
  await expect(dlg).toBeVisible();
  await expect(dlg.getByTestId('bind-template')).toHaveValue(templateId);
  return dlg;
}

/** The bind dialog's dry run / apply request: `POST /api/devices/{dev}/template-links` (body `{template_id, bind}`). */
export function isLinkPost(dev: number) {
  return (r: { method(): string; url(): string }) =>
    r.method() === 'POST' && new URL(r.url()).pathname === `/api/devices/${dev}/template-links`;
}
