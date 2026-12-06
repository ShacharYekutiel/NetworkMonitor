// [infra-S1] i17 — VMware dependency mode and host-maintenance follow windows in the UI (architecture § IT.6.13
// S1-Q2; api.md § [infra-S1] Type changes `Dependency` / `EffectiveDependency` / `MaintenanceWindow.infra_follow`;
// data-model § `dependency_mode = 'infra'`, § Host maintenance mode = maintenance window; IT.6.12-7 answer:
// follow windows are labelled, never edited, ended early by a delete that says it will not re-open).
//
// Real backend + vcsim (tests/sim/vcsim, saved model 8.0.3 behind the read-only privilege shim; skipped without
// the vcsim binary): a vCenter device bound to `vmware_vcenter`, its hosts confirmed as devices, two VMs of the
// cluster promoted. Then, in he / en at 1280 / 390:
// - the promoted VM's device page shows its parent as the host device "(current host from vCenter)"; its
//   dependency editor has the "Infrastructure" mode selected with the hint; a group editor offers it;
// - a host enters maintenance mode in vCenter → the Maintenance page lists a window labelled "Opened by VMware
//   maintenance follow" with the reason line, no enable switch and no edit button; the VM on that host is in
//   maintenance and has its own device-scoped "Maintenance … started" event (what its availability report rows
//   are computed from); deleting the window asks with the "will not be opened again" text and it is not
//   re-opened while the host stays in maintenance;
// - with the feature OFF the stored "Infrastructure" mode stays visible with the "virtualization is off" note
//   and a group editor no longer offers it.
// Restores every toggle / setting it changes; leaves the vCenter and its devices to the throw-away E2E database.
import { expect, test, type Browser, type Page } from '@playwright/test';
import { spawn, spawnSync, type ChildProcess } from 'node:child_process';
import { randomBytes } from 'node:crypto';
import { join } from 'node:path';
import { ADMIN, Api, BASE_URL, apiAs, defaultGroupId, loginViaApi, uid } from '../lib/helpers';
import { publicFeatures, restoreAccount, saveAccount, setFeatures, setLook, tr, type AccountState } from '../lib/dash';

test.describe.configure({ mode: 'serial' });

type Lang = 'en' | 'he';
const COMBOS: [Lang, number][] = [['en', 1280], ['he', 390], ['he', 1280], ['en', 390]];
const ROOT = join(__dirname, '..', '..', '..');
const VCSIM = join(ROOT, 'tests', 'sim', 'vcsim');
const PY = process.env.PY ?? join(ROOT, 'backend', '.venv', 'bin', 'python');
// the simulator login of this run: test-only, generated here, never stored or printed
const SIM_USER = 'qa-i17';
const SIM_PASSWORD = `qa-${randomBytes(9).toString('hex')}`;

let admin: Api;
let sim: ChildProcess | null = null;
let ready: any = null;
let was: Record<string, unknown> = {};
let state: AccountState | null = null;
const lab = { vc: 0, binding: 0, hostGroup: 0, vmGroup: 0, vms: [] as { id: number; device: number; name: string }[], host: { name: '', device: 0 } };

function vim(action: string, ...args: string[]): void {
  // the password goes on stdin, never on a command line
  const r = spawnSync(PY, [join(VCSIM, 'vimctl.py'), JSON.stringify(ready), action, ...args, '--user', SIM_USER, '--password-stdin'], {
    encoding: 'utf8',
    input: `${SIM_PASSWORD}\n`,
  });
  expect(r.status, `vimctl ${action} ${args.join(' ')}: ${r.stdout} ${r.stderr}`).toBe(0);
}

async function startSim(): Promise<any> {
  sim = spawn(PY, [join(VCSIM, 'vcsimctl.py'), 'run', '--version', '8.0.3', '--shim', 'read_only', '--username', SIM_USER, '--password-stdin'], {
    stdio: ['pipe', 'pipe', 'pipe'],
  });
  sim.stdin!.end(`${SIM_PASSWORD}\n`);
  let err = '';
  sim.stderr!.on('data', (d) => (err += String(d)));
  return new Promise((resolve, reject) => {
    let buf = '';
    const t = setTimeout(() => reject(new Error(`vcsim did not start: ${err}`)), 60_000);
    sim!.on('exit', (code) => {
      clearTimeout(t);
      reject(new Error(`vcsim exited (${code}): ${err}`));
    });
    sim!.stdout!.on('data', (d) => {
      buf += String(d);
      const m = /^READY (\{.*\})$/m.exec(buf);
      if (m) {
        clearTimeout(t);
        resolve(JSON.parse(m[1]));
      }
    });
  });
}

const vcsimAvailable = (): boolean =>
  !!process.env.VCSIM_BIN || spawnSync('bash', [join(VCSIM, 'fetch.sh'), '--print-path']).status === 0;

test.beforeAll(async () => {
  test.setTimeout(300_000);
  test.skip(!vcsimAvailable(), 'vcsim binary not found: run tests/sim/vcsim/fetch.sh (govmomi v0.56.2) or set VCSIM_BIN');
  admin = await apiAs();
  const f = await publicFeatures(admin);
  test.skip(!('infra_virtualization' in f), 'the backend does not register infra_virtualization');
  const s = await admin.get('/api/settings');
  was = {
    infra_virtualization: !!f.infra_virtualization,
    infra_sessions_per_target: s.infra_sessions_per_target,
  };
  ready = await startSim();
  await setFeatures(admin, { infra_virtualization: true });

  // the vCenter: a service device with its vsphere credential (CA of this simulator run), bound
  const root = await defaultGroupId(admin);
  const g = await admin.post('/api/groups', { name: uid('qa-i17-vms'), parent_id: root });
  lab.vmGroup = g.id;
  lab.hostGroup = (await admin.post('/api/groups', { name: uid('qa-i17-esxi'), parent_id: root })).id;
  // `localhost`: every vcsim host reports 127.0.0.1 as its management address
  const vc = await admin.post('/api/devices', { group_id: g.id, name: uid('qa-i17-vcenter'), host: 'localhost', auto_sensors: [], infra_kind: 'service' });
  lab.vc = vc.id;
  const { readFileSync } = await import('node:fs');
  await admin.put(`/api/devices/${vc.id}/node-credentials/vsphere`, {
    credentials: { username: SIM_USER, password: SIM_PASSWORD, port: ready.port, verify_tls: true, ca_pem: readFileSync(ready.ca_file, 'ascii') },
  });
  const b = await admin.post(`/api/devices/${vc.id}/bindings`, { template_id: 'vmware_vcenter', dry_run: false });
  lab.binding = b.id;
  // the first collection reads the inventory (run at once on bind)
  let seen: unknown = null;
  await expect
    .poll(
      async () => {
        // the source exists with the binding: an empty stale page until the first collection (30674cd, e623eb1)
        const r = await admin.get(`/api/infra/objects?type=host&binding_id=${lab.binding}&limit=10`);
        seen = {
          hosts: r.items.length,
          stale: r.stale,
          collection: (await admin.get(`/api/devices/${vc.id}/infra/collection`)).items,
          binding: ((await admin.get(`/api/devices/${vc.id}/bindings`)).items ?? []).find((x: any) => x.id === lab.binding),
          load: await admin.get('/api/infra/load').catch((e) => String(e)),
          vcenters: await admin.get('/api/infra/vsphere').catch((e) => String(e)),
        };
        return r.items.length;
      },
      { timeout: 120_000, intervals: [2000] },
    )
    .toBe(4)
    .catch((e) => {
      throw new Error(`${e.message}\nthe vCenter's first collection: ${JSON.stringify(seen)}`);
    });
  await admin.post(`/api/infra/vsphere/${lab.binding}/hosts/confirm`, { group_id: lab.hostGroup });
  const vms = (await admin.get(`/api/infra/objects?binding_id=${lab.binding}&limit=25`)).items.filter((o: any) => o.name.startsWith('DC0_C0_'));
  expect(vms).toHaveLength(2);
  const p = await admin.post('/api/infra/objects/promote', { object_ids: vms.map((o: any) => o.id), group_id: lab.vmGroup, templates: [], add_ping: false, dry_run: false });
  lab.vms = p.created.map((c: any) => ({ id: c.object_id, device: c.device_id, name: c.name }));
  // runs_on follows once the host devices exist: wait until both VMs resolve their parent through vCenter
  for (const v of lab.vms)
    await expect
      .poll(async () => (await admin.get(`/api/devices/${v.device}`)).effective_dependency?.source ?? null, { timeout: 90_000, intervals: [2000], message: `${v.name}: infra parent` })
      .toBe('infra');
  const o = await admin.get(`/api/infra/objects/${lab.vms[0].id}`);
  lab.host = { name: o.host.name, device: o.host.device_id };
  expect(lab.host.device, 'the VM host is a device').toBeGreaterThan(0);
});

test.afterAll(async ({ browser }) => {
  if (ready && lab.host.name) {
    try {
      vim('maint-exit', lab.host.name);
    } catch {
      /* best effort */
    }
  }
  if (admin) {
    await admin.put('/api/settings', { infra_sessions_per_target: was.infra_sessions_per_target ?? 1 }).catch(() => undefined);
    await setFeatures(admin, { infra_virtualization: !!was.infra_virtualization }).catch(() => undefined);
  }
  if (state) {
    const ctx = await browser.newContext({ baseURL: BASE_URL });
    const p = await ctx.newPage();
    await loginViaApi(p, ADMIN, '/', { keepPrefs: true });
    await restoreAccount(p, state);
    await ctx.close();
  }
  sim?.kill('SIGTERM');
});

async function open(browser: Browser, lang: Lang, width: number): Promise<{ page: Page; errors: string[] }> {
  const ctx = await browser.newContext({ baseURL: BASE_URL, viewport: { width, height: 900 } });
  const page = await ctx.newPage();
  const errors: string[] = [];
  page.on('pageerror', (e) => errors.push(e.message));
  await loginViaApi(page, ADMIN, '/', { keepPrefs: true });
  if (!state) state = await saveAccount(page);
  await setLook(page, lang, 'light');
  return { page, errors };
}

async function editDialog(page: Page, path: string, lang: Lang) {
  await page.goto(path);
  await expect(page.locator('main h1')).toBeVisible();
  await page.locator('main').getByRole('button', { name: tr('common.edit', {}, lang), exact: true }).first().click();
  const dlg = page.getByRole('dialog');
  await expect(dlg).toBeVisible();
  return dlg;
}

// ------------------------------------------------------------------------------------------------ ON
for (const [lang, width] of COMBOS) {
  test(`dependency: VM parent "current host from vCenter", editors offer Infrastructure — ${lang}, ${width} px`, async ({ browser }) => {
    const { page, errors } = await open(browser, lang, width);
    const vm = lab.vms[0];
    await page.goto(`/devices/${vm.device}`);
    const parent = page.locator('main p').filter({ hasText: tr('dependency.parent', {}, lang) });
    await expect(parent).toContainText(tr('infra.s1.dep.effective', {}, lang));
    await expect(parent.getByRole('link')).toHaveAttribute('href', `/devices/${lab.host.device}`);
    // the VM's own editor: Infrastructure selected, with its hint
    const dlg = await editDialog(page, `/devices/${vm.device}`, lang);
    const radios = dlg.locator('input[name="dep-mode-device"]');
    await expect(radios).toHaveCount(4);
    const infra = dlg.locator('label').filter({ hasText: tr('infra.s1.dep.mode', {}, lang) });
    await expect(infra.locator('input')).toBeChecked();
    await expect(infra).not.toContainText(tr('infra.s1.dep.offNote', {}, lang));
    await expect(dlg.getByTestId('dep-infra-hint')).toHaveText(tr('infra.s1.dep.hint', {}, lang));
    await page.keyboard.press('Escape');
    // a group editor offers the mode (not selected)
    const g = await editDialog(page, `/groups/${lab.vmGroup}`, lang);
    await expect(g.locator('input[name="dep-mode-group"]')).toHaveCount(4);
    await expect(g.locator('label').filter({ hasText: tr('infra.s1.dep.mode', {}, lang) }).locator('input')).not.toBeChecked();
    await page.keyboard.press('Escape');
    expect(errors).toEqual([]);
    await page.context().close();
  });
}

// ------------------------------------------------------------------------------------------------ follow window
test('host enters maintenance mode in vCenter → one follow window; the VM on it is covered', async () => {
  test.setTimeout(240_000);
  vim('maint-enter', lab.host.name);
  // vcsim does not notify maintenance mode changes (tests/sim/vcsim/README.md): a reconnect makes the collector
  // read the inventory in full — changing the sessions-per-target limit closes the open sessions
  await admin.put('/api/settings', { infra_sessions_per_target: 2 });
  await expect
    .poll(async () => (await admin.get('/api/maintenance-windows')).items.filter((w: any) => w.infra_follow === 'host').length, { timeout: 180_000, intervals: [3000] })
    .toBe(1);
  const w = (await admin.get('/api/maintenance-windows')).items.find((x: any) => x.infra_follow === 'host');
  expect(w.device_id).toBe(lab.host.device);
  expect(w.active_now).toBe(true);
  // the VM on that host: in maintenance, with its own device-scoped event (its report rows read those)
  await expect.poll(async () => (await admin.get(`/api/devices/${lab.vms[0].device}`)).in_maintenance, { timeout: 30_000 }).toBe(true);
  await expect
    .poll(async () => {
      const ev = await admin.get(`/api/events?device_id=${lab.vms[0].device}&kind=maintenance&page_size=20`);
      return ev.items.some((e: any) => e.message.includes(w.name) && /started/i.test(e.message));
    }, { timeout: 30_000 })
    .toBe(true);
});

for (const [lang, width] of COMBOS) {
  test(`maintenance page: follow window labelled, reason line, no switch / edit — ${lang}, ${width} px`, async ({ browser }) => {
    const { page, errors } = await open(browser, lang, width);
    await page.goto('/maintenance');
    const row = page.locator('main li').filter({ has: page.getByTestId('mw-infra-follow') });
    await expect(row).toHaveCount(1);
    await expect(row.getByTestId('mw-infra-follow')).toHaveText(tr('infra.s1.mw.label', {}, lang));
    await expect(row.getByTestId('mw-infra-follow')).toHaveAttribute('title', tr('infra.s1.mw.noEdit', {}, lang));
    await expect(row.getByTestId('mw-infra-follow-reason')).toHaveText(tr('infra.s1.mw.reason', {}, lang));
    await expect(row.getByRole('switch')).toHaveCount(0);
    await expect(row.getByRole('button', { name: tr('common.edit', {}, lang), exact: true })).toHaveCount(0);
    await expect(row.getByRole('button', { name: tr('common.delete', {}, lang), exact: true })).toBeVisible();
    // the expanded detail repeats the reason
    await row.getByRole('button', { name: tr('maintenance.occurrences', {}, lang) }).click();
    await expect(page.getByTestId('mw-infra-follow-reason-detail')).toBeVisible();
    expect(errors).toEqual([]);
    await page.context().close();
  });
}

test('delete ends the follow window early with the "will not be opened again" confirmation; not re-opened', async ({ browser }) => {
  test.setTimeout(180_000);
  const { page, errors } = await open(browser, 'en', 1280);
  const w = (await admin.get('/api/maintenance-windows')).items.find((x: any) => x.infra_follow === 'host');
  await page.goto('/maintenance');
  const row = page.locator('main li').filter({ has: page.getByTestId('mw-infra-follow') });
  await row.getByRole('button', { name: tr('common.delete'), exact: true }).click();
  const dlg = page.getByRole('dialog');
  await expect(dlg).toContainText(tr('infra.s1.mw.deleteTitle'));
  await expect(dlg).toContainText(tr('infra.s1.mw.deleteBody', { name: w.name }));
  await dlg.getByRole('button', { name: tr('common.delete'), exact: true }).click();
  await expect(page.getByTestId('mw-infra-follow')).toHaveCount(0);
  // the host is still in maintenance: no new follow window for this maintenance period (several collections)
  await page.waitForTimeout(45_000);
  expect((await admin.get('/api/maintenance-windows')).items.filter((x: any) => x.infra_follow === 'host')).toEqual([]);
  expect(errors).toEqual([]);
  await page.context().close();
});

// ------------------------------------------------------------------------------------------------ OFF
for (const [lang, width] of [['en', 1280], ['he', 390]] as const) {
  test(`feature OFF: stored Infrastructure mode shown with the "off" note; groups no longer offer it — ${lang}, ${width} px`, async ({ browser }) => {
    await setFeatures(admin, { infra_virtualization: false });
    try {
      const { page, errors } = await open(browser, lang, width);
      const dlg = await editDialog(page, `/devices/${lab.vms[1].device}`, lang);
      const infra = dlg.locator('label').filter({ hasText: tr('infra.s1.dep.mode', {}, lang) });
      await expect(infra.locator('input')).toBeChecked();
      await expect(infra).toContainText(tr('infra.s1.dep.offNote', {}, lang));
      await page.keyboard.press('Escape');
      const g = await editDialog(page, `/groups/${lab.vmGroup}`, lang);
      await expect(g.locator('input[name="dep-mode-group"]')).toHaveCount(3);
      await expect(g).not.toContainText(tr('infra.s1.dep.mode', {}, lang));
      await page.keyboard.press('Escape');
      // OFF: resolves as no parent (data-model "OFF is today")
      expect((await admin.get(`/api/devices/${lab.vms[1].device}`)).effective_dependency?.source ?? null).not.toBe('infra');
      expect(errors).toEqual([]);
      await page.context().close();
    } finally {
      await setFeatures(admin, { infra_virtualization: true });
    }
  });
}
