// [infra QA] i02 — Overview parity (architecture § IT.2.5, § IT.4.1 D1-Q2; api.md § [dash-D1] Built-in blocks
// and the Overview; data-model § "How the Overview renders"). Same browser, same data, feature `dashboards`
// OFF then ON: `/` shows the built-in Overview, which must be today's page — the same blocks in the same order
// with the same texts, counts and link targets (and both equal 1.8.0's rendering of `GET /api/dashboard`), the
// same pixels of the page (screenshot comparison, anti-aliasing tolerance only) at 1280, 1100 and 390 px, in
// Hebrew and English; the live behaviour (a sensor goes down -> the problems block updates without a reload);
// and the shared socket (§ IT.2.4): every network page, and the Overview, keep receiving every value frame
// (no `filtered`), a user dashboard filters to its own sensors, and leaving it un-filters the socket again.
// Restores the toggle, the account and the simulator; deletes what it creates.
import { expect, test, type Browser, type Page } from '@playwright/test';
import { ADMIN, Api, BASE_URL, apiAs, closeMenu, goHome, httpTarget, loginViaApi, menuNav, setPrefs } from '../lib/helpers';
import {
  bodyDump,
  expectInfraOff,
  expectedHome,
  filteringTopics,
  fixtureInventory,
  pngDiff,
  primeLabels,
  publicFeatures,
  readHome,
  recordWs,
  restoreAccount,
  saveAccount,
  setFeatures,
  setLook,
  socketFiltered,
  valueFrames,
  type AccountState,
  type Fixture,
  type HomeModel,
} from '../lib/dash';

test.describe.configure({ mode: 'serial' });

type Lang = 'en' | 'he';
const MAX_DIFF = 0.002; // share of pixels allowed to differ (anti-aliasing / sub-pixel text only)

let admin: Api;
let fx: Fixture | null = null;
let state: AccountState | null = null;
const dashIds: number[] = [];

test.beforeAll(async () => {
  admin = await apiAs();
  await expectInfraOff(admin);
  fx = await fixtureInventory(admin, 'qa-i02');
});

test.afterAll(async ({ browser }) => {
  await httpTarget('ok').catch(() => undefined);
  if (dashIds.length) {
    await setFeatures(admin, { dashboards: true });
    for (const id of dashIds) await admin.call('DELETE', `/api/dashboards/${id}?confirm_kiosk=true`, undefined, [204, 404]).catch(() => undefined);
  }
  await setFeatures(admin, { dashboards: false });
  if (state) {
    const page = await signedIn(browser, 1280);
    await restoreAccount(page, state);
    await page.context().close();
  }
  await fx?.cleanup();
  await expectInfraOff(admin);
});

async function signedIn(browser: Browser, width: number): Promise<Page> {
  const ctx = await browser.newContext({ baseURL: BASE_URL, viewport: { width, height: 900 }, locale: 'en-US', timezoneId: 'UTC' });
  const page = await ctx.newPage();
  await loginViaApi(page, ADMIN, '/', { keepPrefs: true });
  if (!state) state = await saveAccount(page);
  return page;
}

async function dashboards(on: boolean): Promise<void> {
  await setFeatures(admin, { dashboards: on });
  expect((await publicFeatures(admin)).dashboards).toBe(on);
}

/** `/` after a reload: today's page (OFF) or the Overview dashboard view (ON). */
async function openHome(page: Page, on: boolean, lang: Lang): Promise<void> {
  await page.goto('/');
  await expect(page.locator('main h1')).toBeVisible();
  // ON: the Overview at `/` renders today's composition itself (no dash-view wrapper); the feature
  // state shows in the menu (the "Dashboards" entry exists only while ON)
  const nav = await menuNav(page);
  await expect(nav.locator('a[href="/dashboards"]')).toHaveCount(on ? 1 : 0);
  await closeMenu(page);
  await expect(page.getByTestId('dash-feature-off')).toHaveCount(0);
  await primeLabels(page, lang);
  await page.waitForLoadState('networkidle');
}

/** The home model equals 1.8.0's rendering of the current data. */
async function settledModel(page: Page, lang: Lang): Promise<HomeModel> {
  let last: { dom: HomeModel | null; want: HomeModel | null } = { dom: null, want: null };
  const f = await publicFeatures(admin);
  await expect
    .poll(
      async () => {
        const [d, map] = await Promise.all([admin.get('/api/dashboard'), admin.get('/api/overview/map').catch(() => ({ nodes: [] }))]);
        last = { want: expectedHome(d, map.nodes?.length ?? 0, f, true, lang), dom: await readHome(page) };
        return JSON.stringify(last.dom) === JSON.stringify(last.want);
      },
      { timeout: 30_000, intervals: [500, 1000, 2000] },
    )
    .toBe(true)
    .catch(() => expect(last.dom).toEqual(last.want));
  return last.dom!;
}

async function shotBody(page: Page): Promise<Buffer> {
  // the page scrolls inside its shell, so a "full page" shot is only the viewport: grow the viewport to the
  // content height for the shot (capped), then put it back
  const vp = page.viewportSize()!;
  const h = await page.evaluate(() => {
    const m = document.querySelector('main')!;
    let el: HTMLElement | null = m;
    let max = document.documentElement.scrollHeight;
    while (el) {
      max = Math.max(max, el.scrollHeight + el.getBoundingClientRect().top);
      el = el.parentElement;
    }
    return Math.ceil(max);
  });
  await page.setViewportSize({ width: vp.width, height: Math.min(Math.max(h, vp.height), 8000) });
  await page.waitForTimeout(300);
  const shot = await page.screenshot({
    animations: 'disabled',
    caret: 'hide',
    // the "time in state" clock ticks every second
    mask: [page.locator('[data-testid=problem-row] .num'), page.locator('header .num')],
  });
  await page.setViewportSize(vp);
  return shot;
}

for (const lang of ['en', 'he'] as const)
  for (const width of [1280, 1100, 390]) {
    test(`Overview = today's page: blocks, texts, links and pixels — ${lang}, ${width} px`, async ({ browser }) => {
      test.setTimeout(180_000);
      const page = await signedIn(browser, width);
      await setPrefs(page, { 'menu.pinned': false });
      await dashboards(false);
      await setLook(page, lang, 'light');
      let ok = false;
      let report = '';
      for (let attempt = 0; attempt < 3 && !ok; attempt++) {
        await dashboards(false);
        await openHome(page, false, lang);
        const offModel = await settledModel(page, lang);
        const offDump = await bodyDump(page);
        const offShot = await shotBody(page);
        await dashboards(true);
        await openHome(page, true, lang);
        const onModel = await settledModel(page, lang);
        const onDump = await bodyDump(page);
        const onShot = await shotBody(page);
        expect(onModel, 'same blocks, texts, counts and links').toEqual(offModel);
        const d = pngDiff(offShot, onShot);
        const sameDump = JSON.stringify(onDump) === JSON.stringify(offDump);
        ok = sameDump && d.ratio <= MAX_DIFF;
        report = `dump equal: ${sameDump}; pixels: ${JSON.stringify(d)}`;
        if (!sameDump && attempt === 2) expect(onDump, 'visible texts and links in document order').toEqual(offDump);
        if (!ok) await test.info().attach(`diff-${attempt}`, { body: report, contentType: 'text/plain' });
      }
      expect(ok, `OFF vs ON: ${report}`).toBe(true);
      await dashboards(false);
      await page.context().close();
    });
  }

for (const [lang, width] of [['en', 1280], ['he', 390]] as const) {
  test(`live: with the feature ON a sensor going down updates the Overview without a reload — ${lang}, ${width} px`, async ({ browser }) => {
    const page = await signedIn(browser, width);
    await setLook(page, lang, 'light');
    await dashboards(true);
    try {
      await openHome(page, true, lang);
      await settledModel(page, lang);
      await page.evaluate(() => ((window as any).__i02NoReload = true));
      const row = page.locator('#nm-problems [data-testid=problem-row]').filter({ has: page.locator(`a[href="/sensors/${fx!.up}"]`) });
      await expect(row).toHaveCount(0);
      try {
        await httpTarget('fail');
        await admin.post(`/api/sensors/${fx!.up}/run`);
        await expect(row).toHaveCount(1, { timeout: 30_000 });
        await settledModel(page, lang);
      } finally {
        await httpTarget('ok');
      }
      await admin.post(`/api/sensors/${fx!.up}/run`);
      await expect(row).toHaveCount(0, { timeout: 30_000 });
      expect(await page.evaluate(() => (window as any).__i02NoReload === true), 'no reload').toBe(true);
    } finally {
      await dashboards(false);
      await page.context().close();
    }
  });
}

test('shared socket with the feature ON: network pages and the Overview unfiltered; a dashboard filters; leaving un-filters', async ({ browser }) => {
  test.setTimeout(300_000);
  await dashboards(true);
  try {
    const dash = await admin.post('/api/dashboards', {
      name: 'qa-i02 socket',
      owner: { kind: 'personal' },
      definition: {
        schema: 1,
        variables: [],
        widgets: [{ id: 'v1', type: 'value', x: 0, y: 0, w: 3, h: 2, title: null, bind: { sensor: { sensor_id: fx!.down, channel: null } }, options: {} }],
        mobile: { order: null, heights: {} },
      },
    });
    dashIds.push(dash.id);
    const page = await signedIn(browser, 1280);
    await setPrefs(page, { 'menu.pinned': false });
    const log = recordWs(page);
    const expectValueFrame = async (where: string) => {
      const from = log.received.length;
      await expect
        .poll(
          async () => {
            await admin.post(`/api/sensors/${fx!.up}/run`);
            return valueFrames(log, fx!.up, from).length;
          },
          { timeout: 45_000, intervals: [3000], message: `${where}: value frame of an undeclared sensor` },
        )
        .toBeGreaterThan(0);
    };
    // network pages and the Overview: never filtered
    for (const route of ['/', '/events', `/devices/${fx!.deviceIds[0]}`, `/sensors/${fx!.up}`, '/topology', '/dashboards']) {
      await page.goto(route);
      await expect(page.getByTestId('menu-button')).toBeVisible();
      await expectValueFrame(route);
      expect(filteringTopics(log), `${route}: no filtering`).toEqual([]);
    }
    // a user dashboard (tree hidden): filtered to its own sensor; the undeclared sensor's value frames stop
    await page.goto(`/dashboards/${dash.id}`);
    await expect(page.getByTestId('dash-view')).toBeVisible();
    await expect.poll(() => socketFiltered(log), { message: 'dashboard filters the socket' }).toBe(true);
    expect(filteringTopics(log)).toContain(`sensors:${fx!.down}`);
    const from = log.received.length;
    for (let i = 0; i < 3; i++) {
      await admin.post(`/api/sensors/${fx!.up}/run`);
      await page.waitForTimeout(3000);
    }
    // Regression guard for the defect fixed in f24421e (IT-X5, contract a424205): the hub let every poller
    // `sensor.update` frame through a filtered socket because the frame always carries `acknowledged`.
    // Soft, so a regression still fails the test but the un-filter checks below run too.
    expect.soft(valueFrames(log, fx!.up, from), 'filtered: no value frame of other sensors (IT-X5)').toEqual([]);
    // client-side navigation back home: the socket is unfiltered again and value frames arrive
    await goHome(page);
    await expect(page.locator('#nm-problems')).toBeVisible();
    await expect.poll(() => socketFiltered(log), { message: 'leaving the dashboard un-filters' }).toBe(false);
    await expectValueFrame('back on / (client navigation)');
    // the docked tree renders values it did not declare: a dashboard with the tree docked stays unfiltered
    await setPrefs(page, { 'menu.pinned': true });
    const before = log.sent.length;
    await page.goto(`/dashboards/${dash.id}`);
    await expect(page.getByTestId('dash-view')).toBeVisible();
    await expectValueFrame('dashboard with the tree docked');
    expect(socketFiltered({ sent: log.sent.slice(before), received: [] }), 'tree docked: unfiltered').toBe(false);
    await page.context().close();
  } finally {
    await dashboards(false);
  }
});
