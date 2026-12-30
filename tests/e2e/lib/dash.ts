// [infra QA] E2E helpers of the infrastructure line (architecture § IT.4.1 D1-Q0): the infra feature
// toggles, account state snapshot / restore, API helpers for dashboards / teams / users, a fixture
// inventory on the HTTP simulator, and the "today" model of the home page and the ☰ menu that the
// OFF-is-today and Overview-parity specs compare the UI against (structure, texts, counts, order).
import { expect, type Page } from '@playwright/test';
import { execSync } from 'node:child_process';
import { randomBytes } from 'node:crypto';
import { existsSync, mkdirSync as mkdirSync2, readFileSync, rmSync, symlinkSync } from 'node:fs';
import { extname, join } from 'node:path';
import { Api, HTTP_TARGET_URL, defaultGroupId, getPrefs, setPrefs, uid } from './helpers';

// ---------------------------------------------------------------- toggles (data-model § [teams-T],
// § [dash-D1] Feature toggle, § [infra-F0] Settings keys) — all OFF by default
// [1.11 stage D] (api.md § [1.11 stage D] "What is removed") the five area toggles (infra_servers, _virtualization,
// _storage, _hardware, _applications) and infra_mgmt_cmdlets are no longer toggles: PUT /api/settings ignores them and
// every infra route is available. Infrastructure is "in use" once a schema-2 link exists (`useInfra` below).
export const INFRA_FEATURES = ['user_teams', 'dashboards'] as const;
export type InfraFeature = (typeof INFRA_FEATURES)[number];

export async function publicFeatures(api: Api): Promise<Record<string, boolean>> {
  return (await api.get('/api/settings/public')).features;
}
/** True once the backend registers the feature (its key is in the public list). */
export async function featureRegistered(api: Api, name: string): Promise<boolean> {
  return name in (await publicFeatures(api));
}
export async function setFeatures(api: Api, map: Record<string, boolean>): Promise<void> {
  await api.put('/api/settings', Object.fromEntries(Object.entries(map).map(([k, v]) => [`feature_${k}_enabled`, v])));
}
/** [1.11 stage D] A binding-only sensor type is listed: the backend's "infrastructure in use" (api.md § [1.11 stage D]). */
export async function infraInUse(api: Api): Promise<boolean> {
  const types = (await api.get('/api/sensor-types')).items as any[];
  return types.some((t) => 'binding_only' in t || 'source' in t);
}
export type InfraUse = { deviceId: number; bindingId: number; cleanup: () => Promise<void> };
/**
 * [1.11 stage D] Puts infrastructure "in use" the stage-D way (no area toggle any more): a scratch server device
 * linked to the built-in `http_paths` template (one plain HTTP GET of the HTTP simulator, no credential), then waits
 * until the backend lists the binding-only sensor types (what the SPA reads as "in use"). `cleanup` removes the link,
 * its sensors and the device, and waits until the install is network-only again unless another link keeps it in use.
 * Replaces the 1.10 `setFeatures({ infra_<area>: true })` of the specs that need the infrastructure UI before they
 * link anything themselves (e.g. Templates › Import, Settings › Features protections / limits).
 */
export async function useInfra(api: Api, prefix = 'qa-inuse'): Promise<InfraUse> {
  const group_id = await defaultGroupId(api);
  const port = Number(new URL(HTTP_TARGET_URL).port || 80);
  const d = await api.post('/api/devices', { group_id, name: uid(prefix), host: '127.0.0.1', auto_sensors: [], infra_kind: 'server' });
  let bindingId = 0;
  const cleanup = async () => {
    if (bindingId) await api.call('DELETE', `/api/bindings/${bindingId}?sensors=delete`, undefined, [204, 404]).catch(() => undefined);
    await api.call('DELETE', `/api/devices/${d.id}`, undefined, [204, 404]).catch(() => undefined);
    const others = ((await api.get('/api/bindings').catch(() => ({ items: [] }))).items ?? []) as unknown[];
    if (!others.length) await expect.poll(() => infraInUse(api), { timeout: 30_000, message: 'network-only again' }).toBe(false);
  };
  try {
    const b = await api.post(`/api/devices/${d.id}/bindings`, {
      template_id: 'http_paths',
      params: { paths: [{ id: 'qa', path: '/', scheme: 'http', port, expect_status: 200, keyword: '' }] },
      dry_run: false,
    });
    bindingId = b.id;
    await expect.poll(() => infraInUse(api), { timeout: 30_000, message: 'infrastructure in use (a schema-2 link)' }).toBe(true);
  } catch (e) {
    await cleanup().catch(() => undefined);
    throw e;
  }
  return { deviceId: d.id, bindingId, cleanup };
}
/** Every infra toggle the backend knows is OFF (the precondition of the OFF specs). */
export async function expectInfraOff(api: Api): Promise<void> {
  const f = await publicFeatures(api);
  for (const n of INFRA_FEATURES) if (n in f) expect(f[n], `${n} must be OFF`).toBe(false);
}

// ---------------------------------------------------------------- account state (restore after a spec)
export type AccountState = { language: string; prefs: Record<string, unknown> };

export async function saveAccount(page: Page): Promise<AccountState> {
  const me = await (await page.request.get('/api/auth/me')).json();
  return { language: me.user.language, prefs: await getPrefs(page) };
}
/** Puts language and every preference back as saved (keys added since then are removed). */
export async function restoreAccount(page: Page, s: AccountState): Promise<void> {
  const now = await getPrefs(page);
  const patch: Record<string, unknown> = { ...s.prefs };
  for (const k of Object.keys(now)) if (!(k in s.prefs)) patch[k] = null;
  if (Object.keys(patch).length) await setPrefs(page, patch);
  await page.request.patch('/api/auth/me', { data: { language: s.language } });
}

/** Language + theme of the signed-in account, then reload; waits for dir and the theme class. */
export async function setLook(page: Page, lang: 'en' | 'he', theme: 'light' | 'dark'): Promise<void> {
  const r = await page.request.patch('/api/auth/me', { data: { language: lang } });
  expect(r.status(), await r.text()).toBe(200);
  await setPrefs(page, { theme });
  await page.reload();
  await expect(page.locator('html')).toHaveAttribute('dir', lang === 'he' ? 'rtl' : 'ltr');
  await expect(page.locator('html')).toHaveAttribute('lang', lang);
  if (theme === 'dark') await expect(page.locator('html')).toHaveClass(/(^|\s)dark(\s|$)/);
  else await expect(page.locator('html')).not.toHaveClass(/(^|\s)dark(\s|$)/);
  await expect(page.getByTestId('menu-button')).toBeVisible();
}

// ---------------------------------------------------------------- i18n (the real locale files)
const LOCALES = join(__dirname, '..', '..', '..', 'frontend', 'src', 'i18n', 'locales');
const cache: Record<string, any> = {};
function locale(file: string): any {
  if (!cache[file]) cache[file] = JSON.parse(readFileSync(join(LOCALES, file), 'utf8'));
  return cache[file];
}
/** True when the infra locale files exist (D1-F1 is on the branch). */
export const INFRA_I18N = existsSync(join(LOCALES, 'infra.en.json'));

/**
 * i18next lookup with {{var}} interpolation and the CLDR plural forms the app uses (Intl.PluralRules:
 * Hebrew has `_two`); keys under `infra.` come from infra.<lang>.json. Throws on a missing key.
 */
export function tr(key: string, vars: Record<string, unknown> = {}, lang: 'en' | 'he' = 'en'): string {
  const infra = key.startsWith('infra.');
  const root = infra ? locale(`infra.${lang}.json`) : locale(`${lang}.json`);
  const path = infra ? key.slice('infra.'.length) : key;
  const get = (k: string) => k.split('.').reduce((o: any, p) => (o == null ? undefined : o[p]), root);
  let v = get(path);
  if (v === undefined && 'count' in vars) {
    const form = new Intl.PluralRules(lang).select(Number(vars.count));
    v = get(`${path}_${form}`) ?? get(`${path}_other`);
  }
  if (typeof v !== 'string') throw new Error(`i18n key ${lang}:${key} missing`);
  return v.replace(/\{\{\s*(\w+)\s*\}\}/g, (_, n) => String(vars[n] ?? ''));
}

// ---------------------------------------------------------------- API helpers (dashboards, teams, users)
export async function createUser(api: Api, role: 'admin' | 'viewer', prefix = 'qai'): Promise<{ id: number; username: string; password: string }> {
  const username = `${prefix}${uid('u').replace(/[^a-z0-9]/gi, '').slice(-10)}`.toLowerCase();
  const password = `Infra-${randomBytes(9).toString('base64url')}-1x`; // node:crypto (CodeQL insecure randomness)
  const u = await api.post('/api/users', { username, password, role, email: null, language: 'en' });
  return { id: u.id ?? u.user?.id, username, password };
}
export async function deleteUser(api: Api, id: number): Promise<void> {
  await api.del(`/api/users/${id}`).catch(() => undefined);
}
export async function createTeam(api: Api, name: string, memberIds: number[] = []): Promise<any> {
  const t = await api.post('/api/teams', { name, description: '', source: 'local', directory_ref: null });
  if (memberIds.length) await api.put(`/api/teams/${t.id}/members`, { user_ids: memberIds });
  return t;
}
export async function deleteTeam(api: Api, id: number): Promise<void> {
  await api.call('DELETE', `/api/teams/${id}?dashboards=delete`, undefined, [204, 404]).catch(() => undefined);
}
export async function createDashboard(api: Api, name: string, body: Record<string, unknown> = {}): Promise<any> {
  return api.post('/api/dashboards', { name, owner: { kind: 'personal' }, ...body });
}
export async function deleteDashboard(api: Api, id: number): Promise<void> {
  await api.call('DELETE', `/api/dashboards/${id}?confirm_kiosk=true`, undefined, [204, 404]).catch(() => undefined);
}

// ---------------------------------------------------------------- fixture inventory (HTTP simulator)
export type Fixture = { groupId: number; deviceIds: number[]; up: number; down: number; acked: number; cleanup: () => Promise<void> };

/**
 * A group with two devices: an HTTP sensor on the simulator (up), one on a closed port (down) and a
 * second down sensor that is acknowledged. Statuses come from real checks (`POST …/run`).
 */
export async function fixtureInventory(api: Api, tag = 'qa-infra'): Promise<Fixture> {
  const root = await defaultGroupId(api);
  const g = await api.post('/api/groups', { name: uid(`${tag}-site`), parent_id: root });
  const web = await api.post('/api/devices', { group_id: g.id, name: uid(`${tag}-web`), host: '127.0.0.1', auto_sensors: [] });
  const dead = await api.post('/api/devices', { group_id: g.id, name: uid(`${tag}-dead`), host: '127.0.0.1', auto_sensors: [] });
  const mk = (device_id: number, name: string, url: string) =>
    api.post('/api/sensors', { device_id, type: 'http', name, interval_s: 300, config: { url, timeout_s: 3 } });
  const up = await mk(web.id, 'QA web', `${HTTP_TARGET_URL}/`);
  const down = await mk(dead.id, 'QA closed port', 'http://127.0.0.1:9/');
  const acked = await mk(dead.id, 'QA closed port 2', 'http://127.0.0.1:9/x');
  for (const s of [up, down, acked]) await api.post(`/api/sensors/${s.id}/run`);
  for (const [s, want] of [[up, 'up'], [down, 'down'], [acked, 'down']] as const)
    await expect.poll(async () => (await api.get(`/api/sensors/${s.id}`)).status, { timeout: 60_000 }).toBe(want);
  await api.post(`/api/sensors/${acked.id}/acknowledge`, { comment: 'qa infra' });
  return {
    groupId: g.id,
    deviceIds: [web.id, dead.id],
    up: up.id,
    down: down.id,
    acked: acked.id,
    cleanup: async () => {
      for (const d of [web.id, dead.id]) await api.del(`/api/devices/${d}`).catch(() => undefined);
      await api.del(`/api/groups/${g.id}`).catch(() => undefined);
    },
  };
}

// ---------------------------------------------------------------- "today" (1.8.0) models
const ingestOn = (f: Record<string, boolean>) => !!(f.traps || f.syslog);

// ---------------------------------------------------------------- [ops] the documented additions to 1.8.0
// Release 1.9.0 carries "My operations" (docs/architecture.md § 18). It is not an infra feature and has no
// toggle (§ 18.1 "Not a feature: always on"; owner decision: ops is always on, no toggle), so with every infra
// toggle OFF the UI is 1.8.0's PLUS exactly these items — in exactly these places — and nothing else. Every
// "OFF is today" comparison adds them to the 1.8.0 side explicitly; any other difference still fails. Add an
// entry here only for an item § 18 documents, with its one-line reason.
export const OPS_ADDITIONS = [
  {
    id: 'menu:/operations',
    reason:
      'the ☰ "My operations" history page link (any role), last of the Operations section — architecture § 18.8 "History page", owner decision: ops is always on, no toggle',
  },
  {
    id: 'settings-tab:operations',
    reason:
      'the Settings › "Operations and exports" tab (admin), after the last 1.8.0 tab "Assistant (AI)" — architecture § 18.8 "Settings", owner decision: ops is always on, no toggle',
  },
] as const;

// [1.10.0] Always-on additions of the AWS line, applied like OPS_ADDITIONS to the 1.8.0 side only.
export const AWS_ADDITIONS = [
  {
    id: 'settings-tab:aws',
    reason:
      'the Settings › "AWS" tab (shared AWS connections), right before "Assistant (AI)" — architecture § 19 / § 15.1, owner decision (1.10.0 scope): the AWS sign-in of the assistant, always visible in 1.8.0 inside the Assistant tab, moved to its own tab; it has no feature toggle. [1.11 stage I] the same tab at the same place is labelled "Cloud" / "ענן" (decision H10: one Cloud tab, one part per provider; ?tab=aws redirects to ?tab=cloud)',
  },
  {
    id: 'features-row:aws_flow_logs',
    reason:
      'the Settings › Features switch row "AWS VPC Flow Logs" (OFF; name, Off, description, "Configured in Settings → AWS" hint), in the Network group right after the "lag" row — architecture § 15.2.15 "Features" (1.10.0 part 2): the feature is OFF by default and this row is the switch that turns it on; with it OFF nothing else of the feature is visible. [1.11 stage I] the same row of the toggle `cloud_traffic` (decision H13) reads "Cloud traffic logs" with "Configured in Settings → Cloud"',
  },
] as const;

// [help] The (i) help next to each setting (backlog 1.9.1 § 2, infra-pending-owner § 65) is always on (owner
// decision 2026-12-10, no toggle). Unlike OPS_ADDITIONS / AWS_ADDITIONS it is removed from THIS build's side:
// every (i) button carries `data-helptip="<help key>"`, `bodyDump` writes it as one `helptip:<key>` line (and
// nothing else: the button has no text, and the help text copy for screen readers is `hidden`, so the dump
// never contains it), and `withoutHelpTips` drops exactly those lines. Any other difference still fails.
export const HELP_ADDITIONS = [
  {
    id: 'help-tips',
    reason:
      'the (i) help button next to a setting\'s label (`data-helptip`), on every form and settings page — backlog 1.9.1 § 2 / infra-pending-owner § 65, owner decision 2026-12-10: always on, no toggle',
  },
] as const;

const HELPTIP_LINE = /^helptip:help\.[A-Za-z][\w.]*$/;

/**
 * HELP_ADDITIONS `help-tips`: this build's `bodyDump` without its (i) help buttons. Throws on a `helptip:`
 * line that is not a help key, so nothing but a help button can ever be removed.
 */
export function withoutHelpTips(dump: string[]): string[] {
  return dump.filter((line) => {
    if (!line.startsWith('helptip:')) return true;
    if (!HELPTIP_LINE.test(line)) throw new Error(`withoutHelpTips: not a help button line: ${JSON.stringify(line)}`);
    return false;
  });
}

/** AWS_ADDITIONS `features-row:aws_flow_logs`: the row's `bodyDump` while the feature is OFF ([1.11 stage I] the
 * toggle is `cloud_traffic`; its texts are this build's). */
export function awsFlowLogsFeatureRow(lang: 'en' | 'he'): string[] {
  const name = tr('features.name.cloud_traffic', {}, lang);
  return [
    `button[switch]:${name}:false`,
    name,
    tr('features.off', {}, lang),
    tr('features.desc.cloud_traffic', {}, lang),
    tr('features.hint.awsFlowLogsConfigured', {}, lang),
  ];
}

/**
 * AWS_ADDITIONS `features-row:aws_flow_logs`: a 1.8.0 `bodyDump` of /settings?tab=features with the OFF
 * "AWS VPC Flow Logs" row inserted right after the "lag" row (`lagRow`: that row's own `bodyDump` on the
 * 1.8.0 page, which must occur exactly once in `dump`).
 */
export function withAwsFlowLogsFeatureRow(dump: string[], lagRow: string[], lang: 'en' | 'he'): string[] {
  if (!lagRow.length) throw new Error('withAwsFlowLogsFeatureRow: empty "lag" row dump');
  const at: number[] = [];
  for (let i = 0; i + lagRow.length <= dump.length; i++)
    if (lagRow.every((t, k) => dump[i + k] === t)) at.push(i + lagRow.length);
  if (at.length !== 1) throw new Error(`withAwsFlowLogsFeatureRow: the "lag" row occurs ${at.length} times in the 1.8.0 dump (want 1)`);
  return [...dump.slice(0, at[0]), ...awsFlowLogsFeatureRow(lang), ...dump.slice(at[0])];
}

// Intended 1.9.0 bug fixes that change a text 1.8.0 renders (not features; no toggle). Like OPS_ADDITIONS,
// each is named with its one-line reason and applied ONLY to the 1.8.0 side of a comparison, so this build's
// text is compared as is and any other difference still fails.
export const FIXES_1_9_0 = [
  {
    id: 'he-relative-time-count',
    reason:
      'Hebrew relative time drops CLDR\'s literal count ("לפני דקה (1)" -> "לפני דקה", "לפני שעתיים (2)" -> "לפני שעתיים") — commits 3848bc9c, e9516153 (ops line, frontend/src/lib/format.ts formatRelative)',
  },
  {
    id: 'menu-overview-label',
    reason:
      'Owner request (infra round 2026-12-07): the menu item and breadcrumb of the home page read "Overview" / "סקירה" instead of "Dashboard" / "לוח בקרה", next to "Dashboards" (nav.dashboard; the home heading dashboard.title is unchanged) — commit 8c790286',
  },
] as const;

/** FIXES_1_9_0 `menu-overview-label`: a whole text line that is exactly 1.8.0's nav.dashboard label. */
const NAV_DASHBOARD_1_8_0: Record<string, string> = { Dashboard: 'Overview', 'לוח בקרה': 'סקירה' };

/** FIXES_1_9_0 `menu-overview-label` on one 1.8.0 text line of the menu or a breadcrumb (not the home heading, which is unchanged). */
export function asNav190(line: string): string {
  return NAV_DASHBOARD_1_8_0[line] ?? line;
}

/** FIXES_1_9_0 `he-relative-time-count` on one 1.8.0 text line: only a Hebrew one-unit or two-hour relative time ("לפני / בעוד שנייה|דקה|שעה (1)", "שעתיים (2)"). */
export function as190(line: string): string {
  return line
    .replace(/((?:לפני|בעוד) (?:שנייה|דקה|שעה)) \(1\)/g, '$1')
    .replace(/((?:לפני|בעוד) שעתיים) \(2\)/g, '$1');
}

/** The first entry of 1.8.0's ☰ "admin" section for any role (lib/menu.ts at main): the ops link goes before it. */
const MENU_ADMIN_SECTION = ['/settings', '/users', '/audit', '/tokens', '/account'];

/**
 * OPS_ADDITIONS `menu:/operations`: a 1.8.0 menu ([href, label] — label key or rendered label) with the
 * "My operations" link inserted where 1.9.0 puts it (end of the Operations section, before the admin section).
 */
export function withOpsMenu(menu: [string, string][], label: string): [string, string][] {
  const i = menu.findIndex(([h]) => MENU_ADMIN_SECTION.includes(h));
  if (i < 0) throw new Error(`withOpsMenu: no admin-section entry in ${JSON.stringify(menu)}`);
  return [...menu.slice(0, i), ['/operations', label], ...menu.slice(i)];
}

/**
 * OPS_ADDITIONS `settings-tab:operations`: a 1.8.0 `bodyDump` of a /settings page with the "Operations and
 * exports" tab (not selected) inserted right after the tab bar's last 1.8.0 tab ("Assistant (AI)").
 */
export function withOpsSettingsTab(dump: string[], lang: 'en' | 'he'): string[] {
  const last = tr('settings.tab.assistant', {}, lang);
  const at = dump.flatMap((t, i) => (t === last && dump[i - 1]?.startsWith('button[tab]:') ? [i + 1] : []));
  if (at.length !== 1) throw new Error(`withOpsSettingsTab: ${at.length} "${last}" tabs in the 1.8.0 dump (want 1)`);
  return [...dump.slice(0, at[0]), 'button[tab]::false', tr('settings.tab.operations', {}, lang), ...dump.slice(at[0])];
}

/**
 * AWS_ADDITIONS `settings-tab:aws`: a 1.8.0 `bodyDump` of a /settings page with the "AWS" tab (not selected)
 * inserted right before the tab bar's "Assistant (AI)" tab.
 */
export function withAwsSettingsTab(dump: string[], lang: 'en' | 'he'): string[] {
  const asst = tr('settings.tab.assistant', {}, lang);
  const at = dump.flatMap((t, i) => (t === asst && dump[i - 1]?.startsWith('button[tab]:') ? [i - 1] : []));
  if (at.length !== 1) throw new Error(`withAwsSettingsTab: ${at.length} "${asst}" tabs in the 1.8.0 dump (want 1)`);
  // [1.11 stage I] the tab is the Cloud tab (key settings.tab.cloud; was settings.tab.aws "AWS")
  return [...dump.slice(0, at[0]), 'button[tab]::false', tr('settings.tab.cloud', {}, lang), ...dump.slice(at[0])];
}

/** The ☰ screens list of 1.8.0 (frontend/src/lib/menu.ts at main): [href, label key] in order. */
export function todayMenu(isAdmin: boolean, f: Record<string, boolean>): [string, string][] {
  const items: ([string, string] | false)[] = [
    ['/', 'nav.dashboard'],
    isAdmin && !!f.assistant && ['/assistant', 'nav.assistant'],
    ['/events', 'nav.events'],
    ['/device-incidents', 'nav.deviceIncidents'],
    ingestOn(f) && ['/logs', 'nav.logs'],
    ['/topology', 'nav.map'],
    !!f.flows && ['/flows', 'nav.flows'],
    ['/find', 'nav.find'],
    !!f.new_device_alerts && ['/new-devices', 'nav.newDevices'],
    !!f.config_backup && ['/config-backups', 'nav.backups'],
    isAdmin && ['/discovery', 'nav.discovery'],
    ['/templates', 'nav.templates'],
    ['/maintenance', 'nav.maintenance'],
    !!f.reports && ['/reports', 'nav.reports'],
    isAdmin && ['/notifications', 'nav.notifications'],
    isAdmin && ['/settings', 'nav.settings'],
    isAdmin && ['/users', 'nav.users'],
    isAdmin && !!f.audit && ['/audit', 'nav.audit'],
    ['/tokens', 'nav.tokens'],
    ['/account', 'nav.account'],
  ];
  return items.filter((x): x is [string, string] => !!x);
}

export type HomeModel = {
  headline: string;
  subline: string;
  map: boolean;
  quick: string[];
  counters: string[];
  maintenance: boolean;
  sections: string[];
  problems: string[];
  acknowledged: string[];
  unreachable: string[];
  network: string[];
  eventsHeader: string;
  eventRows: number;
};

const sp = (s: string | null | undefined) => (s ?? '').replace(/\s+/g, ' ').trim();

/** The home page of 1.8.0 as the user sees it, read from the DOM (structure, texts, order). */
export async function readHome(page: Page): Promise<HomeModel> {
  return page.locator('main').evaluate((main) => {
    const sp = (s: string | null | undefined) => (s ?? '').replace(/\s+/g, ' ').trim();
    const href = (a: Element | null) => (a ? a.getAttribute('href') : null);
    const h1 = main.querySelector('h1');
    const sub = h1?.nextElementSibling;
    const lists = [...main.querySelectorAll('ul[aria-label]')];
    const quick = lists.find((u) => u.getAttribute('aria-label') === (window as any).__quickLabel);
    const counters = lists.find((u) => u.getAttribute('aria-label') === (window as any).__countersLabel);
    const sections = [...main.querySelectorAll('h2')].map((h) => sp(h.textContent));
    const W = window as any;
    const allSections = [...main.querySelectorAll('section')];
    const byTitle = (title: string | undefined) =>
      title ? (allSections.find((s) => sp(s.querySelector('h2')?.textContent).startsWith(title)) ?? null) : null;
    const rowsOf = (sec: Element | null) => [...(sec?.querySelector('ul')?.children ?? [])];
    const links = (li: Element) => [...li.querySelectorAll('a')].map((a) => `${sp(a.textContent)}=>${href(a)}`).join(' | ');
    const problemSec = main.querySelector('#nm-problems');
    const events = byTitle(W.__evLabel);
    return {
      headline: sp(h1?.textContent),
      subline: sp(sub?.textContent),
      map: !!main.querySelector('[data-testid=home-map]'),
      quick: [...(quick?.querySelectorAll(':scope > li') ?? [])].map((li) => {
        const a = li.querySelector('a');
        return `${sp(li.textContent)}${a ? `=>${href(a)}` : ''}`;
      }),
      counters: [...(counters?.querySelectorAll(':scope > li') ?? [])].map((li) => sp(li.textContent)),
      maintenance: [...main.querySelectorAll('a[href="/maintenance"]')].some((a) => !a.closest('ul')),
      sections,
      problems: [...(problemSec?.querySelectorAll('[data-testid=problem-row]') ?? [])].map(links),
      acknowledged: rowsOf(byTitle(W.__ackLabel)).map(links),
      unreachable: rowsOf(byTitle(W.__unrLabel)).map(links),
      network: rowsOf(byTitle(W.__netLabel)).map((li) => {
        const a = li.querySelector('a');
        return `${sp(li.querySelector('b')?.textContent)}=>${a ? href(a) : 'button'}`;
      }),
      eventsHeader: sp(events?.querySelector('header')?.textContent),
      eventRows: events?.querySelectorAll('tbody tr').length ?? 0,
    };
  });
}

/** Section titles the DOM reader needs to find its sections in the current language. */
export async function primeLabels(page: Page, lang: 'en' | 'he'): Promise<void> {
  await page.evaluate(
    (l) => Object.assign(window as any, l),
    {
      __quickLabel: tr('home.quick', {}, lang),
      __countersLabel: tr('home.counters', {}, lang),
      __ackLabel: tr('dashboard.acknowledged', {}, lang),
      __unrLabel: tr('dashboard.unreachableDevices', {}, lang),
      __netLabel: tr('home.network', {}, lang),
      __evLabel: tr('dashboard.recentEvents', {}, lang),
    },
  );
}

/**
 * What 1.8.0's home page (frontend/src/pages/Dashboard.tsx at main) shows for this data: computed
 * from `GET /api/dashboard`, the overview map, the features and the role.
 */
export function expectedHome(d: any, mapNodes: number, f: Record<string, boolean>, isAdmin: boolean, lang: 'en' | 'he'): HomeModel {
  const t = (k: string, v: Record<string, unknown> = {}) => tr(k, v, lang);
  const n = d.problem_sensors.length;
  const statusCounters = ['down', 'warning', 'unreachable', 'up', ...(['paused', 'unknown'].filter((s) => d.sensor_counts[s] > 0))];
  const nav: [string, string, boolean][] = [
    ['map', '/topology', true],
    ['events', '/events', true],
    ['logs', '/logs', ingestOn(f)],
    ['flows', '/flows', !!f.flows],
    ['newDevices', '/new-devices', !!f.new_device_alerts],
    ['backups', '/config-backups', !!f.config_backup],
    ['maintenance', '/maintenance', true],
    ['reports', '/reports', !!f.reports],
    ['templates', '/templates', true],
  ];
  const sensorLinks = (s: any) =>
    [`${s.device_name}=>/devices/${s.device_id}`, `${s.name}=>/sensors/${s.id}`, ...(s.device_incident_id ? [`=>/device-incidents/${s.device_incident_id}`] : [])].join(' | ');
  const sections = [t('dashboard.problems')];
  if ((d.acknowledged_count ?? 0) > 0) sections.push(`${t('dashboard.acknowledged')} ${d.acknowledged_count}`);
  if ((d.unreachable_devices?.length ?? 0) > 0) sections.push(t('dashboard.unreachableDevices'));
  sections.push(t('home.network'), t('dashboard.recentEvents'));
  return {
    headline: sp(`${t('dashboard.title')}: ${n > 0 ? `${n} ${t('home.needAttention', { count: n })}` : t('home.allGood')}`),
    subline: sp(
      t('home.subline', {
        sensors: t('dashboard.sensorCount', { count: d.sensor_counts.total }),
        devices: t('dashboard.deviceCount', { count: d.device_counts.total }),
      }) + (n > 0 ? ` · ${t('home.restOk')}` : ''),
    ),
    map: mapNodes > 0,
    quick: [
      t('home.qa.problems'),
      `${t('home.qa.events')}=>/events`,
      `${t('home.qa.maintenance')}=>/maintenance`,
      `${t('home.qa.find')}=>/find`,
      t('home.qa.devices'),
      ...(isAdmin ? [t('devices.add'), t('groups.add')] : []),
    ],
    counters: statusCounters.map((s) => sp(`${d.sensor_counts[s]}${t(`status.${s}`)}`)),
    maintenance: d.maintenance.active_window_ids.length > 0,
    sections,
    problems: d.problem_sensors.map(sensorLinks),
    acknowledged: d.acknowledged_sensors.map(sensorLinks),
    unreachable: d.unreachable_devices.map((u: any) =>
      [`${u.name}=>/devices/${u.id}`, ...(u.parent_device_id !== null ? [`${u.parent_device_name}=>/devices/${u.parent_device_id}`] : [])].join(' | '),
    ),
    network: [...nav.filter((x) => x[2]).map(([k, to]) => `${t(`nav.${k}`)}=>${to}`), `${t('nav.allScreens')}=>button`],
    eventsHeader: sp(`${t('dashboard.recentEvents')}${t('dashboard.allEvents')}`),
    eventRows: d.recent_events.length,
  };
}

/** The ☰ screens list as shown: [href, accessible name] per link, in order. */
export async function readMenu(nav: ReturnType<Page['locator']>): Promise<[string, string][]> {
  return nav.locator('a').evaluateAll((as) =>
    as.map((a) => [a.getAttribute('href') ?? '', (a.getAttribute('aria-label') ?? a.textContent ?? '').replace(/\s+/g, ' ').trim()] as [string, string]),
  );
}

// ---------------------------------------------------------------- WebSocket recording (shared-socket contract)
export type WsLog = { sent: any[]; received: any[] };

/** Records every JSON frame the page sends on / receives from `/ws` (from now on, also after reconnects). */
export function recordWs(page: Page): WsLog {
  const log: WsLog = { sent: [], received: [] };
  const parse = (p: string | Buffer) => {
    try {
      return JSON.parse(typeof p === 'string' ? p : p.toString('utf8'));
    } catch {
      return null;
    }
  };
  page.on('websocket', (ws) => {
    if (!/\/ws(\?|$)/.test(ws.url())) return;
    ws.on('framesent', (f) => {
      const m = parse(f.payload);
      if (m) log.sent.push(m);
    });
    ws.on('framereceived', (f) => {
      const m = parse(f.payload);
      if (m) log.received.push(m);
    });
  });
  return log;
}

/** Topics of every subscribe the page sent that would filter the socket or add id sets. */
export function filteringTopics(log: WsLog): string[] {
  return log.sent
    .filter((m) => m.type === 'subscribe' && Array.isArray(m.topics))
    .flatMap((m) => m.topics as string[])
    .filter((t) => t === 'filtered' || /^(sensors|devices|bindings):/.test(t));
}

/** Whether the socket is filtered after the frames sent so far (subscribe / unsubscribe `filtered`). */
export function socketFiltered(log: WsLog): boolean {
  let on = false;
  for (const m of log.sent) {
    if (!Array.isArray(m.topics) || !m.topics.includes('filtered')) continue;
    if (m.type === 'subscribe') on = true;
    if (m.type === 'unsubscribe') on = false;
  }
  return on;
}

/**
 * Value `sensor.update` frames (status unchanged) of `sensorId` received after `from`. (The poller's frames
 * always carry the `acknowledged` key — 1.8.0 behaviour of poller/processor.py — so it is not used here.)
 */
export function valueFrames(log: WsLog, sensorId: number, from = 0): any[] {
  return log.received.slice(from).filter((m) => m.type === 'sensor.update' && m.data?.id === sensorId && !m.data?.status_changed);
}

// ---------------------------------------------------------------- screenshot comparison (no baseline files)
// pngjs as bundled with Playwright (no new package)
// eslint-disable-next-line @typescript-eslint/no-require-imports
const { PNG } = require('playwright-core/lib/utilsBundle') as { PNG: any };

/**
 * Compares two PNG screenshots of the same size. A pixel differs when a channel differs by more than
 * `channel` (anti-aliasing tolerance); returns the share of differing pixels and their bounding box.
 */
export function pngDiff(a: Buffer, b: Buffer, channel = 40): { ratio: number; count: number; size: [number, number] | null; box: number[] | null } {
  const pa = PNG.sync.read(a);
  const pb = PNG.sync.read(b);
  if (pa.width !== pb.width || pa.height !== pb.height)
    return { ratio: 1, count: -1, size: null, box: [pa.width, pa.height, pb.width, pb.height] };
  let count = 0;
  let x0 = Infinity, y0 = Infinity, x1 = -1, y1 = -1;
  for (let y = 0; y < pa.height; y++)
    for (let x = 0; x < pa.width; x++) {
      const i = (y * pa.width + x) * 4;
      if (
        Math.abs(pa.data[i] - pb.data[i]) > channel ||
        Math.abs(pa.data[i + 1] - pb.data[i + 1]) > channel ||
        Math.abs(pa.data[i + 2] - pb.data[i + 2]) > channel
      ) {
        count++;
        x0 = Math.min(x0, x); y0 = Math.min(y0, y); x1 = Math.max(x1, x); y1 = Math.max(y1, y);
      }
    }
  return { ratio: count / (pa.width * pa.height), count, size: [pa.width, pa.height], box: count ? [x0, y0, x1, y1] : null };
}

// ---------------------------------------------------------------- the 1.8.0 SPA on the same backend
// "OFF is today" by direct comparison: the frontend of the base (git merge-base of HEAD and INFRA_BASE_REF)
// is built once per run (vite, the shared node_modules, no install) and served to a page through request
// interception, against the same backend and data as this build.
//
// The base is main as it was before the infrastructure line was released: `v1.9.0^1`, the first parent of the
// 1.9.0 release merge (1.8.1 plus its security fixes; neither "My operations" nor infra). OPS_ADDITIONS and the
// infra deltas of the specs are stated against that base. Before the tag existed the default was origin/main,
// whose merge-base was the same commit; on main after the release (and on any branch that has merged it) the
// merge-base with origin/main is HEAD itself — the 1.9 SPA — and the comparison would add ops and infra twice.
// Without the tag (a shallow checkout without tags) the default falls back to origin/main; a base equal to HEAD
// always fails with the reason, never a silent pass. INFRA_BASE_REF overrides (any ref; its merge-base is used).

// INFRA_REPO: the git checkout to take the merge-base from when the specs run from an exported copy
const REPO = process.env.INFRA_REPO ?? join(__dirname, '..', '..', '..');
let baseDist: string | null = null;
/** Main before the infrastructure line was released: the first parent of the 1.9.0 release merge. */
export const PRE_INFRA_REF = 'v1.9.0^1';

function hasRef(ref: string): boolean {
  try {
    execSync(`git -C "${REPO}" rev-parse --verify --quiet "${ref}^{commit}"`, { stdio: 'pipe' });
    return true;
  } catch {
    return false;
  }
}

export function baseSpaDist(): string {
  if (baseDist) return baseDist;
  const ref = process.env.INFRA_BASE_REF ?? (hasRef(PRE_INFRA_REF) ? PRE_INFRA_REF : 'origin/main');
  const sha = execSync(`git -C "${REPO}" merge-base HEAD ${ref}`, { encoding: 'utf8' }).trim();
  const head = execSync(`git -C "${REPO}" rev-parse HEAD`, { encoding: 'utf8' }).trim();
  if (sha === head) {
    throw new Error(
      `the base SPA (merge-base of HEAD and ${ref}) is HEAD itself (${head.slice(0, 10)}): there is nothing to ` +
        `compare "OFF is today" against. Set INFRA_BASE_REF to main before the infrastructure line ` +
        `(${PRE_INFRA_REF}), with the tags fetched.`,
    );
  }
  const root = join(__dirname, '..', 'test-results', `base-spa-${sha.slice(0, 10)}`);
  const dist = join(root, 'frontend', 'dist');
  if (!existsSync(join(dist, 'index.html'))) {
    rmSync(root, { recursive: true, force: true });
    mkdirSync2(root, { recursive: true });
    execSync(`git -C "${REPO}" archive ${sha} frontend | tar -x -C "${root}"`, { stdio: 'pipe' });
    symlinkSync(join(REPO, 'frontend', 'node_modules'), join(root, 'frontend', 'node_modules'));
    execSync('npx vite build --logLevel error', { cwd: join(root, 'frontend'), stdio: 'pipe', timeout: 600_000 });
  }
  baseDist = dist;
  return dist;
}

const MIME: Record<string, string> = {
  '.js': 'text/javascript', '.css': 'text/css', '.html': 'text/html', '.svg': 'image/svg+xml', '.png': 'image/png',
  '.woff2': 'font/woff2', '.woff': 'font/woff', '.json': 'application/json', '.ico': 'image/x-icon', '.webmanifest': 'application/manifest+json',
};

/** Serves the 1.8.0 SPA to `page` (API and WebSocket still go to the real backend). */
export async function useBaseSpa(page: Page): Promise<void> {
  const dist = baseSpaDist();
  await page.route(
    (url) => !/^\/(api|ws)(\/|$)/.test(url.pathname),
    async (route) => {
      const p = new URL(route.request().url()).pathname;
      const file = join(dist, decodeURIComponent(p));
      const isFile = p !== '/' && existsSync(file) && extname(file) !== '';
      const target = isFile ? file : join(dist, 'index.html');
      await route.fulfill({ status: 200, body: readFileSync(target), contentType: MIME[extname(target)] ?? 'application/octet-stream' });
    },
  );
}

/** Visible texts, link targets and control names of the page body in document order (times folded). */
export async function bodyDump(page: Page, exclude: string[] = [], root = 'main'): Promise<string[]> {
  return page.locator(root).first().evaluate((main, excl) => {
    const out: string[] = [];
    // an excluded element takes its whole card (<section>) with it
    const skip = new Set(excl.flatMap((sel) => [...main.querySelectorAll(sel)].map((e) => e.closest('section') ?? e)));
    const fold = (t: string) => t.replace(/\d{1,2}:\d{2}(:\d{2})?/g, '<t>').replace(/\d+(\.\d+)?\s?(ms|s|m|h|d|sec|min)\b/g, '<dur>');
    const walk = (el: Element) => {
      if (skip.has(el)) return;
      const st = getComputedStyle(el);
      if (st.display === 'none' || st.visibility === 'hidden') return;
      if (el.tagName === 'A') out.push(`a:${el.getAttribute('href')}`);
      // HELP_ADDITIONS: an (i) help button is one marker line (withoutHelpTips removes it)
      if (el.hasAttribute('data-helptip')) {
        out.push(`helptip:${el.getAttribute('data-helptip')}`);
        return;
      }
      if (el.tagName === 'BUTTON' || el.getAttribute('role') === 'switch' || el.getAttribute('role') === 'tab')
        out.push(`${el.tagName.toLowerCase()}[${el.getAttribute('role') ?? ''}]:${el.getAttribute('aria-label') ?? ''}:${el.getAttribute('aria-checked') ?? el.getAttribute('aria-selected') ?? ''}`);
      if (el.tagName === 'INPUT' || el.tagName === 'SELECT' || el.tagName === 'TEXTAREA') out.push(`${el.tagName.toLowerCase()}:${(el as HTMLInputElement).name || el.getAttribute('aria-label') || ''}`);
      for (const n of el.childNodes) {
        if (n.nodeType === 3) {
          const t = fold((n.textContent ?? '').replace(/\s+/g, ' ').trim());
          if (t) out.push(t);
        } else if (n.nodeType === 1) walk(n as Element);
      }
    };
    walk(main);
    return out;
  }, exclude);
}
