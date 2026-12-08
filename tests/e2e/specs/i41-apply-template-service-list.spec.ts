// i41 — the network "Apply template" dialog with the infra areas ON (owner defect on release-infra
// bef8545: choosing "VMware vCenter Server" on a vSphere service device, or "NetApp ONTAP cluster" on a
// storage device, there blanked the page — "TypeError: Cannot read properties of
// undefined (reading 'some')" in hasInterfacesEntry: the schema-2 service templates GET
// /api/device-templates lists while an infra area is ON carry no `entries`, api.md [infra-F0]).
// In he and en, on a service device (vCenter) and a storage device (ONTAP), opened from the device page
// header and from the tree's context menu (both are ApplyTemplateModal): the apply dialog lists none of
// the schema-2 templates the server lists (a service template is bound from device › Templates, never
// applied); if an old build still offers the one the owner chose, choosing it must not take the page
// down. No pageerror, no error panel. Real backend, no simulators. Restores the toggles and the account
// language and deletes the devices it creates.
import { expect, test } from '@playwright/test';
import { apiAs, createDevice, defaultGroupId, loginViaApi, showTree, treeDevice, uid, type Api } from '../lib/helpers';
import { publicFeatures, restoreAccount, saveAccount, setFeatures, tr } from '../lib/dash';

type Lang = 'en' | 'he';
/** [device infra_kind, the template the owner chose, the area it needs] */
const CASES: [string, string, string][] = [
  ['service', 'vmware_vcenter', 'infra_virtualization'],
  ['storage', 'netapp_ontap', 'infra_storage'],
];

let admin: Api;
let was: Record<string, boolean> = {};
const devices: Record<string, number> = {};
let services: { id: string; name: { en: string; he: string } }[] = [];

test.beforeAll(async () => {
  admin = await apiAs();
  const f = await publicFeatures(admin);
  was = { infra_virtualization: !!f.infra_virtualization, infra_storage: !!f.infra_storage };
  await setFeatures(admin, { infra_virtualization: true, infra_storage: true });
  const group_id = await defaultGroupId(admin);
  for (const [kind] of CASES)
    devices[kind] = (await createDevice(admin, { name: uid(`qa-inf-${kind}`), host: '127.0.0.1', group_id, infra_kind: kind })).id;
  const list = (await admin.get('/api/device-templates')) as { items: { id: string; schema?: number; name: { en: string; he: string } }[] };
  services = list.items.filter((x) => x.schema === 2);
});
test.afterAll(async () => {
  if (!admin) return;
  for (const id of Object.values(devices)) await admin.call('DELETE', `/api/devices/${id}`, undefined, [200, 204, 404]);
  await setFeatures(admin, was);
});

for (const lang of ['he', 'en'] as Lang[]) {
  for (const [kind, tplId] of CASES) {
    for (const from of ['header', 'tree'] as const) {
      test(`${lang}: ${kind} device, apply template from the ${from}: no service template (${tplId}), stays rendered`, async ({ page }) => {
        const errors: string[] = [];
        page.on('pageerror', (e) => errors.push(`pageerror: ${e.stack ?? e.message}`));
        // the server lists the service template (the precondition of the defect)
        expect(services.find((x) => x.id === tplId), `${tplId} listed as schema 2`).toBeTruthy();

        await loginViaApi(page);
        const account = await saveAccount(page);
        try {
          const r = await page.request.patch('/api/auth/me', { data: { language: lang } });
          expect(r.status(), await r.text()).toBe(200);
          if (from === 'header') {
            await page.goto(`/devices/${devices[kind]}`);
            await expect(page.locator('html')).toHaveAttribute('dir', lang === 'he' ? 'rtl' : 'ltr');
            await page.getByRole('button', { name: tr('templates.apply', {}, lang) }).first().click();
          } else {
            await page.goto('/');
            await expect(page.locator('html')).toHaveAttribute('dir', lang === 'he' ? 'rtl' : 'ltr');
            await showTree(page);
            const row = treeDevice(page, devices[kind]);
            await expect(row).toBeVisible();
            const box = (await row.boundingBox())!;
            await row.click({ button: 'right', position: { x: 20, y: box.height / 2 } });
            await page.getByRole('menu').getByRole('menuitem', { name: tr('treeMenu.action.applyTemplate', {}, lang) }).click();
          }
          const dlg = page.getByRole('dialog');
          const select = dlg.getByRole('combobox', { name: tr('templates.template', {}, lang) });
          await expect(select).toBeVisible();
          await expect(select.locator('option').nth(1)).toBeAttached(); // the list is loaded
          const values = await select.locator('option').evaluateAll((os) => os.map((o) => (o as HTMLOptionElement).value));
          if (values.includes(tplId)) await select.selectOption(tplId); // what the owner did
          expect(values.filter((v) => services.some((x) => x.id === v)), 'no service template offered for apply').toEqual([]);
          // the one-line hint to the bind section
          await expect(dlg.getByTestId('apply-service-hint')).toContainText(tr('infra.f0.bind.add', {}, lang));
          await expect(dlg).toBeVisible();
          await expect(page.getByTestId('menu-button')).toBeVisible();
          await expect(page.getByTestId('app-error')).toHaveCount(0);
          expect(errors).toEqual([]);
        } finally {
          await restoreAccount(page, account);
        }
      });
    }
  }
}
