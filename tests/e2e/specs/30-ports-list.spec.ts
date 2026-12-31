import { expect, test, type Page } from '@playwright/test';
import { Api, apiAs, loginViaApi, setPrefs, getPrefs } from '../lib/helpers';
import { T, ensurePortLab, openPorts, shot2b2, type PortLab } from '../lib/lab2b2';

// [2b-2] (c) Port list (architecture.md §11.5): default columns, sticky Port column, "Physical ports only",
// one filter across all texts + MACs in any notation + IP/hostname/vendor/neighbour/alias, column chooser
// persisted in the account (`ports.columns`; before: localStorage) across a reload, row click -> modal.
// default mode: a failure does not hide the results of the later tests (state is re-derived per test)
test.describe.configure({ mode: 'default' });

let api: Api;
let lab: PortLab;

test.beforeAll(async () => {
  api = await apiAs();
  lab = await ensurePortLab(api);
});

const list = (page: Page) => page.getByTestId('port-list');
const bodyRows = (page: Page) => list(page).locator('tbody tr');
const firstCells = async (page: Page) => (await list(page).locator('tbody tr td:first-child button').allInnerTexts()).map((s) => s.trim());
async function expectFilter(page: Page, q: string, want: string[]): Promise<void> {
  await list(page).getByRole('searchbox', { name: T('ports.filter') }).fill(q);
  await expect.poll(() => firstCells(page), { message: `filter "${q}"` }).toEqual(want);
}

test('default columns, physical-only toggle, connected texts', async ({ page }) => {
  await loginViaApi(page);
  await setPrefs(page, { 'ports.columns': null }); // [prefs] the choice is in the account
  await openPorts(page, lab.aos.id, 'list');
  const heads = (await list(page).locator('thead th').allInnerTexts()).map((s) => s.trim().toLowerCase());
  // [1.3] the "Connected" default column became "IP" + "Name / neighbor" (api.md [1.3] Ports, architecture § 14.4);
  // [1.7.0] "Important" (port importance) follows Status
  expect(heads).toEqual(['port', 'status', 'important', 'connIp', 'connName', 'vlan', 'mode', 'speed', 'poe', 'rxtx'].map((c) => T(`ports.col.${c}`).toLowerCase()));
  // physical + lag by default: 1-10 + Trk1, not DEFAULT_VLAN
  expect(await firstCells(page)).toEqual(['1', '2', '3', '4', '5', '6', '7', '8', '9', '10', 'Trk1']);
  await list(page).getByRole('checkbox', { name: T('ports.physicalOnly') }).uncheck();
  expect(await firstCells(page)).toContain('DEFAULT_VLAN');
  await list(page).getByRole('checkbox', { name: T('ports.physicalOnly') }).check();
  const row = (name: string) => bodyRows(page).filter({ has: page.locator('td:first-child button', { hasText: new RegExp(`^\\s*${name}\\s*$`) }) }).first();
  await expect(row('9')).toContainText(T('ports.macCount', { count: 7 })); // uplink: "7 MACs"
  await expect(row('10')).toContainText(lab.cw.name); // neighbour name linked to its device
  await expect(row('10').getByRole('link', { name: lab.cw.name })).toHaveAttribute('href', `/devices/${lab.cw.id}`);
  await expect(row('2')).toContainText('phone-12.lan'); // first_mac: hostname first
  await expect(row('2')).toContainText('+1');
  await expect(row('7')).toContainText('10.0.0.17'); // no hostname -> IP
  await expect(row('7')).toContainText('10'); // VLAN (PVID)
  await expect(row('1')).toContainText(T('ports.poeOnClass', { cls: 3 }));
  await expect(row('9')).toContainText(T('ports.mode.trunk'));
  await expect(row('5')).toContainText(T('ports.state.admin_down'));
  await shot2b2(page, 'port-list-en');
});

test('sticky Port column stays visible while the table scrolls horizontally', async ({ page }) => {
  await page.setViewportSize({ width: 480, height: 800 });
  await loginViaApi(page);
  await openPorts(page, lab.aos.id, 'list');
  const th = list(page).locator('thead th').first();
  expect(await th.evaluate((e) => getComputedStyle(e).position)).toBe('sticky');
  const scroller = page.getByTestId('port-list-scroll');
  const canScroll = await scroller.evaluate((e) => e.scrollWidth > e.clientWidth);
  expect(canScroll, 'list wider than the card at 480 px').toBe(true);
  const cell = list(page).locator('tbody tr').first().locator('td').first();
  const x0 = (await cell.boundingBox())!.x;
  await scroller.evaluate((e) => (e.scrollLeft = e.scrollWidth));
  const x1 = (await cell.boundingBox())!.x;
  expect(Math.abs(x1 - x0), 'Port cell did not move').toBeLessThan(2);
  const doc = await page.evaluate(() => [document.documentElement.scrollWidth, document.documentElement.clientWidth]);
  expect(doc[0], 'no page overflow').toBeLessThanOrEqual(doc[1]);
});

test('filter: MAC in 3 notations, prefix, IP, hostname, vendor, neighbour, alias, state text', async ({ page }) => {
  await loginViaApi(page);
  await openPorts(page, lab.aos.id, 'list');
  await expectFilter(page, '0050.5601.0007', ['7']);
  await expectFilter(page, '00-50-56-01-00-07', ['7']);
  await expectFilter(page, '005056010007', ['7']);
  await expectFilter(page, '00:50:56:01:00:01', ['1']);
  await expectFilter(page, '10.0.0.12', ['2']);
  await expectFilter(page, 'PHONE-12', ['2']);
  await expectFilter(page, 'cisco', ['2']);
  await expectFilter(page, lab.cw.name, ['10']);
  await expectFilter(page, 'reception', ['1']); // alias + hostname
  await expectFilter(page, 'zzz-no-such-port', []);
  await expect(list(page)).toContainText(T('ports.noMatch'));
  await expectFilter(page, '', ['1', '2', '3', '4', '5', '6', '7', '8', '9', '10', 'Trk1']);
});

test('column chooser: Alias + IP + Vendor persist after a reload (account)', async ({ page }) => {
  await loginViaApi(page);
  await setPrefs(page, { 'ports.columns': null });
  await openPorts(page, lab.aos.id, 'list');
  await list(page).getByRole('button', { name: T('ports.columns') }).click();
  const chooser = page.getByTestId('column-chooser');
  // [1.3] the connected-IP column is labelled "Connected IP", distinct from the 2b-2 "IP" column
  for (const c of ['alias', 'vendor']) await chooser.getByRole('checkbox', { name: T(`ports.col.${c}`) }).check();
  await chooser.getByRole('checkbox', { name: T('ports.col.ip'), exact: true }).check();
  await chooser.getByRole('checkbox', { name: T('ports.col.rxtx') }).uncheck();
  await page.keyboard.press('Escape');
  // headers are CSS upper-case: compare case-insensitively
  const heads = async () => (await list(page).locator('thead th').allInnerTexts()).map((s) => s.trim().toLowerCase());
  const H = (c: string) => T(`ports.col.${c}`).toLowerCase();
  expect(await heads()).toEqual(expect.arrayContaining([H('alias'), H('ip'), H('vendor')]));
  expect(await heads()).not.toContain(H('rxtx'));
  // [prefs] saved in the account (debounced, 300 ms): under load the four changes can reach the
  // server in more than one save, so wait for the last one (all three shown, rxtx hidden)
  const shown = async () => ((await getPrefs(page))['ports.columns'] as { shown?: string[] } | undefined)?.shown ?? [];
  await expect
    .poll(async () => {
      const s = await shown();
      return ['alias', 'ip', 'vendor'].every((c) => s.includes(c)) && !s.includes('rxtx');
    })
    .toBe(true);
  await page.reload();
  await expect(list(page)).toBeVisible();
  expect(await heads()).toEqual(expect.arrayContaining([H('alias'), H('ip'), H('vendor')]));
  expect(await heads()).not.toContain(H('rxtx'));
  const r1 = bodyRows(page).first();
  await expect(r1).toContainText('Reception PC');
  await expect(r1).toContainText(/VMware/i);
  // a stored choice of unknown columns -> defaults, no crash ([1.3] Port + the default columns incl. IP and
  // Name / neighbor; [1.7.0] + Important: 10 headers)
  await setPrefs(page, { 'ports.columns': { shown: ['oops'], known: ['oops'] } });
  await page.reload();
  await expect(list(page).locator('thead th')).toHaveCount(10);
  // [1.7.0] a choice saved before the Important column existed (1.6.0: it knew every other column) restores
  // exactly, with Important added once; hidden again, it stays hidden after a reload
  const before170 = ['status', 'connected', 'connIp', 'connName', 'vlan', 'mode', 'speed', 'poe', 'rxtx', 'alias', 'duplex', 'mac', 'ip', 'hostname', 'vendor', 'errors', 'lastChange', 'ifIndex', 'kind'];
  await setPrefs(page, { 'ports.columns': { shown: ['alias', 'ip', 'vendor'], known: before170 } });
  await page.reload();
  await expect(list(page).locator('thead th')).toHaveCount(5);
  expect(await heads()).toEqual(['port', 'important', 'alias', 'ip', 'vendor'].map(H));
  await list(page).getByRole('button', { name: T('ports.columns') }).click();
  await page.getByTestId('column-chooser').getByRole('checkbox', { name: T('ports.col.important') }).uncheck();
  await page.keyboard.press('Escape');
  // saved once the account's choice knows the new column (the stored "shown" was already the same list)
  await expect.poll(async () => ((await getPrefs(page))['ports.columns'] as { known?: string[] } | undefined)?.known ?? []).toContain('important');
  expect(((await getPrefs(page))['ports.columns'] as { shown: string[] }).shown).toEqual(['alias', 'ip', 'vendor']);
  await page.reload();
  await expect(list(page).locator('thead th')).toHaveCount(4);
  expect(await heads()).toEqual(['port', 'alias', 'ip', 'vendor'].map(H));
  await setPrefs(page, { 'ports.columns': null });
});

test('row click opens the modal; view toggle keeps ?view=list', async ({ page }) => {
  await loginViaApi(page);
  await openPorts(page, lab.aos.id, 'list');
  await bodyRows(page).nth(6).locator('td').nth(2).click(); // port 7, Connected cell
  await expect(page.getByTestId('port-modal')).toBeVisible();
  await expect(page).toHaveURL(/view=list.*port=7|port=7.*view=list/);
  await page.keyboard.press('Escape');
  await page.getByRole('tab', { name: T('ports.view.faceplate') }).click();
  await expect(page.getByTestId('faceplate')).toBeVisible();
  await page.getByRole('tab', { name: T('ports.view.list') }).click();
  await expect(page).toHaveURL(/view=list/);
});
