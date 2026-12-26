// [1.11 stage B] The device's Templates tab and Unlink with a preview (api.md § [1.11 stage B]). Every
// infra area stays as it is (OFF by default): a device template (schema 1, `generic_ping`, no SNMP
// needed) is linked through `POST /api/devices/{id}/template-links`; the device page then has a
// Templates tab (a device without links has none) with the kind, the link, its sensor and the "from
// template" badge. Unlink: the preview lists every sensor and what happens to it; a change made after
// the preview (the sensor paused through the API) makes the apply `409 preview_changed`, the dialog
// says so and reads the preview again, and the second confirm unlinks with the new token. The sensor
// stays as a standalone sensor and the tab goes away. In Hebrew at 390 px and English at 1280 px.
// Real backend, no simulators. Restores the account and deletes the device it creates.
import { expect, test, type Browser } from '@playwright/test';
import { ADMIN, BASE_URL, apiAs, createDevice, defaultGroupId, loginViaApi, uid, type Api } from '../lib/helpers';
import { restoreAccount, saveAccount, setLook, tr } from '../lib/dash';

test.describe.configure({ mode: 'serial' });

let admin: Api;
const devices: number[] = [];

test.beforeAll(async () => {
  admin = await apiAs();
});
test.afterAll(async () => {
  for (const id of devices) await admin.call('DELETE', `/api/devices/${id}`, undefined, [200, 204, 404]);
});

async function signedIn(browser: Browser, width: number) {
  const ctx = await browser.newContext({ baseURL: BASE_URL, viewport: { width, height: 900 } });
  const page = await ctx.newPage();
  const errors: string[] = [];
  page.on('pageerror', (e) => errors.push(e.message));
  await loginViaApi(page, ADMIN, '/', { keepPrefs: true });
  return { page, errors };
}

for (const [lang, width] of [['he', 390], ['en', 1280]] as const) {
  test(`${lang} ${width}px: Templates tab, from-template badge, unlink preview, 409 preview_changed, unlink`, async ({ browser }) => {
    const group_id = await defaultGroupId(admin);
    const dev = await createDevice(admin, { group_id, name: uid('qa-b118'), host: '127.0.0.1', auto_sensors: [] });
    devices.push(dev.id);
    const { page, errors } = await signedIn(browser, width);
    const account = await saveAccount(page);
    try {
      await setLook(page, lang, 'light');
      // no link yet: no Templates tab
      await page.goto(`/devices/${dev.id}`);
      await expect(page.locator('main h1')).toBeVisible();
      await page.waitForLoadState('networkidle');
      await expect(page.getByRole('tab', { name: tr('devices.tab.templates', {}, lang) })).toHaveCount(0);

      // link a device template (schema 1) through the new endpoint
      const linked = await admin.post(`/api/devices/${dev.id}/template-links`, { template_id: 'generic_ping', apply: {} });
      expect(linked.schema).toBe(1);
      expect(linked.link_id).toBeGreaterThan(0);
      const links = await admin.get(`/api/devices/${dev.id}/template-links`);
      expect(links.items).toHaveLength(1);
      const sensorIds: number[] = links.items[0].sensors.map((s: any) => s.id);
      expect(sensorIds.length).toBeGreaterThan(0);

      await page.goto(`/devices/${dev.id}?tab=templates`);
      const tab = page.getByTestId('templates-tab');
      await expect(tab).toBeVisible();
      await expect(page.getByRole('tab', { name: tr('devices.tab.templates', {}, lang), selected: true })).toBeVisible();
      // the kind, automatic
      await expect(tab.getByTestId('device-kind-name')).toBeVisible();
      await expect(tab.getByTestId('device-kind-source')).toContainText(tr('links.kind.source.discovery', {}, lang));
      const card = tab.getByTestId('template-link');
      await expect(card).toHaveCount(1);
      await expect(card.getByTestId('template-link-sensor')).toHaveCount(sensorIds.length);
      await expect(card.getByTestId('from-template').first()).toHaveText(tr('links.tab.from.linked', {}, lang));
      // no internal ids on screen
      await expect(tab).not.toContainText('generic_ping');

      // unlink: the preview (keep), every sensor listed
      await card.getByTestId('unlink-open').click();
      const dlg = page.getByTestId('unlink-dialog');
      await expect(dlg.getByTestId('unlink-preview')).toHaveAttribute('data-choice', 'keep');
      await expect(dlg.getByTestId('unlink-sensor')).toHaveCount(sensorIds.length);
      for (const s of await dlg.getByTestId('unlink-sensor').all()) await expect(s).toHaveAttribute('data-action', 'standalone');
      await page.screenshot({ path: `test-results/b118-unlink-preview-${lang}-${width}.png` });
      // a change after the preview: the token no longer matches
      await admin.patch(`/api/sensors/${sensorIds[0]}`, { enabled: false });
      const first = page.waitForResponse((r) => r.request().method() === 'POST' && new URL(r.url()).pathname === `/api/template-links/${linked.link_id}/unlink`);
      await dlg.getByTestId('unlink-confirm').click();
      expect((await first).status()).toBe(409);
      await expect(dlg.getByTestId('unlink-changed')).toHaveText(tr('links.unlink.changed', {}, lang));
      expect((await admin.get(`/api/devices/${dev.id}/template-links`)).items, 'nothing changed').toHaveLength(1);
      // the re-read preview; confirm again
      await expect(dlg.getByTestId('unlink-confirm')).toBeEnabled();
      const second = page.waitForResponse((r) => r.request().method() === 'POST' && new URL(r.url()).pathname === `/api/template-links/${linked.link_id}/unlink`);
      await dlg.getByTestId('unlink-confirm').click();
      expect((await second).status()).toBe(200);
      await expect(dlg).toHaveCount(0);
      // the sensors stay, standalone; the device has no link and no Templates tab any more
      expect((await admin.get(`/api/devices/${dev.id}/template-links`)).items).toEqual([]);
      for (const id of sensorIds) expect((await admin.get(`/api/sensors/${id}`)).id).toBe(id);
      await expect(page.getByRole('tab', { name: tr('devices.tab.templates', {}, lang) })).toHaveCount(0);
      expect(errors, 'page errors').toEqual([]);
    } finally {
      await restoreAccount(page, account);
      await page.context().close();
    }
  });
}
