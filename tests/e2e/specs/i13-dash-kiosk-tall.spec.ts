// [infra QA] i13 — kiosk: a dashboard taller than the screen is fitted or slowly scrolled, per screen; the editor
// always warns (owner decision 2026-12-03, commit 9818220; api.md § [dash-D1] Kiosk screens "A dashboard taller than
// the screen", data-model § kiosk rotation `display` / `viewport_w` / `viewport_h`).
//   API — `display` default "fit", 422 for another value; `viewport` reported by `GET /api/kiosk/view?viewport=`
//     (malformed / out of range ignored, never an error); `rotation.display`; `Dashboard.kiosk_screens[]`;
//   fit — 1920×1080 (en / he) and 390×844: nothing cut off, nothing scrolls, the scale is the documented estimate,
//     text stays ≥ 9 px when the editor calls it legible; too tall: still fitted (never clipped), below 75 %;
//   scroll — pause at the top, down at about 30 px/s to the very bottom, pause, back to the top; with
//     prefers-reduced-motion it pages (no intermediate offsets, about 10 s a page); a rotation step stays at least
//     one full pass;
//   per screen — chosen in the screen form, stored on the screen (server side: a fresh browser sees it, the wall
//     uses it), the reported size shown; two screens with the same dashboard behave differently;
//   editor — one warning per screen showing the dashboard (fit N % / scroll ≈ N s / too tall to fit legibly), at the
//     reported size or 1920×1080 "assumed"; none when it fits; not dismissible; he RTL / en, 1280 / 390 px;
//   OFF — `display` refused (409 feature_disabled), the viewport not written, the form has no choice, the wall shows
//     its fixed widgets; ON again: the stored setting is back.
// Turns `noc` / `dashboards` on and restores them; removes what it creates.
import { expect, test, type Browser, type Page } from '@playwright/test';
import { mkdirSync } from 'node:fs';
import { join } from 'node:path';
import { ADMIN, Api, BASE_URL, SCREENSHOT_DIR, apiAs, loginViaApi, uid } from '../lib/helpers';
import { deleteDashboard, fixtureInventory, publicFeatures, restoreAccount, saveAccount, setFeatures, setLook, tr, type AccountState, type Fixture } from '../lib/dash';

test.describe.configure({ mode: 'serial' });
test.setTimeout(180_000);

type Lang = 'en' | 'he';
const SHOTS = process.env.D1_SHOTS ?? join(SCREENSHOT_DIR, 'qa');
let admin: Api;
let fx: Fixture | null = null;
let was = { noc: false, dashboards: false };
let state: AccountState | null = null;
const dashes: number[] = [];
const screens: number[] = [];
let TALL = 0;
let HUGE = 0;
let SHORT = 0;
const TALL_ROWS = 16;
const HUGE_ROWS = 28;

// ---- the documented estimate (api.md: 48 px rows, 16 px gaps, 213 px of kiosk page at ≥ 640 px, floor 75 %)
const rowsPx = (h: number) => h * 48 + (h - 1) * 16;
function estimate(rows: number, vh = 1080): { height: number; available: number; pct: number; pass: number } {
  const height = rowsPx(rows);
  const available = vh - 213;
  return { height, available, pct: Math.floor((available / height) * 100), pass: Math.ceil(12 + Math.round(height - available) / 30) };
}

const def = (widgets: any[]) => ({ schema: 1, variables: [], widgets, mobile: { order: null, heights: {} } });
function tallWidgets(rows: number): any[] {
  // bands of two fixed-height value widgets, a problems-only status list in the last 4 rows
  const out: any[] = [];
  for (let y = 0; y < rows - 4; y += 2)
    for (const x of [0, 6]) out.push({ id: `v${y}${x ? 'b' : 'a'}`, type: 'value', x, y, w: 6, h: 2, title: `QA value ${y}${x ? 'b' : 'a'}`, bind: { sensor: { sensor_id: fx!.up, channel: null } }, options: {} });
  out.push({
    id: 'last', type: 'status_list', x: 0, y: rows - 4, w: 12, h: 4, title: 'QA last',
    bind: { selector: { of: 'sensors', scope: { group_id: fx!.groupId }, sensor_types: [], name_regex: null, status: [], channel: null, template: null } },
    options: { show: 'problems' },
  });
  return out;
}

async function makeScreen(name: string, body: Record<string, unknown>): Promise<{ id: number; token: string; name: string }> {
  const out = await admin.post('/api/kiosk-screens', {
    name, enabled: true, allowed_sources: ['127.0.0.1/32'], scope_group_id: fx!.groupId, widgets: ['summary'],
    language: 'en', show_addresses: false, refresh_s: 30, ...body,
  });
  screens.push(out.item.id);
  return { id: out.item.id, token: out.token, name };
}
const screenItem = async (id: number) => ((await admin.get('/api/kiosk-screens')).items as any[]).find((x) => x.id === id);
async function kioskView(token: string, qs = ''): Promise<any> {
  const r = await admin.ctx.get(`/api/kiosk/view${qs}`, { headers: { 'X-Netmon-Kiosk': token } });
  expect(r.status(), await r.text()).toBe(200);
  return r.json();
}

test.beforeAll(async () => {
  admin = await apiAs();
  const f = await publicFeatures(admin);
  was = { noc: !!f.noc, dashboards: !!f.dashboards };
  await setFeatures(admin, { noc: true, dashboards: true });
  fx = await fixtureInventory(admin, 'qa-i13');
  mkdirSync(SHOTS, { recursive: true });
  for (const [name, rows] of [['qa-i13 tall', TALL_ROWS], ['qa-i13 huge', HUGE_ROWS]] as const) {
    const d = await admin.post('/api/dashboards', { name: uid(name), owner: { kind: 'personal' }, definition: def(tallWidgets(rows)) });
    dashes.push(d.id);
    if (rows === TALL_ROWS) TALL = d.id;
    else HUGE = d.id;
  }
  const s = await admin.post('/api/dashboards', {
    name: uid('qa-i13 short'), owner: { kind: 'personal' },
    definition: def([{ id: 's1', type: 'value', x: 0, y: 0, w: 6, h: 2, title: 'QA short', bind: { sensor: { sensor_id: fx.up, channel: null } }, options: {} }]),
  });
  SHORT = s.id;
  dashes.push(s.id);
});

test.afterAll(async ({ browser }) => {
  await setFeatures(admin, { dashboards: true }).catch(() => undefined);
  for (const id of screens) await admin.del(`/api/kiosk-screens/${id}`).catch(() => undefined);
  for (const id of dashes) await deleteDashboard(admin, id);
  if (state) {
    const { page } = await signedIn(browser, 1280);
    await restoreAccount(page, state);
    await page.context().close();
  }
  await fx?.cleanup();
  await setFeatures(admin, was);
});

// each test starts without the screens of the earlier ones (the editor lists every screen showing a dashboard)
test.afterEach(async () => {
  for (const id of screens.splice(0)) await admin.del(`/api/kiosk-screens/${id}`).catch(() => undefined);
});

async function signedIn(browser: Browser, width: number): Promise<{ page: Page; errors: string[] }> {
  const ctx = await browser.newContext({ baseURL: BASE_URL, viewport: { width, height: width < 640 ? 844 : 900 }, locale: 'en-US', timezoneId: 'UTC' });
  const page = await ctx.newPage();
  const errors: string[] = [];
  page.on('console', (m) => {
    if (m.type() === 'error') errors.push(`console: ${m.text()} @ ${m.location().url}`);
  });
  page.on('pageerror', (e) => errors.push(`pageerror: ${e.message}`));
  await loginViaApi(page, ADMIN, '/', { keepPrefs: true });
  if (!state) state = await saveAccount(page);
  return { page, errors };
}

async function wall(browser: Browser, token: string, width: number, height: number, reduced = false): Promise<{ page: Page; errors: string[] }> {
  const ctx = await browser.newContext({ baseURL: BASE_URL, viewport: { width, height }, reducedMotion: reduced ? 'reduce' : 'no-preference' });
  const page = await ctx.newPage();
  const errors: string[] = [];
  page.on('pageerror', (e) => errors.push(e.message));
  page.on('console', (m) => {
    if (m.type() === 'error') errors.push(`console: ${m.text()}`);
  });
  await page.goto(`/noc#${token}`);
  await expect(page.getByTestId('kiosk-dashboard')).toBeVisible({ timeout: 30_000 });
  const ws = page.getByTestId('kiosk-dashboard').locator('[data-testid=dash-widget]');
  await expect.poll(async () => ws.evaluateAll((els) => els.every((e) => e.getAttribute('data-state') === 'ok')), { timeout: 30_000 }).toBe(true);
  return { page, errors };
}

/** Geometry of the wall: widgets against the window and the frame, the content and the scale. */
async function geometry(page: Page) {
  return page.evaluate(() => {
    const fit = document.querySelector('[data-testid=kiosk-fit]') as HTMLElement;
    const fr = fit.getBoundingClientRect();
    const inner = fit.firstElementChild as HTMLElement;
    const kiosk = document.querySelector('[data-testid=kiosk]') as HTMLElement;
    const pad = parseFloat(getComputedStyle(kiosk).paddingBottom) || 0;
    const scale = Number(fit.getAttribute('data-scale') ?? '1');
    const ws = [...fit.querySelectorAll('[data-testid=dash-widget]')].map((w) => {
      const r = w.getBoundingClientRect();
      return { id: w.getAttribute('data-widget-id'), top: r.top, bottom: r.bottom, left: r.left, right: r.right };
    });
    let minFont = Infinity;
    for (const el of fit.querySelectorAll('[data-testid=dash-widget] *')) {
      const own = [...el.childNodes].some((n) => n.nodeType === 3 && (n.textContent ?? '').trim());
      const st = getComputedStyle(el);
      if (!own || st.display === 'none' || st.visibility === 'hidden' || el.closest('.sr-only')) continue;
      minFont = Math.min(minFont, parseFloat(st.fontSize) * scale);
    }
    return {
      vw: window.innerWidth, vh: window.innerHeight, frameTop: fr.top, innerBottom: inner.getBoundingClientRect().bottom, frameBottom: fr.bottom, available: Math.floor(window.innerHeight - fr.top - pad),
      content: inner.offsetHeight, scale, minFont, ws,
      docScroll: document.documentElement.scrollHeight, docScrollW: document.documentElement.scrollWidth,
      display: fit.getAttribute('data-display'), tall: fit.getAttribute('data-tall'), offset: fit.getAttribute('data-offset'),
    };
  });
}

/**
 * Who makes the page taller (or wider) than the window, read at the moment of a failed geometry check: every element
 * whose box ends below (or right of) the window and is not inside an overflow-clipping ancestor
 * (tag, data-testid, class, rect, position, transform), the layout chain from the kiosk page down to the frame
 * (who pushed the frame down), and the frame's / grid's computed transform, translate, overflow and transition,
 * with data-offset. Only computed on failure (the message of the failing expect).
 */
async function diagnose(page: Page): Promise<string> {
  return page.evaluate(() => {
    const vh = window.innerHeight;
    const vw = window.innerWidth;
    const r = (e: Element) => {
      const b = e.getBoundingClientRect();
      return `[t ${b.top.toFixed(1)} b ${b.bottom.toFixed(1)} l ${b.left.toFixed(1)} r ${b.right.toFixed(1)} h ${b.height.toFixed(1)}]`;
    };
    const name = (e: Element) => {
      const tid = e.getAttribute('data-testid');
      const cls = typeof (e as HTMLElement).className === 'string' ? (e as HTMLElement).className.trim().slice(0, 90) : '';
      return `<${e.tagName.toLowerCase()}${tid ? ` data-testid=${tid}` : ''}${e.getAttribute('data-widget-id') ? ` data-widget-id=${e.getAttribute('data-widget-id')}` : ''}${cls ? ` class="${cls}"` : ''}>`;
    };
    const style = (e: Element) => {
      const st = getComputedStyle(e);
      return `position ${st.position} transform ${st.transform} translate ${st.translate}`;
    };
    // clipped: an ancestor (below <body>) clips its overflow — the element cannot extend the page past that ancestor,
    // which is itself listed when it is the one past the window
    const clippedBy = (e: Element): Element | null => {
      for (let a = e.parentElement; a && a !== document.body && a !== document.documentElement; a = a.parentElement) {
        const st = getComputedStyle(a);
        if (st.overflowY !== 'visible' || st.overflowX !== 'visible') return a;
      }
      return null;
    };
    const out: string[] = [
      `window ${vw}×${vh}, scrollY ${window.scrollY}; html scrollHeight ${document.documentElement.scrollHeight} scrollWidth ${document.documentElement.scrollWidth}; body scrollHeight ${document.body.scrollHeight} ${r(document.body)}`,
    ];
    const offenders: string[] = [];
    let clipped = 0;
    for (const e of document.body.querySelectorAll('*')) {
      const b = e.getBoundingClientRect();
      if (b.bottom <= vh + 1 && b.right <= vw + 1) continue;
      if (b.width === 0 && b.height === 0) continue;
      if (clippedBy(e)) {
        clipped++;
        continue;
      }
      offenders.push(`  ${name(e)} ${r(e)} ${style(e)}`);
    }
    out.push(`elements past the window, not inside an overflow-clipping ancestor (${offenders.length}; ${clipped} more inside one):`, ...offenders.slice(0, 40));
    if (offenders.length > 40) out.push(`  … ${offenders.length - 40} more`);
    const fit = document.querySelector('[data-testid=kiosk-fit]');
    const kiosk = document.querySelector('[data-testid=kiosk]');
    if (kiosk) {
      const st = getComputedStyle(kiosk);
      out.push(`kiosk page ${r(kiosk)} padding ${st.paddingTop} / ${st.paddingBottom} min-height ${st.minHeight}; its children:`);
      for (const c of kiosk.children) {
        out.push(`  ${name(c)} ${r(c)} margin-bottom ${getComputedStyle(c).marginBottom}`);
        // the header wraps when its items do not fit one row: where each of them is
        if (c.tagName === 'HEADER') for (const h of c.children) out.push(`    ${name(h)} ${r(h)} "${(h.textContent ?? '').trim().slice(0, 60)}"`);
      }
    }
    if (fit) {
      out.push('ancestors of the frame:');
      for (let a = fit.parentElement; a && a !== kiosk; a = a.parentElement) {
        out.push(`  ${name(a)} ${r(a)}`);
        for (const c of a.children) if (c !== fit && !c.contains(fit)) out.push(`    sibling ${name(c)} ${r(c)}`);
      }
      for (const [what, e] of [['frame', fit], ['grid (inner)', fit.firstElementChild]] as const) {
        if (!e) continue;
        const st = getComputedStyle(e);
        out.push(
          `${what} ${name(e)} ${r(e)} style="${e.getAttribute('style') ?? ''}" transform ${st.transform} translate ${st.translate} overflow ${st.overflowX}/${st.overflowY} ` +
            `transition ${st.transitionProperty} ${st.transitionDuration} ${st.transitionDelay} offsetHeight ${(e as HTMLElement).offsetHeight}`,
        );
      }
      out.push(`frame data-display ${fit.getAttribute('data-display')} data-tall ${fit.getAttribute('data-tall')} data-scale ${fit.getAttribute('data-scale')} data-offset ${fit.getAttribute('data-offset')}`);
    } else out.push('no [data-testid=kiosk-fit]');
    return '\n' + out.join('\n');
  });
}

/** expect(actual ≤ limit) with the wall's diagnostics in the message when it does not hold. */
async function expectAtMost(page: Page, actual: number, limit: number, message: string) {
  expect(actual, actual <= limit ? message : `${message}${await diagnose(page)}`).toBeLessThanOrEqual(limit);
}

async function expectNothingCut(page: Page, g: Awaited<ReturnType<typeof geometry>>, what: string) {
  expect(g.ws.length).toBeGreaterThan(0);
  for (const w of g.ws) {
    expect(w.top, `${what}: ${w.id} top`).toBeGreaterThanOrEqual(-1);
    await expectAtMost(page, w.bottom, g.vh + 1, `${what}: ${w.id} bottom within the window (${g.vh})`);
    await expectAtMost(page, w.bottom, g.frameBottom + 1, `${what}: ${w.id} not clipped by the frame`);
    expect(w.left, `${what}: ${w.id} left`).toBeGreaterThanOrEqual(-1);
    await expectAtMost(page, w.right, g.vw + 1, `${what}: ${w.id} right within the window (${g.vw})`);
  }
  await expectAtMost(page, g.docScroll, g.vh + 1, `${what}: the page does not scroll`);
  await expectAtMost(page, g.docScrollW, g.vw + 1, `${what}: no horizontal scroll`);
}

/** data-offset of the frame sampled in the page every 100 ms for `seconds`: [ms since start, offset][]. */
async function sampleOffsets(page: Page, seconds: number): Promise<[number, number][]> {
  return page.evaluate(
    (s) =>
      new Promise<[number, number][]>((resolve) => {
        const out: [number, number][] = [];
        const t0 = performance.now();
        const fit = document.querySelector('[data-testid=kiosk-fit]')!;
        const iv = setInterval(() => {
          out.push([Math.round(performance.now() - t0), Number(fit.getAttribute('data-offset') ?? '0')]);
          if (performance.now() - t0 > s * 1000) {
            clearInterval(iv);
            resolve(out);
          }
        }, 100);
      }),
    seconds,
  );
}

// ---------------------------------------------------------------- API
test('API: display default fit, 422 for another value; viewport reported (malformed ignored); rotation.display; Dashboard.kiosk_screens', async () => {
  const sc = await makeScreen(uid('qa-i13 api'), { dashboards: [{ dashboard_id: TALL }] });
  let it = await screenItem(sc.id);
  expect([it.display, it.viewport]).toEqual(['fit', null]);
  const bad = await admin.ctx.fetch(`/api/kiosk-screens/${sc.id}`, { method: 'PATCH', data: { display: 'zoom' } });
  expect(bad.status(), await bad.text()).toBe(422);
  expect((await kioskView(sc.token)).rotation.display).toBe('fit');
  await kioskView(sc.token, '?viewport=1920x1080');
  expect((await screenItem(sc.id)).viewport).toEqual({ w: 1920, h: 1080 });
  for (const q of ['abc', '50x50', '1920x99999', '1920x', '1920X1080', '-5x100', '1920x1080x2']) {
    const v = await kioskView(sc.token, `?viewport=${encodeURIComponent(q)}`);
    expect(v.rotation, `viewport=${q}: still a normal view`).not.toBeNull();
    expect((await screenItem(sc.id)).viewport, `viewport=${q} ignored`).toEqual({ w: 1920, h: 1080 });
  }
  await admin.patch(`/api/kiosk-screens/${sc.id}`, { display: 'scroll' });
  it = await screenItem(sc.id);
  expect(it.display).toBe('scroll');
  expect((await kioskView(sc.token)).rotation.display).toBe('scroll');
  const d = await admin.get(`/api/dashboards/${TALL}`);
  expect(d.kiosk_screens.find((x: any) => x.id === sc.id)).toEqual({ id: sc.id, name: sc.name, display: 'scroll', viewport: { w: 1920, h: 1080 } });
  // a screen without rotation rows: the reported size is not written
  const plain = await makeScreen(uid('qa-i13 plain'), {});
  await kioskView(plain.token, '?viewport=1280x720');
  expect((await screenItem(plain.id)).viewport, 'no rotation: not written').toBeNull();
  await admin.del(`/api/kiosk-screens/${sc.id}`);
  await admin.del(`/api/kiosk-screens/${plain.id}`);
});

// ---------------------------------------------------------------- fit
for (const [lang, width, height] of [['en', 1920, 1080], ['he', 1920, 1080], ['en', 390, 844], ['he', 390, 844]] as const) {
  test(`fit (default): nothing cut off, readable, the documented scale; the screen reports its size — ${lang}, ${width}×${height}`, async ({ browser }) => {
    const sc = await makeScreen(uid(`qa-i13 fit ${lang} ${width}`), { dashboards: [{ dashboard_id: TALL }], language: lang });
    const { page, errors } = await wall(browser, sc.token, width, height);
    await expect(page.locator('html')).toHaveAttribute('dir', lang === 'he' ? 'rtl' : 'ltr');
    const fit = page.getByTestId('kiosk-fit');
    await expect(fit).toHaveAttribute('data-display', 'fit');
    await expect(fit).toHaveAttribute('data-tall', 'true');
    await expect(fit).toHaveAttribute('data-scale', /^0\.\d+$/);
    await expect(fit).not.toHaveAttribute('data-offset', /.*/);
    await page.waitForTimeout(1500); // settle (auto-height list, fonts)
    const g = await geometry(page);
    await expectNothingCut(page, g, `${lang} ${width}`);
    // the frame's measured scale: available / content height
    expect(Math.abs(g.scale - g.available / (g.content || 1)), `scale ${g.scale} = ${g.available}/${g.content}`).toBeLessThan(0.01);
    if (width >= 640) {
      const e = estimate(TALL_ROWS, height);
      // the editor's estimate (213 px of page around the grid) against what the wall does
      expect.soft(Math.abs(g.available - e.available), `available on the wall ${g.available} vs the documented ${e.available}`).toBeLessThanOrEqual(8);
      expect.soft(Math.abs(Math.floor(g.scale * 100) - e.pct), `wall ${Math.floor(g.scale * 100)} % vs editor estimate ${e.pct} %`).toBeLessThanOrEqual(2);
      expect(g.scale, 'legible: the editor says "fit", not "too tall"').toBeGreaterThanOrEqual(0.75);
      expect(g.minFont, `smallest text on the wall ${g.minFont.toFixed(1)} px`).toBeGreaterThanOrEqual(9);
      // the start edge: the widget at x = 0 is left in English, right in Hebrew
      const a = g.ws.find((w) => w.id === 'v0a')!;
      const b = g.ws.find((w) => w.id === 'v0b')!;
      if (lang === 'he') expect(a.left, 'x = 0 at the right (RTL)').toBeGreaterThan(b.left);
      else expect(a.left).toBeLessThan(b.left);
      // laid out wider by the same factor: the scaled grid still fills the width
      const right = Math.max(...g.ws.map((w) => w.right));
      const left = Math.min(...g.ws.map((w) => w.left));
      expect(right - left, 'fills the width').toBeGreaterThan(g.vw * 0.85);
    } else {
      expect(g.minFont, `phone: smallest text ${g.minFont.toFixed(1)} px`).toBeGreaterThan(0);
    }
    await page.screenshot({ path: join(SHOTS, `i13-fit-${lang}-${width}.png`) });
    // the size the screen reported (for the editor)
    await expect.poll(async () => (await screenItem(sc.id)).viewport, { timeout: 15_000 }).toEqual({ w: width, h: height });
    expect(errors, 'browser console').toEqual([]);
    await page.context().close();
  });
}

test('fit: too tall to fit legibly is still fitted, never clipped (scale below 75 %), 1920×1080', async ({ browser }) => {
  const sc = await makeScreen(uid('qa-i13 huge'), { dashboards: [{ dashboard_id: HUGE }] });
  const { page, errors } = await wall(browser, sc.token, 1920, 1080);
  await expect(page.getByTestId('kiosk-fit')).toHaveAttribute('data-scale', /^0\.\d+$/);
  await page.waitForTimeout(1500);
  const g = await geometry(page);
  await expectNothingCut(page, g, 'huge');
  expect(g.scale).toBeLessThan(0.75);
  expect.soft(Math.abs(Math.floor(g.scale * 100) - estimate(HUGE_ROWS).pct), `wall ${g.scale} vs estimate ${estimate(HUGE_ROWS).pct} %`).toBeLessThanOrEqual(2);
  await page.screenshot({ path: join(SHOTS, 'i13-fit-huge-en-1920.png') });
  expect(errors).toEqual([]);
  await page.context().close();
});

// ---------------------------------------------------------------- scroll
for (const [lang, width, height] of [['en', 1920, 1080], ['he', 390, 844]] as const) {
  test(`slow scroll: pause, down at ~30 px/s to the very bottom, pause, back to the top — ${lang}, ${width}×${height}`, async ({ browser }) => {
    test.setTimeout(240_000);
    const sc = await makeScreen(uid(`qa-i13 scroll ${lang}`), { dashboards: [{ dashboard_id: TALL }], display: 'scroll', language: lang });
    const { page, errors } = await wall(browser, sc.token, width, height);
    const fit = page.getByTestId('kiosk-fit');
    await expect(fit).toHaveAttribute('data-display', 'scroll');
    await expect(fit).toHaveAttribute('data-tall', 'true');
    await expect(fit).not.toHaveAttribute('data-scale', /.*/);
    const g = await geometry(page);
    const max = Math.round(g.content - g.available);
    expect(max, 'there is something to scroll').toBeGreaterThan(20);
    const cycle = 12 + (2 * max) / 30;
    const samples = await sampleOffsets(page, Math.min(cycle + 4, 200));
    const vals = samples.map((s) => s[1]);
    expect(Math.min(...vals)).toBe(0);
    expect(Math.max(...vals), 'reaches the bottom').toBeGreaterThanOrEqual(max - 1);
    expect(Math.max(...vals), 'not past the bottom').toBeLessThanOrEqual(max + 1);
    // the speed: from leaving the top to arriving at the bottom
    const leave = samples.findIndex((s) => s[1] > 0);
    const arrive = samples.findIndex((s) => s[1] >= max - 1);
    expect(leave).toBeGreaterThanOrEqual(0);
    const speed = max / ((samples[arrive][0] - samples[leave - 1 < 0 ? 0 : leave - 1][0]) / 1000);
    expect(speed, `scroll speed ${speed.toFixed(1)} px/s`).toBeGreaterThan(20);
    expect(speed).toBeLessThan(45);
    // the pause at the bottom (~6 s), then back up to 0
    const leaveBottom = samples.findIndex((s, i) => i > arrive && s[1] < max - 1);
    expect(leaveBottom, 'leaves the bottom again').toBeGreaterThan(arrive);
    const pause = (samples[leaveBottom][0] - samples[arrive][0]) / 1000;
    expect(pause, `pause at the bottom ${pause}s`).toBeGreaterThan(5);
    expect(pause).toBeLessThan(7.5);
    const back = samples.findIndex((s, i) => i > leaveBottom && s[1] === 0);
    expect(back, 'returns to the top').toBeGreaterThan(leaveBottom);
    // monotonic down, then up
    for (let i = leave; i < arrive; i++) expect(samples[i + 1][1]).toBeGreaterThanOrEqual(samples[i][1]);
    for (let i = leaveBottom; i < back; i++) expect(samples[i + 1][1]).toBeLessThanOrEqual(samples[i][1]);
    // at the bottom the last widget is fully visible
    await page.waitForFunction((m) => Number(document.querySelector('[data-testid=kiosk-fit]')!.getAttribute('data-offset')) >= m - 1, max, { timeout: 60_000 });
    const atBottom = await geometry(page);
    const last = atBottom.ws.find((w) => w.id === 'last')!;
    await expectAtMost(page, last.bottom, atBottom.frameBottom + 1, 'the last widget is fully visible at the bottom');
    // the grid's own end (an auto-height list may end above its box) is at the frame's bottom edge
    await expectAtMost(page, Math.abs(atBottom.innerBottom - atBottom.frameBottom), 2, `grid end ${atBottom.innerBottom} vs frame bottom ${atBottom.frameBottom}`);
    await expectAtMost(page, atBottom.docScroll, atBottom.vh + 1, 'the page itself does not scroll');
    await expectAtMost(page, atBottom.docScrollW, atBottom.vw + 1, 'no horizontal scroll');
    await page.screenshot({ path: join(SHOTS, `i13-scroll-bottom-${lang}-${width}.png`) });
    expect(errors, 'browser console').toEqual([]);
    await page.context().close();
  });
}

test('slow scroll with prefers-reduced-motion: pages (no intermediate offsets), about 10 s a page, back to the first', async ({ browser }) => {
  test.setTimeout(180_000);
  const sc = await makeScreen(uid('qa-i13 reduced'), { dashboards: [{ dashboard_id: TALL }], display: 'scroll' });
  const { page, errors } = await wall(browser, sc.token, 1920, 1080, true);
  expect(await page.evaluate(() => matchMedia('(prefers-reduced-motion: reduce)').matches)).toBe(true);
  const g = await geometry(page);
  const max = Math.round(g.content - g.available);
  const step = Math.max(1, g.available - 64);
  const pages = Math.ceil(max / step) + 1;
  const allowed = new Set(Array.from({ length: pages }, (_, i) => Math.min(max, i * step)));
  const samples = await sampleOffsets(page, pages * 10 + 12);
  const vals = new Set(samples.map((s) => s[1]));
  for (const v of vals) expect(allowed.has(v), `offset ${v} is a page start (${[...allowed]})`).toBe(true);
  for (const v of allowed) expect(vals.has(v), `page at ${v} shown`).toBe(true);
  // each full page is shown ~10 s
  const changes = samples.filter((s, i) => i > 0 && s[1] !== samples[i - 1][1]).map((s) => s[0]);
  expect(changes.length).toBeGreaterThanOrEqual(2);
  for (let i = 1; i < changes.length; i++) {
    const held = (changes[i] - changes[i - 1]) / 1000;
    expect(held, `page held ${held}s`).toBeGreaterThan(8.5);
    expect(held).toBeLessThan(11.5);
  }
  expect(errors).toEqual([]);
  await page.context().close();
});

// open item 6.3: more than two pages — every page in order, none skipped, no offset in between, ~10 s each, then
// the first again (api.md: pages of the visible height less one 64 px row, 10 s each). HUGE (28 rows, ≈ 1776 px) in
// a 1280×720 window (≈ 507 px left for the grid) is ≥ 3.5 screens: 4 pages, a 40 s cycle.
test('slow scroll with prefers-reduced-motion, ≥ 3.5 screens tall: every page in order (~10 s each), then the first again', async ({ browser }) => {
  test.setTimeout(150_000);
  const sc = await makeScreen(uid('qa-i13 reduced many'), { dashboards: [{ dashboard_id: HUGE }], display: 'scroll' });
  const { page, errors } = await wall(browser, sc.token, 1280, 720, true);
  expect(await page.evaluate(() => matchMedia('(prefers-reduced-motion: reduce)').matches)).toBe(true);
  const fit = page.getByTestId('kiosk-fit');
  await expect(fit).toHaveAttribute('data-display', 'scroll');
  await expect(fit).toHaveAttribute('data-tall', 'true');
  const g = await geometry(page);
  expect(g.content / g.available, `content ${g.content} px vs ${g.available} px visible`).toBeGreaterThanOrEqual(3.4);
  const max = Math.round(g.content - g.available);
  const step = Math.max(1, g.available - 64);
  const pages = Math.ceil(max / step) + 1;
  expect(pages, 'more than two pages (otherwise i13 above already covers it)').toBeGreaterThanOrEqual(4);
  const starts = Array.from({ length: pages }, (_, i) => Math.min(max, i * step));
  // one full cycle from wherever sampling starts, plus the way back to the first page and one more page change
  const samples = await sampleOffsets(page, pages * 10 + 14);
  // run-length: [offset, first ms, last ms]
  const runs: [number, number, number][] = [];
  for (const [ms, v] of samples) {
    const last = runs[runs.length - 1];
    if (last && last[0] === v) last[2] = ms;
    else runs.push([v, ms, ms]);
  }
  const seq = runs.map((r) => r[0]);
  for (const v of seq) expect(starts, `offset ${v} is a page start (no intermediate offset); sequence ${seq}`).toContain(v);
  // consecutive pages only: page i is followed by page i+1, the last by the first
  for (let i = 1; i < seq.length; i++) {
    const a = starts.indexOf(seq[i - 1]);
    const b = starts.indexOf(seq[i]);
    expect(b, `after page ${a} (offset ${seq[i - 1]}) comes page ${(a + 1) % pages}; sequence ${seq}`).toBe((a + 1) % pages);
  }
  for (const v of starts) expect(seq, `page at ${v} shown; sequence ${seq}`).toContain(v);
  const wrap = seq.findIndex((v, i) => i > 0 && v === 0 && seq[i - 1] === max);
  expect(wrap, `back to the first page after the last; sequence ${seq}`).toBeGreaterThan(0);
  // every page held about 10 s (the first and last runs are cut by the sampling window)
  const held = runs.slice(1, -1).map((r, i) => (runs[i + 2][1] - r[1]) / 1000);
  expect(held.length, `whole pages observed: ${held}`).toBeGreaterThanOrEqual(pages - 1);
  for (const h of held) {
    expect(h, `page held ${h}s (${held})`).toBeGreaterThan(8.5);
    expect(h).toBeLessThan(11.5);
  }
  // the last page shows the very end of the grid
  await page.waitForFunction((m) => Number(document.querySelector('[data-testid=kiosk-fit]')!.getAttribute('data-offset')) === m, max, { timeout: 60_000 });
  // the global reduced-motion rule (index.css: transition-duration 0.01ms on every element) makes the jump land one
  // frame after the attribute: read the geometry once it has settled
  await expect(async () => {
    const x = await geometry(page);
    const d = Math.round(x.innerBottom - x.frameBottom);
    expect(d, d === 0 ? '' : `the grid ends at the frame bottom on the last page${await diagnose(page)}`).toBe(0);
  }).toPass({ timeout: 15_000 });
  const atEnd = await geometry(page);
  await expectAtMost(page, atEnd.ws.find((w) => w.id === 'last')!.bottom, atEnd.frameBottom + 1, 'the last widget is fully visible on the last page');
  await expectAtMost(page, atEnd.docScroll, atEnd.vh + 1, 'the page itself does not scroll');
  await page.screenshot({ path: join(SHOTS, 'i13-reduced-many-last-en-1280.png') });
  expect(errors, 'browser console').toEqual([]);
  await page.context().close();
});

// The space above the frame changes while the wall runs: the header wraps (a long screen name next to the clock and
// the "updated" time, whose widths change every second — CI 2026-12-07: the clock wrapped under the name at 1280 px,
// the frame kept the height measured before and the page grew by that row: scrollHeight 785 in a 720 px window),
// a banner appears above the dashboard (the stale-data warning) and goes again. The frame follows each change: the
// page never scrolls, the frame ends at the kiosk page's bottom padding, and gets its height back afterwards.
for (const display of ['scroll', 'fit'] as const) {
  test(`the frame follows the space above it (header wraps, a banner comes and goes): the page never scrolls — ${display}, reduced motion, 1280×720`, async ({ browser }) => {
    const sc = await makeScreen(uid(`qa-i13 above ${display}`), { dashboards: [{ dashboard_id: HUGE }], display });
    const { page, errors } = await wall(browser, sc.token, 1280, 720, true);
    const fit = page.getByTestId('kiosk-fit');
    await expect(fit).toHaveAttribute('data-display', display);
    await expect(fit).toHaveAttribute('data-tall', 'true');
    const fits = async (what: string) => {
      await expect(async () => {
        const g = await geometry(page);
        const pad = await page.getByTestId('kiosk').evaluate((k) => parseFloat(getComputedStyle(k).paddingBottom) || 0);
        await expectAtMost(page, g.docScroll, g.vh + 1, `${what}: the page itself does not scroll`);
        // the frame reaches down to the page's bottom padding: neither past it nor short of it
        await expectAtMost(page, Math.abs(g.frameBottom - (g.vh - pad)), 1, `${what}: frame bottom ${g.frameBottom} vs ${g.vh} − ${pad} px padding`);
      }).toPass({ timeout: 10_000 });
      return geometry(page);
    };
    const before = await fits('at the start');
    const frameH = before.frameBottom - before.frameTop;
    // the header wraps (as a long name does): the clock goes to a row of its own
    await page.locator('[data-testid=kiosk] > header h1').evaluate((h) => ((h as HTMLElement).style.flexBasis = '100%'));
    const wrapped = await fits('the header wrapped');
    expect(wrapped.frameTop, 'the header really is taller now').toBeGreaterThan(before.frameTop + 20);
    // (its bottom stays at the page's bottom padding: checked in fits)
    expect(wrapped.frameBottom - wrapped.frameTop, 'the frame gave up the space the header took').toBeLessThan(frameH - 20);
    await page.locator('[data-testid=kiosk] > header h1').evaluate((h) => ((h as HTMLElement).style.flexBasis = ''));
    const unwrapped = await fits('the header one row again');
    expect(Math.round(unwrapped.frameBottom - unwrapped.frameTop), 'the frame has its height back').toBe(Math.round(frameH));
    // a banner above the dashboard (like the stale-data warning), then gone again
    await page.getByTestId('kiosk').evaluate((k) => {
      const b = document.createElement('div');
      b.setAttribute('data-testid', 'qa-banner');
      b.style.height = '80px';
      k.insertBefore(b, k.querySelector('[data-testid=kiosk-dashboard]'));
    });
    const banner = await fits('a banner above');
    expect(Math.round(banner.frameTop - before.frameTop)).toBe(80);
    await page.getByTestId('qa-banner').evaluate((b) => b.remove());
    const gone = await fits('the banner gone');
    expect(Math.round(gone.frameBottom - gone.frameTop), 'the frame has its height back').toBe(Math.round(frameH));
    expect(errors, 'browser console').toEqual([]);
    await page.context().close();
  });
}

// ---------------------------------------------------------------- the reported size follows a resize
// open item 6.2: api.md "The kiosk page sends GET /api/kiosk/view?viewport=<w>x<h> … after a resize (debounced 2 s)";
// the editor's warning follows the stored size (fits ↔ does not fit). TALL is 16 rows ≈ 1008 px: it fits in
// 1920×1300 (1087 px left), not in 1920×1080 (867 px: fit ≈ 86 %) nor 1280×800 (587 px: below 75 %, "illegible").
test('resize: the wall re-reports its size once per resize burst (debounced), the editor warning follows (fits ↔ does not fit)', async ({ browser }) => {
  test.setTimeout(150_000);
  const sc = await makeScreen(uid('qa-i13 resize'), { dashboards: [{ dashboard_id: TALL }] });
  const { page: wp, errors: wallErrors } = await wall(browser, sc.token, 1920, 1080);
  const reports: string[] = [];
  wp.on('request', (r) => {
    const u = new URL(r.url());
    if (u.pathname === '/api/kiosk/view' && u.searchParams.has('viewport')) reports.push(u.searchParams.get('viewport')!);
  });
  await expect.poll(async () => (await screenItem(sc.id)).viewport, { timeout: 15_000 }).toEqual({ w: 1920, h: 1080 });
  const { page: ed, errors } = await signedIn(browser, 1280);
  await setLook(ed, 'en', 'light');
  const warning = ed.locator(`[data-testid=kiosk-tall][data-screen-id="${sc.id}"]`);
  const editor = async () => {
    await ed.goto(`/dashboards/${TALL}/edit`);
    await expect(ed.getByTestId('dash-editor')).toBeVisible();
  };
  try {
    await editor();
    await expect(warning, 'reported 1920×1080: does not fit').toHaveAttribute('data-kind', 'fit');
    await expect(warning).toContainText('1920×1080');

    // taller window: a burst of resizes ends at 1920×1300 → one report, the stored size, no warning; the wall unscales
    for (const h of [1150, 1200, 1250, 1300]) {
      await wp.setViewportSize({ width: 1920, height: h });
      await wp.waitForTimeout(200);
    }
    await expect.poll(async () => (await screenItem(sc.id)).viewport, { timeout: 15_000 }).toEqual({ w: 1920, h: 1300 });
    await expect(wp.getByTestId('kiosk-fit')).not.toHaveAttribute('data-tall', /.*/);
    await expect(wp.getByTestId('kiosk-fit')).not.toHaveAttribute('data-scale', /.*/);
    await wp.waitForTimeout(2500); // a late duplicate would show here
    expect(reports, 'one report per resize burst, with the final size').toEqual(['1920x1300']);
    await editor();
    await expect(warning, 'fits at 1920×1300: no warning for this screen').toHaveCount(0);
    await expect(ed.getByTestId('dash-kiosk-tall')).toHaveCount(0);

    // smaller window: does not fit again, now below the legibility floor
    await wp.setViewportSize({ width: 1280, height: 800 });
    await expect.poll(async () => (await screenItem(sc.id)).viewport, { timeout: 15_000 }).toEqual({ w: 1280, h: 800 });
    await expect(wp.getByTestId('kiosk-fit')).toHaveAttribute('data-tall', 'true');
    await expect(wp.getByTestId('kiosk-fit')).toHaveAttribute('data-scale', /^0\.\d+$/);
    await editor();
    await expect(warning, 'reported 1280×800: too tall to fit legibly').toHaveAttribute('data-kind', 'illegible');
    await expect(warning).toContainText('1280×800');
    expect(reports).toEqual(['1920x1300', '1280x800']);

    // back to 1920×1080: the warning is a plain "fit" again
    await wp.setViewportSize({ width: 1920, height: 1080 });
    await expect.poll(async () => (await screenItem(sc.id)).viewport, { timeout: 15_000 }).toEqual({ w: 1920, h: 1080 });
    await editor();
    await expect(warning).toHaveAttribute('data-kind', 'fit');
    await expect(warning).toContainText('1920×1080');
    expect(errors, 'editor console').toEqual([]);
    expect(wallErrors, 'wall console').toEqual([]);
  } finally {
    await ed.context().close();
    await wp.context().close();
  }
});

test('rotation: a scrolled step stays at least one full pass (max(dwell_s, pass)), then the next dashboard', async ({ browser }) => {
  test.setTimeout(180_000);
  const sc = await makeScreen(uid('qa-i13 dwell'), { dashboards: [{ dashboard_id: TALL, dwell_s: 10 }, { dashboard_id: SHORT, dwell_s: 10 }], display: 'scroll' });
  const ctx = await browser.newContext({ baseURL: BASE_URL, viewport: { width: 1920, height: 1080 } });
  const page = await ctx.newPage();
  await page.goto(`/noc#${sc.token}`);
  const shown = page.getByTestId('kiosk-dashboard');
  await expect(shown).toHaveAttribute('data-dashboard-id', String(TALL), { timeout: 30_000 });
  const t0 = Date.now();
  await expect(page.getByTestId('kiosk-fit')).toHaveAttribute('data-tall', 'true');
  const g = await geometry(page);
  const pass = Math.ceil(12 + Math.round(g.content - g.available) / 30);
  expect(pass, 'a pass is longer than the dwell (otherwise this proves nothing)').toBeGreaterThan(12);
  await expect(shown).toHaveAttribute('data-dashboard-id', String(SHORT), { timeout: (pass + 15) * 1000 });
  const stayed = (Date.now() - t0) / 1000;
  expect(stayed, `stayed ${stayed}s, one pass ${pass}s, dwell 10 s`).toBeGreaterThan(pass - 1.5);
  expect(stayed).toBeLessThan(pass + 5);
  // the short dashboard: no scroll, its own 10 s
  await expect(page.getByTestId('kiosk-fit')).not.toHaveAttribute('data-tall', /.*/);
  await ctx.close();
});

// ---------------------------------------------------------------- per screen, in the screen form
for (const [lang, width] of [['en', 1280], ['he', 390]] as const) {
  test(`per screen: chosen in the screen form, stored on the screen (a fresh browser and the wall see it) — ${lang}, ${width} px`, async ({ browser }) => {
    const a = await makeScreen(uid(`qa-i13 form A ${lang}`), { dashboards: [{ dashboard_id: TALL }] });
    const b = await makeScreen(uid(`qa-i13 form B ${lang}`), { dashboards: [{ dashboard_id: TALL }] });
    const noRot = await makeScreen(uid(`qa-i13 form none ${lang}`), {});
    await kioskView(a.token, '?viewport=1920x1080');
    const { page, errors } = await signedIn(browser, width);
    await setLook(page, lang, 'light');
    const openForm = async (p: Page, name: string) => {
      await p.goto('/settings?tab=noc');
      await p.locator('tr', { hasText: name }).getByRole('button', { name: tr('common.edit', {}, lang) }).click();
      const dlg = p.getByRole('dialog');
      await expect(dlg.getByTestId('kiosk-rotation')).toBeVisible();
      return dlg;
    };
    let dlg = await openForm(page, a.name);
    const choice = dlg.getByTestId('kiosk-display');
    await expect(choice).toBeVisible();
    await expect(choice.locator('legend')).toHaveText(tr('infra.dash.kiosk.display', {}, lang));
    await expect(dlg.getByTestId('kiosk-display-fit'), 'default: fit').toBeChecked();
    await expect(dlg.getByTestId('kiosk-display-scroll')).not.toBeChecked();
    await expect(choice).toContainText(tr('infra.dash.kiosk.fit', {}, lang));
    await expect(choice).toContainText(tr('infra.dash.kiosk.scroll', {}, lang));
    await expect(dlg.getByTestId('kiosk-viewport')).toContainText(tr('infra.dash.kiosk.viewport', {}, lang));
    await expect(dlg.getByTestId('kiosk-viewport')).toContainText('1920×1080');
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth + 1), 'no horizontal scroll').toBe(true);
    await page.screenshot({ path: join(SHOTS, `i13-form-${lang}-${width}.png`) });
    await dlg.getByTestId('kiosk-display-scroll').check();
    const req = page.waitForRequest((r) => new URL(r.url()).pathname === `/api/kiosk-screens/${a.id}` && r.method() === 'PATCH');
    await dlg.getByRole('button', { name: tr('common.save', {}, lang) }).click();
    expect((await req).postDataJSON().display).toBe('scroll');
    await expect(dlg).toBeHidden();
    await expect.poll(async () => (await screenItem(a.id)).display).toBe('scroll');
    expect((await screenItem(b.id)).display, 'the other screen keeps its own').toBe('fit');
    // a screen not yet reported: "assumed 1920×1080"
    dlg = await openForm(page, b.name);
    await expect(dlg.getByTestId('kiosk-viewport')).toHaveText(tr('infra.dash.kiosk.viewportUnknown', {}, lang));
    await page.keyboard.press('Escape');
    // a screen without a rotation: no choice
    await page.goto('/settings?tab=noc');
    await page.locator('tr', { hasText: noRot.name }).getByRole('button', { name: tr('common.edit', {}, lang) }).click();
    await expect(page.getByRole('dialog').getByTestId('kiosk-rotation')).toBeVisible();
    await expect(page.getByRole('dialog').getByTestId('kiosk-display')).toHaveCount(0);
    expect(errors, 'browser console').toEqual([]);
    await page.context().close();

    // stored on the screen, not in the browser: a fresh browser (no storage) shows it
    const fresh = await browser.newContext({ baseURL: BASE_URL, viewport: { width, height: 900 } });
    const fp = await fresh.newPage();
    await loginViaApi(fp, ADMIN, '/', { keepPrefs: true });
    const fdlg = await openForm(fp, a.name);
    await expect(fdlg.getByTestId('kiosk-display-scroll')).toBeChecked();
    await fresh.close();
    // the two walls with the same dashboard behave differently
    expect((await kioskView(a.token)).rotation.display).toBe('scroll');
    expect((await kioskView(b.token)).rotation.display).toBe('fit');
    for (const [sc, want] of [[a, 'scroll'], [b, 'fit']] as const) {
      const w = await wall(browser, sc.token, 1920, 1080);
      await expect(w.page.getByTestId('kiosk-fit')).toHaveAttribute('data-display', want);
      await w.page.context().close();
    }
    for (const s of [a, b, noRot]) await admin.del(`/api/kiosk-screens/${s.id}`);
  });
}

// ---------------------------------------------------------------- the editor warning
for (const [lang, width] of [['en', 1280], ['he', 1280], ['he', 390], ['en', 390]] as const) {
  test(`editor: one warning per screen (fit N % / scroll ≈ N s / assumed size / too tall), none when it fits — ${lang}, ${width} px`, async ({ browser }) => {
    const sFit = await makeScreen(uid(`qa-i13 ed fit ${lang}${width}`), { dashboards: [{ dashboard_id: TALL }, { dashboard_id: HUGE }] });
    const sScroll = await makeScreen(uid(`qa-i13 ed scroll ${lang}${width}`), { dashboards: [{ dashboard_id: TALL }], display: 'scroll' });
    const sNew = await makeScreen(uid(`qa-i13 ed new ${lang}${width}`), { dashboards: [{ dashboard_id: TALL }, { dashboard_id: SHORT }] });
    await kioskView(sFit.token, '?viewport=1920x1080');
    await kioskView(sScroll.token, '?viewport=1920x1080');
    const t = (k: string, v: Record<string, unknown> = {}) => tr(`infra.dash.kiosk.tall.${k}`, v, lang);
    const e = estimate(TALL_ROWS);
    const h = estimate(HUGE_ROWS);
    const { page, errors } = await signedIn(browser, width);
    await setLook(page, lang, 'light');
    try {
      await page.goto(`/dashboards/${TALL}/edit`);
      await expect(page.getByTestId('dash-editor')).toBeVisible();
      const box = page.getByTestId('dash-kiosk-tall');
      await expect(box).toBeVisible();
      const warn = (id: number) => box.locator(`[data-testid=kiosk-tall][data-screen-id="${id}"]`);
      await expect(box.getByTestId('kiosk-tall')).toHaveCount(3);
      // open item 5: several screens → one summary line with the count; the per-screen warnings open on demand
      // (collapsed by default at phone width, open on wider screens)
      await expect(box.getByTestId('kiosk-tall-summary')).toContainText(t('summaryTitle', { count: 3 }));
      const toggle = box.getByTestId('dash-kiosk-tall-toggle');
      await expect(toggle).toHaveAttribute('aria-expanded', width < 640 ? 'false' : 'true');
      if (width < 640) {
        await expect(warn(sFit.id)).toBeHidden();
        await page.screenshot({ path: join(SHOTS, `i13-editor-tall-collapsed-${lang}-${width}.png`), fullPage: false });
        await toggle.click();
        await expect(toggle).toHaveAttribute('aria-expanded', 'true');
      }
      await expect(warn(sFit.id)).toBeVisible();
      // fit, reported 1920×1080
      await expect(warn(sFit.id)).toHaveAttribute('data-kind', 'fit');
      await expect(warn(sFit.id)).toContainText(t('fitTitle', { screen: sFit.name }));
      await expect(warn(sFit.id)).toContainText(t('fit', { size: '1920×1080', assumed: '', pct: e.pct }));
      // scroll, one pass
      await expect(warn(sScroll.id)).toHaveAttribute('data-kind', 'scroll');
      await expect(warn(sScroll.id)).toContainText(t('scrollTitle', { screen: sScroll.name }));
      await expect(warn(sScroll.id)).toContainText(t('scroll', { size: '1920×1080', assumed: '', s: e.pass }));
      // not reported yet: 1920×1080 assumed, and said
      await expect(warn(sNew.id)).toHaveAttribute('data-kind', 'fit');
      await expect(warn(sNew.id)).toContainText(t('fit', { size: '1920×1080', assumed: t('assumed'), pct: e.pct }));
      // always: not dismissible — the only button is the disclosure, and collapsing keeps the summary
      await expect(box.locator('button')).toHaveCount(1);
      await expect(box.locator('button')).toHaveAttribute('aria-expanded', 'true');
      if (lang === 'he') expect(await warn(sFit.id).evaluate((el) => getComputedStyle(el).direction)).toBe('rtl');
      expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth + 1), 'no horizontal scroll').toBe(true);
      await page.screenshot({ path: join(SHOTS, `i13-editor-tall-${lang}-${width}.png`), fullPage: false });
      // collapsing (keyboard) never hides the warning itself
      await toggle.focus();
      await page.keyboard.press('Enter');
      await expect(toggle).toHaveAttribute('aria-expanded', 'false');
      await expect(warn(sFit.id)).toBeHidden();
      await expect(box.getByTestId('kiosk-tall-summary')).toBeVisible();

      // too tall to fit legibly
      await page.goto(`/dashboards/${HUGE}/edit`);
      const hw = page.locator(`[data-testid=kiosk-tall][data-screen-id="${sFit.id}"]`);
      await expect(hw).toHaveAttribute('data-kind', 'illegible');
      await expect(hw).toContainText(t('illegibleTitle', { screen: sFit.name }));
      await expect(hw).toContainText(t('illegible', { size: '1920×1080', assumed: '', pct: h.pct, floor: 75 }));
      await page.screenshot({ path: join(SHOTS, `i13-editor-illegible-${lang}-${width}.png`) });

      // fits: nothing said (the screen shows it)
      await page.goto(`/dashboards/${SHORT}/edit`);
      await expect(page.getByTestId('dash-editor')).toBeVisible();
      expect((await admin.get(`/api/dashboards/${SHORT}`)).kiosk_screens.map((x: any) => x.id)).toContain(sNew.id);
      await expect(page.getByTestId('dash-kiosk-tall')).toHaveCount(0);
      expect(errors, 'browser console').toEqual([]);
    } finally {
      await page.context().close();
      for (const s of [sFit, sScroll, sNew]) await admin.del(`/api/kiosk-screens/${s.id}`).catch(() => undefined);
    }
  });
}

test('editor: a screen that reported a phone size is estimated with the phone column and says its size', async ({ browser }) => {
  const sc = await makeScreen(uid('qa-i13 ed phone'), { dashboards: [{ dashboard_id: TALL }] });
  await kioskView(sc.token, '?viewport=390x844');
  const { page, errors } = await signedIn(browser, 1280);
  await setLook(page, 'en', 'light');
  await page.goto(`/dashboards/${TALL}/edit`);
  const w = page.locator(`[data-testid=kiosk-tall][data-screen-id="${sc.id}"]`);
  await expect(w).toBeVisible();
  await expect(w).toContainText('390×844');
  // documented: the phone column below 640 px; 12 value widgets of 2 rows + a 4-row list stacked is far taller
  await expect(w).toHaveAttribute('data-kind', 'illegible');
  expect(errors).toEqual([]);
  await page.context().close();
  await admin.del(`/api/kiosk-screens/${sc.id}`);
});

// ---------------------------------------------------------------- feature OFF
test('dashboards OFF: display refused (409), the viewport not written, no choice in the form, fixed widgets on the wall; ON again: the setting is back', async ({ browser }) => {
  const sc = await makeScreen(uid('qa-i13 off'), { dashboards: [{ dashboard_id: TALL }], display: 'scroll' });
  await kioskView(sc.token, '?viewport=1920x1080');
  try {
    await setFeatures(admin, { dashboards: false });
    for (const body of [{ display: 'fit' }, { display: 'scroll', name: 'x' }]) {
      const r = await admin.ctx.fetch(`/api/kiosk-screens/${sc.id}`, { method: 'PATCH', data: body });
      expect(r.status(), JSON.stringify(body)).toBe(409);
      const err = (await r.json()).error;
      expect(err.code).toBe('feature_disabled');
    }
    const post = await admin.ctx.post('/api/kiosk-screens', {
      data: { name: uid('qa-i13 off new'), enabled: true, allowed_sources: ['127.0.0.1/32'], scope_group_id: null, widgets: ['summary'], language: 'en', show_addresses: false, refresh_s: 30, display: 'scroll' },
    });
    expect(post.status(), await post.text()).toBe(409);
    expect((await admin.ctx.fetch(`/api/kiosk-screens/${sc.id}`, { method: 'PATCH', data: { refresh_s: 20 } })).status(), 'other fields as today').toBe(200);
    const v = await kioskView(sc.token, '?viewport=1280x720');
    expect([v.rotation, v.dashboard]).toEqual([null, null]);
    const it = await screenItem(sc.id);
    expect(it.viewport, 'not written while OFF').toEqual({ w: 1920, h: 1080 });
    // the form: no rotation, no choice; a save sends no display
    const { page, errors } = await signedIn(browser, 1280);
    await setLook(page, 'en', 'light');
    await page.goto('/settings?tab=noc');
    await page.locator('tr', { hasText: sc.name }).getByRole('button', { name: tr('common.edit', {}, 'en') }).click();
    const dlg = page.getByRole('dialog');
    await expect(dlg.getByTestId('kiosk-display')).toHaveCount(0);
    await expect(dlg.getByTestId('kiosk-rotation')).toHaveCount(0);
    const req = page.waitForRequest((r) => new URL(r.url()).pathname === `/api/kiosk-screens/${sc.id}` && r.method() === 'PATCH');
    await dlg.getByRole('button', { name: tr('common.save', {}, 'en') }).click();
    const body = (await req).postDataJSON();
    expect(Object.keys(body)).not.toContain('display');
    await expect(dlg).toBeHidden();
    // the wall: fixed widgets, no fit frame
    const ctx = await browser.newContext({ baseURL: BASE_URL, viewport: { width: 1920, height: 1080 } });
    const wp = await ctx.newPage();
    await wp.goto(`/noc#${sc.token}`);
    await expect(wp.getByTestId('kiosk-kpis')).toBeVisible({ timeout: 30_000 });
    await expect(wp.getByTestId('kiosk-fit')).toHaveCount(0);
    await ctx.close();
    expect(errors).toEqual([]);
    await page.context().close();
  } finally {
    await setFeatures(admin, { dashboards: true });
  }
  const it = await screenItem(sc.id);
  expect([it.display, it.viewport], 'ON again: the stored setting').toEqual(['scroll', { w: 1920, h: 1080 }]);
  expect((await kioskView(sc.token)).rotation.display).toBe('scroll');
});
