// [infra QA] i05 — dashboards: visibility, sharing and data exposure (architecture § IT.4.1 D1-Q4; api.md
// § [dash-D1] Endpoints / Permissions / Batch data / Import / export / Kiosk screens; data-model § Visibility).
// Who sees which dashboard (personal, team member / non-member, admin, shared with everyone, team_can_edit),
// 404 without an existence oracle; a viewer never gets data through a dashboard that the API would not give
// him directly (values equal the sensor API's, no secrets); a kiosk never shows addresses unless the screen
// allows it and nothing outside its scope; an export holds no ids, values, secrets or user names; the
// user-delete choice; and the UI of a dashboard that is not visible (he / en, desktop / phone).
// Turns `dashboards`, `user_teams` and `noc` on for the spec and restores them; deletes what it creates.
import { expect, test, type Browser } from '@playwright/test';
import { ADMIN, Api, BASE_URL, apiAs, loginViaApi } from '../lib/helpers';
import { createUser, deleteUser, fixtureInventory, publicFeatures, setFeatures, setLook, tr, type Fixture } from '../lib/dash';

test.describe.configure({ mode: 'serial' });

const SECRET = 'qa-i05-community-Z9x';
let admin: Api;
let fx: Fixture | null = null;
let was: Record<string, boolean> = {};
let a: { id: number; username: string; password: string };
let b: { id: number; username: string; password: string };
let apiA: Api;
let apiB: Api;
let teamId = 0;
let snmpDevice = 0;
const dashes: number[] = [];
const screens: number[] = [];

const def = (widgets: any[]) => ({ schema: 1, variables: [], widgets, mobile: { order: null, heights: {} } });
const valueW = (id: string, sensor_id: number, x = 0) => ({ id, type: 'value', x, y: 0, w: 3, h: 2, title: null, bind: { sensor: { sensor_id, channel: null } }, options: {} });
const tableW = (id: string, groupId: number | null, y = 2) => ({
  id, type: 'table', x: 0, y, w: 12, h: 6, title: null,
  bind: { selector: { of: 'sensors', scope: groupId ? { group_id: groupId } : null, sensor_types: [], name_regex: null, status: [], channel: null, template: null } },
  options: { columns: ['name', 'device', 'status', 'value', 'address'] },
});

async function as(user: { username: string; password: string }): Promise<Api> {
  const { request } = await import('@playwright/test');
  const ctx = await request.newContext({ baseURL: BASE_URL });
  const api = new Api(ctx);
  await api.post('/api/auth/login', { username: user.username, password: user.password });
  return api;
}
const status = async (api: Api, method: string, path: string, body?: unknown) =>
  (await api.ctx.fetch(path, { method, data: body, headers: body ? { 'Content-Type': 'application/json' } : undefined })).status();

test.beforeAll(async () => {
  admin = await apiAs();
  const f = await publicFeatures(admin);
  was = { dashboards: !!f.dashboards, user_teams: !!f.user_teams, noc: !!f.noc };
  await setFeatures(admin, { dashboards: true, user_teams: true, noc: true });
  fx = await fixtureInventory(admin, 'qa-i05');
  // a device carrying an SNMP secret (must never appear in dashboard data, exports or kiosk views)
  const d = await admin.post('/api/devices', {
    group_id: fx.groupId, name: 'qa-i05-snmp', host: '127.0.0.205', auto_sensors: [],
    snmp_credentials: { version: 'v2c', port: 161, community: SECRET, timeout_s: 1, retries: 0 },
  });
  snmpDevice = d.id;
  expect((await admin.get(`/api/devices/${d.id}`)).snmp_credentials).toMatchObject({ community: null, community_set: true });
  a = await createUser(admin, 'viewer', 'qai05a');
  b = await createUser(admin, 'viewer', 'qai05b');
  apiA = await as(a);
  apiB = await as(b);
  const t = await admin.post('/api/teams', { name: `qa-i05 team ${Date.now()}`, description: '', source: 'local', directory_ref: null });
  teamId = t.id;
  await admin.put(`/api/teams/${teamId}/members`, { user_ids: [a.id] });
});

test.afterAll(async () => {
  for (const id of screens) await admin.del(`/api/kiosk-screens/${id}`).catch(() => undefined);
  for (const id of dashes) await admin.call('DELETE', `/api/dashboards/${id}?confirm_kiosk=true`, undefined, [204, 404]).catch(() => undefined);
  if (teamId) await admin.call('DELETE', `/api/teams/${teamId}?dashboards=delete`, undefined, [204, 404]).catch(() => undefined);
  for (const u of [a, b]) if (u) await admin.call('DELETE', `/api/users/${u.id}?dashboards=delete`, undefined, [204, 404]).catch(() => deleteUser(admin, u.id));
  if (snmpDevice) await admin.del(`/api/devices/${snmpDevice}`).catch(() => undefined);
  await fx?.cleanup();
  await setFeatures(admin, was);
});

test('visibility: personal, team (member / non-member / admin), shared with everyone — invisible is 404', async () => {
  const mine = await apiA.post('/api/dashboards', { name: 'qa-i05 personal A', owner: { kind: 'personal' }, definition: def([valueW('v1', fx!.up)]) });
  dashes.push(mine.id);
  const team = await apiA.post('/api/dashboards', { name: 'qa-i05 team', owner: { kind: 'team', team_id: teamId }, definition: def([valueW('v1', fx!.up)]) });
  dashes.push(team.id);
  expect(team.owner).toMatchObject({ kind: 'team', team_id: teamId });
  // personal: only A (not B, not even an admin)
  expect(await status(apiA, 'GET', `/api/dashboards/${mine.id}`)).toBe(200);
  expect(await status(apiB, 'GET', `/api/dashboards/${mine.id}`)).toBe(404);
  expect(await status(admin, 'GET', `/api/dashboards/${mine.id}`)).toBe(404);
  expect(await status(apiB, 'POST', `/api/dashboards/${mine.id}/data`, {})).toBe(404);
  expect(await status(apiB, 'GET', `/api/dashboards/${mine.id}/export`)).toBe(404);
  // no existence oracle: an id that never existed answers the same
  const ghost = await apiB.ctx.get('/api/dashboards/999999');
  const hidden = await apiB.ctx.get(`/api/dashboards/${mine.id}`);
  expect(hidden.status()).toBe(ghost.status());
  expect((await hidden.json()).error.code).toBe((await ghost.json()).error.code);
  // team: members and admins; not B
  expect(await status(apiB, 'GET', `/api/dashboards/${team.id}`)).toBe(404);
  expect(await status(admin, 'GET', `/api/dashboards/${team.id}`)).toBe(200);
  const listB = (await apiB.get('/api/dashboards')).items.map((x: any) => x.id);
  expect(listB).not.toContain(mine.id);
  expect(listB).not.toContain(team.id);
  const listAdmin = (await admin.get('/api/dashboards')).items.map((x: any) => x.id);
  expect(listAdmin).toContain(team.id);
  expect(listAdmin, 'admins never see other users\' personal dashboards').not.toContain(mine.id);
  // a viewer cannot share with everyone; an admin can — then B sees it, read-only
  expect(await status(apiA, 'PATCH', `/api/dashboards/${team.id}`, { shared_all: true })).toBe(403);
  await admin.patch(`/api/dashboards/${team.id}`, { shared_all: true });
  const seen = await apiB.get(`/api/dashboards/${team.id}`);
  expect(seen.rights.can_edit).toBe(false);
  expect(seen.kiosk_screens).toEqual([]);
  expect(await status(apiB, 'PUT', `/api/dashboards/${team.id}`, { name: 'x', definition: seen.definition })).toBe(403);
  // the Overview: visible to everyone, never editable
  const list = (await apiB.get('/api/dashboards')).items;
  expect(list[0].owner).toEqual({ kind: 'builtin', key: 'overview' });
  const r = await admin.ctx.fetch(`/api/dashboards/${list[0].id}`, { method: 'DELETE' });
  expect(r.status()).toBe(409);
  expect((await r.json()).error.code).toBe('dashboard_builtin');
});

test('team_can_edit: a member edits only when allowed; the creator / admin sets it; a non-member never', async () => {
  const team = await apiA.get(`/api/dashboards/${dashes[1]}`);
  // another member
  await admin.put(`/api/teams/${teamId}/members`, { user_ids: [a.id, b.id] });
  try {
    const asB = await apiB.get(`/api/dashboards/${team.id}`);
    expect(asB.rights.can_edit).toBe(false);
    const put = async () =>
      apiB.ctx.fetch(`/api/dashboards/${team.id}`, {
        method: 'PUT',
        data: { name: 'qa-i05 team (B)', definition: asB.definition },
        headers: { 'Content-Type': 'application/json', 'If-Match': `"${asB.revision}"` },
      });
    expect((await put()).status()).toBe(403);
    expect(await status(apiB, 'PATCH', `/api/dashboards/${team.id}`, { team_can_edit: true })).toBe(403);
    await apiA.patch(`/api/dashboards/${team.id}`, { team_can_edit: true });
    expect((await apiB.get(`/api/dashboards/${team.id}`)).rights.can_edit).toBe(true);
    expect((await put()).status()).toBe(200);
    expect(await status(apiB, 'DELETE', `/api/dashboards/${team.id}`)).toBe(403);
  } finally {
    await admin.put(`/api/teams/${teamId}/members`, { user_ids: [a.id] });
  }
  expect(await status(apiB, 'GET', `/api/dashboards/${team.id}`), 'shared with everyone: still visible').toBe(200);
  await admin.patch(`/api/dashboards/${team.id}`, { shared_all: false });
  expect(await status(apiB, 'GET', `/api/dashboards/${team.id}`), 'no longer a member, not shared').toBe(404);
});

test('data: a viewer gets through a dashboard exactly what the sensor API gives him, never a secret', async () => {
  // Both reads must see the same poll: fx.up / fx.down are live sensors (interval 300 s since the
  // fixture), so a scheduled poll between the dashboard read and the sensor read changed last_value
  // (CI aws-infra 310a0011: 2.451 vs 1.813). Not a product inconsistency — both read the stored
  // channel; the dashboard additionally caches a widget for dashboards_cache_s. Here the two sensors
  // get a one-day interval (the scheduler then runs each once, 0.5–2 s later: wait for that run),
  // so no poll falls between the two reads; the fixture's interval is restored afterwards.
  const sids = [fx!.up, fx!.down];
  const before = Object.fromEntries(
    await Promise.all(sids.map(async (sid) => [sid, (await admin.get(`/api/sensors/${sid}`)).last_check_at] as const)),
  );
  for (const sid of sids) await admin.patch(`/api/sensors/${sid}`, { interval_s: 86_400 });
  // the scheduler's one run after an interval change is due 0.5–2 s later (poller/scheduler.py
  // upsert); past that window and with that run recorded, the next poll is a day away
  await new Promise((res) => setTimeout(res, 2_500));
  for (const sid of sids)
    await expect
      .poll(async () => (await admin.get(`/api/sensors/${sid}`)).last_check_at, { timeout: 30_000 })
      .not.toBe(before[sid]);
  try {
    await dataMatchesSensorApi();
  } finally {
    for (const sid of sids) await admin.patch(`/api/sensors/${sid}`, { interval_s: 300 }).catch(() => undefined);
  }
});

async function dataMatchesSensorApi(): Promise<void> {
  const d = await apiB.post('/api/dashboards', {
    name: 'qa-i05 data', owner: { kind: 'personal' },
    definition: def([valueW('v1', fx!.up), valueW('v2', fx!.down, 3), tableW('t1', fx!.groupId)]),
  });
  dashes.push(d.id);
  const data = await apiB.post(`/api/dashboards/${d.id}/data`, {});
  const all = data.pending?.length ? await apiB.post(`/api/dashboards/${d.id}/data`, { widgets: data.pending }) : data;
  const widgets = { ...data.widgets, ...all.widgets };
  for (const [w, sid] of [['v1', fx!.up], ['v2', fx!.down]] as const) {
    expect(widgets[w].state, w).toBe('ok');
    const s = await apiB.get(`/api/sensors/${sid}`);
    const v = widgets[w].data;
    expect(v.sensor).toMatchObject({ id: sid, name: s.name, device_id: s.device_id, status: s.status });
    const ch = s.channels.find((c: any) => c.key === v.channel.key);
    expect(v.channel.value, `${w}: the sensor API's latest value`).toBe(ch?.last_value ?? null);
  }
  expect(widgets.t1.state).toBe('ok');
  const names = widgets.t1.data.rows.map((r: any) => r.id).sort();
  const viaApi = (await apiB.get(`/api/sensors?group_id=${fx!.groupId}&page_size=500`)).items.map((s: any) => s.id).sort();
  expect(names, 'selector rows = the sensors the API lists for the group').toEqual(viaApi);
  const text = JSON.stringify({ data, all });
  expect(text).not.toContain(SECRET);
  expect(text).not.toMatch(/"(password|community|token|secret)"\s*:/i);
}

test('export: natural references only — no ids, values, secrets or user names; import maps them back', async () => {
  const id = dashes[dashes.length - 1];
  const r = await apiB.ctx.get(`/api/dashboards/${id}/export`);
  expect(r.status()).toBe(200);
  expect(r.headers()['content-disposition']).toMatch(/attachment; filename="netmon-dashboard-.*\.json"/);
  const file = await r.json();
  const text = JSON.stringify(file);
  expect(file.netmon_dashboard).toBe(1);
  for (const w of file.definition.widgets) {
    const bind = w.bind.sensor ?? null;
    if (bind) expect(bind.sensor_id, 'id replaced by a ref').toEqual({ ref: expect.any(String) });
  }
  expect(text).not.toContain(SECRET);
  for (const u of [a.username, b.username, ADMIN.username]) expect(text, `no user name ${u}`).not.toContain(`"${u}"`);
  expect(text).not.toMatch(/"(value|last_value|created_by_name|updated_by_name)"\s*:/);
  const prev = await apiB.post('/api/dashboards/import', { file_name: 'x.json', file, owner: { kind: 'personal' }, dry_run: true });
  expect(prev.refs.every((x: any) => x.status === 'matched'), JSON.stringify(prev.refs)).toBe(true);
  const imp = await apiB.post('/api/dashboards/import', { file_name: 'x.json', file, owner: { kind: 'personal' }, dry_run: false, digest: prev.digest, mapping: {} });
  dashes.push(imp.id);
  expect(imp.source.kind).toBe('import');
  expect(imp.definition.widgets.map((w: any) => w.bind)).toEqual((await apiB.get(`/api/dashboards/${id}`)).definition.widgets.map((w: any) => w.bind));
  const changed = { ...file, name: 'tampered' };
  const bad = await apiB.ctx.post('/api/dashboards/import', { data: { file_name: 'x.json', file: changed, owner: { kind: 'personal' }, dry_run: false, digest: prev.digest, mapping: {} } });
  expect(bad.status()).toBe(409);
  expect((await bad.json()).error.code).toBe('import_digest_mismatch');
});

test('kiosk rotation: addresses only with show_addresses, nothing outside the scope, no controls', async () => {
  const d = await admin.post('/api/dashboards', {
    name: 'qa-i05 wall', owner: { kind: 'personal' },
    definition: def([valueW('v1', fx!.up), tableW('t1', null), { id: 'pb', type: 'builtin', x: 0, y: 8, w: 6, h: 4, title: null, bind: { builtin: { block: 'quick_actions', scope: null } }, options: {} }]),
  });
  dashes.push(d.id);
  // personal dashboards of the acting admin may be shown on a kiosk
  const scopedOther = await admin.post('/api/groups', { name: `qa-i05 other ${Date.now()}` });
  try {
    for (const [show, scope] of [[false, null], [true, null], [false, scopedOther.id]] as const) {
      const out = await admin.post('/api/kiosk-screens', {
        name: `qa-i05 wall ${show}-${scope}`, enabled: true, allowed_sources: ['127.0.0.1/32'], scope_group_id: scope,
        widgets: ['summary'], language: 'en', show_addresses: show, refresh_s: 10,
      });
      screens.push(out.item.id);
      await admin.patch(`/api/kiosk-screens/${out.item.id}`, { dashboards: [{ dashboard_id: d.id }], rotation_s: 30 });
      const view = await (await admin.ctx.get('/api/kiosk/view', { headers: { 'X-Netmon-Kiosk': out.token } })).json();
      expect(view.rotation).toMatchObject({ count: 1, step: 0 });
      expect(view.dashboard.id).toBe(d.id);
      expect(view.summary ?? null, 'fixed widget keys null with a rotation').toBeNull();
      const w = view.dashboard.data.widgets;
      const text = JSON.stringify(view);
      expect(text).not.toContain(SECRET);
      if (scope) {
        expect(w.v1.state, 'fixed sensor outside the scope').toBe('not_found');
        expect(w.t1.data?.rows ?? [], 'selector: nothing outside the scope').toEqual([]);
        expect(w.t1.outside_scope).toBeGreaterThan(0);
      } else {
        const rows = w.t1.data.rows.filter((r: any) => r.device_id === fx!.deviceIds[0]);
        expect(rows.length).toBeGreaterThan(0);
        for (const r of rows) expect(r.address, `show_addresses ${show}`).toBe(show ? '127.0.0.1' : null);
        if (!show) expect(text).not.toContain('127.0.0.205');
      }
      expect(w.pb.data ?? null, 'blocks with controls render nothing on a kiosk').toBeNull();
    }
  } finally {
    await admin.del(`/api/groups/${scopedOther.id}`).catch(() => undefined);
  }
});

test('user delete: a user with dashboards needs the choice; transfer moves them', async () => {
  const c = await createUser(admin, 'viewer', 'qai05c');
  const apiC = await as(c);
  const mine = await apiC.post('/api/dashboards', { name: 'qa-i05 C', owner: { kind: 'personal' } });
  const r = await admin.ctx.fetch(`/api/users/${c.id}`, { method: 'DELETE' });
  expect(r.status()).toBe(409);
  const body = await r.json();
  expect(body.error.code).toBe('user_has_dashboards');
  expect(body.error.details[0].count).toBe(1);
  await admin.call('DELETE', `/api/users/${c.id}?dashboards=transfer&to_user_id=${a.id}`, undefined, [204]);
  const moved = (await apiA.get('/api/dashboards')).items.find((x: any) => x.name === 'qa-i05 C');
  expect(moved?.id).toBe(mine.id);
  dashes.push(mine.id);
});

async function page(browser: Browser, user: { username: string; password: string }, width: number) {
  const ctx = await browser.newContext({ baseURL: BASE_URL, viewport: { width, height: 900 } });
  const p = await ctx.newPage();
  await loginViaApi(p, user, '/', { keepPrefs: true });
  return p;
}

test('UI: a dashboard the viewer may not see shows "no longer exists" (he 390 px, en 1280 px); the owner sees it', async ({ browser }) => {
  const hiddenId = dashes[0];
  for (const [lang, width] of [['en', 1280], ['he', 390]] as const) {
    const pb = await page(browser, b, width);
    await setLook(pb, lang, 'light');
    await pb.goto(`/dashboards/${hiddenId}`);
    await expect(pb.getByTestId('dash-gone')).toBeVisible();
    await expect(pb.getByTestId('dash-view')).toHaveCount(0);
    await pb.context().close();
    const pa = await page(browser, a, width);
    await setLook(pa, lang, 'light');
    await pa.goto(`/dashboards/${hiddenId}`);
    await expect(pa.getByTestId('dash-view')).toBeVisible();
    await expect(pa.locator('main')).toContainText('qa-i05 personal A');
    await pa.context().close();
  }
  void tr;
});
