// [1.11 stage E] Server and hardware collectors (docs/design-1.11.md §13, api.md § [1.11 stage E]): the four collector
// switches nested under "Server and hardware collectors" (disabled while it is OFF); with them ON, an IPMI connection
// profile is created in the UI (every field with its (i), password write-only, never in an answer), a BMC device form
// offers the IPMI section and a hypervisor the WinRM one; the templates are listed only while ON; OFF again: the
// ipmi kind is refused and the forms are as before. No device is contacted (reserved documentation addresses).
import { expect, test } from '@playwright/test';
import { apiAs, createDevice, defaultGroupId, loginViaApi, uid, type Api } from '../lib/helpers';
import { raw } from '../lib/lab';
import { setFeatures, setLook } from '../lib/dash';

test.describe.configure({ mode: 'serial' });

const SWITCHES = ['server_collectors', 'hyperv', 'linux_ssh', 'redfish', 'ipmi'] as const;
const CHILDREN = SWITCHES.slice(1);
const SECRET = 'qa-e-Ipmi-pw-1';
let admin: Api;
const D: Record<string, number> = {};
let profileName = '';

const allOff = () => Object.fromEntries(SWITCHES.map((s) => [s, false]));
const allOn = () => Object.fromEntries(SWITCHES.map((s) => [s, true]));

test.beforeAll(async () => {
  admin = await apiAs();
  await setFeatures(admin, allOff());
  const g = await defaultGroupId(admin);
  const t = uid('e');
  for (const [n, kind, host] of [['bmc', 'bmc', '192.0.2.61'], ['hv', 'hypervisor', '192.0.2.62']] as const) {
    const d = await createDevice(admin, { group_id: g, name: `e-${n}-${t}`, host, auto_sensors: [] });
    await admin.patch(`/api/devices/${d.id}`, { infra_kind: kind });
    D[n] = d.id;
  }
});

test.afterAll(async () => {
  const list = await admin.get(`/api/connection-profiles?page_size=1000`);
  for (const p of list.items.filter((x: any) => x.name === profileName)) await admin.del(`/api/connection-profiles/${p.id}`);
  for (const id of Object.values(D)) await admin.del(`/api/devices/${id}`);
  await setFeatures(admin, allOff());
});

test('API: every switch OFF; templates not listed; ipmi kind refused (409 with both features)', async () => {
  const pub = (await admin.get('/api/settings/public')).features;
  for (const s of SWITCHES) expect(pub[s], s).toBe(false);
  const ids = ((await admin.get('/api/device-templates')).items as any[]).map((t) => t.id);
  for (const id of ['hyperv_host', 'linux_server', 'redfish_bmc', 'ipmi_bmc']) expect(ids).not.toContain(id);
  const r = await raw(admin, 'POST', '/api/connection-profiles', {
    kind: 'ipmi', name: `e-ipmi-${uid('e')}`, credentials: { username: 'monitor', password: SECRET },
  });
  expect(r.status).toBe(409);
});

test('Features: the four collector switches sit under their parent, disabled while it is OFF (en / he)', async ({ page }) => {
  await loginViaApi(page);
  for (const lang of ['en', 'he'] as const) {
    await setLook(page, lang, 'light');
    await page.goto('/settings?tab=features');
    const sec = page.getByTestId('infra-features');
    await expect(sec.locator('[data-feature="server_collectors"]').getByRole('switch')).toBeEnabled();
    for (const c of CHILDREN) {
      const row = sec.locator(`[data-feature="${c}"]`);
      await expect(row).toHaveAttribute('data-parent', 'server_collectors');
      await expect(row.getByRole('switch')).toBeDisabled();
      await expect(row.getByRole('switch')).toHaveAttribute('aria-checked', 'false');
    }
  }
  await setLook(page, 'en', 'light');
});

test('ON: an IPMI profile in the UI, password write-only; BMC offers IPMI, hypervisor WinRM; templates listed', async ({ page }) => {
  await setFeatures(admin, allOn());
  const ids = ((await admin.get('/api/device-templates')).items as any[]).map((t) => t.id);
  for (const id of ['hyperv_host', 'linux_server', 'redfish_bmc', 'ipmi_bmc']) expect(ids).toContain(id);
  await loginViaApi(page);
  await setLook(page, 'en', 'light');
  await page.goto('/settings?tab=connectionProfiles');
  await page.getByRole('button', { name: 'Add profile' }).first().click();
  const dlg = page.locator('[role=dialog]').first();
  await dlg.getByTestId('profile-kind').getByText('IPMI', { exact: true }).click();
  const fields = dlg.getByTestId('ipmi-fields');
  await expect(fields).toBeVisible();
  await expect(dlg.getByTestId('ipmi-weak')).toBeVisible();
  // every IPMI field has its (i)
  for (const label of ['User name', 'Password', 'Port', 'Cipher suite'])
    await expect(fields.getByRole('button', { name: new RegExp(label) })).toHaveCount(1);
  expect(await dlg.getByTestId('ipmi-cipher').locator('option').evaluateAll((o) => o.map((x) => (x as HTMLOptionElement).value))).toEqual(['17', '12', '8', '3']);
  profileName = `e-ipmi-${uid('e')}`;
  await dlg.getByRole('textbox', { name: 'Name' }).first().fill(profileName);
  await dlg.getByTestId('ipmi-username').fill('monitor');
  await dlg.getByTestId('ipmi-password').fill(SECRET);
  await dlg.getByRole('button', { name: 'Save' }).click();
  await expect(dlg).toBeHidden();
  const list = await admin.get(`/api/connection-profiles?kind=ipmi&page_size=1000`);
  const p = list.items.find((x: any) => x.name === profileName);
  expect(p.credentials).toMatchObject({ username: 'monitor', password: null, password_set: true, port: 623, cipher_suite: 17 });
  expect(JSON.stringify(list)).not.toContain(SECRET);
  expect(JSON.stringify(await admin.get(`/api/connection-profiles/${p.id}`))).not.toContain(SECRET);

  await page.goto(`/devices/${D.bmc}`);
  await page.getByRole('button', { name: 'Edit', exact: true }).first().click();
  await expect(page.getByTestId('ipmi-section')).toBeVisible();
  await expect(page.getByTestId('winrm-section')).toHaveCount(0);
  await page.keyboard.press('Escape');
  await page.goto(`/devices/${D.hv}`);
  await page.getByRole('button', { name: 'Edit', exact: true }).first().click();
  await expect(page.getByTestId('winrm-section')).toBeVisible();
  await expect(page.getByTestId('vsphere-section')).toBeVisible();
  await expect(page.getByTestId('ipmi-section')).toHaveCount(0);
});

test('OFF again: the ipmi kind is not offered, the stored profile is still listed and deletable; forms as before', async ({ page }) => {
  await setFeatures(admin, { server_collectors: false });
  const pub = (await admin.get('/api/settings/public')).features;
  for (const c of CHILDREN) expect(pub[c], `${c} reads OFF while the parent is OFF`).toBe(false);
  const r = await raw(admin, 'POST', '/api/connection-profiles/test', {
    kind: 'ipmi', host: '192.0.2.61', credentials: { username: 'monitor', password: SECRET },
  });
  expect(r.status).toBe(409);
  const stored = (await admin.get('/api/connection-profiles?page_size=1000')).items.find((x: any) => x.name === profileName);
  expect(stored?.kind, 'the stored ipmi profile is still listed').toBe('ipmi');
  expect(stored.credentials.password).toBeNull();
  await admin.del(`/api/connection-profiles/${stored.id}`); // and deletable
  await loginViaApi(page);
  await setLook(page, 'en', 'light');
  await page.goto(`/devices/${D.bmc}`);
  await page.getByRole('button', { name: 'Edit', exact: true }).first().click();
  await expect(page.locator('[role=dialog]').first()).toBeVisible();
  await expect(page.getByTestId('ipmi-section')).toHaveCount(0);
  await page.keyboard.press('Escape');
  await page.goto(`/devices/${D.hv}`);
  await page.getByRole('button', { name: 'Edit', exact: true }).first().click();
  await expect(page.locator('[role=dialog]').first()).toBeVisible();
  await expect(page.getByTestId('winrm-section')).toHaveCount(0);
});
