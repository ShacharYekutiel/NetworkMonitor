// [1.7.0 acceptance round] 100 — owner finding: the dashboard's network map card at 360 and 390 px cut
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

// [1.7.0] owner finding: adjacent group names longer than a node's slot (132 px) overlapped each other,
// on desktop too. A label now never takes more than the room between its node and the nearest node of
// its row: a long name ends in an ellipsis, the full name stays in its title and the node's accessible
// name. Checked with ten long top-level names (wider than the hero at 1440 px, scaled on a phone).
const LONG = {
  he: (i: number) => `קבוצת מתגי הגישה בקומה ${i + 1} של הבניין הראשי`,
  en: (i: number) => `Access switches floor ${i + 1} of the main building`,
};

/** Label boxes (name, caption) of different nodes in a row that intersect; truncated names without a title. */
async function labelClashes(page: Page) {
  return page.evaluate(() => {
    const hero = document.querySelector('[data-testid=home-map]') as HTMLElement;
    const boxes = [...hero.querySelectorAll('[data-node]')].flatMap((n) =>
      [...n.querySelectorAll(':scope > b, :scope > small')].map((el) => ({
        id: n.getAttribute('data-node')!,
        text: el.textContent!.trim(),
        r: el.getBoundingClientRect(),
        cut: (el as HTMLElement).scrollWidth > (el as HTMLElement).clientWidth + 1,
        title: el.getAttribute('title'),
        label: n.getAttribute('aria-label') ?? '',
      })),
    );
    const clash: string[] = [];
    for (let i = 0; i < boxes.length; i++)
      for (let j = i + 1; j < boxes.length; j++) {
        const a = boxes[i];
        const b = boxes[j];
        if (a.id === b.id) continue;
        const x = Math.min(a.r.right, b.r.right) - Math.max(a.r.left, b.r.left);
        const y = Math.min(a.r.bottom, b.r.bottom) - Math.max(a.r.top, b.r.top);
        if (x > 0.5 && y > 0.5) clash.push(`"${a.text.slice(0, 24)}" x "${b.text.slice(0, 24)}" (${Math.round(x)}px)`);
      }
    const untitled = boxes
      .filter((b) => b.cut && (b.title !== b.text || !b.label.includes(b.text)))
      .map((b) => `${b.id} "${b.text.slice(0, 24)}" title=${b.title}`);
    const cut = boxes.filter((b) => b.cut).length;
    return { clash, untitled, cut, names: boxes.length };
  });
}

test('long group names never overlap (he + en, desktop and phone); full name in the title', async ({ page }) => {
  const made: number[] = [];
  for (let i = 0; i < 10; i++) {
    const name = `${i % 2 ? LONG.en(i) : LONG.he(i)} ${uid('').slice(1)}`;
    made.push((await admin.post('/api/groups', { name, parent_id: null })).id);
  }
  extra.push(...made);
  for (const [width, lang] of [
    [1440, 'he'],
    [1440, 'en'],
    [1024, 'he'],
    [390, 'he'],
    [360, 'en'],
  ] as const) {
    const map = await home(page, width, lang);
    if (lang === 'he' && (width === 1440 || width === 390)) {
      mkdirSync(SHOT_DIR, { recursive: true });
      await map.screenshot({ path: join(SHOT_DIR, `he-${width}-long-names.png`) });
    }
    const r = await labelClashes(page);
    expect(r.names, `labels at ${width} ${lang}`).toBeGreaterThan(20);
    expect(r.clash, `overlapping labels at ${width} ${lang}`).toEqual([]);
    expect(r.cut, `long names are shortened at ${width} ${lang}`).toBeGreaterThan(0);
    expect(r.untitled, `shortened names keep the full name at ${width} ${lang}`).toEqual([]);
    if (width < 600) {
      const m = await measure(page);
      expect(m.bad, `cut at ${width} ${lang}`).toEqual([]);
    }
  }
  for (const id of made) await admin.del(`/api/groups/${id}`);
  extra.splice(extra.indexOf(made[0]), made.length);
});
