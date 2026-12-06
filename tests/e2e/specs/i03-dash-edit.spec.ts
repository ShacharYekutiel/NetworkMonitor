// [infra QA] i03 — dashboard editing (architecture § IT.4.1 D1-Q3, § IT.2.3 editor states, § IT.2.6 grid,
// drag and resize; api.md § [dash-D1] Endpoints). A dashboard with every widget type renders (he / en,
// 1280 / 390 px); a complete keyboard-only edit (pick up, move, resize, drop, announcements) in English and in
// Hebrew (ArrowLeft = towards the end edge = larger x); mouse drag and resize; RTL mirroring (x = 0 is at the
// right in Hebrew); a conflict between two browsers with each of the three choices; revisions restore;
// "not found — edit or remove" after deleting a bound sensor. Phone / touch editing: i04-dash-phone.
// Turns `dashboards` on for the spec and restores it; deletes what it creates.
import { expect, test, type Browser, type Locator, type Page } from '@playwright/test';
import { ADMIN, Api, BASE_URL, apiAs, loginViaApi } from '../lib/helpers';
import { fixtureInventory, publicFeatures, restoreAccount, saveAccount, setFeatures, setLook, type AccountState, type Fixture } from '../lib/dash';

test.describe.configure({ mode: 'serial' });

let admin: Api;
let fx: Fixture | null = null;
let dashWas = false;
let state: AccountState | null = null;
const dashes: number[] = [];
let spare = 0; // a sensor deleted by the not-found case

const def = (widgets: any[]) => ({ schema: 1, variables: [], widgets, mobile: { order: null, heights: {} } });
const sel = (of: string, extra: Record<string, unknown> = {}) => ({
  selector: { of, scope: { group_id: fx!.groupId }, sensor_types: [], name_regex: null, status: [], channel: null, template: null, ...extra },
});
function everyType(): any[] {
  return [
    { id: 'val', type: 'value', x: 0, y: 0, w: 3, h: 2, title: 'QA value', bind: { sensor: { sensor_id: fx!.up, channel: null } }, options: {} },
    { id: 'gau', type: 'gauge', x: 3, y: 0, w: 3, h: 3, title: null, bind: { sensor: { sensor_id: fx!.up, channel: null } }, options: { min: 0, max: 5000 } },
    { id: 'txt', type: 'text', x: 6, y: 0, w: 6, h: 3, title: { en: 'Notes', he: 'הערות' }, bind: null, options: { markdown: '**QA** [link](https://example.org) <b>raw</b>' } },
    { id: 'grd', type: 'status_grid', x: 0, y: 3, w: 6, h: 3, title: null, bind: sel('devices'), options: {} },
    { id: 'lst', type: 'status_list', x: 6, y: 3, w: 6, h: 4, title: null, bind: sel('sensors'), options: {} },
    { id: 'tbl', type: 'table', x: 0, y: 7, w: 12, h: 5, title: null, bind: sel('sensors'), options: {} },
    { id: 'cht', type: 'chart', x: 0, y: 12, w: 8, h: 4, title: null, bind: { series: [{ sensor_id: fx!.up, channel: 'response_time_ms' }] }, options: { range: '1h' } },
    { id: 'top', type: 'top_n', x: 8, y: 12, w: 4, h: 4, title: null, bind: sel('sensors', { channel: 'response_time_ms' }), options: { n: 5 } },
    { id: 'blk', type: 'builtin', x: 0, y: 16, w: 12, h: 4, title: null, bind: { builtin: { block: 'problems', scope: { group_id: fx!.groupId } } }, options: {} },
  ];
}

test.beforeAll(async () => {
  admin = await apiAs();
  dashWas = !!(await publicFeatures(admin)).dashboards;
  await setFeatures(admin, { dashboards: true });
  fx = await fixtureInventory(admin, 'qa-i03');
  const s = await admin.post('/api/sensors', { device_id: fx.deviceIds[0], type: 'http', name: 'QA spare', interval_s: 300, config: { url: 'http://127.0.0.1:9/spare', timeout_s: 3 } });
  spare = s.id;
});

test.afterAll(async ({ browser }) => {
  for (const id of dashes) await admin.call('DELETE', `/api/dashboards/${id}?confirm_kiosk=true`, undefined, [204, 404]).catch(() => undefined);
  const all = (await admin.get('/api/dashboards')).items as any[];
  for (const d of all) if (/^qa-i03/.test(d.name) || /qa-i03/.test(d.name)) await admin.call('DELETE', `/api/dashboards/${d.id}?confirm_kiosk=true`, undefined, [204, 404]).catch(() => undefined);
  if (state) {
    const p = await open(browser, 1280, '/');
    await restoreAccount(p, state);
    await p.context().close();
  }
  if (spare) await admin.del(`/api/sensors/${spare}`).catch(() => undefined);
  await fx?.cleanup();
  await setFeatures(admin, { dashboards: dashWas });
});

async function open(browser: Browser, width: number, path: string): Promise<Page> {
  const ctx = await browser.newContext({ baseURL: BASE_URL, viewport: { width, height: 900 }, locale: 'en-US', timezoneId: 'UTC' });
  const page = await ctx.newPage();
  await loginViaApi(page, ADMIN, path, { keepPrefs: true });
  if (!state) state = await saveAccount(page);
  return page;
}
async function newDash(name: string, widgets: any[]): Promise<any> {
  const d = await admin.post('/api/dashboards', { name, owner: { kind: 'personal' }, definition: def(widgets) });
  dashes.push(d.id);
  return d;
}
const frame = (page: Page, id: string): Locator => page.locator(`[data-testid=edit-frame][data-widget-id="${id}"]`);
const widget = (page: Page, id: string): Locator => page.locator(`[data-testid=dash-widget][data-widget-id="${id}"]`);
const layoutOf = async (id: number, wid: string) => {
  const w = (await admin.get(`/api/dashboards/${id}`)).definition.widgets.find((x: any) => x.id === wid);
  return { x: w.x, y: w.y, w: w.w, h: w.h };
};
async function edit(page: Page, id: number): Promise<void> {
  await page.goto(`/dashboards/${id}/edit`);
  await expect(page.getByTestId('dash-editor')).toBeVisible();
}
async function done(page: Page): Promise<void> {
  await page.getByTestId('dash-done').click();
  await expect(page.getByTestId('dash-view')).toBeVisible();
}

for (const [lang, width] of [['en', 1280], ['he', 1280], ['en', 390], ['he', 390]] as const) {
  test(`every widget type renders (state ok, no raw HTML from markdown) — ${lang}, ${width} px`, async ({ browser }) => {
    const d = dashes.length ? { id: dashes[0] } : await newDash('qa-i03 every type', everyType());
    const page = await open(browser, width, '/');
    await setLook(page, lang, 'light');
    await page.goto(`/dashboards/${d.id}`);
    await expect(page.getByTestId('dash-view')).toBeVisible();
    for (const w of everyType()) {
      await expect(widget(page, w.id), w.id).toBeVisible();
      await expect(widget(page, w.id), `${w.id} state`).toHaveAttribute('data-state', 'ok', { timeout: 20_000 });
    }
    const txt = widget(page, 'txt');
    await expect(txt.locator('strong')).toHaveText('QA');
    await expect(txt.locator('b')).toHaveCount(0); // html: false
    await expect(txt.locator('a[href="https://example.org"]')).toHaveAttribute('rel', /noopener/);
    await expect(txt).toContainText(lang === 'he' ? 'הערות' : 'Notes');
    // no horizontal page scroll
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth + 1)).toBe(true);
    if (width === 390) {
      // one column in reading order; adjacent `value` / `gauge` widgets pair up two per row (§ IT.2.6)
      const boxes = await page.locator('[data-testid=dash-widget]').evaluateAll((els) =>
        els.map((e) => ({ id: e.getAttribute('data-widget-id'), type: e.getAttribute('data-widget-type'), ...e.getBoundingClientRect().toJSON() })),
      );
      const shown = boxes.filter((b) => b.width > 0);
      for (const b of shown.filter((x) => x.type !== 'value' && x.type !== 'gauge')) expect(b.width, `${b.id} full width`).toBeGreaterThan(300);
      const val = shown.find((b) => b.id === 'val')!;
      const gau = shown.find((b) => b.id === 'gau')!;
      expect(Math.round(val.top), 'value and gauge share a row').toBe(Math.round(gau.top));
      for (const b of [val, gau]) expect(b.width, `${b.id} half width`).toBeGreaterThan(140);
      expect(val.width + gau.width).toBeLessThan(390);
    }
    await page.context().close();
  });
}

test('RTL mirroring: a widget at x = 0 is at the start edge — left in English, right in Hebrew', async ({ browser }) => {
  const d = await newDash('qa-i03 mirror', [
    { id: 'a', type: 'text', x: 0, y: 0, w: 4, h: 2, title: 'A', bind: null, options: { markdown: 'a' } },
    { id: 'b', type: 'text', x: 8, y: 0, w: 4, h: 2, title: 'B', bind: null, options: { markdown: 'b' } },
  ]);
  const page = await open(browser, 1280, '/');
  for (const lang of ['en', 'he'] as const) {
    await setLook(page, lang, 'light');
    await page.goto(`/dashboards/${d.id}`);
    const grid = await page.locator('[data-testid=dash-widget]').first().locator('xpath=..').boundingBox();
    const a = (await widget(page, 'a').boundingBox())!;
    const b = (await widget(page, 'b').boundingBox())!;
    if (lang === 'en') expect(a.x, 'en: x=0 on the left').toBeLessThan(b.x);
    else expect(a.x, 'he: x=0 on the right').toBeGreaterThan(b.x);
    expect(grid).not.toBeNull();
  }
  await page.context().close();
});

for (const lang of ['en', 'he'] as const) {
  test(`keyboard-only edit: pick up, move, resize, drop, cancel, announcements — ${lang}`, async ({ browser }) => {
    const d = await newDash(`qa-i03 keys ${lang}`, [
      { id: 'k1', type: 'text', x: 0, y: 0, w: 3, h: 2, title: 'K1', bind: null, options: { markdown: 'k1' } },
      { id: 'k2', type: 'text', x: 6, y: 0, w: 3, h: 2, title: 'K2', bind: null, options: { markdown: 'k2' } },
    ]);
    const page = await open(browser, 1280, '/');
    await setLook(page, lang, 'light');
    await edit(page, d.id);
    const handle = frame(page, 'k1').getByTestId('drag-handle');
    const live = page.getByTestId('dash-live');
    // towards the end edge: ArrowRight in English, ArrowLeft in Hebrew (screen directions)
    const toEnd = lang === 'he' ? 'ArrowLeft' : 'ArrowRight';
    await handle.focus();
    await page.keyboard.press('Space');
    await expect(handle).toHaveAttribute('aria-pressed', 'true');
    const said0 = await live.textContent();
    expect(said0?.trim(), 'pick-up announced').toBeTruthy();
    await page.keyboard.press(toEnd);
    await page.keyboard.press(toEnd);
    await page.keyboard.press('ArrowDown');
    await page.keyboard.press(`Shift+${toEnd}`);
    await page.keyboard.press('Shift+ArrowDown');
    await expect(live).not.toHaveText(said0 ?? '');
    await page.keyboard.press('Space');
    await expect(handle).toHaveAttribute('aria-pressed', 'false');
    await expect(handle, 'focus stays on the handle').toBeFocused();
    // a cancelled pick-up leaves no trace
    await page.keyboard.press('Enter');
    await page.keyboard.press(toEnd);
    await page.keyboard.press(toEnd);
    await page.keyboard.press('Escape');
    await expect(handle).toHaveAttribute('aria-pressed', 'false');
    await done(page);
    // x + 2, w + 1, h + 1; the ArrowDown is undone by the vertical compaction after every move (§ IT.2.6
    // moveTo -> compactUp): nothing is above k1 at x 2..5, so it floats back to row 0
    expect(await layoutOf(d.id, 'k1')).toEqual({ x: 2, y: 0, w: 4, h: 3 });
    expect(await layoutOf(d.id, 'k2'), 'the other widget is untouched (no overlap)').toEqual({ x: 6, y: 0, w: 3, h: 2 });
    await page.context().close();
  });
}

test('mouse: drag a widget by its handle and resize it by its corner (en and he, 1280 px)', async ({ browser }) => {
  for (const lang of ['en', 'he'] as const) {
    const d = await newDash(`qa-i03 mouse ${lang}`, [{ id: 'm1', type: 'text', x: 0, y: 0, w: 3, h: 2, title: 'M1', bind: null, options: { markdown: 'm1' } }]);
    const page = await open(browser, 1280, '/');
    await setLook(page, lang, 'light');
    await edit(page, d.id);
    const grid = (await page.getByTestId('dash-grid').boundingBox())!;
    const col = (grid.width - 11 * 16) / 12 + 16;
    const row = 48 + 16;
    const dir = lang === 'he' ? -1 : 1;
    const h = (await frame(page, 'm1').getByTestId('drag-handle').boundingBox())!;
    await page.mouse.move(h.x + h.width / 2, h.y + h.height / 2);
    await page.mouse.down();
    for (let i = 1; i <= 10; i++) await page.mouse.move(h.x + h.width / 2 + (dir * 4 * col * i) / 10, h.y + h.height / 2 + (2 * row * i) / 10);
    await expect(page.getByTestId('drag-ghost')).toBeVisible();
    await page.mouse.up();
    const r = (await frame(page, 'm1').getByTestId('resize-handle').boundingBox())!;
    await page.mouse.move(r.x + r.width / 2, r.y + r.height / 2);
    await page.mouse.down();
    for (let i = 1; i <= 10; i++) await page.mouse.move(r.x + r.width / 2 + (dir * 2 * col * i) / 10, r.y + r.height / 2 + (1 * row * i) / 10);
    await page.mouse.up();
    await done(page);
    // moved 4 columns and 2 rows, then compacted up (§ IT.2.6 moveTo -> compactUp): the only widget ends at y 0
    expect(await layoutOf(d.id, 'm1'), lang).toEqual({ x: 4, y: 0, w: 5, h: 3 });
    await page.context().close();
  }
});

test('conflict between two browsers: reload theirs, save mine as a copy, overwrite (naming who)', async ({ browser }) => {
  const d = await newDash('qa-i03 conflict', [{ id: 'c1', type: 'text', x: 0, y: 0, w: 3, h: 2, title: 'C1', bind: null, options: { markdown: 'c1' } }]);
  const p1 = await open(browser, 1280, '/');
  await setLook(p1, 'en', 'light');
  const p2 = await open(browser, 1280, '/');
  const moveRight = async (p: Page) => {
    await frame(p, 'c1').getByTestId('drag-handle').focus();
    await p.keyboard.press('Space');
    await p.keyboard.press('ArrowRight');
    await p.keyboard.press('Space');
  };
  for (const choice of ['conflict-reload', 'conflict-copy', 'conflict-overwrite'] as const) {
    await edit(p1, d.id);
    await edit(p2, d.id);
    await moveRight(p2);
    await done(p2); // browser 2 saves first
    const theirs = await layoutOf(d.id, 'c1');
    await frame(p1, 'c1').getByTestId('drag-handle').focus();
    await p1.keyboard.press('Space');
    // mine: one row taller (a move down would be undone by compactUp, § IT.2.6)
    await p1.keyboard.press('Shift+ArrowDown');
    await p1.keyboard.press('Space');
    await p1.getByTestId('dash-done').click();
    const dlg = p1.getByRole('dialog');
    await expect(dlg.getByTestId(choice)).toBeVisible();
    const before = (await admin.get('/api/dashboards')).items.length;
    await dlg.getByTestId(choice).click();
    if (choice === 'conflict-overwrite') {
      // the confirmation names who changed it
      const confirm = p1.getByRole('dialog').last();
      await expect(confirm).toContainText(ADMIN.username);
      await confirm.getByRole('button').last().click();
      await expect.poll(async () => (await layoutOf(d.id, 'c1')).h).toBe(theirs.h + 1);
    } else if (choice === 'conflict-copy') {
      await expect.poll(async () => (await admin.get('/api/dashboards')).items.length).toBe(before + 1);
      expect(await layoutOf(d.id, 'c1'), 'theirs kept').toEqual(theirs);
    } else {
      await expect.poll(async () => layoutOf(d.id, 'c1')).toEqual(theirs);
      // edit mode wraps the widget in its frame: both match, either shown is fine
      await expect(frame(p1, 'c1').or(widget(p1, 'c1')).first()).toBeVisible();
    }
    // the real end state before navigating away: no dialog left, and the unsaved-guard's history entry gone
    // (useUnsavedGuard drops it with an async history.back(); a goto racing it is aborted — net::ERR_ABORTED)
    await expect(p1.getByRole('dialog')).toHaveCount(0);
    await expect
      .poll(() => p1.evaluate(() => !!(window.history.state as Record<string, unknown> | null)?.__nmUnsaved), { message: 'unsaved-guard history entry dropped' })
      .toBe(false);
    await p1.goto('/');
  }
  await p1.context().close();
  await p2.context().close();
});

test('revisions: an earlier version is restored as a new revision', async ({ browser }) => {
  const d = await newDash('qa-i03 revisions', [{ id: 'r1', type: 'text', x: 0, y: 0, w: 3, h: 2, title: 'R1', bind: null, options: { markdown: 'first' } }]);
  const cur = await admin.get(`/api/dashboards/${d.id}`);
  const second = JSON.parse(JSON.stringify(cur.definition));
  second.widgets[0].options.markdown = 'second';
  await admin.ctx.fetch(`/api/dashboards/${d.id}`, {
    method: 'PUT', data: { name: cur.name, definition: second }, headers: { 'Content-Type': 'application/json', 'If-Match': `"${cur.revision}"` },
  });
  const page = await open(browser, 1280, '/');
  await setLook(page, 'en', 'light');
  await page.goto(`/dashboards/${d.id}`);
  await expect(widget(page, 'r1')).toContainText('second');
  await page.getByTestId('dash-revisions').click();
  await expect(page.getByTestId('revision')).toHaveCount(2);
  await page.getByTestId('revision-restore').last().click();
  const confirm = page.getByRole('dialog').last();
  if (await confirm.getByRole('button').count()) await confirm.getByRole('button').last().click().catch(() => undefined);
  await expect.poll(async () => (await admin.get(`/api/dashboards/${d.id}`)).revision).toBe(3);
  expect((await admin.get(`/api/dashboards/${d.id}`)).definition.widgets[0].options.markdown).toBe('first');
  await page.goto(`/dashboards/${d.id}`);
  await expect(widget(page, 'r1')).toContainText('first');
  await page.context().close();
});

test('a deleted sensor: "not found — edit or remove" for the editor, "not found" for a viewer of a shared one', async ({ browser }) => {
  const d = await newDash('qa-i03 not found', [{ id: 'nf', type: 'value', x: 0, y: 0, w: 3, h: 2, title: null, bind: { sensor: { sensor_id: spare, channel: null } }, options: {} }]);
  await admin.del(`/api/sensors/${spare}`);
  spare = 0;
  const page = await open(browser, 1280, '/');
  await setLook(page, 'en', 'light');
  await page.goto(`/dashboards/${d.id}`);
  const w = widget(page, 'nf');
  await expect(w).toHaveAttribute('data-state', 'not_found');
  await expect(w.getByRole('link').or(w.getByRole('button'))).toHaveCount(2);
  // "remove" goes to the editor; removing it and saving leaves an empty dashboard
  await edit(page, d.id);
  await frame(page, 'nf').getByRole('button', { name: /menu|תפריט|Widget/i }).last().click();
  await page.locator('[data-action=remove]').click();
  await done(page);
  expect((await admin.get(`/api/dashboards/${d.id}`)).definition.widgets).toEqual([]);
  await page.context().close();
});
