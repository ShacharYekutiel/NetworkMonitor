// [infra QA] i01 — "OFF is today" (architecture § IT.4.1 D1-Q1; api.md § [dash-D1] "OFF is today";
// data-model § [dash-D1] Feature toggle). With the infrastructure toggles OFF (the default) the product is
// 1.8.0: the home page `/` is today's page — the same blocks in the same order with the same texts, counts
// and link targets, computed here from `GET /api/dashboard` exactly as 1.8.0's page renders it — in Hebrew
// and English, light and dark theme, at 1280 px and at 390 px (phone), for an admin and a viewer; the ☰
// screens list is 1.8.0's (no "Dashboards" entry); `/dashboards` is not a dashboard page (the feature-off
// page once the infra frontend is on the branch, 1.8.0's not-found page before); a sensor going down updates
// the problems block without a reload; a kiosk shows its fixed widgets (also with rotation rows stored, once
// the backend knows rotations).
// Stable assertions only (structure, texts, counts, order) — the repository has no pixel-comparison
// convention. Restores every setting / preference it changes and deletes what it creates.
import { expect, test, type Browser, type Page } from '@playwright/test';
import { ADMIN, Api, BASE_URL, apiAs, closeMenu, httpTarget, loginViaApi, menuNav, setPrefs } from '../lib/helpers';
import {
  INFRA_FEATURES,
  INFRA_I18N,
  bodyDump,
  withoutHelpTips,
  useBaseSpa,
  createUser,
  deleteDashboard,
  deleteUser,
  expectInfraOff,
  expectedHome,
  featureRegistered,
  fixtureInventory,
  primeLabels,
  filteringTopics,
  publicFeatures,
  readHome,
  recordWs,
  valueFrames,
  readMenu,
  restoreAccount,
  saveAccount,
  setFeatures,
  setLook,
  todayMenu,
  tr,
  type AccountState,
  type Fixture,
  withOpsMenu,
  withAwsSettingsTab,
  withAwsFlowLogsFeatureRow,
  withOpsSettingsTab,
  as190,
  asNav190,
} from '../lib/dash';

test.describe.configure({ mode: 'serial' });

type Lang = 'en' | 'he';
type User = { username: string; password: string };
const COMBOS: { lang: Lang; theme: 'light' | 'dark'; width: number }[] = [];
for (const lang of ['en', 'he'] as const)
  for (const theme of ['light', 'dark'] as const) for (const width of [1280, 390]) COMBOS.push({ lang, theme, width });

let admin: Api;
let fx: Fixture | null = null;
let viewer: { id: number; username: string; password: string } | null = null;
let adminState: AccountState | null = null;

test.beforeAll(async () => {
  admin = await apiAs();
  await expectInfraOff(admin);
  fx = await fixtureInventory(admin, 'qa-i01');
  viewer = await createUser(admin, 'viewer', 'qai01');
});

test.afterAll(async ({ browser }) => {
  await httpTarget('ok').catch(() => undefined);
  if (adminState) {
    const page = await signedIn(browser, ADMIN, 1280);
    await restoreAccount(page, adminState);
    await page.context().close();
  }
  if (viewer) await deleteUser(admin, viewer.id);
  await fx?.cleanup();
  await expectInfraOff(admin);
});

/** A fresh browser context signed in as `user` (the account's preferences kept). */
async function signedIn(browser: Browser, user: User, width: number): Promise<Page> {
  const ctx = await browser.newContext({ baseURL: BASE_URL, viewport: { width, height: 900 }, locale: 'en-US', timezoneId: 'UTC' });
  const page = await ctx.newPage();
  await loginViaApi(page, user, '/', { keepPrefs: true });
  return page;
}

/** The home page equals 1.8.0's rendering of the current data (retried until both settle). */
async function expectTodayHome(page: Page, api: Api, isAdmin: boolean, lang: Lang): Promise<void> {
  await expect(page.locator('main h1')).toBeVisible();
  await primeLabels(page, lang);
  const f = await publicFeatures(api);
  let last: { dom: unknown; want: unknown } = { dom: null, want: null };
  await expect
    .poll(
      async () => {
        const [d, map] = await Promise.all([api.get('/api/dashboard'), api.get('/api/overview/map').catch(() => ({ nodes: [] }))]);
        const want = expectedHome(d, map.nodes?.length ?? 0, f, isAdmin, lang);
        const dom = await readHome(page);
        last = { dom, want };
        return JSON.stringify(dom) === JSON.stringify(want);
      },
      { timeout: 30_000, intervals: [500, 1000, 2000], message: 'home page differs from 1.8.0' },
    )
    .toBe(true)
    .catch(() => {
      // show the difference field by field
      expect(last.dom).toEqual(last.want);
    });
  expect(last.dom).toEqual(last.want);
}

/** The ☰ screens list is 1.8.0's + OPS_ADDITIONS: same links in the same order, labelled in the UI language. */
async function expectTodayMenu(page: Page, api: Api, isAdmin: boolean, lang: Lang): Promise<void> {
  const want = withOpsMenu(todayMenu(isAdmin, await publicFeatures(api)), 'nav.myOperations');
  const nav = await menuNav(page);
  const got = await readMenu(nav);
  expect(got.map(([h]) => h), 'menu links (order)').toEqual(want.map(([h]) => h));
  for (let i = 0; i < want.length; i++) expect(got[i][1].startsWith(tr(want[i][1], {}, lang)), `${got[i][1]} ~ ${want[i][1]}`).toBe(true);
  expect(got.some(([h]) => h.startsWith('/dashboards')), 'no Dashboards entry while OFF').toBe(false);
  await closeMenu(page);
}

/** A relative time ("12 seconds ago", "לפני 12 שניות") with its number replaced, so two reads a second apart compare equal. */
function relTime(line: string): string {
  return line
    .replace(/\b\d+ (seconds?|minutes?|hours?) ago\b/g, '<n> $1 ago')
    .replace(/לפני \d+ /g, 'לפני <n> ');
}

test('precondition: every infra toggle the backend knows is OFF', async () => {
  await expectInfraOff(admin);
  const r = await admin.ctx.get('/api/dashboard');
  expect(r.status()).toBe(200);
});

for (const { lang, theme, width } of COMBOS) {
  test(`admin home page and menu are 1.8.0's — ${lang}, ${theme}, ${width} px`, async ({ browser }) => {
    const page = await signedIn(browser, ADMIN, width);
    if (!adminState) adminState = await saveAccount(page);
    await setLook(page, lang, theme);
    await expectTodayHome(page, admin, true, lang);
    await expectTodayMenu(page, admin, true, lang);
    await page.context().close();
  });
}

for (const { lang, theme, width } of [
  { lang: 'en' as const, theme: 'light' as const, width: 1280 },
  { lang: 'he' as const, theme: 'dark' as const, width: 390 },
]) {
  test(`viewer home page and menu are 1.8.0's — ${lang}, ${theme}, ${width} px`, async ({ browser }) => {
    const page = await signedIn(browser, viewer!, width);
    const vApi = new Api(page.request);
    await setLook(page, lang, theme);
    await expectTodayHome(page, vApi, false, lang);
    await expectTodayMenu(page, vApi, false, lang);
    await page.context().close(); // a throw-away account: deleted in afterAll
  });
}

test('/dashboards is not a dashboard page while OFF (he / en, desktop / phone, admin / viewer)', async ({ browser }) => {
  for (const [user, width, lang] of [
    [ADMIN, 1280, 'en'],
    [viewer!, 390, 'he'],
  ] as const) {
    const page = await signedIn(browser, user, width);
    await setLook(page, lang, 'light');
    for (const path of ['/dashboards', '/dashboards/1', '/dashboards/new']) {
      await page.goto(path);
      const off = page.getByTestId('dash-feature-off');
      const notFound = page.locator('main').getByText(tr('errors.not_found', {}, lang));
      if (INFRA_I18N) {
        // D1-F1 is on the branch: the contract's feature-off page (architecture § IT.2.3 "Routes")
        await expect(off, `${path}: feature-off page`).toBeVisible();
        await expect(off).toContainText(tr('infra.dash.off.title', {}, lang));
      } else {
        await expect(notFound, `${path}: 1.8.0 not-found page`).toBeVisible();
      }
      // not the home page either (no problems block, no quick actions)
      await expect(page.locator('#nm-problems')).toHaveCount(0);
      await expect(page.locator(`main ul[aria-label="${tr('home.quick', {}, lang)}"]`)).toHaveCount(0);
    }
    await page.context().close();
  }
});

// The shared socket (api.md § [dash-D1] WebSocket; data-model § Feature toggle: "the SPA never sends them"
// while OFF): on every page the SPA asks for no filtering and no id topics, and a value-only frame of a
// sensor the page did not declare still arrives — with the inventory tree hidden and docked.
test('shared socket while OFF: no page asks for filtering; value frames reach every page (tree hidden / docked)', async ({ browser }) => {
  test.setTimeout(240_000);
  const routes = ['/', '/events', `/devices/${fx!.deviceIds[0]}`, `/sensors/${fx!.up}`, '/topology', '/find', '/maintenance', '/dashboards'];
  for (const pinned of [false, true]) {
    const page = await signedIn(browser, ADMIN, 1280);
    if (!adminState) adminState = await saveAccount(page);
    await setPrefs(page, { 'menu.pinned': pinned });
    const log = recordWs(page);
    for (const route of routes) {
      await page.goto(route);
      await expect(page.getByTestId('menu-button')).toBeVisible();
      await expect.poll(() => log.received.some((m) => m.type === 'hello'), { message: 'socket open' }).toBe(true);
      const from = log.received.length;
      await expect
        .poll(
          async () => {
            await admin.post(`/api/sensors/${fx!.up}/run`);
            return valueFrames(log, fx!.up, from).length;
          },
          { timeout: 45_000, intervals: [3000], message: `${route} (tree ${pinned ? 'docked' : 'hidden'}): value frame of an undeclared sensor` },
        )
        .toBeGreaterThan(0);
      expect(filteringTopics(log), `${route}: no filtering topics while OFF`).toEqual([]);
    }
    const subscribed = log.received.filter((m) => m.type === 'subscribed');
    for (const m of subscribed) expect(m.data.filtered ?? false, 'server reply: unfiltered').toBe(false);
    await page.context().close();
  }
});

// STAGE_D_ADDITIONS templates-service (1.8.0 side): mark the 1.8.0 Templates page's card (<section>) of each
// given template id — the id is the exact text of the card title's <code> — and return how many cards each id
// marked. Only cards whose id is in `ids` are marked; nothing is matched by name or text pattern.
const SERVICE_CARD_MARK = 'data-e2e-stage-d-service';
async function markServiceCards(page: Page, ids: string[]): Promise<Record<string, number>> {
  return page.locator('main').first().evaluate(
    (main, [ids, mark]) => {
      const hits: Record<string, number> = {};
      for (const sec of main.querySelectorAll(`[${mark}]`)) sec.removeAttribute(mark);
      // a card is a <section> with no <section> inside it
      for (const sec of main.querySelectorAll('section')) {
        if (sec.querySelector('section')) continue;
        const id = sec.querySelector('code')?.textContent?.trim() ?? '';
        if (!ids.includes(id)) continue;
        sec.setAttribute(mark, '');
        hits[id] = (hits[id] ?? 0) + 1;
      }
      return hits;
    },
    [ids, SERVICE_CARD_MARK] as [string[], string],
  );
}

// Direct comparison with 1.8.0: the SPA of the branch point with main, served to a second browser against
// the same backend and data, renders every page the infra line touched exactly as this build does while the
// toggles are OFF — the only allowed additions are the "Dashboards, cloud and server collectors" card of Settings ›
// Features (the switches that turn the features on) and the always-on [ops] items of OPS_ADDITIONS (lib/dash.ts;
// architecture § 18), the AWS line's AWS_ADDITIONS (the AWS tab; the OFF "AWS VPC Flow Logs" switch row of
// Settings › Features) and the intended 1.9.0 fixes of FIXES_1_9_0, added to / applied on the 1.8.0 side by name;
// this build's (i) help buttons (HELP_ADDITIONS help-tips) are removed from its own side. A device with `infra_kind` set keeps today's page.
test('1.8.0 SPA vs this SPA, same backend, toggles OFF: touched pages, menu and the kiosk screen form are identical', async ({ browser }) => {
  test.setTimeout(600_000);
  const nocWas = (await publicFeatures(admin)).noc;
  const dev = fx!.deviceIds[0];
  try {
    if (!nocWas) await setFeatures(admin, { noc: true });
    await admin.patch(`/api/devices/${dev}`, { infra_kind: 'server' });
    // STAGE_D_ADDITIONS templates-service: the schema-2 (service) templates as the API lists them now
    const serviceTplIds = ((await admin.get('/api/device-templates')).items as { id: string; schema?: number }[])
      .filter((x) => x.schema === 2)
      .map((x) => x.id);
    expect(serviceTplIds.length, 'stage D lists the service templates on every install').toBeGreaterThan(0);
    const routes = [
      '/', `/devices/${dev}`, `/devices/${fx!.deviceIds[1]}`, `/sensors/${fx!.up}`, '/events', '/topology', '/find', '/maintenance',
      '/templates', '/users', '/users?tab=teams', '/settings?tab=features', '/settings?tab=noc', '/tokens',
    ];
    for (const [lang, width] of [['en', 1280], ['he', 390]] as const) {
      const today = await signedIn(browser, ADMIN, width);
      if (!adminState) adminState = await saveAccount(today);
      await useBaseSpa(today);
      await setLook(today, lang, 'light');
      const now = await signedIn(browser, ADMIN, width);
      await now.reload();
      for (const route of routes) {
        // OPS_ADDITIONS settings-tab:operations — every /settings page of 1.9.0 has the Operations tab;
        // AWS_ADDITIONS settings-tab:aws — and of 1.10.0 the AWS tab;
        // AWS_ADDITIONS features-row:aws_flow_logs — Settings › Features gains exactly the OFF flow-log switch row
        let lagRow: string[] = [];
        const want = (d: string[]) => {
          const x = route.startsWith('/settings') ? withAwsSettingsTab(withOpsSettingsTab(d, lang), lang) : d;
          return route === '/settings?tab=features' ? withAwsFlowLogsFeatureRow(x, lagRow, lang) : x;
        };
        let a: string[] = [];
        let b: string[] = [];
        for (let attempt = 0; attempt < 3; attempt++) {
          await Promise.all([today.goto(route), now.goto(route)]);
          await Promise.all([today.waitForLoadState('networkidle'), now.waitForLoadState('networkidle')]);
          await Promise.all([expect(today.getByTestId('menu-button')).toBeVisible(), expect(now.getByTestId('menu-button')).toBeVisible()]);
          if (route === '/settings?tab=features') {
            // the allowance is that one row, OFF, right after "lag" (its predecessor in the Network group)
            await expect(now.locator('li[data-feature="cloud_traffic"]')).toHaveCount(1);
            expect(await now.locator('li[data-feature="cloud_traffic"]').evaluate((li) => li.previousElementSibling?.getAttribute('data-feature'))).toBe('lag');
            lagRow = (await bodyDump(today, [], 'li[data-feature="lag"]')).map(relTime).map(as190).map(asNav190); // as `a`
          }
          // STAGE_D_ADDITIONS templates-service (1.8.0 side): the 1.8.0 page, served against this backend, renders
          // the same schema-2 cards (one <section> per template, its id in the title's <code>). Exactly those cards
          // are dropped from its capture: matched by the exact template id from GET /api/device-templates
          // (`schema: 2`), and the number dropped must equal the number of schema-2 templates (each id one card).
          let oldSide: string[] = [];
          if (route === '/templates') {
            await expect
              .poll(() => markServiceCards(today, serviceTplIds), { message: `${lang} ${width}px /templates (1.8.0): one card per schema-2 template id` })
              .toEqual(Object.fromEntries(serviceTplIds.map((id) => [id, 1])));
            oldSide = [`[${SERVICE_CARD_MARK}]`];
            await expect(now.locator('main [data-testid=service-template]'), 'this SPA: the same schema-2 cards').toHaveCount(serviceTplIds.length);
            expect(await today.locator(`main [${SERVICE_CARD_MARK}]`).count(), 'cards stripped (1.8.0) = schema-2 templates').toBe(serviceTplIds.length);
          }
          // relative times ("13 seconds ago" / "לפני 13 שניות") move on between the two reads: compare them as a placeholder
          a = (await bodyDump(today, oldSide)).map(relTime).map(as190).map(route === '/' ? (l: string) => l : asNav190); // FIXES_1_9_0: on the 1.8.0 side only ('/' has no breadcrumb; its heading is unchanged)
          // STAGE_D_ADDITIONS templates-service: [1.11 stage D] the area switches are removed, so the backend lists the
          // schema-2 (service) templates on every install (api.md § [1.11 stage D] "What is removed"); /templates
          // gains their cards and the all / service filter with its count. Nothing else on the page changes. The 1.8.0
          // page shows the same cards (it lists what the API returns): they are dropped from its side above, by exact
          // template id, with the count asserted — see markServiceCards.
          const stageD = route === '/templates' ? ['[data-testid=service-template]', '[data-testid=tpl-filter]', '[data-testid=tpl-service-count]'] : [];
          b = withoutHelpTips(await bodyDump(now, ['[data-testid=infra-features]', ...stageD])).map(relTime); // HELP_ADDITIONS help-tips
          if (JSON.stringify(want(a)) === JSON.stringify(b)) break;
        }
        expect(b, `${lang} ${width}px ${route}: as 1.8.0`).toEqual(want(a));
      }
      // the ☰ menu
      const navA = (await readMenu(await menuNav(today))).map(([h, l]) => [h, asNav190(l)] as [string, string]); // FIXES_1_9_0 menu-overview-label
      const navB = await readMenu(await menuNav(now));
      // OPS_ADDITIONS menu:/operations
      expect(navB, `${lang}: menu as 1.8.0 + ops`).toEqual(withOpsMenu(navA, tr('nav.myOperations', {}, lang)));
      await closeMenu(today);
      await closeMenu(now);
      // the kiosk screen form (a dialog)
      for (const p of [today, now]) {
        await p.goto('/settings?tab=noc');
        await p.getByRole('button', { name: tr('kiosk.add', {}, lang) }).click();
        await expect(p.getByRole('dialog')).toBeVisible();
      }
      // the form fills its defaults in an effect after the first paint: compare once both have settled
      let fa: string[] = [];
      let fb: string[] = [];
      await expect
        .poll(async () => {
          fa = await bodyDump(today, [], '[role=dialog]');
          fb = withoutHelpTips(await bodyDump(now, [], '[role=dialog]')); // HELP_ADDITIONS help-tips
          return JSON.stringify(fa) === JSON.stringify(fb);
        }, { timeout: 10_000 })
        .toBe(true)
        .catch(() => undefined);
      expect(fb, `${lang}: kiosk screen form as 1.8.0`).toEqual(fa);
      await today.context().close();
      await now.context().close();
    }
  } finally {
    await admin.patch(`/api/devices/${dev}`, { infra_kind: null }).catch(() => undefined);
    if (!nocWas) await setFeatures(admin, { noc: false });
  }
});

// [1.10.0] part 2 (architecture § 15.2.15): the Flows page and its ☰ entry follow `flows` OR `cloud_traffic`. With
// both OFF they are 1.8.0's — the page is the feature-off notice (no source switch, no cloud view) and the menu
// has no /flows link — so the flow-log feature adds nothing there while OFF (its only OFF trace is the Features
// switch row, AWS_ADDITIONS features-row:aws_flow_logs).
test('flows and cloud_traffic OFF: /flows and the ☰ menu are 1.8.0\'s (en 1280 px, he 390 px)', async ({ browser }) => {
  test.setTimeout(300_000);
  const f0 = await publicFeatures(admin);
  try {
    if (f0.flows || f0.cloud_traffic) await setFeatures(admin, { flows: false, cloud_traffic: false });
    for (const [lang, width] of [['en', 1280], ['he', 390]] as const) {
      const today = await signedIn(browser, ADMIN, width);
      if (!adminState) adminState = await saveAccount(today);
      await useBaseSpa(today);
      await setLook(today, lang, 'light');
      const now = await signedIn(browser, ADMIN, width);
      await now.reload();
      let a: string[] = [];
      let b: string[] = [];
      for (let attempt = 0; attempt < 3; attempt++) {
        await Promise.all([today.goto('/flows'), now.goto('/flows')]);
        await Promise.all([today.waitForLoadState('networkidle'), now.waitForLoadState('networkidle')]);
        await Promise.all([expect(today.getByTestId('menu-button')).toBeVisible(), expect(now.getByTestId('menu-button')).toBeVisible()]);
        a = (await bodyDump(today)).map(relTime).map(as190).map(asNav190); // FIXES_1_9_0 on the 1.8.0 side only
        b = withoutHelpTips(await bodyDump(now)).map(relTime); // HELP_ADDITIONS help-tips
        if (JSON.stringify(a) === JSON.stringify(b)) break;
      }
      expect(b, `${lang} ${width}px /flows: as 1.8.0`).toEqual(a);
      await expect(now.getByTestId('flows-scope')).toHaveCount(0);
      await expect(now.getByTestId('flows-cloud')).toHaveCount(0);
      const navA = (await readMenu(await menuNav(today))).map(([h, l]) => [h, asNav190(l)] as [string, string]); // FIXES_1_9_0 menu-overview-label
      const navB = await readMenu(await menuNav(now));
      expect(navB.some(([h]) => h === '/flows'), 'no Flows link').toBe(false);
      // OPS_ADDITIONS menu:/operations
      expect(navB, `${lang}: menu as 1.8.0 + ops`).toEqual(withOpsMenu(navA, tr('nav.myOperations', {}, lang)));
      await closeMenu(today);
      await closeMenu(now);
      await today.context().close();
      await now.context().close();
    }
  } finally {
    if (f0.flows || f0.cloud_traffic) await setFeatures(admin, { flows: !!f0.flows, cloud_traffic: !!f0.cloud_traffic });
  }
});

// T-F1 (Settings › Users gains a Teams tab) and D1-F11 (the kiosk screen form gains a rotation editor)
// changed shared pages: with the toggles OFF both are 1.8.0's — no Users / Teams switch, no rotation
// editor, and the screen form never sends the rotation keys.
test('Settings › Users and the kiosk screen form are 1.8.0\'s while OFF (en 1280 px, he 390 px)', async ({ browser }) => {
  const nocWas = (await publicFeatures(admin)).noc;
  const created: number[] = [];
  try {
    if (!nocWas) await setFeatures(admin, { noc: true });
    for (const [lang, width] of [['en', 1280], ['he', 390]] as const) {
      const page = await signedIn(browser, ADMIN, width);
      if (!adminState) adminState = await saveAccount(page);
      await setLook(page, lang, 'light');
      // Users: no Users / Teams switch, the 1.8.0 list (also with ?tab=teams in the URL)
      const users = (await admin.get('/api/users?page_size=1000')).items ?? [];
      for (const path of ['/users', '/users?tab=teams']) {
        await page.goto(path);
        await expect(page.getByRole('button', { name: tr('users.add', {}, lang) })).toBeVisible();
        await expect(page.locator('main [role=tablist]').filter({ hasText: tr('infra.teams.tab.teams', {}, lang) })).toHaveCount(0);
        await expect(page.locator('main').getByText(tr('infra.teams.tab.teams', {}, lang), { exact: true })).toHaveCount(0);
        await expect(page.getByTestId('user-row')).toHaveCount(users.length);
      }
      // kiosk screen form: no rotation editor; a save sends 1.8.0's body (no dashboards / rotation_s)
      await page.goto('/settings?tab=noc');
      await page.getByRole('button', { name: tr('kiosk.add', {}, lang) }).click();
      const dlg = page.getByRole('dialog');
      await expect(dlg).toBeVisible();
      await expect(dlg.getByTestId('kiosk-rotation')).toHaveCount(0);
      await dlg.getByRole('textbox').first().fill(`qa-i01 form ${lang}`); // Name (label carries the required mark)
      await dlg.getByRole('textbox').nth(1).fill('127.0.0.1/32');
      const req = page.waitForRequest((r) => r.url().endsWith('/api/kiosk-screens') && r.method() === 'POST');
      await dlg.getByRole('button', { name: tr('common.save', {}, lang) }).click();
      const body = (await req).postDataJSON();
      expect(Object.keys(body)).not.toContain('dashboards');
      expect(Object.keys(body)).not.toContain('rotation_s');
      await expect
        .poll(async () => ((await admin.get('/api/kiosk-screens')).items as any[]).find((x) => x.name === `qa-i01 form ${lang}`)?.id ?? null)
        .not.toBeNull();
      const item = ((await admin.get('/api/kiosk-screens')).items as any[]).find((x) => x.name === `qa-i01 form ${lang}`);
      created.push(item.id);
      if ('dashboards' in item) expect(item.dashboards).toEqual([]);
      if ('rotation_s' in item) expect(item.rotation_s).toBe(30);
      await page.context().close();
    }
  } finally {
    for (const id of created) await admin.del(`/api/kiosk-screens/${id}`).catch(() => undefined);
    if (!nocWas) await setFeatures(admin, { noc: false });
  }
});

// [infra-F0] what landed with F0 (F0-F1 server page, F0-F2 Templates page, D1-F12 Features section, the
// binding-only sensor types): with every toggle OFF the device page of a device with `infra_kind` has no
// server tabs, the Templates page has no Import button ([1.11 stage D] its service templates are listed on every
// install: STAGE_D_ADDITIONS templates-service), the add-sensor type list
// has no binding-only type, and Settings › Features shows the infrastructure switches — all OFF — and
// nothing else new (the rest of the tab is compared with 1.8.0 above).
test('F0 pieces are invisible while OFF: server page, Templates, sensor types, Features section (he / en, 1280 / 390)', async ({ browser }) => {
  const dev = fx!.deviceIds[0];
  // [infra-S6] + infra_mgmt_cmdlets: a switch in the same section (nested under Applications), not an area, so not in
  // dash.ts INFRA_FEATURES (whose users turn areas ON)
  // [1.10] + cloud_inventory: its switch is in the same section (not a template area either)
  // [1.11 stage E] + the server and hardware collector switches (same section, each OFF; not template areas)
  const sectionFeatures: readonly string[] = [
    ...INFRA_FEATURES, 'infra_mgmt_cmdlets', 'cloud_inventory',
    'server_collectors', 'hyperv', 'linux_ssh', 'redfish', 'ipmi',
  ];
  const registered = Object.keys(await publicFeatures(admin)).filter((n) => sectionFeatures.includes(n));
  const types = (await admin.get('/api/sensor-types')).items as any[];
  expect(types.filter((t) => 'binding_only' in t || 'source' in t), 'no binding-only type listed while OFF').toEqual([]);
  try {
    await admin.patch(`/api/devices/${dev}`, { infra_kind: 'server' });
    const d = await admin.get(`/api/devices/${dev}`);
    expect(d.infra_kind, 'infra_kind stored (present: not null)').toBe('server');
    for (const [lang, width] of [['en', 1280], ['he', 390]] as const) {
      const page = await signedIn(browser, ADMIN, width);
      if (!adminState) adminState = await saveAccount(page);
      await setLook(page, lang, 'light');
      // device page: today's page, no server tab bar / select
      await page.goto(`/devices/${dev}`);
      await expect(page.locator('main h1')).toBeVisible();
      await expect(page.getByTestId('server-tabs')).toHaveCount(0);
      await expect(page.getByTestId('server-tab-select')).toHaveCount(0);
      // Templates: no Import button (shown once infrastructure is in use). STAGE_D_ADDITIONS templates-service:
      // [1.11 stage D] the service templates are listed on every install (the area switches are removed), so their
      // cards may be shown; each is a read-only card (no bind control on this page)
      await page.goto('/templates');
      await expect(page.locator('main h1')).toBeVisible();
      await page.waitForLoadState('networkidle');
      await expect(page.getByTestId('tpl-import-open')).toHaveCount(0);
      // Settings › Features: exactly the registered infra switches, each OFF, nothing else in the card
      await page.goto('/settings?tab=features');
      const sec = page.getByTestId('infra-features');
      if (registered.length === 0) {
        await expect(sec).toHaveCount(0);
      } else {
        await expect(sec).toBeVisible();
        const rows = sec.locator(':scope > li');
        await expect(rows).toHaveCount(registered.length);
        expect((await rows.evaluateAll((ls) => ls.map((l) => l.getAttribute('data-feature')))).sort()).toEqual([...registered].sort());
        const switches = sec.getByRole('switch');
        await expect(switches).toHaveCount(registered.length);
        for (const s of await switches.all()) await expect(s).toHaveAttribute('aria-checked', 'false');
        const card = page.locator('section').filter({ has: sec });
        await expect(card.locator('input, select, textarea, a')).toHaveCount(0);
        await expect(card.getByRole('button')).toHaveCount(0);
      }
      await page.context().close();
    }
  } finally {
    await admin.patch(`/api/devices/${dev}`, { infra_kind: null }).catch(() => undefined);
  }
});

test('live: a sensor going down appears in the problems block without a reload (en, 1280 px)', async ({ browser }) => {
  const page = await signedIn(browser, ADMIN, 1280);
  await setLook(page, 'en', 'light');
  await expectTodayHome(page, admin, true, 'en');
  await page.evaluate(() => ((window as any).__i01NoReload = true));
  const row = page.locator('#nm-problems [data-testid=problem-row]').filter({ has: page.locator(`a[href="/sensors/${fx!.up}"]`) });
  await expect(row).toHaveCount(0);
  try {
    await httpTarget('fail');
    await admin.post(`/api/sensors/${fx!.up}/run`);
    await expect(row).toHaveCount(1, { timeout: 30_000 });
    await expectTodayHome(page, admin, true, 'en');
  } finally {
    await httpTarget('ok');
  }
  await admin.post(`/api/sensors/${fx!.up}/run`);
  await expect(row).toHaveCount(0, { timeout: 30_000 });
  expect(await page.evaluate(() => (window as any).__i01NoReload === true), 'no reload happened').toBe(true);
  await page.context().close();
});

test('kiosk shows its fixed widgets while OFF (also with rotation rows stored), he / en, 1920 / 390 px', async ({ browser }) => {
  const nocWas = (await publicFeatures(admin)).noc;
  let screenId: number | null = null;
  let dashId: number | null = null;
  const dashWas = await featureRegistered(admin, 'dashboards');
  try {
    if (!nocWas) await setFeatures(admin, { noc: true });
    const out = await admin.post('/api/kiosk-screens', {
      name: 'qa-i01 wall', enabled: true, allowed_sources: ['127.0.0.1/32'], scope_group_id: null,
      widgets: ['summary', 'down_devices', 'problems', 'recent_alerts'], language: 'en', show_addresses: false, refresh_s: 10,
    });
    screenId = out.item.id;
    if (dashWas) {
      // D1 backend on the branch: store a rotation while ON, then turn the feature OFF again
      await setFeatures(admin, { dashboards: true });
      const d = await admin.post('/api/dashboards', { name: 'qa-i01 rotation', owner: { kind: 'personal' } });
      dashId = d.id;
      await admin.patch(`/api/kiosk-screens/${screenId}`, { dashboards: [{ dashboard_id: dashId }], rotation_s: 20 });
      await setFeatures(admin, { dashboards: false });
      const r = await admin.ctx.fetch(`/api/kiosk-screens/${screenId}`, { method: 'PATCH', data: { rotation_s: 30 } });
      expect(r.status(), 'rotation keys while OFF').toBe(409);
      expect((await r.json()).error.code).toBe('feature_disabled');
    }
    for (const [lang, width] of [['en', 1920], ['he', 390]] as const) {
      await admin.patch(`/api/kiosk-screens/${screenId}`, { language: lang });
      const view = await (await admin.ctx.get('/api/kiosk/view', { headers: { 'X-Netmon-Kiosk': out.token } })).json();
      if ('rotation' in view) expect(view.rotation, 'rotation null while OFF').toBeNull();
      if ('dashboard' in view) expect(view.dashboard, 'dashboard null while OFF').toBeNull();
      expect(view.summary).not.toBeNull();
      const ctx = await browser.newContext({ baseURL: BASE_URL, viewport: { width, height: 1080 } });
      const page = await ctx.newPage();
      await page.goto(`/noc#${out.token}`);
      const kiosk = page.getByTestId('kiosk');
      await expect(kiosk.getByTestId('kiosk-kpis')).toBeVisible();
      await expect(kiosk.locator('h1')).toHaveText('qa-i01 wall');
      const want = [
        tr('noc.downDevices', { n: view.down_devices.length }, lang),
        tr('noc.problems', { n: view.problems.length }, lang),
        tr('noc.recentAlerts', {}, lang),
      ];
      await expect.poll(async () => (await kiosk.locator('h2').allTextContents()).map((s) => s.trim()), { timeout: 20_000 }).toEqual(want);
      await ctx.close();
    }
  } finally {
    if (dashId !== null) {
      await setFeatures(admin, { dashboards: true });
      await deleteDashboard(admin, dashId);
      await setFeatures(admin, { dashboards: false });
    }
    if (screenId !== null) await admin.del(`/api/kiosk-screens/${screenId}`).catch(() => undefined);
    if (!nocWas) await setFeatures(admin, { noc: false });
  }
});
