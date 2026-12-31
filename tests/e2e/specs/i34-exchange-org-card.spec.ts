// [infra-S6] i34 — the Exchange organisation: its read, its link set-up and the management cmdlets (plan S6-Q2;
// api.md § [infra-S6] `ExchangeOrg`, `ExchangeCmdlets`, `…/members/preview`, `…/members`, `…/privileges/*`;
// architecture § IT.11.9 / IT.11.10). [1.11 stage D] (api.md § [1.11 stage D] "What is removed", "Management cmdlets:
// risk acceptance"): the organisation card (H1) and its read GET /api/infra/exchange/{id} (404) are removed; the
// kept `PUT …/server-order` still answers the `ExchangeOrg` object (lib/exchangeSim.ts `orgRead`); the set-up stays on
// the organisation's link (Templates tab: "Confirm servers…", the cmdlet account's "Check now", accept / withdraw);
// running the cmdlets at all is a risk accepted on the device's PowerShell collection sensor (replaces the 1.10
// toggle and opt-in, H6). Real backend + the S6 simulators (lib/exchangeSim.ts: fake AD with the synthetic
// organisation, PSRP stub with Kerberos, WS-Man sim as QA-EXSE-01, SMTP sinks and the HTTPS endpoints at localhost),
// he / en at 1280 / 390:
// - the organisation as read: name, versions, the members and the "new server" notices of the servers that are not
//   members, the DAGs, item 24 transport queues (QA-EXSE-01's counters), item 25 certificates expiring within the
//   warning period (the endpoints' certificate), item 26 databases not on their preferred server; no card on the
//   device page; the link set-up offered; the PowerShell collection sensor: risk not accepted;
// - the members re-confirm: "Confirm servers…" reads `members/preview` (no remote call) and confirms the rows chosen;
// - the cmdlets: the risk accepted on the PowerShell collection sensor (warning, explicit tick, cancel changes
//   nothing); the link's check: the fixed list of the 7 approved commands, read-only; an account with more commands
//   → "collection waits" (blocked) → accept the privileges risk in its dialog → accepted → withdraw → blocked again →
//   the sensor's risk withdrawn → nothing more reaches the PSRP stub;
// - with the cmdlets accepted and collected: the serving server, QA-EXSE-02's queues from the cmdlets, item 26,
//   item 27 (the server in maintenance) on the organisation's sensors;
// - at every step the read-only proofs: only allow-listed `Command` objects reached the PSRP stub (never script text),
//   no LDAP write, no mail command, no authenticated / redirected HTTP request; no password in any API answer.
// Removed with H1 / H6 (behaviour that no longer exists by decision): the card's display (version badges, member /
// notice / DAG / queue / certificate / not-preferred rows) and the 1.10 opt-in / opt-out dialogs and their audit.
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
  orgRead,
  psrpClearLog,
  psrpLog,
  psrpProfile,
  psrpRuns,
  psrpSensor,
  setCmdletsRisk,
  type OrgLab,
} from '../lib/exchangeSim';

test.describe.configure({ mode: 'serial' });

type Lang = 'en' | 'he';
const FEATURES = ['audit'] as const;
let admin: Api;
let was: Record<string, boolean> = {};
let state: AccountState | null = null;
let lab: OrgLab | null = null;

test.beforeAll(async () => {
  test.setTimeout(600_000);
  admin = await apiAs();
  test.skip(!process.env.KDC_DIR, 'no KDC (krb5kdc not installed): the PSRP stub is Kerberos only');
  // [1.11 stage D] no area / cmdlets toggle any more (api.md § [1.11 stage D] "What is removed")
  const f = await publicFeatures(admin);
  was = Object.fromEntries(FEATURES.map((n) => [n, !!f[n]]));
  await setFeatures(admin, { audit: true }); // audit: the risk rows
  lab = await orgLab(admin, await defaultGroupId(admin), 'qa-i34-org');
});

test.afterAll(async ({ browser }) => {
  if (admin) await dropOrgLab(admin, lab);
  if (Object.keys(was).length) await setFeatures(admin, { audit: was.audit });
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

/** [1.11 stage D] H1: the organisation as read (the kept server-order answer; GET …/exchange/{id} is removed). */
const org = async (): Promise<any> => orgRead(admin, lab!.binding);
/** [1.11 stage D] The link's cmdlet-account check (its answer is the `ExchangeCmdlets` part). */
const check = async (): Promise<any> => admin.post(`/api/infra/exchange/${lab!.binding}/privileges/check`);

/** [1.11 stage D] The Exchange set-up of the organisation's link (Templates tab of the organisation device). */
async function setup(page: Page) {
  await page.goto(`/devices/${lab!.org}?tab=templates`);
  const c = page.getByTestId('link-setup-exchange');
  await expect(c).toBeVisible({ timeout: 60_000 });
  return c;
}

/** [1.11 stage D] The organisation device's PowerShell collection sensor page with its risk acceptance. */
async function riskCard(page: Page) {
  const sen = await psrpSensor(admin, lab!.org);
  expect(sen, 'the PowerShell collection sensor').toBeTruthy();
  await page.goto(`/sensors/${sen.id}`);
  const r = page.getByTestId('risk-acceptance');
  await expect(r).toBeVisible({ timeout: 60_000 });
  return { r, sensor: sen };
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
  test(`the organisation as read, no card, the link set-up, cmdlets not accepted — ${lang}, ${width} px`, async ({ browser }) => {
    test.setTimeout(240_000);
    expect((await admin.ctx.get(`/api/infra/exchange/${lab!.binding}`)).status(), 'H1: the card read is removed').toBe(404);
    const o = await org();
    // the organisation as the server reads it
    expect(o.org?.name).toBe(ORG);
    expect(o.members.map((m: any) => m.name).sort()).toEqual(['QA-EXSE-01', 'QA-EXSE-02']);
    expect(o.member_notices.map((n: any) => [n.server, n.change]).sort()).toEqual(
      ALL_SERVERS.filter((s) => !s.startsWith('QA-EXSE')).map((s) => [s, 'new']),
    );
    expect(o.dags.map((d: any) => d.name).sort()).toEqual(['QA-DAG-19', 'QA-DAG-SE']);
    expect(o.cmdlets).toMatchObject({ credential: true, serving_server: null });
    expect(o.cmdlets.risk.accepted).toBe(false);
    const ex1 = lab!.members['QA-EXSE-01'];
    expect(o.queues.map((q: any) => q.device_id)).toContain(ex1);
    const certs = o.certificates_expiring.filter((c: any) => c.device_id === ex1);
    expect(certs.map((c: any) => c.port).sort((a: number, b: number) => a - b)).toEqual([25, 443, 587]);
    for (const c of certs) {
      expect(c.subject_cn).toBe(CERT_CN);
      expect(c.days_left).toBeGreaterThanOrEqual(CERT_DAYS - 2);
      expect(c.days_left).toBeLessThanOrEqual(CERT_DAYS);
    }

    // item 26 without the cmdlets: DB-SE-02 runs on QA-EXSE-01 (its counters, joined), its preferred server is QA-EXSE-02
    const d = o.databases_not_preferred.find((x: any) => x.database === 'DB-SE-02');
    expect(d).toMatchObject({ preferred: 'QA-EXSE-02' });
    expect(d.mounted_on.toLowerCase()).toBe('qa-exse-01');
    expect(o.dags.map((x: any) => x.cluster_binding_id ?? null), 'neither DAG has its Windows cluster bound here').toEqual([null, null]);

    const { page, errors, answers, exchange } = await open(browser, lang, width);
    // the device page: no organisation card (H1), the organisation's sensors listed
    await page.goto(`/devices/${lab!.org}`);
    await expect(page.locator('main h1')).toBeVisible();
    await page.waitForLoadState('networkidle');
    await expect(page.getByTestId('ex-card')).toHaveCount(0);
    const notPref = await orgSensor('databases_not_preferred');
    expect(notPref, 'the item 26 rollup').toBeTruthy();
    await expect(page.locator('main')).toContainText(notPref.name);
    // the link set-up: members confirm and the cmdlet account check offered, nothing checked yet
    const c = await setup(page);
    await expect(c.getByTestId('ex-members-open')).toBeVisible();
    await expect(c.getByTestId('ex-cmdlets')).toHaveAttribute('data-checked', 'false');
    await expect(c.getByTestId('ex-check')).toBeVisible();
    // the management cmdlets: not accepted on the PowerShell collection sensor
    const { r } = await riskCard(page);
    await expect(r).toHaveAttribute('data-accepted', 'false');
    await expect(r.getByTestId('risk-off')).toContainText(tr('risk.off', {}, lang));
    await expect(r.getByTestId('risk-accept')).toBeVisible();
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
      // not members, no device: offered as skip (owner decision), created only when chosen
      'QA-EX16-01': 'skip',
      'QA-EX19-01': 'skip',
      'QA-EX19-02': 'skip',
      'QA-EXSE-01': 'link',
      'QA-EXSE-02': 'link',
    });
    const { page, errors, answers, exchange } = await open(browser, lang, width);
    const c = await setup(page);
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
    // the three servers that are not members: skipped by default (nothing created), each saying so
    await expect(dlg.getByTestId('exchange-counts')).toHaveText(tr('infra.s6.bind.counts', { link: '2', create: '0', skip: '3' }, lang));
    for (const n of ['QA-EX16-01', 'QA-EX19-01', 'QA-EX19-02']) {
      await expect(
        dlg.locator(`[data-testid="exchange-server"][data-server="${n}"]`).getByTestId('exchange-skipped'),
      ).toHaveText(tr('infra.s6.bind.skippedUnmatched', {}, lang));
    }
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

// ------------------------------------------------------------------------------------------------ the cmdlets
// [1.11 stage D] (H6) the 1.10 opt-in is replaced by the risk accepted on the PowerShell collection sensor; the
// privileges accept / withdraw of the cmdlet account stay on the organisation's link.
for (const [lang, width] of [['en', 1280], ['he', 390]] as const) {
  test(`cmdlets: risk accepted on the sensor; the 7 approved commands, read only; more commands → blocked → accept → withdraw; risk withdrawn → no PSRP — ${lang}, ${width} px`, async ({ browser }) => {
    test.setTimeout(300_000);
    await psrpProfile(lab!.psrp, 'exact');
    await psrpClearLog(lab!.psrp);
    const { page, errors, answers } = await open(browser, lang, width);
    let { r, sensor } = await riskCard(page);
    await expect(r).toHaveAttribute('data-accepted', 'false');

    // the risk dialog: the warning, "Accept" only after the explicit tick; cancel changes nothing, sends nothing
    await r.getByTestId('risk-accept').click();
    const dlg = page.getByTestId('risk-accept-dialog');
    await expect(dlg).toBeVisible();
    await expect(dlg.getByTestId('risk-warning')).toContainText(tr('risk.warnBody', {}, lang));
    await expect(dlg.getByTestId('risk-accept-do')).toBeDisabled();
    await page.keyboard.press('Escape');
    await expect(dlg).toHaveCount(0);
    expect((await admin.get(`/api/sensors/${sensor.id}/risk-acceptance`)).accepted).toBe(false);
    expect(await psrpLog(lab!.psrp)).toEqual([]);
    await r.getByTestId('risk-accept').click();
    await dlg.getByRole('checkbox').check();
    const put = page.waitForRequest((q) => q.method() === 'PUT' && new URL(q.url()).pathname === `/api/sensors/${sensor.id}/risk-acceptance`);
    await dlg.getByTestId('risk-accept-do').click();
    expect((await put).postDataJSON()).toEqual({ accepted: true, confirm: 'accept_risk' });
    await expect(dlg).toHaveCount(0, { timeout: 60_000 });
    await expect(r).toHaveAttribute('data-accepted', 'true');
    await expect(r.getByTestId('risk-accepted')).toContainText(ADMIN.username);
    expect(await admin.get(`/api/sensors/${sensor.id}/risk-acceptance`)).toMatchObject({ accepted: true, accepted_by: ADMIN.username });
    let audit = (await admin.get('/api/audit?page_size=50')).items.map((i: any) => i.action);
    expect(audit).toContain('sensor.risk_accept');
    // the accept re-plans the collector, which checks the account itself: let that pass finish first, so a check
    // still in flight cannot store its (older) report after the ones below
    await collectNow(admin, lab!.org, 'psrp');

    // the link: "Check now" → read only, the fixed list as shown (each approved cmdlet with the parameter always sent)
    let c = await setup(page);
    let cm = c.getByTestId('ex-cmdlets');
    await cm.getByTestId('ex-check').click();
    await expect(cm).toHaveAttribute('data-checked', 'true', { timeout: 60_000 });
    await expect(cm.getByTestId('ex-cmdlets-list').locator('li')).toHaveText(
      APPROVED.map((x) => (['Get-MailboxDatabase', 'Get-DatabaseAvailabilityGroup'].includes(x) ? `${x} -Status` : x)),
    );
    await expect(cm.getByTestId('ex-cmdlets-list')).toContainText(tr('infra.s6.card.cmdletsFixed', {}, lang));
    await expect(cm.getByTestId('ex-cmdlets-list').locator('input, textarea, select')).toHaveCount(0);
    await expect(cm.getByTestId('ex-cmdlets-blocked')).toHaveCount(0);
    await expect(cm.getByTestId('ex-accept')).toHaveCount(0);
    // read without a new check (each check also asks the collector to check: no extra ones here)
    expect((await org()).cmdlets.privileges.state).toBe('read_only');
    expect(await psrpRuns(lab!.psrp), 'the check runs Get-Command').toContain('Get-Command');

    // an account with more commands: "Check now" → collection waits
    await psrpProfile(lab!.psrp, 'excess');
    // each "Check now" also asks the collector for its own rights check (a forced psrp job). The one of the check
    // above may still be running with the account's earlier rights (read before the stub changed): its report,
    // stored after the check below, would replace the excess one (the accepted digest then reads "accepted for older
    // rights", and a withdraw is not blocked). The collector runs one psrp job of the organisation at a time, so one
    // collection that finishes after the stub changed means no job that read the earlier rights is left; the jobs
    // after it, and the ones the check and the accept below ask for, read the excess rights.
    await collectNow(admin, lab!.org, 'psrp');
    await cm.getByTestId('ex-check').click();
    await expect(cm.getByTestId('ex-cmdlets-blocked')).toHaveText(tr('infra.s6.card.blocked', {}, lang), { timeout: 60_000 });
    await expect.poll(async () => (await org()).cmdlets.privileges.state, { timeout: 30_000 }).toBe('excess');
    let o = (await org()).cmdlets;
    expect(o.privileges).toMatchObject({ state: 'excess', blocking: true });
    for (const x of ['Set-Mailbox', 'New-MailboxExportRequest', 'Remove-MailboxDatabase']) await expect(cm).toContainText(x);
    // accept the privileges risk: its own dialog, explicit tick, the digest shown is sent
    await cm.getByTestId('ex-accept').click();
    const acc = page.getByTestId('ex-accept-dialog');
    await expect(acc).toBeVisible();
    await expect(acc).toContainText(tr('infra.s6.card.acceptBody', {}, lang));
    await expect(acc.getByTestId('ex-accept-do')).toBeDisabled();
    await acc.getByRole('checkbox').check();
    // the digest shown is the one sent; a 409 (the rights read again meanwhile, e.g. by the collector's own check)
    // shows "changed" with the fresh report in the same dialog: tick again and accept (the product's flow)
    for (let attempt = 0; ; attempt++) {
      const sent = page.waitForRequest((q) => q.method() === 'POST' && q.url().endsWith(`/api/infra/exchange/${lab!.binding}/privileges/accept`));
      const answered = page.waitForResponse((r) => r.request().method() === 'POST' && r.url().endsWith(`/api/infra/exchange/${lab!.binding}/privileges/accept`));
      await acc.getByTestId('ex-accept-do').click();
      const body = (await sent).postDataJSON();
      expect(body).toMatchObject({ digest: expect.any(String), confirm: 'accept_risk' });
      if ((await answered).status() === 200 || attempt >= 2) {
        expect((await answered).status(), 'accepted').toBe(200);
        o = (await org()).cmdlets;
        expect(o.risk.digest, 'the digest sent is the one stored').toBe(body.digest);
        break;
      }
      // the marker is an empty span inside the warning banner (shown only when `changed`): attached,
      // as i15's vs-bind-priv-changed; an empty element is never "visible" to Playwright
      await expect(acc.getByTestId('ex-accept-changed')).toBeAttached();
      await expect(acc.getByTestId('ex-accept-do')).toBeDisabled();
      await acc.getByRole('checkbox').check();
    }
    await expect(acc).toHaveCount(0);
    await expect(cm.getByTestId('ex-accepted')).toBeVisible();
    await expect(cm.getByTestId('ex-cmdlets-blocked')).toHaveCount(0);
    expect((await org()).cmdlets.risk).toMatchObject({ accepted: true, current: true, accepted_by: ADMIN.username });
    // withdraw: blocked again
    await cm.getByTestId('ex-withdraw').click();
    const wd = page.getByTestId('ex-withdraw-dialog');
    await expect(wd).toContainText(tr('infra.s6.card.withdrawBody', {}, lang));
    await wd.getByTestId('ex-withdraw-do').click();
    await expect(wd).toHaveCount(0);
    await expect(cm.getByTestId('ex-cmdlets-blocked')).toBeVisible();
    expect((await org()).cmdlets.risk.accepted).toBe(false);

    // the sensor's risk withdrawn (was the 1.10 opt-out): its confirm, then nothing more reaches the PSRP stub
    ({ r, sensor } = await riskCard(page));
    await r.getByTestId('risk-withdraw').click();
    const off = page.getByTestId('risk-withdraw-dialog');
    await expect(off).toContainText(tr('risk.withdrawBody', {}, lang));
    await psrpProfile(lab!.psrp, 'exact');
    await expectPsrpReadOnly(lab!.psrp);
    await psrpClearLog(lab!.psrp);
    await off.getByTestId('risk-withdraw-do').click();
    await expect(off).toHaveCount(0);
    await expect(r).toHaveAttribute('data-accepted', 'false');
    expect((await admin.get(`/api/sensors/${sensor.id}/risk-acceptance`)).accepted).toBe(false);
    expect((await org()).cmdlets.serving_server).toBeNull();
    await collectNow(admin, lab!.org, 'ldap');
    expect(await psrpLog(lab!.psrp), 'risk withdrawn: no PSRP connection').toEqual([]);
    audit = (await admin.get('/api/audit?page_size=50')).items.map((i: any) => i.action);
    for (const a of ['sensor.risk_withdraw', 'infra_exchange.risk_accept', 'infra_exchange.risk_withdraw']) expect(audit).toContain(a);
    await proofs(answers);
    expect(errors).toEqual([]);
    await page.context().close();
  });
}

// ------------------------------------------------------------------------------------------------ known defects
// DEFECT_VERSIONS (reported, S6-Q2): exchange_org.yaml has no `supported_versions`, so every version of the
// organisation reads `unknown` with no support (bind dialog and card); the contract (plan S6-04, architecture IT.11.14)
// says SE supported, 2019 / 2016 best effort. Fixed by B13 (exchange_org v2).
test('the organisation\'s versions carry their support (SE supported, 2019 / 2016 best effort; DEFECT_VERSIONS fixed)', async () => {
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
// created (the card's certificate CN stays empty). Fixed by B13 (sets at bind, version probe then first collection).
test('a member bound by the confirm collects its queries and keeps its certificate sets (DEFECT_CONFIRM_BIND fixed)', async () => {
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

// ------------------------------------------------------------------------------------------------ option B collected
test.describe('cmdlets on and collected', () => {
  test.beforeAll(async () => {
    test.setTimeout(420_000);
    await psrpProfile(lab!.psrp, 'exact');
    // [1.11 stage D] the risk accepted on the PowerShell collection sensor (was PUT …/cmdlets, removed)
    expect((await setCmdletsRisk(admin, lab!.org, true)).accepted).toBe(true);
    expect((await check()).privileges.state).toBe('read_only');
    // `mounted_on` is confirmed by a second collection; the rollups read the stored rows on the next one
    await expect
      .poll(
        async () => {
          await collectNow(admin, lab!.org, 'psrp');
          const o = await org();
          // the serving server is asserted in the test itself (a defect there must not hide behind this wait)
          return o.queues.length === 2 && o.databases_not_preferred.length > 0 ? 'collected' : 'waiting';
        },
        { timeout: 360_000, intervals: [1000], message: 'option B collected (queues of both members, mounted-on)' },
      )
      .toBe('collected');
    await collectNow(admin, lab!.org, 'psrp');
  });
  test.afterAll(async () => {
    await setCmdletsRisk(admin, lab!.org, false);
  });

  for (const [lang, width] of [['he', 1280], ['en', 390]] as const) {
    test(`QA-EXSE-02's queues from the cmdlets, item 26 / 27 sensors — ${lang}, ${width} px`, async ({ browser }) => {
      test.setTimeout(180_000);
      const o = await org();
      const ex2 = lab!.members['QA-EXSE-02'];
      expect(o.databases_not_preferred).toEqual(expect.arrayContaining([expect.objectContaining({ database: 'DB-SE-02' })]));
      const q2 = o.queues.find((q: any) => q.device_id === ex2);
      expect(q2).toBeTruthy();
      const { page, errors, answers } = await open(browser, lang, width);
      // the link's check: not blocked (the serving server: the last test below; the card's queue /
      // not-preferred rows are removed, H1)
      const c = await setup(page);
      const cm = c.getByTestId('ex-cmdlets');
      await cm.getByTestId('ex-check').click();
      await expect(cm).toHaveAttribute('data-checked', 'true', { timeout: 60_000 });
      await expect(cm.getByTestId('ex-cmdlets-blocked')).toHaveCount(0);
      // items 26 / 27 on the organisation's rollups (defaults: warning), naming the database / server
      const notPref = await orgSensor('databases_not_preferred');
      expect(notPref.status, notPref.status_message).toBe('warning');
      expect(notPref.status_message).toContain('DB-SE-02');
      // DEFECT_STALE_BLOCK fixed (1.11 stage D QA): after the cmdlets test (risk withdrawn while the account had
      // more commands) the exact profile is checked read-only; the job right after the check read the collection
      // state `blocked` (written by the writer after the forced check-only job) and stopped every cmdlet sensor with
      // "Collection blocked: … (5 rights beyond read)" until the next check interval. The gate now trusts the stored
      // read-only report and runs the job (with a fresh check in its session), so the rollups collect again
      const maint = await orgSensor('servers_in_maintenance');
      expect(maint.status, maint.status_message).toBe('warning');
      expect(maint.status_message).toContain('QA-EXSE-02');
      await proofs(answers);
      expect(errors).toEqual([]);
      await page.context().close();
    });
  }

  // DEFECT_SERVING_SERVER fixed (1.11 stage D QA): with the risk accepted and the cmdlets collected, the organisation
  // names its serving server (it read the 1.10 opt-in column, which stage D no longer writes).
  test('the serving server is named: QA-EXSE-01, in the API and on the link', async ({ browser }) => {
    expect((await org()).cmdlets.serving_server).toEqual({ device_id: lab!.members['QA-EXSE-01'], name: 'QA-EXSE-01' });
    const { page, errors } = await open(browser, 'en', 1280);
    const cm = (await setup(page)).getByTestId('ex-cmdlets');
    await cm.getByTestId('ex-check').click();
    await expect(cm).toHaveAttribute('data-checked', 'true', { timeout: 60_000 });
    await expect(cm.getByTestId('ex-serving')).toContainText('QA-EXSE-01');
    expect(errors).toEqual([]);
    await page.context().close();
  });
});
