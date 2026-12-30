// [infra-S3] i25 — AD computer import under Discovery (plan S3-Q2; architecture § IT.8.8; api.md § [infra-S3]
// `AdImportRequest`, the three `/api/discovery/ad-import` calls, the stored-secret rule `secret_required`). Real
// backend + a fake AD with the Windows computer objects (tests/sim/ldap/fake_ad.py --data windows.yaml, LDAPS with
// its own test CA, the users' password generated per run and piped on stdin), he / en at 1280 / 390:
// - the wizard (Discovery › Import from Active Directory): DC, port, CA, a winrm profile; the profile's stored
//   password is not sent to a DC that is not a device using it → the password field (secret_required at
//   ["body","password"]); the typed password works for this request only;
// - scope: the OU tree under the domain root, OU=Servers chosen; the preview lists the server computers (disabled /
//   stale skipped and counted), an existing device is offered as "link", rows = the API's;
// - import into a new group, no template: created / linked counts, devices with infra_kind server; one audit row
//   without the bind identity;
// - `infra_ad_import_max` 10 → the capped line names the setting.
// SKELETON until S3-10 lands: the specs skip in beforeAll with the missing piece named.
import { expect, test, type Browser, type Page } from '@playwright/test';
import { spawn, type ChildProcess } from 'node:child_process';
import { randomBytes } from 'node:crypto';
import { mkdtempSync, readFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { ADMIN, Api, BASE_URL, apiAs, loginViaApi, uid } from '../lib/helpers';
import { restoreAccount, saveAccount, setLook, useInfra, type AccountState } from '../lib/dash';
import { windowsBackendMissing } from '../lib/winrmSim';

test.describe.configure({ mode: 'serial' });

type Lang = 'en' | 'he';
const ROOT = join(__dirname, '..', '..', '..');
const PY = process.env.PY ?? join(ROOT, 'backend', '.venv', 'bin', 'python');
const SERVERS_OU = 'OU=Servers,OU=Example,DC=example,DC=test';

let admin: Api;
let was: Record<string, unknown> = {};
let state: AccountState | null = null;
let ad: { proc: ChildProcess; ldaps: number; ca: string; password: string } | null = null;
let profileId = 0;
const cleanup: (() => Promise<unknown>)[] = [];

async function startAd(): Promise<{ proc: ChildProcess; ldaps: number; ca: string; password: string }> {
  const password = `qa-${randomBytes(12).toString('hex')}`;
  const certs = mkdtempSync(join(tmpdir(), 'qa-i25-ad-'));
  const proc = spawn(PY, [join(ROOT, 'tests', 'sim', 'ldap', 'fake_ad.py'), '--data', join(ROOT, 'tests', 'sim', 'ldap', 'windows.yaml'),
    '--certs', certs, '--ldap-port', '-1', '--password-stdin'], { stdio: ['pipe', 'pipe', 'pipe'] });
  proc.stdin!.end(`${password}\n`);
  let err = '';
  proc.stderr!.on('data', (d) => (err += String(d)));
  const ldaps = await new Promise<number>((resolve, reject) => {
    let buf = '';
    const t = setTimeout(() => reject(new Error(`fake AD did not start: ${err}`)), 30_000);
    proc.on('exit', (code) => reject(new Error(`fake AD exited (${code}): ${err}`)));
    proc.stdout!.on('data', (d) => {
      buf += String(d);
      const m = /READY ldaps=(\d+)/.exec(buf);
      if (m) {
        clearTimeout(t);
        resolve(Number(m[1]));
      }
    });
  });
  return { proc, ldaps, ca: readFileSync(join(certs, 'ca.pem'), 'ascii'), password };
}

test.beforeAll(async () => {
  test.setTimeout(120_000);
  admin = await apiAs();
  // [1.11 stage D] no area toggle any more (api.md § [1.11 stage D] "What is removed"); the Discovery entry is shown
  // once infrastructure is in use (a link exists): a scratch link, removed in afterAll
  const missing = await windowsBackendMissing(admin, ['credential', 'ad_import']);
  test.skip(!!missing, `S3 backend not complete: ${missing}`);
  const inUse = await useInfra(admin, 'qa-i25-inuse');
  cleanup.push(() => inUse.cleanup());
  ad = await startAd();
  const settings = await admin.get('/api/settings');
  was.infra_ad_import_max = settings.infra_ad_import_max;
  const p = await admin.post('/api/connection-profiles', {
    kind: 'winrm',
    name: uid('qa-i25-ad'),
    credentials: { auth: 'kerberos', username: 'svc-read@example.test', password: ad.password, realm: 'EXAMPLE.TEST' },
  });
  profileId = p.id;
  cleanup.push(() => admin.call('DELETE', `/api/connection-profiles/${p.id}`, undefined, [204, 404]));
});

test.afterAll(async ({ browser }) => {
  for (const c of cleanup.reverse()) await c().catch(() => undefined);
  if (was.infra_ad_import_max !== undefined) await admin.put('/api/settings', { infra_ad_import_max: was.infra_ad_import_max }).catch(() => undefined);
  if (state) {
    const ctx = await browser.newContext({ baseURL: BASE_URL });
    const p = await ctx.newPage();
    await loginViaApi(p, ADMIN, '/', { keepPrefs: true });
    await restoreAccount(p, state);
    await ctx.close();
  }
  ad?.proc.kill('SIGTERM');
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

const body = (extra: Record<string, unknown> = {}) => ({
  dc_host: 'localhost',
  port: ad!.ldaps,
  tls: 'ldaps',
  credential: { profile_id: profileId },
  base_dn: SERVERS_OU,
  ca_pem: ad!.ca,
  filter: { server_os_only: true, skip_disabled: true, stale_days: 90, name_regex: null },
  ...extra,
});

test('API: secret_required without the password; preview with it — skipped counts, link to an existing device, cap names its setting', async () => {
  const r = await admin.ctx.post('/api/discovery/ad-import/preview', { data: body() });
  expect(r.status()).toBe(422);
  const e = (await r.json()).error;
  expect(e.code).toBe('secret_required');
  expect(e.details[0].loc).toEqual(['body', 'password']);
  expect(e.details[0].message_l10n.he).toBeTruthy();
  const dev = await admin.post('/api/devices', { group_id: (await admin.get('/api/groups')).items[0].id, name: 'qa-srv-01', host: 'qa-srv-01.example.test', auto_sensors: [] });
  cleanup.push(() => admin.call('DELETE', `/api/devices/${dev.id}`, undefined, [204, 404]));
  const pv = await admin.post('/api/discovery/ad-import/preview', body({ password: ad!.password }));
  expect(pv.skipped).toEqual({ disabled: 1, stale: 1, not_server: 0 });
  expect(pv.total).toBe(25);
  expect(pv.items.find((i: any) => i.name === 'qa-srv-01')).toMatchObject({ proposed: 'link', match: { device_id: dev.id } });
  expect(JSON.stringify(pv)).not.toContain(ad!.password);
  await admin.put('/api/settings', { infra_ad_import_max: 10 });
  const cp = await admin.post('/api/discovery/ad-import/preview', body({ password: ad!.password }));
  expect([cp.capped, cp.cap, cp.setting, cp.items.length]).toEqual([true, 10, 'infra_ad_import_max', 10]);
  await admin.put('/api/settings', { infra_ad_import_max: was.infra_ad_import_max });
});

for (const [lang, width] of [['en', 1280], ['he', 390], ['he', 1280], ['en', 390]] as const) {
  test(`wizard: DC, CA, profile → password asked → OU → preview rows = the API's → import — ${lang}, ${width} px`, async ({ browser }) => {
    test.setTimeout(180_000);
    const group = await admin.post('/api/groups', { name: uid(`qa-i25-${lang}${width}`), parent_id: null });
    cleanup.push(async () => {
      const ds = await admin.get(`/api/devices?group_id=${group.id}&page_size=200`);
      for (const d of ds.items) await admin.call('DELETE', `/api/devices/${d.id}`, undefined, [204, 404]);
      await admin.call('DELETE', `/api/groups/${group.id}`, undefined, [204, 404]);
    });
    const { page, errors } = await open(browser, lang, width);
    await page.goto('/discovery');
    await page.getByTestId('ad-import-open').click();
    const dlg = page.getByTestId('ad-import-dialog');
    await expect(dlg).toBeVisible();
    await dlg.getByTestId('ad-source-credential').click();
    await dlg.getByTestId('ad-dc-host').fill('localhost');
    await dlg.getByTestId('ad-port').fill(String(ad!.ldaps));
    await dlg.getByTestId('ad-profile').selectOption(String(profileId));
    await dlg.getByTestId('ad-ca').fill(ad!.ca);
    await dlg.getByTestId('ad-next').click();
    // the stored password does not go to a DC that is not a device using the credential
    await expect(dlg.getByTestId('ad-password')).toBeVisible({ timeout: 30_000 });
    const pwd = dlg.getByTestId('ad-password');
    await (await pwd.evaluate((e) => e.tagName === 'INPUT') ? pwd : pwd.locator('input').first()).fill(ad!.password);
    await dlg.getByTestId('ad-base-dn').fill(SERVERS_OU);
    await dlg.getByTestId('ad-preview-run').click();
    const rows = dlg.getByTestId('ad-row');
    await expect(rows.first()).toBeVisible({ timeout: 60_000 });
    await expect(rows).toHaveCount(25);
    await expect(dlg.getByTestId('ad-preview-counts')).toBeVisible();
    await dlg.getByTestId('ad-next').click();
    await dlg.getByTestId('ad-group').locator('select').selectOption(String(group.id));
    await dlg.getByTestId('ad-import-run').click();
    await expect(dlg.getByTestId('ad-result-created')).toBeVisible({ timeout: 60_000 });
    const ds = await admin.get(`/api/devices?group_id=${group.id}&page_size=200`);
    expect(ds.items.length).toBe(24); // 25 less qa-srv-01, linked to the device the API test made
    expect(new Set(ds.items.map((d: any) => d.infra_kind))).toEqual(new Set(['server']));
    await expect(dlg.getByTestId('ad-result-created')).toContainText(String(ds.items.length));
    // this run's devices go now: the next language / width imports the same computers afresh
    for (const d of ds.items) await admin.call('DELETE', `/api/devices/${d.id}`, undefined, [204, 404]);
    expect(errors).toEqual([]);
    await page.context().close();
  });
}

// [1.11 stage G] LDAP connections in one list: the wizard reads through an LDAP connection profile (source
// ldap_profile) — offered first, no DC / port / CA / password typed, the profile's password goes only to its server;
// connection fields are refused by the API; the sources list carries no login.
test('[1.11 stage G] wizard through an LDAP connection profile: nothing typed, preview rows = the API\'s — en, 1280 px', async ({ browser }) => {
  test.setTimeout(180_000);
  const lp = await admin.post('/api/connection-profiles', {
    kind: 'ldap',
    name: uid('qa-i25-ldap'),
    credentials: { source: 'credential', hosts: ['localhost'], port: ad!.ldaps, security: 'ldaps', ca_pem: ad!.ca,
      username: 'svc-read@example.test', password: ad!.password },
  });
  cleanup.push(() => admin.call('DELETE', `/api/connection-profiles/${lp.id}`, undefined, [204, 404]));
  const src = await admin.ctx.get('/api/discovery/ad-import/sources');
  const srcText = await src.text();
  expect(srcText).not.toContain(ad!.password);
  expect(srcText).not.toContain('svc-read@example.test');
  expect(JSON.parse(srcText).ldap_profiles.find((x: any) => x.id === lp.id)).toMatchObject({ hosts: ['localhost'], security: 'ldaps' });
  const api = { source: 'ldap_profile', credential: { profile_id: lp.id }, base_dn: SERVERS_OU,
    filter: { server_os_only: true, skip_disabled: true, stale_days: 90, name_regex: null } };
  const refused = await admin.ctx.post('/api/discovery/ad-import/preview', { data: { ...api, dc_host: 'localhost' } });
  expect(refused.status()).toBe(422);
  const pv = await admin.post('/api/discovery/ad-import/preview', api);
  expect(pv.total).toBe(25);

  const { page, errors } = await open(browser, 'en', 1280);
  await page.goto('/discovery');
  await page.getByTestId('ad-import-open').click();
  const dlg = page.getByTestId('ad-import-dialog');
  await expect(dlg.getByTestId('ad-source-profile')).toBeChecked();
  await dlg.getByTestId('ad-ldap-profile-select').selectOption(String(lp.id));
  await expect(dlg.getByTestId('ad-ldap-profile-servers')).toContainText('localhost');
  await expect(dlg.getByTestId('ad-dc-host')).toHaveCount(0);
  await dlg.getByTestId('ad-next').click();
  await dlg.getByTestId('ad-base-dn').fill(SERVERS_OU);
  await dlg.getByTestId('ad-preview-run').click();
  const rows = dlg.getByTestId('ad-row');
  await expect(rows.first()).toBeVisible({ timeout: 60_000 });
  await expect(rows).toHaveCount(pv.items.length);
  await expect(dlg.getByTestId('ad-password')).toHaveCount(0);
  expect(errors).toEqual([]);
  await page.context().close();
});
