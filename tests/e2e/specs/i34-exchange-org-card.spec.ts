// [infra-S6] i34 — the Exchange organisation card (plan S6-Q2; api.md § [infra-S6] `ExchangeOrg`, `ExchangeCmdlets`,
// `…/members/preview`, `…/members`, `…/cmdlets`, `…/privileges/*`; architecture § IT.11.9 / IT.11.10). Real backend +
// the S6 simulators (lib/exchangeSim.ts: fake AD with the synthetic organisation, PSRP stub with Kerberos, WS-Man sim
// as QA-EXSE-01, SMTP sinks and the HTTPS endpoints at localhost), he / en at 1280 / 390:
// - the card: organisation and versions with support, the members and the "new server" notices of the servers that
//   are not members, the DAGs (their Windows cluster not monitored), item 24 transport queues (QA-EXSE-01's counters),
//   item 25 certificates expiring within the warning period (the endpoints' certificate), item 26 databases not on
//   their preferred server; the management cmdlets "not used" with the opt-in offered;
// - the members re-confirm: "Review servers…" reads `members/preview` (no remote call) and confirms the rows chosen;
// - the cmdlets opt-in: the fixed list of the 7 approved commands, the risk, the explicit confirm (Turn on is
//   disabled until ticked) → on (read only); an account with more commands → "collection waits" (blocked) → accept
//   the risk in its dialog → accepted → withdraw → blocked again → opt-out → not used, and nothing more reaches the
//   PSRP stub;
// - with the cmdlets on and collected: the serving server, QA-EXSE-02's queues from the cmdlets, item 27 (the server
//   in maintenance) on the organisation's sensor;
// - at every step the read-only proofs: only allow-listed `Command` objects reached the PSRP stub (never script text),
//   no LDAP write, no mail command, no authenticated / redirected HTTP request; no password in any API answer.
// No global-empty assertion: everything is scoped to this spec's organisation and members. Restores every toggle /
// preference it changes and deletes what it creates.
import { expect, test, type Browser, type Page } from '@playwright/test';
import { ADMIN, Api, BASE_URL, apiAs, defaultGroupId, loginViaApi } from '../lib/helpers';
import { publicFeatures, restoreAccount, saveAccount, setFeatures, setLook, tr, type AccountState } from '../lib/dash';
import { expectReadOnly as expectWinrmReadOnly, winrmCredentials } from '../lib/winrmSim';
import {
  ALL_SERVERS,
  APPROVED,
  CERT_CN,
  CERT_DAYS,
  ORG,
  collectNow,
  deleteExchangeDevice,
  dropOrgLab,
  expectLdapReadOnly,
  expectProbesReadOnly,
  expectPsrpReadOnly,
  orgLab,
  psrpClearLog,
  psrpLog,
  psrpProfile,
  psrpRuns,
  type OrgLab,
} from '../lib/exchangeSim';

test.describe.configure({ mode: 'serial' });

type Lang = 'en' | 'he';
const FEATURES = ['infra_applications', 'infra_mgmt_cmdlets', 'infra_servers', 'audit'] as const;
let admin: Api;
let was: Record<string, boolean> = {};
let state: AccountState | null = null;
let lab: OrgLab | null = null;

test.beforeAll(async () => {
  test.setTimeout(600_000);
  admin = await apiAs();
  const f = await publicFeatures(admin);
  test.skip(!('infra_mgmt_cmdlets' in f), 'the backend does not register infra_mgmt_cmdlets');
  test.skip(!process.env.KDC_DIR, 'no KDC (krb5kdc not installed): the PSRP stub is Kerberos only');
  was = Object.fromEntries(FEATURES.map((n) => [n, !!f[n]]));
  await setFeatures(admin, { infra_applications: true, infra_servers: true, audit: true }); // audit: the opt-in rows
  await setFeatures(admin, { infra_mgmt_cmdlets: true });
  lab = await orgLab(admin, await defaultGroupId(admin), 'qa-i34-org');
});

test.afterAll(async ({ browser }) => {
  if (admin) await dropOrgLab(admin, lab);
  if (Object.keys(was).length) {
    await setFeatures(admin, { infra_mgmt_cmdlets: was.infra_mgmt_cmdlets }).catch(() => undefined);
    await setFeatures(admin, { infra_applications: was.infra_applications, infra_servers: was.infra_servers, audit: was.audit });
  }
  if (state) {
    const ctx = await browser.newContext({ baseURL: BASE_URL });
    const p = await ctx.newPage();
    await loginViaApi(p, ADMIN, '/', { keepPrefs: true });
    await restoreAccount(p, state);
    await ctx.close();
  }
});

async function open(browser: Browser, lang: Lang, width: number): Promise<{ page: Page; errors: string[]; answers: string[]; exchange: string[] }> {
  const ctx = await browser.newContext({ baseURL: BASE_URL, viewport: { width, height: width > 640 ? 1000 : 844 } });
  const page = await ctx.newPage();
  const errors: string[] = [];
  const answers: string[] = [];
  const exchange: string[] = [];
  page.on('pageerror', (e) => errors.push(e.message));
  page.on('request', (r) => {
    const u = new URL(r.url());
    if (u.pathname.startsWith('/api/infra/exchange')) exchange.push(`${r.method()} ${u.pathname}`);
  });
  page.on('response', async (r) => {
    if (new URL(r.url()).pathname.startsWith('/api/')) answers.push(await r.text().catch(() => ''));
  });
  await loginViaApi(page, ADMIN, '/', { keepPrefs: true });
  if (!state) state = await saveAccount(page);
  await setLook(page, lang, 'light');
  return { page, errors, answers, exchange };
}

const org = async (): Promise<any> => admin.get(`/api/infra/exchange/${lab!.binding}`);

/** The organisation device's page with the card of this spec's binding. */
async function card(page: Page) {
  await page.goto(`/devices/${lab!.org}`);
  const c = page.locator(`[data-testid="ex-card"][data-binding="${lab!.binding}"]`);
  await expect(c).toBeVisible({ timeout: 60_000 });
  return c;
}

async function proofs(answers: string[]): Promise<void> {
  await expectPsrpReadOnly(lab!.psrp);
  await expectLdapReadOnly(lab!.ad);
  await expectProbesReadOnly(lab!.ep);
  await expectWinrmReadOnly(lab!.winrm);
  for (const a of answers) for (const s of lab!.secrets) expect(a).not.toContain(s);
}

const sensorsOf = async (dev: number): Promise<any[]> => (await admin.get(`/api/sensors?device_id=${dev}`)).items ?? [];
const orgSensor = async (key: string): Promise<any> =>
  (await sensorsOf(lab!.org)).find((s) => s.binding?.kind === 'rollup' && s.binding?.sensor_key === key) ?? null;

// ------------------------------------------------------------------------------------------------ option A
for (const [lang, width] of [['en', 1280], ['he', 390], ['he', 1280], ['en', 390]] as const) {
  test(`the card: organisation, versions, members and notices, DAGs, items 24-26, cmdlets not used — ${lang}, ${width} px`, async ({ browser }) => {
    test.setTimeout(240_000);
    const o = await org();
    // the API (the card renders exactly this)
    expect(o.org?.name).toBe(ORG);
    expect(o.members.map((m: any) => m.name).sort()).toEqual(['QA-EXSE-01', 'QA-EXSE-02']);
    expect(o.member_notices.map((n: any) => [n.server, n.change]).sort()).toEqual(
      ALL_SERVERS.filter((s) => !s.startsWith('QA-EXSE')).map((s) => [s, 'new']),
    );
    expect(o.dags.map((d: any) => d.name).sort()).toEqual(['QA-DAG-19', 'QA-DAG-SE']);
    expect(o.cmdlets).toMatchObject({ feature_on: true, feature_state: 'on', opt_in: false, credential: true });
    const ex1 = lab!.members['QA-EXSE-01'];
    expect(o.queues.map((q: any) => q.device_id)).toContain(ex1);
    const certs = o.certificates_expiring.filter((c: any) => c.device_id === ex1);
    expect(certs.map((c: any) => c.port).sort((a: number, b: number) => a - b)).toEqual([25, 443, 587]);
    for (const c of certs) {
      expect(c.subject_cn).toBe(CERT_CN);
      expect(c.days_left).toBeGreaterThanOrEqual(CERT_DAYS - 2);
      expect(c.days_left).toBeLessThanOrEqual(CERT_DAYS);
    }

    const { page, errors, answers, exchange } = await open(browser, lang, width);
    const c = await card(page);
    await expect(page.locator('main')).toContainText(tr('infra.s6.card.title', { name: ORG }, lang));
    const versions = c.getByTestId('ex-versions').locator('li');
    await expect(versions).toHaveCount(o.versions.length);
    for (const v of o.versions) {
      const row = versions.filter({ hasText: v.version });
      await expect(row.getByTestId('version-badge')).toHaveAttribute('data-status', v.version_status);
      await expect(row).toContainText(tr('infra.s6.bind.servers', { count: v.servers, n: String(v.servers) }, lang));
    }
    // members and notices
    const members = c.getByTestId('ex-member');
    await expect(members).toHaveCount(2);
    for (const n of ['QA-EXSE-01', 'QA-EXSE-02']) await expect(c.getByTestId('ex-members')).toContainText(n);
    await expect(members.and(page.locator('[data-removed="true"]'))).toHaveCount(0);
    const notices = c.getByTestId('ex-notices').locator('li[data-change="new"]');
    await expect(notices).toHaveCount(3);
    for (const n of o.member_notices) await expect(c.getByTestId('ex-notices')).toContainText(tr('infra.s6.card.notice.new', { server: n.server }, lang));
    // DAGs: neither has its Windows cluster bound here
    await expect(c.getByTestId('ex-dag')).toHaveCount(2);
    for (const d of await c.getByTestId('ex-dag').all()) await expect(d).toContainText(tr('infra.s6.card.dagNoCluster', {}, lang));
    // item 26 without the cmdlets: DB-SE-02 runs on QA-EXSE-01 (its counters, joined), its preferred server is QA-EXSE-02
    const d = o.databases_not_preferred.find((x: any) => x.database === 'DB-SE-02');
    expect(d).toMatchObject({ preferred: 'QA-EXSE-02' });
    expect(d.mounted_on.toLowerCase()).toBe('qa-exse-01');
    await expect(c.getByTestId('ex-notpreferred-row')).toHaveCount(o.databases_not_preferred.length);
    await expect(c.getByTestId('ex-notpreferred-row').filter({ hasText: 'DB-SE-02' })).toHaveText(
      tr('infra.s6.card.notPreferredRow', { database: 'DB-SE-02', on: d.mounted_on, preferred: d.preferred }, lang),
    );
    // item 24: the queues of QA-EXSE-01 (its counters)
    const q1 = o.queues.find((q: any) => q.device_id === ex1);
    await expect(c.getByTestId('ex-queue').filter({ hasText: 'QA-EXSE-01' })).toContainText(
      tr('infra.s6.card.queueRow', { total: String(q1.total), poison: String(q1.poison) }, lang),
    );
    // item 25: the endpoints' certificate on 25 / 587 / 443, expiring within the 60-day warning
    const rows = c.getByTestId('ex-cert');
    await expect(rows).toHaveCount(o.certificates_expiring.length);
    for (const port of [25, 587, 443]) {
      const r = rows.filter({ hasText: `QA-EXSE-01:${port}` });
      await expect(r).toHaveCount(1);
      await expect(r).toContainText(CERT_CN);
      const days = certs.find((x: any) => x.port === port).days_left;
      await expect(r).toContainText(tr('infra.s6.card.certDays', { count: days, n: String(days) }, lang));
    }
    // the management cmdlets: not used for this organisation, the opt-in offered (a credential is set)
    const cm = c.getByTestId('ex-cmdlets');
    await expect(cm).toHaveAttribute('data-state', 'not_opted');
    await expect(cm.getByTestId('ex-cmdlets-notopted')).toHaveText(tr('infra.s6.card.notOpted', {}, lang));
    await expect(cm.getByTestId('ex-cmdlets-nocred')).toHaveCount(0);
    await expect(cm.getByTestId('ex-optin')).toBeVisible();
    expect(exchange.every((r) => r.startsWith('GET '))).toBe(true);
    expect((await psrpLog(lab!.psrp)).filter((e) => e.op === 'create'), 'option B is not used: no PSRP connection').toEqual([]);
    await proofs(answers);
    expect(errors).toEqual([]);
    await page.context().close();
  });
}

// ------------------------------------------------------------------------------------------------ members re-confirm
for (const [lang, width] of [['en', 1280], ['he', 390]] as const) {
  test(`members re-confirm: "Review servers…" from members/preview, the rows chosen are confirmed — ${lang}, ${width} px`, async ({ browser }) => {
    test.setTimeout(180_000);
    const prev = await admin.get(`/api/infra/exchange/${lab!.binding}/members/preview`);
    expect(Object.fromEntries(prev.items.map((s: any) => [s.name, s.action]))).toEqual({
      'QA-EX16-01': 'create',
      'QA-EX19-01': 'create',
      'QA-EX19-02': 'create',
      'QA-EXSE-01': 'link',
      'QA-EXSE-02': 'link',
    });
    const { page, errors, answers, exchange } = await open(browser, lang, width);
    const c = await card(page);
    const before = (await psrpLog(lab!.psrp)).length;
    const searches = await expectLdapReadOnly(lab!.ad);
    await c.getByTestId('ex-members-open').click();
    const dlg = page.getByTestId('ex-members-dialog');
    await expect(dlg).toBeVisible();
    await expect(dlg.getByTestId('exchange-server')).toHaveCount(5);
    for (const s of prev.items) {
      const row = dlg.locator(`[data-testid="exchange-server"][data-server="${s.name}"]`);
      await expect(row).toHaveAttribute('data-action', s.action);
      await expect(row).toContainText(s.dns_name);
    }
    await expect(dlg.getByTestId('exchange-counts')).toHaveText(tr('infra.s6.bind.counts', { link: '2', create: '3', skip: '0' }, lang));
    // the three servers that are not members: skipped (nothing created)
    for (const n of ['QA-EX16-01', 'QA-EX19-01', 'QA-EX19-02']) {
      await dlg.locator(`[data-testid="exchange-server"][data-server="${n}"]`).getByTestId('exchange-action').selectOption('skip');
    }
    await expect(dlg.getByTestId('exchange-counts')).toHaveText(tr('infra.s6.bind.counts', { link: '2', create: '0', skip: '3' }, lang));
    const sent = page.waitForRequest((r) => r.method() === 'POST' && new URL(r.url()).pathname === `/api/infra/exchange/${lab!.binding}/members`);
    await dlg.getByTestId('ex-members-do').click();
    const body = (await sent).postDataJSON();
    expect(Object.fromEntries(body.items.map((i: any) => [i.server, i.action]))).toEqual({
      'QA-EX16-01': 'skip',
      'QA-EX19-01': 'skip',
      'QA-EX19-02': 'skip',
      'QA-EXSE-01': 'link',
      'QA-EXSE-02': 'link',
    });
    await expect(dlg).toHaveCount(0);
    await expect(page.getByText(tr('infra.s6.card.membersDone', { linked: '2', created: '0', skipped: '3' }, lang))).toBeVisible();
    const o = await org();
    expect(o.members.map((m: any) => m.name).sort()).toEqual(['QA-EXSE-01', 'QA-EXSE-02']);
    // the preview and the confirm reach neither the directory nor a member server
    expect(exchange).toContain(`GET /api/infra/exchange/${lab!.binding}/members/preview`);
    expect(await expectLdapReadOnly(lab!.ad)).toBe(searches);
    expect((await psrpLog(lab!.psrp)).length).toBe(before);
    await proofs(answers);
    expect(errors).toEqual([]);
    await page.context().close();
  });
}

// ------------------------------------------------------------------------------------------------ the cmdlets opt-in
for (const [lang, width] of [['en', 1280], ['he', 390]] as const) {
  test(`cmdlets: the 7 approved commands, explicit confirm → on; more commands → blocked → accept → withdraw → opt-out — ${lang}, ${width} px`, async ({ browser }) => {
    test.setTimeout(300_000);
    await psrpProfile(lab!.psrp, 'exact');
    await psrpClearLog(lab!.psrp);
    const { page, errors, answers } = await open(browser, lang, width);
    const c = await card(page);
    const cm = c.getByTestId('ex-cmdlets');
    await expect(cm).toHaveAttribute('data-state', 'not_opted');

    // the opt-in dialog: the fixed list, the risk, Turn on only after the explicit tick
    await cm.getByTestId('ex-optin').click();
    const dlg = page.getByTestId('ex-optin-dialog');
    await expect(dlg).toBeVisible();
    // the fixed list as shown: each approved cmdlet with the parameter the product always sends
    await expect(dlg.getByTestId('ex-cmdlets-list').locator('li')).toHaveText(
      APPROVED.map((x) => (['Get-MailboxDatabase', 'Get-DatabaseAvailabilityGroup'].includes(x) ? `${x} -Status` : x)),
    );
    await expect(dlg.getByTestId('ex-cmdlets-list')).toContainText(tr('infra.s6.card.cmdletsFixed', {}, lang));
    await expect(dlg.getByTestId('ex-cmdlets-list').locator('input, textarea, select')).toHaveCount(0);
    await expect(dlg.getByTestId('ex-optin-risk')).toHaveText(tr('infra.s6.card.optInRisk', {}, lang));
    await expect(dlg.getByTestId('ex-optin-do')).toBeDisabled();
    // cancel: nothing changes, nothing is sent
    await page.keyboard.press('Escape');
    await expect(dlg).toHaveCount(0);
    expect((await org()).cmdlets.opt_in).toBe(false);
    expect(await psrpLog(lab!.psrp)).toEqual([]);
    await cm.getByTestId('ex-optin').click();
    await dlg.getByRole('checkbox').check();
    await dlg.getByTestId('ex-optin-do').click();
    await expect(dlg).toHaveCount(0, { timeout: 60_000 });
    await expect(cm).toHaveAttribute('data-state', 'on');
    await expect(cm.getByTestId('ex-cmdlets-on')).toContainText(ADMIN.username);
    let o = await org();
    expect(o.cmdlets).toMatchObject({ opt_in: true, opt_in_by: ADMIN.username });
    expect(o.cmdlets.privileges.state).toBe('read_only');
    expect((await psrpRuns(lab!.psrp))[0], 'the opt-in runs the privilege check first').toBe('Get-Command');
    const audit = (await admin.get('/api/audit?page_size=50')).items.map((i: any) => i.action);
    expect(audit).toContain('infra_exchange.cmdlets_on');

    // an account with more commands: "Check now" → collection waits
    await psrpProfile(lab!.psrp, 'excess');
    await cm.getByTestId('ex-check').click();
    await expect(cm).toHaveAttribute('data-state', 'blocked', { timeout: 60_000 });
    await expect(cm.getByTestId('ex-cmdlets-blocked')).toHaveText(tr('infra.s6.card.blocked', {}, lang));
    o = await org();
    expect(o.cmdlets.privileges).toMatchObject({ state: 'excess', blocking: true });
    for (const x of ['Set-Mailbox', 'New-MailboxExportRequest', 'Remove-MailboxDatabase']) await expect(cm).toContainText(x);
    // accept the risk: its own dialog, explicit tick, the digest shown is sent
    await cm.getByTestId('ex-accept').click();
    const acc = page.getByTestId('ex-accept-dialog');
    await expect(acc).toBeVisible();
    await expect(acc).toContainText(tr('infra.s6.card.acceptBody', {}, lang));
    await expect(acc.getByTestId('ex-accept-do')).toBeDisabled();
    await acc.getByRole('checkbox').check();
    const sent = page.waitForRequest((r) => r.method() === 'POST' && r.url().endsWith(`/api/infra/exchange/${lab!.binding}/privileges/accept`));
    await acc.getByTestId('ex-accept-do').click();
    expect((await sent).postDataJSON()).toEqual({ digest: o.cmdlets.privileges.digest, confirm: 'accept_risk' });
    await expect(acc).toHaveCount(0);
    await expect(cm).toHaveAttribute('data-state', 'on');
    await expect(cm.getByTestId('ex-accepted')).toBeVisible();
    expect((await org()).cmdlets.risk).toMatchObject({ accepted: true, current: true, accepted_by: ADMIN.username });
    // withdraw: blocked again
    await cm.getByTestId('ex-withdraw').click();
    const wd = page.getByTestId('ex-withdraw-dialog');
    await expect(wd).toContainText(tr('infra.s6.card.withdrawBody', {}, lang));
    await wd.getByTestId('ex-withdraw-do').click();
    await expect(wd).toHaveCount(0);
    await expect(cm).toHaveAttribute('data-state', 'blocked');
    expect((await org()).cmdlets.risk.accepted).toBe(false);

    // opt-out: its confirm, then nothing more reaches the PSRP stub
    await cm.getByTestId('ex-optout').click();
    const off = page.getByTestId('ex-optout-dialog');
    await expect(off).toContainText(tr('infra.s6.card.optOutBody', {}, lang));
    await psrpProfile(lab!.psrp, 'exact');
    await expectPsrpReadOnly(lab!.psrp);
    await psrpClearLog(lab!.psrp);
    await off.getByTestId('ex-optout-do').click();
    await expect(off).toHaveCount(0);
    await expect(cm).toHaveAttribute('data-state', 'not_opted');
    o = await org();
    expect(o.cmdlets).toMatchObject({ opt_in: false, serving_server: null });
    await collectNow(admin, lab!.org, 'ldap');
    expect(await psrpLog(lab!.psrp), 'opted out: no PSRP connection').toEqual([]);
    const actions = (await admin.get('/api/audit?page_size=50')).items.map((i: any) => i.action);
    for (const a of ['infra_exchange.cmdlets_off', 'infra_exchange.risk_accept', 'infra_exchange.risk_withdraw']) expect(actions).toContain(a);
    await proofs(answers);
    expect(errors).toEqual([]);
    await page.context().close();
  });
}

// ------------------------------------------------------------------------------------------------ option B collected
test.describe('cmdlets on and collected', () => {
  test.beforeAll(async () => {
    test.setTimeout(420_000);
    await psrpProfile(lab!.psrp, 'exact');
    const c = await admin.put(`/api/infra/exchange/${lab!.binding}/cmdlets`, { enabled: true, confirm: 'enable_cmdlets' });
    expect(c.privileges.state).toBe('read_only');
    // `mounted_on` is confirmed by a second collection; the rollups read the stored rows on the next one
    await expect
      .poll(
        async () => {
          await collectNow(admin, lab!.org, 'psrp');
          const o = await org();
          return o.queues.length === 2 && o.databases_not_preferred.length > 0 && !!o.cmdlets.serving_server ? 'collected' : 'waiting';
        },
        { timeout: 360_000, intervals: [1000], message: 'option B collected (queues of both members, mounted-on)' },
      )
      .toBe('collected');
    await collectNow(admin, lab!.org, 'psrp');
  });
  test.afterAll(async () => {
    await admin.put(`/api/infra/exchange/${lab!.binding}/cmdlets`, { enabled: false });
  });

  for (const [lang, width] of [['he', 1280], ['en', 390]] as const) {
    test(`serving server, QA-EXSE-02's queues from the cmdlets, item 26 row, item 27 sensor — ${lang}, ${width} px`, async ({ browser }) => {
      test.setTimeout(180_000);
      const o = await org();
      const ex2 = lab!.members['QA-EXSE-02'];
      expect(o.cmdlets.serving_server).toEqual({ device_id: lab!.members['QA-EXSE-01'], name: 'QA-EXSE-01' });
      expect(o.databases_not_preferred).toEqual(expect.arrayContaining([expect.objectContaining({ database: 'DB-SE-02' })]));
      const q2 = o.queues.find((q: any) => q.device_id === ex2);
      expect(q2).toBeTruthy();
      const { page, errors, answers } = await open(browser, lang, width);
      const c = await card(page);
      const cm = c.getByTestId('ex-cmdlets');
      await expect(cm).toHaveAttribute('data-state', 'on');
      await expect(cm.getByTestId('ex-serving')).toContainText('QA-EXSE-01');
      await expect(c.getByTestId('ex-queue').filter({ hasText: 'QA-EXSE-02' })).toBeVisible();
      const row = c.getByTestId('ex-notpreferred-row').filter({ hasText: 'DB-SE-02' });
      const d = o.databases_not_preferred.find((x: any) => x.database === 'DB-SE-02');
      await expect(row).toHaveText(tr('infra.s6.card.notPreferredRow', { database: 'DB-SE-02', on: d.mounted_on, preferred: d.preferred }, lang));
      // items 26 / 27 on the organisation's rollups (defaults: warning), naming the database / server
      const notPref = await orgSensor('databases_not_preferred');
      expect(notPref.status).toBe('warning');
      expect(notPref.status_message).toContain('DB-SE-02');
      const maint = await orgSensor('servers_in_maintenance');
      expect(maint.status).toBe('warning');
      expect(maint.status_message).toContain('QA-EXSE-02');
      await proofs(answers);
      expect(errors).toEqual([]);
      await page.context().close();
    });
  }
});

// ------------------------------------------------------------------------------------------------ known defects
// DEFECT_VERSIONS (reported, S6-Q2): exchange_org.yaml has no `supported_versions`, so every version of the
// organisation reads `unknown` with no support (bind dialog and card); the contract (plan S6-04, architecture IT.11.14)
// says SE supported, 2019 / 2016 best effort. Expected to fail until fixed (then remove `test.fail`).
test('known defect: the organisation\'s versions carry their support (SE supported, 2019 / 2016 best effort)', async () => {
  test.fail(true, 'DEFECT_VERSIONS: exchange_org has no supported_versions');
  const o = await org();
  expect(Object.fromEntries(o.versions.map((v: any) => [v.version, v.version_status]))).toEqual({
    '15.2.2562.17': 'supported',
    '15.2.1748.10': 'best_effort',
    '15.1.2507.6': 'best_effort',
  });
});

// DEFECT_CONFIRM_BIND (reported, S6-Q2): a member's `exchange_server` / `exchange_endpoints` bound by the members
// confirm (`bind_defaults`, no dry run) gets no version until the daily version probe, so every query but the version
// probe stays unsupported (no services, queues, mounted databases, events), and its instance sets (`cert_*`) are never
// created (the card's certificate CN stays empty). Expected to fail until fixed (then remove `test.fail`).
test('known defect: a member bound by the confirm collects its queries and keeps its certificate sets', async () => {
  test.fail(true, 'DEFECT_CONFIRM_BIND: bindings of the members confirm wait for the daily version probe, no sets');
  test.setTimeout(240_000);
  const g = await defaultGroupId(admin);
  const dev = (await admin.post('/api/devices', { group_id: g, name: 'QA-EX19-01', host: 'localhost', auto_sensors: [], infra_kind: 'server' })).id;
  try {
    await admin.put(`/api/devices/${dev}/node-credentials/winrm`, { credentials: winrmCredentials(lab!.winrm) });
    const r = await admin.post(`/api/infra/exchange/${lab!.binding}/members`, {
      items: [{ server: 'QA-EX19-01', action: 'link', device_id: dev, bind: ['exchange_server', 'exchange_endpoints'] }],
    });
    expect(r.linked).toBe(1);
    await collectNow(admin, dev, 'winrm');
    await collectNow(admin, dev, 'http');
    await expect
      .poll(
        async () => {
          await collectNow(admin, dev, 'winrm');
          await collectNow(admin, dev, 'http');
          const bs = (await admin.get(`/api/devices/${dev}/bindings`)).items;
          const srv = bs.find((b: any) => b.template_id === 'exchange_server');
          const ep = bs.find((b: any) => b.template_id === 'exchange_endpoints');
          return { version: !!srv?.detected_version, queues: srv?.queries.find((q: any) => q.id === 'transport_queues')?.supported, sets: ep?.set_count };
        },
        { timeout: 90_000, intervals: [2000] },
      )
      .toEqual({ version: true, queues: true, sets: 3 });
  } finally {
    await deleteExchangeDevice(admin, dev);
    await collectNow(admin, lab!.org, 'ldap');
  }
});
