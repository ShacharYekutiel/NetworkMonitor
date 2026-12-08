// [infra QA] i10 — collection failure (architecture § IT.4.3 F0-Q3, F0-08, F0-F3, IT-X16; data-model § Collection
// state, Collection status sensor, § [grouping] G1; api.md § [infra-F0] Endpoints: collection, retry, node
// credentials, connection test). Two devices on the HTTP appliance simulator, bound to `qa_appliance`:
//   A — alert grouping OFF for the device: a wrong credential turns the collection-status sensor down and the
//       binding's sensors unknown (infra_unknown_on_collection_failure ON, the default); no incident;
//   B — alert grouping ON (N = 3, W = 30 s, the defaults, set on the device): the binding's sensors read down with
//       the cause and go out as ONE incident message (a global rule "down / warning / up" delivering to a webhook
//       channel on the local receiver, so the rows are sendable — G1);
//   both — after 2 consecutive authentication failures the pair is in back-off with the message "HTTP authentication
//       failed — paused 1 h to avoid locking the account" (collection state and status sensor); the device page shows
//       it (`collection-backoff`) with "Retry now" (`collection-retry`; en 1280 px for A, he 390 px for B); once the
//       appliance accepts the stored credential again, "Retry now" brings the collection back to ok.
// The credentials of A and B are typed into the device form (`http-*`, he / en, 1280 / 390), never sent by the
// spec through the API. A third device C on a TLS appliance (certificate for another name): the connection test
// dialog with the `port` field fails at the certificate step and offers the fingerprint; "Pin this certificate"
// fills the form; with certificate checks off the pinned test passes; saved, the API holds the pin and never the
// password; a wrong pin fails at the TLS step. A dry-run preview on C (credential typed in the UI) authenticates.
// The appliance turns authentication on after the bind, so a bind-time defect cannot mask the collection checks.
// No real secret anywhere: the passwords are generated (node:crypto); no response, WebSocket frame, page text or
// screenshot (masked password fields only) carries them. Browser console free of errors.
// Turns `infra_applications` on and restores it; removes what it creates.
import { expect, test, type Browser, type Page } from '@playwright/test';
import { spawn, type ChildProcess } from 'node:child_process';
import { X509Certificate, randomBytes } from 'node:crypto';
import { existsSync, mkdirSync, readFileSync, readdirSync, rmSync, statSync } from 'node:fs';
import { join } from 'node:path';
import { ADMIN, Api, BASE_URL, SCREENSHOT_DIR, apiAs, loginViaApi, uid } from '../lib/helpers';
import { fixtureInventory, publicFeatures, restoreAccount, saveAccount, setFeatures, setLook, tr, type AccountState, type Fixture } from '../lib/dash';
import { allRule, deleteRule, hooksFor, incidentHooks, incidents, sensorHooks, webhookChannel } from '../lib/labGrouping';

test.describe.configure({ mode: 'serial' });
test.setTimeout(900_000);

const FIX = join(__dirname, '..', '..', '..', 'backend', 'tests', 'fixtures', 'templates_infra');
const SHOTS = process.env.F0_SHOTS ?? join(SCREENSHOT_DIR, 'qa');
const CERTS = process.env.CERTS_DIR ?? '';
// the message states the remaining pause (credentials.paused_message): "1 h" when written, "56 min" a few minutes later
const PAUSED = /HTTP authentication failed — paused (1 h|[1-5]?[0-9] min) to avoid locking the account/;
const PAUSED_RE = new RegExp(`^${PAUSED.source}$`);

type Sim = { proc: ChildProcess; port: number; ctl: number };
let admin: Api;
let fx: Fixture | null = null;
let was = false;
let sim: Sim | null = null;
let tls: Sim | null = null;
let state: AccountState | null = null;
let hookChannel = 0;
let rule: any = null;
const hookPath = `/qa-i10-${randomBytes(4).toString('hex')}`;
const user = `qa${randomBytes(4).toString('hex')}`;
const good = randomBytes(18).toString('base64url');
const wrong = randomBytes(18).toString('base64url');
const SECRETS = [good, wrong];
type Dev = { id: number; name: string; binding: number; grouping: 'on' | 'off' };
const devs: Dev[] = [];
let devC = 0;
let setupLog: any[] = [];

async function startSim(extra: string[] = []): Promise<Sim> {
  const py = process.env.PY ?? 'python3';
  const simDir = process.env.SIM_DIR ?? join(__dirname, '..', '..', 'sim');
  const proc = spawn(py, [join(simDir, 'httpapp', 'appliance.py'), '--port', '0', '--control-port', '0', ...extra], { stdio: ['ignore', 'pipe', 'inherit'] });
  proc.on('exit', (code, signal) => console.error(`[qa] appliance simulator exited: code ${code}, signal ${signal}`));
  const [port, ctl] = await new Promise<[number, number]>((resolve, reject) => {
    let buf = '';
    const t = setTimeout(() => reject(new Error('appliance simulator did not start')), 15_000);
    proc.stdout!.on('data', (d) => {
      buf += String(d);
      const m = /READY (\d+) (\d+)/.exec(buf);
      if (m) {
        clearTimeout(t);
        resolve([Number(m[1]), Number(m[2])]);
      }
    });
  });
  return { proc, port, ctl };
}

async function ctl(s: Sim, path: string, body?: unknown): Promise<any> {
  const r = await fetch(`http://127.0.0.1:${s.ctl}${path}`, {
    method: body === undefined ? 'GET' : 'POST',
    headers: { 'content-type': 'application/json' },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  return r.json();
}
const appliancePassword = (password: string) => ctl(sim!, '/auth', { mode: 'basic', username: user, password, protect_about: true });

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
const hexOf = (sha: string) => sha.replace(/[^0-9a-f]/gi, '').toLowerCase();
const esc = (x: string) => x.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
/** "· paused until <any time> to avoid locking the account" in the language */
const pausedUntil = (lang: 'en' | 'he') => new RegExp(`^· ${tr('infra.f0.coll.pausedUntil', { time: '\u0000' }, lang).split('\u0000').map(esc).join('.+')}$`);
const noSecret = (where: string, text: string) => {
  for (const s of SECRETS) expect(text.includes(s), `${where} carries a password`).toBe(false);
};

test.beforeAll(async () => {
  admin = await apiAs();
  was = !!(await publicFeatures(admin)).infra_applications;
  mkdirSync(SHOTS, { recursive: true });
  sim = await startSim();
  expect(CERTS && existsSync(join(CERTS, 'wrong.pem')), 'the test PKI of run.sh (CERTS_DIR)').toBeTruthy();
  // a TLS appliance whose certificate names another host (wrong.test): verification fails, the fingerprint is offered
  tls = await startSim(['--cert', join(CERTS, 'wrong.pem'), '--key', join(CERTS, 'wrong.key')]);
  await ctl(tls, '/auth', { mode: 'basic', username: user, password: good, protect_about: true });
  fx = await fixtureInventory(admin, 'qa-i10');
  await setFeatures(admin, { infra_applications: true });
  const content = readFileSync(join(FIX, 'v1', 'qa_appliance.yaml'), 'utf8');
  const dry = await admin.post('/api/device-templates/import', { file_name: 'qa_appliance.yaml', content, dry_run: true });
  expect(dry.ok, JSON.stringify(dry.errors)).toBe(true);
  const r = await admin.ctx.post('/api/device-templates/import', { data: { file_name: 'qa_appliance.yaml', content, dry_run: false, digest: dry.digest } });
  expect(r.status(), await r.text()).toBe(201);
  // a healthy appliance (its start state has a stopped service and an 87.5 % volume): before the failure nothing is
  // down or warning, so the only incident of B is the one the failure opens
  const svc = ((await ctl(sim, '/state')).services as any[]).map((x) => ({ ...x, state: 'running' }));
  await ctl(sim, '/services', { set: svc });
  await ctl(sim, '/volumes', { patch: { id: 'vol-0002', free_bytes: 1500 * 2 ** 30 } });
  // a rule that delivers (so the members' problems are sendable rows, data-model § [grouping] Terms)
  hookChannel = await webhookChannel(admin, hookPath);
  rule = await allRule(admin, [hookChannel]);
  for (const grouping of ['off', 'on'] as const) {
    const name = uid(`qa-i10-${grouping}`);
    const d = await admin.post('/api/devices', {
      group_id: fx.groupId, name, host: '127.0.0.1', auto_sensors: [], infra_kind: 'service',
      alert_grouping: grouping === 'on' ? { grouping: 'on', window_s: 30, min_sensors: 3 } : { grouping: 'off' },
    });
    const b = await admin.post(`/api/devices/${d.id}/bindings`, { template_id: 'qa_appliance', params: { port: sim.port }, dry_run: false });
    devs.push({ id: d.id, name, binding: b.id, grouping });
  }
  devC = (await admin.post('/api/devices', { group_id: fx.groupId, name: uid('qa-i10-tls'), host: '127.0.0.1', auto_sensors: [], infra_kind: 'service' })).id;
});

test.afterAll(async ({ browser }) => {
  for (const d of devs) {
    await admin.call('DELETE', `/api/bindings/${d.binding}?sensors=delete`, undefined, [204, 404, 409]).catch(() => undefined);
    await admin.del(`/api/devices/${d.id}`).catch(() => undefined);
  }
  if (devC) await admin.del(`/api/devices/${devC}`).catch(() => undefined);
  for (const id of created) await admin.del(`/api/devices/${id}`).catch(() => undefined);
  if (rule) await deleteRule(admin, rule);
  if (hookChannel) await admin.del(`/api/notification-channels/${hookChannel}`).catch(() => undefined);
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
  sim?.proc.kill();
  tls?.proc.kill();
});

/** A signed-in admin page; console errors, and every response / WebSocket frame checked for the passwords. */
async function adminPage(browser: Browser, width: number): Promise<{ page: Page; errors: string[]; leaks: string[] }> {
  const ctx = await browser.newContext({ baseURL: BASE_URL, viewport: { width, height: width < 640 ? 844 : 900 }, deviceScaleFactor: 2 });
  const page = await ctx.newPage();
  const errors: string[] = [];
  const leaks: string[] = [];
  page.on('console', (m) => {
    if (m.type() === 'error') errors.push(`console: ${m.text()} @ ${m.location().url}`);
  });
  page.on('pageerror', (e) => errors.push(`pageerror: ${e.message}`));
  page.on('response', async (r) => {
    const body = await r.text().catch(() => '');
    if (SECRETS.some((s) => body.includes(s))) leaks.push(`response ${r.request().method()} ${r.url()}`);
  });
  page.on('websocket', (ws) => ws.on('framereceived', (f) => {
    if (SECRETS.some((s) => String(f.payload).includes(s))) leaks.push(`ws frame ${String(f.payload).slice(0, 60)}`);
  }));
  await loginViaApi(page, ADMIN, '/', { keepPrefs: true });
  if (!state) state = await saveAccount(page);
  return { page, errors, leaks };
}

/** Opens the device form and fills a manual basic `http_api` credential (nothing saved yet). */
async function credentialForm(page: Page, deviceId: number, lang: 'en' | 'he', fresh = true) {
  await page.goto(`/devices/${deviceId}`);
  await page.locator('main').getByRole('button', { name: tr('common.edit', {}, lang), exact: true }).click();
  const dlg = page.getByRole('dialog');
  const sec = dlg.getByTestId('http-api-section');
  await expect(sec).toBeVisible();
  await expect(sec.getByTestId('http-origin')).toContainText(fresh ? tr('infra.f0.cred.originNone', {}, lang) : tr('credMode.origin.selfManual', {}, lang));
  await sec.getByTestId('http-mode').getByRole('radio', { name: tr('credMode.manual', {}, lang), exact: true }).click();
  await sec.getByTestId('http-auth').getByRole('radio', { name: tr('infra.f0.cred.authKind.basic', {}, lang), exact: true }).click();
  await sec.getByTestId('http-username').fill(user);
  await sec.getByTestId('http-password').fill(good);
  await expect(sec.getByTestId('http-password')).toHaveAttribute('type', 'password');
  return { dlg, sec };
}

async function saveForm(page: Page, dlg: ReturnType<Page['getByRole']>, lang: 'en' | 'he') {
  await dlg.getByRole('button', { name: tr('common.save', {}, lang), exact: true }).click();
  await expect(dlg).toHaveCount(0);
}

async function storedCredential(deviceId: number) {
  const st = ((await admin.get(`/api/devices/${deviceId}/node-credentials`)).items as any[]).find((x) => x.kind === 'http_api');
  noSecret('node-credentials', JSON.stringify(st));
  return st;
}

test('the credentials of A and B are typed into the device form (en 1280 / he 390); stored write-only', async ({ browser }) => {
  for (const [d, lang, width] of [[devs[0], 'en', 1280], [devs[1], 'he', 390]] as const) {
    const { page, errors, leaks } = await adminPage(browser, width);
    await setLook(page, lang, 'light');
    const { dlg, sec } = await credentialForm(page, d.id, lang);
    await page.screenshot({ path: join(SHOTS, `i10-credential-${lang}-${width}.png`) });
    await saveForm(page, dlg, lang);
    const st = await storedCredential(d.id);
    expect([st.mode, st.credentials.auth, st.credentials.username, st.credentials.password, st.credentials.password_set, st.credentials.verify_tls])
      .toEqual(['manual', 'basic', user, null, true, true]);
    expect(st.effective.source).toBe('self');
    // opened again: "saved (hidden)", the field empty, the origin says manual
    await page.locator('main').getByRole('button', { name: tr('common.edit', {}, lang), exact: true }).click();
    await expect(sec.getByTestId('http-password')).toHaveValue('');
    await expect(sec.getByTestId('http-password')).toHaveAttribute('placeholder', tr('infra.f0.cred.savedHidden', {}, lang));
    await expect(sec.getByTestId('http-origin')).toContainText(tr('credMode.origin.selfManual', {}, lang));
    noSecret('page', await page.content());
    await page.keyboard.press('Escape');
    expect(leaks, 'responses / frames').toEqual([]);
    expect(errors, 'browser console').toEqual([]);
    await page.context().close();
  }
  // the appliance's administrator turns authentication on after the bind
  await appliancePassword(good);
  await fetch(`http://127.0.0.1:${sim!.ctl}/log`, { method: 'DELETE' });
  for (const d of devs) expect((await admin.ctx.post(`/api/devices/${d.id}/infra/collection/http/retry`)).status()).toBe(202);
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
      .poll(async () => (await members(d)).filter((s) => s.enabled && (!s.last_check_at || s.status !== 'up')).map((s) => `${s.name}: ${s.status}`), { timeout: 90_000, message: `${d.name} members collected` })
      .toEqual([]);
    expect(await incidents(admin, d.id), `${d.name}: no incident before the failure`).toEqual([]);
  }
  setupLog = (await ctl(sim!, '/log')) as any[];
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
    noSecret('collection state', JSON.stringify(c));
    await expect.poll(async () => (await statusSensor(d))?.status_message ?? '', { timeout: 60_000 }).toMatch(PAUSED);
  }
  // grouping ON: the members went out as ONE incident message; grouping OFF: no incident (unknown is not sendable)
  const [a, b] = devs;
  await expect.poll(async () => (await incidents(admin, b.id)).length, { timeout: 90_000, message: 'one incident for B' }).toBe(1);
  const inc = (await incidents(admin, b.id))[0];
  noSecret('incident', JSON.stringify(inc));
  await expect.poll(async () => incidentHooks(await hooksFor(hookPath, b.id), 'incident_problem').length, { timeout: 90_000, message: 'B: one incident message' }).toBe(1);
  const hooksB = await hooksFor(hookPath, b.id);
  noSecret('webhook payloads', JSON.stringify(hooksB));
  const memberIds = new Set((await members(b)).map((s) => s.id));
  expect(sensorHooks(hooksB, 'problem').filter((h) => memberIds.has(h.body?.sensor?.id)).map((h) => h.body?.sensor?.name), 'B: no per-sensor problem message for members').toEqual([]);
  expect(await incidents(admin, a.id), 'A (grouping OFF): no incident').toEqual([]);
  const hooksA = await hooksFor(hookPath, a.id);
  const memberA = new Set((await members(a)).map((s) => s.id));
  expect(sensorHooks(hooksA, 'problem').filter((h) => memberA.has(h.body?.sensor?.id)).map((h) => h.body?.sensor?.name), 'A: unknown members send nothing').toEqual([]);
  expect(sensorHooks(hooksA, 'problem').map((h) => h.body?.sensor?.name), 'A: the collection-status sensor alerts').toContain('HTTP collection');
  // while backed off the appliance sees no request with the stored credential
  const r0 = ((await ctl(sim!, '/log')) as any[]).length;
  await new Promise((r) => setTimeout(r, 70_000));
  expect(((await ctl(sim!, '/log')) as any[]).length, 'no request during the back-off').toBe(r0);
});

test('the device page shows the back-off and "Retry now" brings the collection back once the appliance accepts the credential (en 1280 / he 390)', async ({ browser }) => {
  await appliancePassword(good);
  for (const [d, lang, width] of [[devs[0], 'en', 1280], [devs[1], 'he', 390]] as const) {
    const { page, errors, leaks } = await adminPage(browser, width);
    await setLook(page, lang, 'light');
    await page.goto(`/devices/${d.id}?tab=bindings`);
    const strip = page.locator('[data-testid="collection"]').filter({ hasText: 'http' });
    await expect(strip).toHaveAttribute('data-state', 'backoff');
    await expect(strip).toContainText(tr('infra.f0.coll.backoff', {}, lang));
    await expect(strip.getByTestId('collection-backoff')).toBeVisible();
    await expect(strip.getByTestId('collection-backoff')).toHaveText(pausedUntil(lang));
    // the server's text in the session's language (IT-X25 error_l10n; the remaining time may tick meanwhile)
    const c = await collection(d);
    expect(c.error_l10n?.en, 'error_l10n.en is the error').toMatch(PAUSED);
    expect(c.error_l10n?.he, 'error_l10n.he present').toBeTruthy();
    await expect(strip).toContainText(new RegExp(esc(c.error_l10n[lang]).replace(/\d+/g, '\\d+')));
    await page.screenshot({ path: join(SHOTS, `i10-backoff-${lang}-${width}.png`) });
    const retry = strip.getByTestId('collection-retry');
    await expect(retry).toHaveText(tr('infra.f0.coll.retry', {}, lang));
    await retry.click();
    await expect(page.getByText(tr('infra.f0.coll.retried', {}, lang))).toBeVisible();
    await expect.poll(async () => (await collection(d))?.state, { timeout: 90_000, message: `${d.name} back to ok` }).toBe('ok');
    // live: the strip follows the infra.collection frame without a reload
    await expect(strip).toHaveAttribute('data-state', 'ok', { timeout: 30_000 });
    await expect(strip.getByTestId('collection-retry')).toHaveCount(0);
    await expect(strip.getByTestId('collection-backoff')).toHaveCount(0);
    await expect.poll(async () => (await statusSensor(d))?.status, { timeout: 60_000 }).toBe('up');
    await page.screenshot({ path: join(SHOTS, `i10-recovered-${lang}-${width}.png`) });
    noSecret('page', await page.content());
    expect(leaks, 'responses / frames').toEqual([]);
    expect(errors, 'browser console').toEqual([]);
    await page.context().close();
  }
});

test('connection test with port on a TLS appliance: certificate refused, "Pin this certificate", pinned test passes, saved (en 390 / he 1280)', async ({ browser }) => {
  const want = hexOf(new X509Certificate(readFileSync(join(CERTS, 'wrong.pem'))).fingerprint256);
  let first = true;
  for (const [lang, width] of [['en', 390], ['he', 1280]] as const) {
    const { page, errors, leaks } = await adminPage(browser, width);
    await setLook(page, lang, 'light');
    const { dlg, sec } = await credentialForm(page, devC, lang, first);
    if (!first) {
      // stored from the first round: clear the pin and turn checks on again, so the flow starts afresh
      await sec.getByTestId('http-pin').fill('');
      await sec.getByLabel(tr('infra.f0.cred.verifyTls', {}, lang)).check();
    }
    await expect(sec.getByLabel(tr('infra.f0.cred.verifyTls', {}, lang))).toBeChecked();
    await sec.getByTestId('http-test').click();
    const td = page.getByTestId('http-test-dialog');
    await expect(td).toBeVisible();
    // the port field: out of range is refused before anything is sent
    await td.getByTestId('http-test-port').fill('70000');
    await expect(td.getByTestId('http-test-port')).toHaveAttribute('aria-invalid', 'true');
    await expect(td.getByTestId('http-test-run')).toBeDisabled();
    await td.getByTestId('http-test-port').fill(String(tls!.port));
    await td.getByTestId('http-test-path').fill('/api/about');
    await td.getByTestId('http-test-run').click();
    // checks on: the certificate names another host → the TLS step fails, the fingerprint is offered
    const steps = td.getByTestId('http-test-steps');
    await expect(steps).toBeVisible({ timeout: 30_000 });
    await expect(steps.locator('li[data-ok="false"]')).toContainText(tr('infra.f0.test.step.tls', {}, lang));
    await expect(td.getByTestId('http-test-result')).toHaveCount(0);
    await expect(td.getByTestId('http-test-port-refused')).toHaveCount(0);
    const cert = td.getByTestId('http-test-cert');
    await expect(cert).toBeVisible();
    expect(hexOf(await cert.locator('code').innerText()), 'the offered fingerprint is the server certificate').toBe(want);
    await page.screenshot({ path: join(SHOTS, `i10-test-tls-failed-${lang}-${width}.png`) });
    await td.getByTestId('http-test-pin').click();
    await expect(td.getByTestId('http-test-pin')).toBeDisabled();
    await expect(cert).toContainText(tr('infra.f0.test.pinned', {}, lang));
    await td.getByRole('button', { name: tr('common.close', {}, lang), exact: true }).last().click();
    await expect(td).toHaveCount(0);
    expect(hexOf(await sec.getByTestId('http-pin').inputValue())).toBe(want);
    // checks off: only the pinned certificate is accepted
    await sec.getByLabel(tr('infra.f0.cred.verifyTls', {}, lang)).uncheck();
    await expect(sec).toContainText(tr('infra.f0.cred.verifyOffWarn', {}, lang));
    await sec.getByTestId('http-test').click();
    await td.getByTestId('http-test-port').fill(String(tls!.port));
    await td.getByTestId('http-test-path').fill('/api/about');
    await td.getByTestId('http-test-run').click();
    const res = td.getByTestId('http-test-result');
    await expect(res).toBeVisible({ timeout: 30_000 });
    await expect(res).toContainText(`127.0.0.1:${tls!.port}`);
    await expect(res).toContainText('HTTP 200');
    await expect(td.getByTestId('http-test-port-mismatch'), 'the server tested the port asked for').toHaveCount(0);
    await expect(res.locator('[data-testid="http-test-steps"] li[data-ok="true"]')).toHaveCount(await res.locator('[data-testid="http-test-steps"] li').count());
    await expect(res.getByTestId('http-test-steps')).toContainText(tr('infra.f0.test.step.auth', {}, lang));
    await page.screenshot({ path: join(SHOTS, `i10-test-pinned-ok-${lang}-${width}.png`) });
    await td.getByRole('button', { name: tr('common.close', {}, lang), exact: true }).last().click();
    await saveForm(page, dlg, lang);
    const st = await storedCredential(devC);
    expect([st.mode, st.credentials.verify_tls, hexOf(st.credentials.pinned_sha256 ?? ''), st.credentials.password_set]).toEqual(['manual', false, want, true]);
    noSecret('page', await page.content());
    expect(leaks, 'responses / frames').toEqual([]);
    // the failed test is answered 502 http_error (api.md § [infra-F0] Errors): the browser logs that resource load;
    // nothing else may appear
    const expected502 = /^console: Failed to load resource: the server responded with a status of 502 \(Bad Gateway\) @ .*\/api\/connection-profiles\/test$/;
    expect(errors.filter((e) => expected502.test(e)).length, 'the 502 of the failed test').toBe(1);
    expect(errors.filter((e) => !expected502.test(e)), 'browser console').toEqual([]);
    await page.context().close();
    first = false;
  }
  // a wrong pin fails at the TLS step, before the credential is sent (the appliance logs no request)
  await fetch(`http://127.0.0.1:${tls!.ctl}/log`, { method: 'DELETE' });
  const r = await admin.ctx.post('/api/connection-profiles/test', {
    data: { kind: 'http_api', device_id: devC, path: '/api/about', port: tls!.port, credentials: { auth: 'basic', username: user, password: good, verify_tls: false, ca_pem: null, pinned_sha256: '0'.repeat(64) } },
  });
  expect(r.status()).toBe(502);
  const body = await r.text();
  noSecret('502 answer', body);
  expect(body).toMatch(/fingerprint does not match/);
  expect(((await ctl(tls!, '/log')) as any[]).length, 'nothing reached the appliance').toBe(0);
});

// IT-X19: the node is created, its credential PUT fails once; Save again → one device, the credential stored
const created: number[] = [];
test('new device with a credential: the credential save fails once, Save again creates no second device (en 1280 / he 390)', async ({ browser }) => {
  for (const [lang, width] of [['en', 1280], ['he', 390]] as const) {
    const { page, errors, leaks } = await adminPage(browser, width);
    await setLook(page, lang, 'light');
    const name = uid(`qa-i10-x19-${lang}`);
    await page.goto(`/groups/${fx!.groupId}`);
    await page.getByRole('button', { name: tr('devices.add', {}, lang), exact: true }).click();
    const dlg = page.getByRole('dialog');
    await dlg.getByLabel(new RegExp(`^${tr('common.name', {}, lang)}`)).fill(name);
    await dlg.getByLabel(new RegExp(`^${tr('devices.host', {}, lang)}`)).fill('127.0.0.1');
    const sec = dlg.getByTestId('http-api-section');
    await sec.getByTestId('http-mode').getByRole('radio', { name: tr('credMode.manual', {}, lang), exact: true }).click();
    await sec.getByTestId('http-auth').getByRole('radio', { name: tr('infra.f0.cred.authKind.basic', {}, lang), exact: true }).click();
    await sec.getByTestId('http-username').fill(user);
    await sec.getByTestId('http-password').fill(good);
    const posts: string[] = [];
    page.on('request', (r) => {
      if (r.method() === 'POST' && new URL(r.url()).pathname === '/api/devices') posts.push(r.url());
    });
    let failed = 0;
    await page.route('**/api/devices/*/node-credentials/http_api', async (route) => {
      if (route.request().method() === 'PUT' && failed === 0) {
        failed++;
        return route.fulfill({ status: 503, contentType: 'application/json', body: JSON.stringify({ error: { code: 'unavailable', message: 'Service unavailable (QA)', details: [] } }) });
      }
      return route.fallback();
    });
    await dlg.getByRole('button', { name: tr('common.save', {}, lang), exact: true }).click();
    const prefix = tr('infra.f0.cred.nodeSavedCredsFailed.device', { reason: '\u0000' }, lang).split('\u0000')[0];
    await expect(dlg).toContainText(prefix);
    expect(failed).toBe(1);
    const mine = async () => ((await admin.get(`/api/devices?q=${encodeURIComponent(name)}&page_size=50`)).items as any[]).filter((x) => x.name === name);
    expect((await mine()).length, 'the device itself was saved').toBe(1);
    const id = (await mine())[0].id;
    created.push(id);
    expect((await storedCredential(id)).mode, 'the credential was not stored').not.toBe('manual');
    await page.screenshot({ path: join(SHOTS, `i10-x19-cred-failed-${lang}-${width}.png`) });
    await dlg.getByRole('button', { name: tr('common.save', {}, lang), exact: true }).click();
    await expect(dlg).toHaveCount(0);
    expect(posts.length, 'one POST /api/devices').toBe(1);
    expect((await mine()).length, 'exactly one device').toBe(1);
    const st = await storedCredential(id);
    expect([st.mode, st.credentials.username, st.credentials.password_set]).toEqual(['manual', user, true]);
    await page.unrouteAll({ behavior: 'ignoreErrors' });
    noSecret('page', await page.content());
    expect(leaks, 'responses / frames').toEqual([]);
    // the fulfilled 503 is logged by the browser as a failed resource load; nothing else may appear
    const expected503 = /^console: Failed to load resource: the server responded with a status of 503 .*node-credentials\/http_api$/;
    expect(errors.filter((e) => !expected503.test(e)), 'browser console').toEqual([]);
    await page.context().close();
  }
});

// last, so that a failure here does not keep the checks above from running (serial file)
test('every request to the appliance carried the device credential; a dry-run preview authenticates and detects the version', async () => {
  expect(setupLog.length).toBeGreaterThan(0);
  expect(setupLog.filter((r) => r.auth !== 'basic'), 'no collection request without the credential').toEqual([]);
  for (const d of devs) {
    const pv = await admin.patch(`/api/bindings/${d.binding}`, { params: { port: sim!.port }, dry_run: true });
    expect(pv.queries.map((q: any) => `${q.id}: ${q.status}`), `${d.name}: preview with the device credential`).toEqual(pv.queries.map((q: any) => `${q.id}: ok`));
    expect(pv.detected_version, `${d.name}: the version probe authenticated`).toBe('2.4.1');
  }
  // C: the credential typed in the UI (user / password; pin and checks apply to HTTPS only) on the plain appliance
  const pc = await admin.post(`/api/devices/${devC}/bindings`, { template_id: 'qa_appliance', params: { port: sim!.port }, dry_run: true });
  expect(pc.queries.map((q: any) => `${q.id}: ${q.status}`), 'C: preview with the credential set in the UI').toEqual(pc.queries.map((q: any) => `${q.id}: ok`));
  expect(pc.detected_version).toBe('2.4.1');
  noSecret('preview', JSON.stringify(pc));
  expect((await admin.get(`/api/devices/${devC}/bindings`)).items, 'a dry run stores nothing').toEqual([]);
});
