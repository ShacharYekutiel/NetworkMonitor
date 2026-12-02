// [infra QA] i10 — collection failure (architecture § IT.4.3 F0-Q3, F0-08; data-model § Collection state, Collection
// status sensor; api.md § [infra-F0] Endpoints: collection, retry, node credentials). Two devices on the HTTP
// appliance simulator, each with its own manual `http_api` credential (basic), bound to `qa_appliance`:
//   A — alert grouping OFF for the device: a wrong credential turns the collection-status sensor down and the
//       binding's sensors unknown (infra_unknown_on_collection_failure ON, the default);
//   B — alert grouping ON (window 0): the binding's sensors read down with the cause and form one incident;
//   both — after 2 consecutive authentication failures the pair is in back-off with the message "HTTP authentication
//       failed — paused 1 h to avoid locking the account" (collection state and status sensor), the device page shows
//       it with "Retry now" (en 1280 px for A, he 390 px for B); once the appliance accepts the stored credential
//       again, "Retry now" in the UI brings the collection back to ok; a dry-run preview (and its version probe)
//       authenticates with the device credential.
// The appliance turns authentication on after the bind, so a bind-time defect cannot mask the collection checks.
// No real secret anywhere: the passwords are generated (node:crypto) and the API never returns them.
// Turns `infra_applications` on and restores it; removes what it creates.
import { expect, test, type Browser } from '@playwright/test';
import { spawn, type ChildProcess } from 'node:child_process';
import { randomBytes } from 'node:crypto';
import { existsSync, readFileSync, readdirSync, rmSync, statSync } from 'node:fs';
import { join } from 'node:path';
import { ADMIN, Api, BASE_URL, SCREENSHOT_DIR, apiAs, loginViaApi, uid } from '../lib/helpers';
import { fixtureInventory, publicFeatures, restoreAccount, saveAccount, setFeatures, setLook, tr, type AccountState, type Fixture } from '../lib/dash';
import { incidents } from '../lib/labGrouping';

test.describe.configure({ mode: 'serial' });
test.setTimeout(900_000);

const FIX = join(__dirname, '..', '..', '..', 'backend', 'tests', 'fixtures', 'templates_infra');
const SHOTS = process.env.F0_SHOTS ?? join(SCREENSHOT_DIR, 'qa');
// the message states the remaining pause (credentials.paused_message): "1 h" when written, "56 min" a few minutes later
const PAUSED_RE = /^HTTP authentication failed — paused (1 h|[1-5]?[0-9] min) to avoid locking the account$/;

let admin: Api;
let fx: Fixture | null = null;
let was = false;
let sim: ChildProcess | null = null;
let simPort = 0;
let ctlPort = 0;
let state: AccountState | null = null;
const user = `qa${randomBytes(4).toString('hex')}`;
const good = randomBytes(18).toString('base64url');
const wrong = randomBytes(18).toString('base64url');
type Dev = { id: number; name: string; binding: number; grouping: 'on' | 'off' };
const devs: Dev[] = [];
let setupLog: any[] = [];

async function ctl(path: string, body?: unknown): Promise<any> {
  const r = await fetch(`http://127.0.0.1:${ctlPort}${path}`, {
    method: body === undefined ? 'GET' : 'POST',
    headers: { 'content-type': 'application/json' },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  return r.json();
}
const appliancePassword = (password: string) => ctl('/auth', { mode: 'basic', username: user, password, protect_about: true });

function removeImported(): void {
  const dir = join(process.env.E2E_DATA_DIR ?? '', 'templates');
  if (!process.env.E2E_DATA_DIR || !existsSync(dir)) return;
  const walk = (d: string) => {
    for (const n of readdirSync(d)) {
      const p = join(d, n);
      if (statSync(p).isDirectory()) walk(p);
      else if (/^qa_appliance\./.test(n)) rmSync(p);
    }
  };
  walk(dir);
}

const collection = async (d: Dev) => ((await admin.get(`/api/devices/${d.id}/infra/collection`)).items as any[]).find((c) => c.source === 'http') ?? null;
const sensorsOf = async (d: Dev) => (await admin.get(`/api/sensors?device_id=${d.id}&page_size=500`)).items as any[];
const statusSensor = async (d: Dev) => (await sensorsOf(d)).find((s) => s.name === 'HTTP collection' && !s.binding);
const members = async (d: Dev) => (await sensorsOf(d)).filter((s) => s.binding?.id === d.binding);

test.beforeAll(async () => {
  admin = await apiAs();
  was = !!(await publicFeatures(admin)).infra_applications;
  const py = process.env.PY ?? 'python3';
  const simDir = process.env.SIM_DIR ?? join(__dirname, '..', '..', 'sim');
  sim = spawn(py, [join(simDir, 'httpapp', 'appliance.py'), '--port', '0', '--control-port', '0'], { stdio: ['ignore', 'pipe', 'inherit'] });
  sim.on('exit', (code, signal) => console.error(`[qa] appliance simulator exited: code ${code}, signal ${signal}`));
  [simPort, ctlPort] = await new Promise<[number, number]>((resolve, reject) => {
    let buf = '';
    const t = setTimeout(() => reject(new Error('appliance simulator did not start')), 15_000);
    sim!.stdout!.on('data', (d) => {
      buf += String(d);
      const m = /READY (\d+) (\d+)/.exec(buf);
      if (m) {
        clearTimeout(t);
        resolve([Number(m[1]), Number(m[2])]);
      }
    });
  });
  fx = await fixtureInventory(admin, 'qa-i10');
  await setFeatures(admin, { infra_applications: true });
  const content = readFileSync(join(FIX, 'v1', 'qa_appliance.yaml'), 'utf8');
  const dry = await admin.post('/api/device-templates/import', { file_name: 'qa_appliance.yaml', content, dry_run: true });
  expect(dry.ok, JSON.stringify(dry.errors)).toBe(true);
  const r = await admin.ctx.post('/api/device-templates/import', { data: { file_name: 'qa_appliance.yaml', content, dry_run: false, digest: dry.digest } });
  expect(r.status(), await r.text()).toBe(201);
  for (const grouping of ['off', 'on'] as const) {
    const name = uid(`qa-i10-${grouping}`);
    const d = await admin.post('/api/devices', {
      group_id: fx.groupId, name, host: '127.0.0.1', auto_sensors: [], infra_kind: 'service',
      alert_grouping: grouping === 'on' ? { grouping: 'on', window_s: 0, min_sensors: 2 } : { grouping: 'off' },
    });
    const cred = await admin.put(`/api/devices/${d.id}/node-credentials/http_api`, { credentials: { auth: 'basic', username: user, password: good } });
    expect(cred.mode).toBe('manual');
    expect(JSON.stringify(cred), 'the secret is never returned').not.toContain(good);
    const b = await admin.post(`/api/devices/${d.id}/bindings`, { template_id: 'qa_appliance', params: { port: simPort }, dry_run: false });
    devs.push({ id: d.id, name, binding: b.id, grouping });
  }
  // the appliance's administrator turns authentication on after the bind (the bind-time probe and preview with a
  // credential are checked in the last test)
  await appliancePassword(good);
  await fetch(`http://127.0.0.1:${ctlPort}/log`, { method: 'DELETE' });
  for (const d of devs) expect((await admin.ctx.post(`/api/devices/${d.id}/infra/collection/http/retry`)).status()).toBe(202);
});

test.afterAll(async ({ browser }) => {
  for (const d of devs) {
    await admin.call('DELETE', `/api/bindings/${d.binding}?sensors=delete`, undefined, [204, 404, 409]).catch(() => undefined);
    await admin.del(`/api/devices/${d.id}`).catch(() => undefined);
  }
  removeImported();
  await admin.post('/api/device-templates/reload').catch(() => undefined);
  await fx?.cleanup();
  if (state) {
    const ctx = await browser.newContext({ baseURL: BASE_URL });
    const p = await ctx.newPage();
    await loginViaApi(p, ADMIN, '/', { keepPrefs: true });
    await restoreAccount(p, state);
    await ctx.close();
  }
  await setFeatures(admin, { infra_applications: was });
  sim?.kill();
});

test('with the right credential the collection is ok and every request authenticates', async () => {
  for (const d of devs) {
    await expect.poll(async () => (await collection(d))?.state ?? 'none', { timeout: 90_000, message: `${d.name} collection` }).toBe('ok');
    const c = await collection(d);
    expect(c.error).toBeNull();
    await expect.poll(async () => (await statusSensor(d))?.status ?? 'none', { timeout: 60_000 }).toBe('up');
    // every member collected once (instance sensors appear at the first sync; "sync now" collects them at once),
    // so the failure below is not a new instance's grace period (design § 3.4 rule 2)
    expect((await admin.ctx.post(`/api/bindings/${d.binding}/sync`)).status()).toBe(202);
    await expect
      .poll(async () => (await members(d)).filter((s) => s.enabled && !s.last_check_at).map((s) => s.name), { timeout: 90_000, message: `${d.name} members collected` })
      .toEqual([]);
  }
  setupLog = (await ctl('/log')) as any[];
  expect(setupLog.filter((r) => r.auth === 'basic' && r.auth_ok).length).toBeGreaterThan(0);
});

test('a wrong credential: status sensor down, members unknown (grouping OFF) / down in one incident (grouping ON), back-off after 2 failures', async () => {
  await appliancePassword(wrong);
  const t0 = Date.now();
  // first failure now (retry runs the pair soon), the second at the next scheduled collection
  for (const d of devs) expect((await admin.ctx.post(`/api/devices/${d.id}/infra/collection/http/retry`)).status()).toBe(202);
  for (const d of devs) {
    await expect.poll(async () => (await statusSensor(d))?.status ?? 'none', { timeout: 90_000, message: `${d.name} status sensor` }).toBe('down');
    const want = d.grouping === 'off' ? 'unknown' : 'down';
    await expect
      .poll(async () => (await members(d)).filter((s) => s.enabled && s.status !== want).map((s) => `${s.name}: ${s.status} ${s.status_message}`), {
        // a member changes at the next collection of its own query: volumes run every 300 s (result cache 150 s)
        timeout: 360_000,
        message: `${d.name} members ${want}`,
      })
      .toEqual([]);
    for (const s of await members(d)) if (s.enabled) expect(`${s.name}: ${s.status_message}`, 'the cause is stated').toMatch(/authentication/i);
  }
  // back-off after the second consecutive authentication failure
  for (const d of devs) {
    await expect.poll(async () => (await collection(d))?.state, { timeout: 150_000, message: `${d.name} back-off` }).toBe('backoff');
    const c = await collection(d);
    expect(c.error_class).toBe('auth_failed');
    expect(c.error).toMatch(PAUSED_RE);
    expect(c.backoff_until).not.toBeNull();
    const until = Date.parse(c.backoff_until) - t0;
    expect(until, 'paused about 1 h').toBeGreaterThan(55 * 60_000);
    expect(until).toBeLessThan(65 * 60_000);
    expect(JSON.stringify(c)).not.toContain(good);
    await expect.poll(async () => (await statusSensor(d))?.status_message ?? '', { timeout: 60_000 }).toMatch(/HTTP authentication failed — paused (1 h|[1-5]?[0-9] min) to avoid locking the account/);
  }
  // grouping ON: the members went out as one incident; grouping OFF: no incident from unknown members
  const [a, b] = devs;
  await expect.poll(async () => (await incidents(admin, b.id)).length, { timeout: 60_000, message: 'one incident for B' }).toBe(1);
  const inc = (await incidents(admin, b.id))[0];
  expect(JSON.stringify(inc)).not.toContain(good);
  for (const i of await incidents(admin, a.id)) expect(JSON.stringify(i), 'A: unknown members open no incident of their own').not.toMatch(/Appliance health|Volume |Service /);
  // while backed off the appliance sees no request with the stored credential
  const r0 = ((await ctl('/log')) as any[]).length;
  await new Promise((r) => setTimeout(r, 70_000));
  expect(((await ctl('/log')) as any[]).length, 'no request during the back-off').toBe(r0);
});

async function adminPage(browser: Browser, width: number) {
  const ctx = await browser.newContext({ baseURL: BASE_URL, viewport: { width, height: width < 640 ? 844 : 900 }, deviceScaleFactor: 2 });
  const page = await ctx.newPage();
  const errors: string[] = [];
  page.on('pageerror', (e) => errors.push(e.message));
  await loginViaApi(page, ADMIN, '/', { keepPrefs: true });
  if (!state) state = await saveAccount(page);
  return { page, errors };
}

test('the device page shows the back-off and "Retry now" brings the collection back once the appliance accepts the credential (en 1280 / he 390)', async ({ browser }) => {
  await appliancePassword(good);
  for (const [d, lang, width] of [[devs[0], 'en', 1280], [devs[1], 'he', 390]] as const) {
    const { page, errors } = await adminPage(browser, width);
    await setLook(page, lang, 'light');
    await page.goto(`/devices/${d.id}?tab=bindings`);
    const strip = page.locator('[data-testid="collection"]').filter({ hasText: 'http' });
    await expect(strip).toHaveAttribute('data-state', 'backoff');
    await expect(strip).toContainText(tr('infra.f0.coll.backoff', {}, lang));
    await expect(strip).toContainText(/HTTP authentication failed — paused (1 h|[1-5]?[0-9] min) to avoid locking the account/);
    await page.screenshot({ path: join(SHOTS, `i10-backoff-${lang}-${width}.png`) });
    await strip.getByRole('button', { name: tr('infra.f0.coll.retry', {}, lang) }).click();
    await expect.poll(async () => (await collection(d))?.state, { timeout: 90_000, message: `${d.name} back to ok` }).toBe('ok');
    await page.reload();
    await expect(page.locator('[data-testid="collection"]').filter({ hasText: 'http' })).toHaveAttribute('data-state', 'ok');
    await expect.poll(async () => (await statusSensor(d))?.status, { timeout: 60_000 }).toBe('up');
    await page.screenshot({ path: join(SHOTS, `i10-recovered-${lang}-${width}.png`) });
    expect(errors).toEqual([]);
    await page.context().close();
  }
});

// last, so that a failure here does not keep the checks above from running (serial file)
test('every request to the appliance carried the device credential; a dry-run preview authenticates and detects the version', async () => {
  expect(setupLog.length).toBeGreaterThan(0);
  expect(setupLog.filter((r) => r.auth !== 'basic'), 'no collection request without the credential').toEqual([]);
  for (const d of devs) {
    const pv = await admin.patch(`/api/bindings/${d.binding}`, { params: { port: simPort }, dry_run: true });
    expect(pv.queries.map((q: any) => `${q.id}: ${q.status}`), `${d.name}: preview with the device credential`).toEqual(pv.queries.map((q: any) => `${q.id}: ok`));
    expect(pv.detected_version, `${d.name}: the version probe authenticated`).toBe('2.4.1');
  }
});
