// [infra-S2] i21 — NetApp EMS events in the event list (plan S2-Q2; data-model § [infra-S2] Vendor events;
// api.md § [infra-S2] `Event.kind` "infra_vendor_event", event list filter). Real backend + the ONTAP REST mock
// (9.12.1), he / en at 1280 / 390:
// - after the first collection the EMS events of severity emergency / alert / error newer than the look-back are
//   vendor events of the cluster device (text "EMS <level> <name> on <subject>: <text>", ≤ 300 chars);
// - the event list offers the "Vendor event" kind chip while infrastructure is in use ([1.11 stage D]; was: while
//   infra_storage is ON); `?kind=infra_vendor_event`
//   shows exactly the server's rows; new EMS events added on the mock appear after the next collection, and none
//   is written twice (the cursor); a burst above `infra_vendor_events_max_per_poll` is stored as the most severe
//   first plus one summary event;
// - [1.11 stage D] network-only again (the link removed, the device kept; was: feature OFF): the chip disappears, the
//   stored rows stay in the plain list (not in use is today for the filter only).
// SKELETON until the S2 backend lands (S2-06 cursor + vendor events, S2-07 / S2-08): the specs skip in beforeAll
// with the missing piece named; every step below is written against the contract.
import { expect, test, type Browser, type Page } from '@playwright/test';
import { ADMIN, Api, BASE_URL, apiAs, defaultGroupId, loginViaApi } from '../lib/helpers';
import { infraInUse, restoreAccount, saveAccount, setLook, tr, type AccountState } from '../lib/dash';
import { addEms, bindCluster, clusterDevice, mockLog, startOntapMock, storageBackendMissing, type OntapMock } from '../lib/ontapMock';

test.describe.configure({ mode: 'serial' });

type Lang = 'en' | 'he';
let admin: Api;
let mock: OntapMock | null = null;
let state: AccountState | null = null;
const L = { device: 0, binding: 0 };

test.beforeAll(async () => {
  test.setTimeout(240_000);
  admin = await apiAs();
  // [1.11 stage D] no area toggle any more (api.md § [1.11 stage D] "What is removed"): nothing to turn on
  const missing = await storageBackendMissing(admin);
  test.skip(!!missing, `S2 backend not complete: ${missing}`);
  mock = await startOntapMock({ release: '9.12.1' });
  L.device = (await clusterDevice(admin, mock, await defaultGroupId(admin), 'ro', 'qa-i21')).id;
  // the fixture's EMS events are dated 2026-12-01: events added now are inside the look-back
  // names outside the template's default `ems_exclude` list (wafl.vol.full, monitor.fan.failed, … are excluded)
  await addEms(
    mock,
    { severity: 'error', name: 'qa.raid.degraded', log_message: 'QA raid group degraded' },
    { severity: 'alert', name: 'qa.shelf.alert', log_message: 'QA shelf alert' },
    { severity: 'notice', name: 'qa.info', log_message: 'QA notice (not read)' },
  );
  L.binding = await bindCluster(admin, L.device);
});

test.afterAll(async ({ browser }) => {
  if (L.binding) await admin.call('DELETE', `/api/bindings/${L.binding}?sensors=delete&devices=delete`, undefined, [204, 404]).catch(() => undefined);
  if (L.device) await admin.call('DELETE', `/api/devices/${L.device}`, undefined, [204, 404]).catch(() => undefined);
  if (state) {
    const ctx = await browser.newContext({ baseURL: BASE_URL });
    const p = await ctx.newPage();
    await loginViaApi(p, ADMIN, '/', { keepPrefs: true });
    await restoreAccount(p, state);
    await ctx.close();
  }
  mock?.stop();
});

async function open(browser: Browser, lang: Lang, width: number): Promise<{ page: Page; errors: string[] }> {
  const ctx = await browser.newContext({ baseURL: BASE_URL, viewport: { width, height: width > 640 ? 1000 : 844 } });
  const page = await ctx.newPage();
  const errors: string[] = [];
  page.on('pageerror', (e) => errors.push(e.message));
  await loginViaApi(page, ADMIN, '/', { keepPrefs: true });
  if (!state) state = await saveAccount(page);
  await setLook(page, lang, 'light');
  return { page, errors };
}

const vendorEvents = async (): Promise<any[]> => (await admin.get(`/api/events?kind=infra_vendor_event&device_id=${L.device}&page_size=200`)).items;

test('API: EMS events of the look-back become vendor events, once each (cursor)', async () => {
  test.setTimeout(420_000);
  try {
    await expect.poll(async () => (await vendorEvents()).length, { timeout: 120_000 }).toBe(2);
  } catch (e) {
    // what reached the array, and the binding's view of the EMS query
    const ems = (await mockLog(mock!)).filter((r) => r.path === '/api/support/ems/events');
    const sets = await admin.ctx.get(`/api/devices/${L.device}/infra/sets`);
    const b = await admin.get(`/api/devices/${L.device}/bindings`);
    test.info().annotations.push({ type: 'ems requests', description: JSON.stringify(ems.map((r) => [r.status, r.query])) });
    test.info().annotations.push({ type: 'binding', description: JSON.stringify(b).slice(0, 3000) });
    const all = await admin.get(`/api/events?device_id=${L.device}&page_size=50`);
    test.info().annotations.push({ type: 'device events', description: JSON.stringify(all.items.map((e: any) => [e.kind, e.message])).slice(0, 2000) });
    const src = await admin.get(`/api/infra/storage/${L.binding}`);
    test.info().annotations.push({ type: 'source', description: JSON.stringify(src).slice(0, 1500) });
    test.info().annotations.push({ type: 'sets', description: (await sets.text()).slice(0, 2000) });
    throw e;
  }
  const evs = await vendorEvents();
  for (const e of evs) {
    expect(e.kind).toBe('infra_vendor_event');
    expect(e.message.length).toBeLessThanOrEqual(300);
    expect(e.message).toMatch(/^EMS /);
  }
  expect(evs.map((e) => e.message).join('\n')).not.toContain('QA notice');
  await addEms(mock!, { severity: 'error', name: 'qa.disk.failed', log_message: 'QA disk failed' });
  await expect.poll(async () => (await vendorEvents()).length, { timeout: 180_000 }).toBe(3);
  // no repeat over further collections
  await new Promise((r) => setTimeout(r, 70_000));
  expect((await vendorEvents()).length).toBe(3);
});

for (const [lang, width] of [['en', 1280], ['he', 390], ['he', 1280], ['en', 390]] as const) {
  test(`event list: "Vendor event" chip, filtered rows = the server's — ${lang}, ${width} px`, async ({ browser }) => {
    const want = await vendorEvents();
    expect(want.length, 'vendor events stored by the API test').toBeGreaterThan(0);
    const { page, errors } = await open(browser, lang, width);
    await page.goto('/events');
    const chips = page.getByTestId('event-kind-chips');
    await chips.getByText(tr('eventKind.infra_vendor_event', {}, lang), { exact: true }).click();
    await expect(page).toHaveURL(/kind=infra_vendor_event/);
    for (const e of want.slice(0, 5)) await expect(page.locator('main')).toContainText(e.message.slice(0, 40));
    expect(errors).toEqual([]);
    await page.context().close();
  });
}

// [1.11 stage D] no area toggle: the 1.10 "feature OFF" state is now "infrastructure not in use" — the cluster's
// link removed (its device kept), so no schema-2 link is left (last test of this serial file)
test('network-only again (link removed): no chip; the stored vendor events stay in the plain list', async ({ browser }) => {
  const n = (await vendorEvents()).length;
  expect(n, 'vendor events stored by the tests above').toBeGreaterThan(0);
  await admin.call('DELETE', `/api/bindings/${L.binding}?sensors=delete`, undefined, [204]);
  L.binding = 0;
  // network-only needs no schema-2 link anywhere: a link another spec of the same run keeps leaves it in use
  const others = ((await admin.get('/api/bindings')).items ?? []) as any[];
  test.skip(others.length > 0, `infrastructure still in use by other links: ${others.map((b) => b.template_id).join(', ')}`);
  await expect.poll(() => infraInUse(admin), { timeout: 30_000, message: 'not in use once the link is gone' }).toBe(false);
  const { page, errors } = await open(browser, 'en', 1280);
  await page.goto('/events');
  await expect(page.getByTestId('event-kind-chips')).toBeVisible();
  await expect(page.getByTestId('event-kind-chips')).not.toContainText(tr('eventKind.infra_vendor_event'));
  expect((await admin.get(`/api/events?device_id=${L.device}&page_size=200`)).items.filter((e: any) => e.kind === 'infra_vendor_event').length).toBe(n);
  expect(errors).toEqual([]);
  await page.context().close();
});
