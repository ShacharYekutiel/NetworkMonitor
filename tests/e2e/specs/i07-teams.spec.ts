// [infra QA] i07 — user teams (architecture § IT.4.2 T-Q1; api.md § [teams-T]; data-model § [teams-T]
// Membership refresh at login). An admin creates a local team in the UI (he / en, 1280 / 390 px) and an LDAP
// team bound to a nested directory group; signing in through the fake AD refreshes the membership (direct and
// nested members, origin "directory"); while `user_teams` is OFF a sign-in issues no team search; a team
// dashboard is visible to members only; deleting a team with dashboards asks and moves them to the creator;
// a viewer cannot open Teams. Turns `ldap`, `user_teams`, `dashboards` on and restores them (and the LDAP
// settings); deletes what it creates.
import { expect, test, type Browser } from '@playwright/test';
import { ADMIN, Api, BASE_URL, apiAs, loginViaApi } from '../lib/helpers';
import { AD, LDAP_CONTROL_URL, ldapConfig, tryLogin } from '../lib/lab2b3';
import { createUser, deleteUser, publicFeatures, restoreAccount, saveAccount, setFeatures, setLook, tr, type AccountState } from '../lib/dash';

test.describe.configure({ mode: 'serial' });

const SERVERS_DN = 'CN=Team-Servers,OU=Groups,DC=example,DC=net';
let admin: Api;
let was: Record<string, boolean> = {};
let ldapWas: any = null;
let state: AccountState | null = null;
let viewer: { id: number; username: string; password: string } | null = null;
const teams: number[] = [];
const dashes: number[] = [];

const ctl = async (method: string, path: string) => (await fetch(`${LDAP_CONTROL_URL}${path}`, { method })).json();

test.beforeAll(async () => {
  admin = await apiAs();
  const f = await publicFeatures(admin);
  was = { ldap: !!f.ldap, user_teams: !!f.user_teams, dashboards: !!f.dashboards };
  ldapWas = (await admin.get('/api/settings')).ldap;
  await admin.put('/api/settings', { ldap: ldapConfig() });
  await setFeatures(admin, { ldap: true, user_teams: true, dashboards: true });
  viewer = await createUser(admin, 'viewer', 'qai07v');
});

test.afterAll(async ({ browser }) => {
  for (const id of dashes) await admin.call('DELETE', `/api/dashboards/${id}`, undefined, [204, 404]).catch(() => undefined);
  for (const id of teams) await admin.call('DELETE', `/api/teams/${id}?dashboards=delete`, undefined, [204, 404, 409]).catch(() => undefined);
  const users = (await admin.get('/api/users?page_size=1000')).items as any[];
  for (const u of users) if (['tserver', 'tstorage'].includes(u.username)) await admin.call('DELETE', `/api/users/${u.id}?dashboards=delete`, undefined, [204, 404]).catch(() => undefined);
  if (viewer) await deleteUser(admin, viewer.id);
  if (state) {
    const ctx = await browser.newContext({ baseURL: BASE_URL });
    const p = await ctx.newPage();
    await loginViaApi(p, ADMIN, '/', { keepPrefs: true });
    await restoreAccount(p, state);
    await ctx.close();
  }
  // toggles first: complete AD settings are required only while the `ldap` feature is ON
  await setFeatures(admin, was);
  // the stored bind password is write-only: put the earlier settings back without it (kept when null)
  if (ldapWas) {
    const { bind_password_set: _s, bind_password_unreadable: _u, ...rest } = ldapWas;
    // secret fields: null keeps the stored value, "" clears it (api.md § Secret fields)
    await admin.put('/api/settings', { ldap: { ...rest, bind_password: ldapWas.bind_password_set ? null : '' } });
  }
});

async function adminPage(browser: Browser, width: number) {
  const ctx = await browser.newContext({ baseURL: BASE_URL, viewport: { width, height: 900 } });
  const p = await ctx.newPage();
  await loginViaApi(p, ADMIN, '/', { keepPrefs: true });
  if (!state) state = await saveAccount(p);
  return p;
}

for (const [lang, width] of [['en', 1280], ['he', 390]] as const) {
  test(`admin creates a local team with a member in the UI — ${lang}, ${width} px`, async ({ browser }) => {
    const page = await adminPage(browser, width);
    await setLook(page, lang, 'light');
    await page.goto('/users');
    await page.getByRole('tab', { name: tr('infra.teams.tab.teams', {}, lang) }).click();
    await expect(page.getByTestId('teams-tab')).toBeVisible();
    await page.getByTestId('team-add').click();
    const name = `qa-i07 local ${lang} ${Date.now() % 100000}`;
    await page.getByTestId('team-name').fill(name);
    await page.getByTestId('team-save').click();
    await expect(page.getByTestId('team-row').filter({ hasText: name })).toBeVisible();
    const t = ((await admin.get('/api/teams')).items as any[]).find((x) => x.name === name);
    teams.push(t.id);
    expect(t).toMatchObject({ source: 'local', directory_ref: null, member_count: 0 });
    // local team: the members dialog is a user picker (T-F1); member-row lists only directory members
    await page.getByTestId('team-row').filter({ hasText: name }).click();
    const pick = page.getByRole('dialog').getByRole('checkbox', { name: viewer!.username });
    await expect(pick).not.toBeChecked();
    await pick.check();
    await page.getByTestId('members-save').click();
    await expect.poll(async () => (await admin.get(`/api/teams/${t.id}/members`)).items.map((m: any) => m.user_id)).toEqual([viewer!.id]);
    await page.reload();
    await expect(page.getByTestId('team-row').filter({ hasText: name })).toContainText(tr('infra.teams.members', { count: 1 }, lang));
    await page.getByTestId('team-row').filter({ hasText: name }).click();
    await expect(page.getByRole('dialog').getByRole('checkbox', { name: viewer!.username })).toBeChecked();
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth + 1), 'no sideways scroll').toBe(true);
    await page.context().close();
  });
}

test('LDAP team: bound to a nested directory group; sign-in refreshes the membership (direct and nested)', async () => {
  const t = await admin.post('/api/teams', { name: `qa-i07 servers ${Date.now() % 100000}`, description: '', source: 'ldap', directory_ref: SERVERS_DN });
  teams.push(t.id);
  expect(t.directory_missing).toBe(false);
  expect(t.directory_sid).toMatch(/^S-1-5-21-/);
  // manual edits of a directory team are refused
  const r = await admin.ctx.fetch(`/api/teams/${t.id}/members`, { method: 'PUT', data: { user_ids: [viewer!.id] } });
  expect(r.status()).toBe(409);
  expect((await r.json()).error.code).toBe('team_directory_managed');
  // directory test with the bind account
  const test1 = await admin.post(`/api/teams/${t.id}/directory-test`, { username: 'tstorage' });
  expect(test1).toMatchObject({ member: true, user_found: true, group_found: true });
  for (const u of ['tserver', 'tstorage']) {
    const login = await tryLogin(u, AD.password);
    expect(login.status, `${u} signs in`).toBe(200);
  }
  const members = (await admin.get(`/api/teams/${t.id}/members`)).items as any[];
  expect(members.map((m) => m.username).sort()).toEqual(['tserver', 'tstorage']);
  for (const m of members) expect(m.origin).toBe('directory');
  const mine = await (await tryLogin('tstorage', AD.password)).api.get('/api/teams/mine');
  expect(mine.items.map((x: any) => x.id)).toContain(t.id);
});

test('user_teams OFF: a sign-in issues no team search; membership is kept as stored', async () => {
  const t = teams[teams.length - 1];
  await setFeatures(admin, { user_teams: false });
  try {
    await ctl('DELETE', '/binds');
    const login = await tryLogin('tserver', AD.password);
    expect(login.status).toBe(200);
    const searches = (await ctl('GET', '/searches')) as any[];
    expect(searches.filter((s) => JSON.stringify(s).includes('Team-Servers')), 'no team search while OFF').toEqual([]);
    expect((await login.api.get('/api/teams/mine')).items).toEqual([]);
    const r = await admin.ctx.get('/api/teams');
    expect(r.status()).toBe(409);
    expect((await r.json()).error.details).toEqual([{ feature: 'user_teams' }]);
  } finally {
    await setFeatures(admin, { user_teams: true });
  }
  expect(((await admin.get(`/api/teams/${t}/members`)).items as any[]).length).toBe(2);
});

test('a team dashboard is visible to members only; deleting the team asks and moves it to its creator', async () => {
  const t = teams[teams.length - 1];
  const server = (await tryLogin('tserver', AD.password)).api;
  const storage = (await tryLogin('tstorage', AD.password)).api;
  const other = (await tryLogin(viewer!.username, viewer!.password)).api;
  const d = await server.post('/api/dashboards', { name: 'qa-i07 team dash', owner: { kind: 'team', team_id: t } });
  dashes.push(d.id);
  expect((await storage.ctx.get(`/api/dashboards/${d.id}`)).status(), 'nested member sees it').toBe(200);
  expect((await other.ctx.get(`/api/dashboards/${d.id}`)).status(), 'non-member: 404').toBe(404);
  expect((await other.ctx.post('/api/dashboards', { data: { name: 'x', owner: { kind: 'team', team_id: t } } })).status(), 'non-member cannot create').toBe(403);
  const r = await admin.ctx.fetch(`/api/teams/${t}`, { method: 'DELETE' });
  expect(r.status()).toBe(409);
  expect((await r.json()).error).toMatchObject({ code: 'team_has_dashboards', details: [{ count: 1 }] });
  await admin.call('DELETE', `/api/teams/${t}?dashboards=personal`, undefined, [204]);
  teams.pop();
  const moved = await server.get(`/api/dashboards/${d.id}`);
  expect(moved.owner).toMatchObject({ kind: 'personal' });
  expect((await storage.ctx.get(`/api/dashboards/${d.id}`)).status(), 'no longer a team dashboard').toBe(404);
});

test('a viewer cannot open Teams (API 403, no tab)', async ({ browser }) => {
  const v = (await tryLogin(viewer!.username, viewer!.password)).api;
  expect((await v.ctx.get('/api/teams')).status()).toBe(403);
  expect((await v.ctx.get('/api/teams/mine')).status()).toBe(200);
  const ctx = await browser.newContext({ baseURL: BASE_URL, viewport: { width: 390, height: 844 } });
  const p = await ctx.newPage();
  await loginViaApi(p, viewer!, '/users?tab=teams', { keepPrefs: true });
  await expect(p.getByTestId('teams-tab')).toHaveCount(0);
  await ctx.close();
});
