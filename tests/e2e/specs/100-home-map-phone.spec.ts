// [1.6.0 acceptance round] 100 — owner finding: the dashboard's network map card at 360 and 390 px cut
// the "Default" node at the card edge and scrolled sideways inside the card (the map was laid out at
// least 320 px wide in a ~264 px hero). On phones the map is now laid out at the hero's width and
// scaled down to fit: no node or label sticks out of the hero and nothing scrolls inside it, in RTL
// and LTR, also with more top-level groups than fit side by side. Wide screens are unchanged
// (no scaling, the hero keeps its own sideways scroll).
import { expect, test, type Page } from '@playwright/test';
import { mkdirSync } from 'node:fs';
import { join } from 'node:path';
import { Api, apiAs, loginViaApi, SCREENSHOT_DIR, uid } from '../lib/helpers';
import { horizontalOverflow } from '../lib/lab';

test.describe.configure({ mode: 'serial' });
test.use({ deviceScaleFactor: 2 });

const SHOT_DIR = process.env.MAP_SHOT_DIR ?? join(SCREENSHOT_DIR, 'home-map-phone');

let admin: Api;
const extra: number[] = [];

test.beforeAll(async () => {
  admin = await apiAs();
});

test.afterAll(async () => {
  await admin.patch('/api/auth/me', { language: 'en' }).catch(() => undefined);
  for (const id of extra) await admin.del(`/api/groups/${id}`).catch(() => undefined);
});

async function home(page: Page, width: number, lang: 'en' | 'he') {
  await page.setViewportSize({ width, height: 900 });
  await loginViaApi(page, undefined, '/');
  await page.request.patch('/api/auth/me', { data: { language: lang } });
  await page.reload();
  await expect(page.locator('html')).toHaveAttribute('dir', lang === 'he' ? 'rtl' : 'ltr');
  const map = page.getByTestId('home-map');
  await expect(map.locator('[data-node]').first()).toBeVisible();
  await map.scrollIntoViewIfNeeded();
  await page.waitForTimeout(500);
  return map;
}

/** Every node (tile and words) inside the hero; the hero does not scroll sideways. */
async function measure(page: Page) {
  return page.evaluate(() => {
    const hero = document.querySelector('[data-testid=home-map]') as HTMLElement;
    const h = hero.getBoundingClientRect();
    const card = hero.parentElement!.parentElement!.getBoundingClientRect(); // the map region
    const bad: string[] = [];
    const nodes = [...hero.querySelectorAll('[data-node]')];
    for (const n of nodes)
      for (const el of [n, ...n.querySelectorAll('span, b, small')]) {
        const r = el.getBoundingClientRect();
        if (r.width === 0) continue;
        if (r.left < h.left - 0.5 || r.right > h.right + 0.5)
          bad.push(`${n.getAttribute('data-node')} "${el.textContent!.trim().slice(0, 20)}": ${Math.round(r.left)}..${Math.round(r.right)} vs hero ${Math.round(h.left)}..${Math.round(h.right)}`);
        if (r.left < card.left - 0.5 || r.right > card.right + 0.5) bad.push(`${n.getAttribute('data-node')} outside the card`);
      }
    return {
      nodes: nodes.length,
      fit: hero.getAttribute('data-fit'),
      scroll: { scrollWidth: hero.scrollWidth, clientWidth: hero.clientWidth },
      bad,
    };
  });
}

async function check(page: Page, width: number, lang: 'en' | 'he', shot?: string) {
  await home(page, width, lang);
  if (shot) {
    mkdirSync(SHOT_DIR, { recursive: true });
    await page.screenshot({ path: join(SHOT_DIR, `${shot}.png`) });
  }
  const m = await measure(page);
  expect(m.nodes).toBeGreaterThan(0);
  expect(m.fit, `fit mode at ${width}`).not.toBeNull();
  expect(m.scroll.scrollWidth, `hero scrolls sideways at ${width} ${lang}`).toBeLessThanOrEqual(m.scroll.clientWidth + 1);
  expect(m.bad, `cut at ${width} ${lang}`).toEqual([]);
  const o = await horizontalOverflow(page);
  expect(o.scrollWidth - o.clientWidth, `page overflow at ${width}`).toBeLessThanOrEqual(1);
  return m;
}

for (const width of [360, 390]) {
  for (const lang of ['he', 'en'] as const) {
    test(`${lang} ${width}px: the map fits its card`, async ({ page }) => {
      await check(page, width, lang, lang === 'he' ? `he-${width}-home-map` : undefined);
    });
  }
}

test('phones with more top-level groups than fit: scaled down, still whole (he + en)', async ({ page }) => {
  for (let i = 0; i < 4; i++) extra.push((await admin.post('/api/groups', { name: uid(`qa100-g${i}`), parent_id: null })).id);
  for (const [width, lang] of [
    [360, 'he'],
    [390, 'en'],
  ] as const) {
    const m = await check(page, width, lang, lang === 'he' ? `he-${width}-home-map-5-groups` : undefined);
    expect(Number(m.fit), `scaled at ${width}`).toBeLessThan(1);
  }
});

test('desktop 1440px: unchanged (no scaling)', async ({ page }) => {
  await home(page, 1440, 'he');
  const m = await measure(page);
  expect(m.fit).toBeNull();
  expect(m.bad).toEqual([]);
});
