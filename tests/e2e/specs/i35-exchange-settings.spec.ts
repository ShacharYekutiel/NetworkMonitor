// [infra-S6] i35 — the Exchange settings rows, owner items 24–28 (plan S6-Q2; architecture § IT.11.13; data-model
// § [infra-S6] Settings keys; api.md § [infra-S5] "Setting-backed bound" and the [infra-S6] `status_from` choice).
// Real backend + the S6 simulators (lib/exchangeSim.ts), he / en at 1280 / 390:
// - Settings › Features with Applications ON: the protections "cmdlet account with more commands blocks" and
//   "Exchange cmdlets over HTTPS only" (item 28) ON by default; the limits of item 24 (transport / poison queues) and
//   item 25 (certificate warning / down days) with their defaults; the status choices of items 26 / 27 (warning /
//   down / off), "warning" by default;
// - item 24: a down bound below the warning bound is refused in the form; a saved warning bound is the queue sensor's
//   effective bound "from setting" (API and sensor page) after the next collection, without a rebind;
// - items 26 / 27 "off": saved from the form; the database not on its preferred server and the server in maintenance
//   are still shown (card row, sensor message) but no longer drive the status (the rollups are not warning); the
//   sensor page says "off — shown only, never drives the status"; back to "warning" → warning again;
// - Kerberos names the host as entered (network lead, 2026-12-04): the lab's members are entered by their FQDN and
//   the keytab holds exactly `HTTP/<fqdn>`; a member entered by a short name gets the PSRP test's `spn_unknown`
//   naming the principal krb5 asked for (`HTTP/<short>@REALM`), never the generic `auth_failed`, and the
//   organisation's bind preview warns `kerberos_short_hostname`.
// Restores every toggle / preference / setting it changes and deletes what it creates. No global-empty assertion.
import { expect, test, type Browser, type Page } from '@playwright/test';
import { ADMIN, Api, BASE_URL, apiAs, defaultGroupId, loginViaApi } from '../lib/helpers';
import { publicFeatures, restoreAccount, saveAccount, setFeatures, setLook, tr, type AccountState } from '../lib/dash';
import {
  SE_HOSTS,
  SHORT_HOSTS,
  collectNow,
  dropOrgLab,
  expectLdapReadOnly,
  expectProbesReadOnly,
  expectPsrpReadOnly,
  orgLab,
  psrpCredentials,
  psrpProfile,
  type OrgLab,
} from '../lib/exchangeSim';

test.describe.configure({ mode: 'serial' });

type Lang = 'en' | 'he';
const FEATURES = ['infra_applications', 'infra_mgmt_cmdlets', 'infra_servers'] as const;
const PROTECTIONS = ['infra_mgmt_cmdlets_block_excess', 'infra_exchange_psrp_https_only'];
const LIMITS: Record<string, number> = {
  infra_exchange_queue_warning: 100,
  infra_exchange_queue_down: 500,
  infra_exchange_poison_warning: 0,
  infra_exchange_cert_warning_days: 60,
  infra_exchange_cert_down_days: 14,
};
const STATUS_KEYS = ['infra_exchange_db_not_preferred_status', 'infra_exchange_maintenance_status'];
const KEYS = [...PROTECTIONS, ...Object.keys(LIMITS), ...STATUS_KEYS];
let admin: Api;
let was: Record<string, boolean> = {};
let before: Record<string, unknown> = {};
let state: AccountState | null = null;
let lab: OrgLab | null = null;

test.beforeAll(async () => {
  test.setTimeout(900_000);
  admin = await apiAs();
  const f = await publicFeatures(admin);
  test.skip(!('infra_mgmt_cmdlets' in f), 'the backend does not register infra_mgmt_cmdlets');
  test.skip(!process.env.KDC_DIR, 'no KDC (krb5kdc not installed): the PSRP stub is Kerberos only');
  was = Object.fromEntries(FEATURES.map((n) => [n, !!f[n]]));
  await setFeatures(admin, { infra_applications: true, infra_servers: true });
  await setFeatures(admin, { infra_mgmt_cmdlets: true });
  const s = await admin.get('/api/settings');
  before = Object.fromEntries(KEYS.filter((k) => k in s).map((k) => [k, s[k]]));
  lab = await orgLab(admin, await defaultGroupId(admin), 'qa-i35-org');
  // option B on and collected: the database not on its preferred server, the server in maintenance (items 26 / 27)
  await psrpProfile(lab.psrp, 'exact');
  await admin.put(`/api/infra/exchange/${lab.binding}/cmdlets`, { enabled: true, confirm: 'enable_cmdlets' });
  await expect
    .poll(
      async () => {
        await collectNow(admin, lab!.org, 'ldap');
        await collectNow(admin, lab!.org, 'psrp');
        return [(await rollup('databases_not_preferred'))?.status, (await rollup('servers_in_maintenance'))?.status].join(' ');
      },
      { timeout: 420_000, intervals: [1000], message: 'items 26 / 27 rollups read (warning)' },
    )
    .toBe('warning warning');
});

test.afterAll(async ({ browser }) => {
  if (Object.keys(before).length) await admin.put('/api/settings', before).catch(() => undefined);
  if (admin) await dropOrgLab(admin, lab);
  if (Object.keys(was).length) {
    await setFeatures(admin, { infra_mgmt_cmdlets: was.infra_mgmt_cmdlets }).catch(() => undefined);
    await setFeatures(admin, { infra_applications: was.infra_applications, infra_servers: was.infra_servers });
  }
  if (state) {
    const ctx = await browser.newContext({ baseURL: BASE_URL });
    const p = await ctx.newPage();
    await loginViaApi(p, ADMIN, '/', { keepPrefs: true });
    await restoreAccount(p, state);
    await ctx.close();
  }
});

async function open(browser: Browser, lang: Lang, width: number): Promise<{ page: Page; errors: string[]; answers: string[] }> {
  const ctx = await browser.newContext({ baseURL: BASE_URL, viewport: { width, height: width > 640 ? 1000 : 844 } });
  const page = await ctx.newPage();
  const errors: string[] = [];
  const answers: string[] = [];
  page.on('pageerror', (e) => errors.push(e.message));
  page.on('response', async (r) => {
    if (new URL(r.url()).pathname.startsWith('/api/')) answers.push(await r.text().catch(() => ''));
  });
  await loginViaApi(page, ADMIN, '/', { keepPrefs: true });
  if (!state) state = await saveAccount(page);
  await setLook(page, lang, 'light');
  return { page, errors, answers };
}

const sensorsOf = async (dev: number): Promise<any[]> => (await admin.get(`/api/sensors?device_id=${dev}`)).items ?? [];
async function rollup(key: string): Promise<any> {
  return (await sensorsOf(lab!.org)).find((s) => s.binding?.kind === 'rollup' && s.binding?.sensor_key === key) ?? null;
}
const queuesSensor = async (): Promise<any> =>
  (await sensorsOf(lab!.members['QA-EXSE-01'])).find((s) => s.binding?.sensor_key === 'queues' && s.binding?.kind !== 'rollup') ?? null;

/** Settings › Features with the limits section open. */
async function features(page: Page) {
  await page.goto('/settings?tab=features');
  const limits = page.getByTestId('infra-limits');
  await expect(limits).toBeVisible();
  if (!(await limits.evaluate((d) => (d as HTMLDetailsElement).open))) await limits.locator('summary').click();
  return limits;
}

async function proofs(answers: string[]): Promise<void> {
  await expectPsrpReadOnly(lab!.psrp);
  await expectLdapReadOnly(lab!.ad);
  await expectProbesReadOnly(lab!.ep);
  for (const a of answers) for (const s of lab!.secrets) expect(a).not.toContain(s);
}

// ------------------------------------------------------------------------------------------------ the rows
for (const [lang, width] of [['en', 1280], ['he', 390], ['he', 1280], ['en', 390]] as const) {
  test(`the rows of items 24–28 with their defaults — ${lang}, ${width} px`, async ({ browser }) => {
    const s = await admin.get('/api/settings');
    for (const k of PROTECTIONS) expect(s[k], k).toBe(true);
    for (const [k, v] of Object.entries(LIMITS)) expect(s[k], k).toBe(v);
    for (const k of STATUS_KEYS) expect(s[k], k).toBe('warning');
    const { page, errors } = await open(browser, lang, width);
    const limits = await features(page);
    for (const k of PROTECTIONS) {
      const row = page.locator(`[data-protection="${k}"]`);
      await expect(row, k).toHaveCount(1);
      await expect(row.getByRole('switch')).toBeChecked();
      await expect(row).toContainText(tr(`infra.protect.name.${k}`, {}, lang));
    }
    for (const [k, v] of Object.entries(LIMITS)) {
      const row = limits.locator(`[data-limit="${k}"]`);
      await expect(row, k).toBeVisible();
      await expect(row).toContainText(tr(`infra.limits.name.${k}`, {}, lang));
      await expect(row.locator('input')).toHaveValue(String(v));
    }
    const ex = limits.getByTestId('exchange-settings');
    await expect(ex).toBeVisible();
    for (const k of STATUS_KEYS) {
      const sel = ex.getByTestId(`ex-status-${k}`);
      await expect(sel).toHaveValue('warning');
      await expect(sel.locator('option')).toHaveText(['warning', 'down', 'off'].map((x) => tr(`infra.s6.settings.status.${x}`, {}, lang)));
      await expect(ex.locator(`[data-limit="${k}"]`)).toContainText(tr(`infra.limits.why.${k}`, {}, lang));
    }
    await expect(ex.getByTestId('ex-settings-save')).toBeDisabled();
    expect(errors).toEqual([]);
    await page.context().close();
  });
}

// ------------------------------------------------------------------------------------------------ item 24
for (const [lang, width] of [['en', 1280], ['he', 390]] as const) {
  test(`item 24: down below warning refused; a saved warning bound is the queue sensor's bound "from setting" — ${lang}, ${width} px`, async ({ browser }) => {
    test.setTimeout(300_000);
    const value = lang === 'en' ? 7 : 9;
    const { page, errors, answers } = await open(browser, lang, width);
    try {
      const limits = await features(page);
      const warn = limits.locator('[data-limit="infra_exchange_queue_warning"] input');
      const down = limits.locator('[data-limit="infra_exchange_queue_down"] input');
      await warn.fill('600');
      await expect(limits.locator('[data-limit="infra_exchange_queue_down"]').getByTestId('limit-error')).toBeVisible();
      await expect(limits.getByTestId('limits-save')).toBeDisabled();
      await warn.fill(String(value));
      await expect(limits.getByTestId('limit-error')).toHaveCount(0);
      await expect(down).toHaveValue('500');
      const saved = page.waitForResponse((r) => r.request().method() === 'PUT' && new URL(r.url()).pathname === '/api/settings');
      await limits.getByTestId('limits-save').click();
      expect((await saved).status()).toBe(200);
      expect((await admin.get('/api/settings')).infra_exchange_queue_warning).toBe(value);
      // the next collection evaluates the queue channels with the new bound (no rebind)
      let ch: any = null;
      await expect
        .poll(
          async () => {
            await collectNow(admin, lab!.members['QA-EXSE-01'], 'winrm');
            const q = await queuesSensor();
            ch = (q?.channels ?? []).find((c: any) => c.effective_thresholds?.warning_max);
            return ch?.effective_thresholds.warning_max.value ?? null;
          },
          { timeout: 180_000, intervals: [1000], message: 'the queue bound from the setting' },
        )
        .toBe(value);
      expect(ch.effective_thresholds.warning_max).toMatchObject({ source: 'setting', setting: 'infra_exchange_queue_warning' });
      const q = await queuesSensor();
      await page.goto(`/sensors/${q.id}`);
      const eff = page.locator('[data-testid="effective-bound"][data-bound="warning_max"][data-source="setting"]').first();
      await expect(eff).toBeVisible({ timeout: 30_000 });
      await expect(eff).toContainText(tr('infra.limits.name.infra_exchange_queue_warning', {}, lang));
      await expect(eff).toContainText(String(value));
      await proofs(answers);
      expect(errors).toEqual([]);
    } finally {
      await admin.put('/api/settings', { infra_exchange_queue_warning: LIMITS.infra_exchange_queue_warning });
      await page.context().close();
    }
  });
}

// ------------------------------------------------------------------------------------------------ items 26 / 27 off
for (const [lang, width] of [['he', 1280], ['en', 390]] as const) {
  test(`items 26 / 27 "off": still shown, never drive the status; back to warning — ${lang}, ${width} px`, async ({ browser }) => {
    test.setTimeout(420_000);
    const { page, errors, answers } = await open(browser, lang, width);
    try {
      let limits = await features(page);
      let ex = limits.getByTestId('exchange-settings');
      for (const k of STATUS_KEYS) await ex.getByTestId(`ex-status-${k}`).selectOption('off');
      let saved = page.waitForResponse((r) => r.request().method() === 'PUT' && new URL(r.url()).pathname === '/api/settings');
      await ex.getByTestId('ex-settings-save').click();
      expect((await saved).request().postDataJSON()).toEqual(Object.fromEntries(STATUS_KEYS.map((k) => [k, 'off'])));
      const s = await admin.get('/api/settings');
      for (const k of STATUS_KEYS) expect(s[k]).toBe('off');
      // the next collection: shown (named in the message), not driving the status
      await expect
        .poll(
          async () => {
            // item 26 is evaluated with the organisation's LDAP collection, item 27 with the cmdlets'
            await collectNow(admin, lab!.org, 'ldap');
            await collectNow(admin, lab!.org, 'psrp');
            return [(await rollup('databases_not_preferred'))?.status, (await rollup('servers_in_maintenance'))?.status];
          },
          { timeout: 180_000, intervals: [1000], message: 'the rollups no longer warn' },
        )
        .toEqual(['up', 'up']);
      const np = await rollup('databases_not_preferred');
      const mt = await rollup('servers_in_maintenance');
      expect(np.status_message ?? '').toContain('DB-SE-02');
      expect(mt.status_message ?? '').toContain('QA-EXSE-02');
      // the card still lists the database (item 26 is shown)
      await page.goto(`/devices/${lab!.org}`);
      const card = page.locator(`[data-testid="ex-card"][data-binding="${lab!.binding}"]`);
      await expect(card.getByTestId('ex-notpreferred-row').filter({ hasText: 'DB-SE-02' })).toBeVisible({ timeout: 60_000 });
      // the sensor page: "off — shown only, never drives the status", linked to the setting
      for (const [sen, key] of [[np, 'infra_exchange_db_not_preferred_status'], [mt, 'infra_exchange_maintenance_status']] as const) {
        await page.goto(`/sensors/${sen.id}`);
        const st = page.getByTestId('effective-status').first();
        await expect(st).toHaveAttribute('data-value', 'off', { timeout: 30_000 });
        await expect(st).toContainText(tr('infra.s6.bound.statusValue.off', {}, lang));
        await expect(st).toContainText(tr(`infra.limits.name.${key}`, {}, lang));
      }
      // back to warning from the form
      limits = await features(page);
      ex = limits.getByTestId('exchange-settings');
      for (const k of STATUS_KEYS) await expect(ex.getByTestId(`ex-status-${k}`)).toHaveValue('off');
      for (const k of STATUS_KEYS) await ex.getByTestId(`ex-status-${k}`).selectOption('warning');
      saved = page.waitForResponse((r) => r.request().method() === 'PUT' && new URL(r.url()).pathname === '/api/settings');
      await ex.getByTestId('ex-settings-save').click();
      expect((await saved).status()).toBe(200);
      await expect
        .poll(
          async () => {
            // item 26 is evaluated with the organisation's LDAP collection, item 27 with the cmdlets'
            await collectNow(admin, lab!.org, 'ldap');
            await collectNow(admin, lab!.org, 'psrp');
            return [(await rollup('databases_not_preferred'))?.status, (await rollup('servers_in_maintenance'))?.status];
          },
          { timeout: 180_000, intervals: [1000], message: 'the rollups warn again' },
        )
        .toEqual(['warning', 'warning']);
      await proofs(answers);
      expect(errors).toEqual([]);
    } finally {
      await admin.put('/api/settings', Object.fromEntries(STATUS_KEYS.map((k) => [k, 'warning'])));
      await page.context().close();
    }
  });
}

// ------------------------------------------------------------------------------------------------ Kerberos: FQDN only
const bindingParams = async (): Promise<any> =>
  ((await admin.get(`/api/devices/${lab!.org}/bindings`)).items as any[]).find((b) => b.id === lab!.binding).params;
const psrpTest = (credentials: Record<string, unknown>) =>
  admin.ctx.fetch('/api/connection-profiles/test', { method: 'POST', data: { kind: 'psrp', device_id: lab!.org, credentials } });

/** Runs `fn` while both members are entered by their short names (the lab's hosts file resolves them to the same
 *  servers); the FQDNs are put back afterwards. */
async function withShortNames<T>(fn: () => Promise<T>): Promise<T> {
  for (const n of Object.keys(SE_HOSTS)) await admin.patch(`/api/devices/${lab!.members[n]}`, { host: SHORT_HOSTS[n] });
  try {
    return await fn();
  } finally {
    for (const n of Object.keys(SE_HOSTS)) await admin.patch(`/api/devices/${lab!.members[n]}`, { host: SE_HOSTS[n] });
  }
}

/** The organisation's PSRP test with the members at their short names: its 502 detail. TLS is pinned to the stub's
 *  certificate (which names the FQDNs only), so the test reaches the Kerberos step. */
async function shortNameFailure(): Promise<{ status: number; body: string; detail: any }> {
  return withShortNames(async () => {
    const r = await psrpTest({ ...psrpCredentials(lab!.psrp), verify_tls: false, ca_pem: null, pinned_sha256: lab!.psrp.ready.cert_sha256 });
    const body = await r.text();
    return { status: r.status(), body, detail: r.status() === 502 ? JSON.parse(body).error.details[0] : null };
  });
}

test('members entered by a short name: spn_unknown naming HTTP/<short> (not auth_failed); the bind preview warns kerberos_short_hostname', async () => {
  test.setTimeout(180_000);
  for (const n of Object.keys(SE_HOSTS)) expect((await admin.get(`/api/devices/${lab!.members[n]}`)).host, `${n}: entered by FQDN`).toBe(SE_HOSTS[n]);
  // the lab as it is (members by FQDN, the keytab holds exactly HTTP/<fqdn>): the PSRP test passes Kerberos
  const ok = await psrpTest(psrpCredentials(lab!.psrp));
  expect(ok.status(), await ok.text()).toBe(200);
  const params = await bindingParams();
  expect((await admin.patch(`/api/bindings/${lab!.binding}`, { params, dry_run: true })).warnings).not.toContain('kerberos_short_hostname');
  // short names: the KDC does not know HTTP/<short>, and the error says which principal (the reason spn_unknown,
  // not the back-off class auth_failed)
  const f = await shortNameFailure();
  expect(f.status, f.body).toBe(502);
  expect({ step: f.detail.step, reason: f.detail.reason }, f.body).toEqual({ step: 'auth', reason: 'spn_unknown' });
  expect(f.detail.message_l10n.en, f.body).toMatch(/^the KDC does not know the service principal HTTP\/qa-exse-0[12](@EXAMPLE\.TEST)?\. /);
  // the network lead's hint: enter the device by its FQDN (as the UI's krb.fqdnHint)
  expect(f.detail.message_l10n.en, f.body).toContain('register the device by its full DNS name (FQDN), e.g. HTTP/<fqdn>');
  expect(f.body).not.toContain(lab!.psrp.password);
  // the organisation's bind preview while they are short: the warning, never a block
  const pv = await withShortNames(() => admin.patch(`/api/bindings/${lab!.binding}`, { params, dry_run: true }));
  expect(pv.warnings).toContain('kerberos_short_hostname');
  expect(await psrpTest(psrpCredentials(lab!.psrp)).then((r) => r.status())).toBe(200);
});

// DEFECT_KRB_SPN_HE (fixed): api.md § [infra-S6] — the PSRP test's `502 message_l10n.he` is the Kerberos reason's own
// Hebrew text (kerberos.HE, kept through the WS-Man handshake): for spn_unknown it names the principal and adds the
// FQDN hint, never the step's Hebrew with the English detail ("שלב האימות נכשל: the KDC does not know …").
test('the short-name error has its own Hebrew text: the principal and the FQDN hint (DEFECT_KRB_SPN_HE)', async () => {
  test.setTimeout(120_000);
  const f = await shortNameFailure();
  expect(f.detail?.reason, f.body).toBe('spn_unknown');
  const he: string = f.detail.message_l10n.he;
  expect(he, f.body).toMatch(/^ה-KDC אינו מכיר את שם השירות \u200eHTTP\/qa-exse-0[12](@EXAMPLE\.TEST)?\u200e\. /);
  expect(he, f.body).toContain('רשמו את ההתקן לפי שם ה-DNS המלא שלו (FQDN)');
  expect(he, f.body).toContain('HTTP/<fqdn>');
  expect(he, f.body).not.toContain('שלב האימות נכשל');
  expect(he, f.body).not.toContain('the KDC does not know');
  expect(f.body).not.toContain(lab!.psrp.password);
});
