// [infra-S7] S7-F1: the bind dialog's `sharepoint` part, contract-mocked (api.md § [infra-S7]: the
// bind body's `sharepoint: {seed_device_id, add_by_name}`, `BindingPreview.sharepoint`,
// `POST /api/infra/sharepoint/{binding_id}/members`; the S5 binding picker `GET /api/bindings?template=`;
// the S5 `databases` view for the live content-database count): the seed picker and add by name, the
// farm identity or why not, the servers with link / create / skip and their binds, the member confirm
// after the binding, the `web_apps` editor (paste a URL, the vhost explained and checked as a DNS
// host name — plan row NL-V —, "0 = the setting"), the `sql_instances` binding list, the content
// pattern's live count, the member-check cap with its setting, the errors; feature OFF → nothing
// requested; he / en, phone.
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render as rtlRender, screen, waitFor, within } from '@testing-library/react';
import i18n from '../../../i18n';
import type { BindingPreview } from '../../../api/infra';
import type { SharePointPreview } from '../../../api/infraSharePoint';
import { adminUser, mockFetch, type Call } from '../../../test/v13';
import { DashWrap, stubViewport } from '../../../test/dash';
import { BindingsTab } from './BindingsTab';
import {
  addNames,
  initialSharePointMembers,
  patternRegExp,
  sharePointBindBody,
  sharePointMembersBody,
} from './SharePointBindBlock';
import { parseWebAppUrl, vhostError, webAppRowErrors, webAppUrl } from './sharepointWebApps';

const spPreview = (extra: Partial<SharePointPreview> = {}): SharePointPreview => ({
  seed: { device_id: 21, name: 'SP-APP1' },
  farm_id: '6f1c2a10-1111-4222-8333-944455556666',
  farm_id_note: null,
  seed_error: null,
  servers: [
    {
      device_id: 21,
      name: 'SP-APP1',
      farm_id: '6f1c2a10-1111-4222-8333-944455556666',
      version: '16.0.20326.20278',
      server_role: 'Application',
      action: 'link',
      source: 'farm_id',
      candidates: [],
    },
    {
      device_id: null,
      name: 'sp-app3.example.test',
      farm_id: null,
      version: null,
      server_role: null,
      // a typed name with no device: the server proposes skip (owner decision; create when chosen)
      action: 'skip',
      source: 'by_name',
      candidates: [],
    },
    {
      device_id: null,
      name: 'SP-WFE2',
      farm_id: '6f1c2a10-1111-4222-8333-944455556666',
      version: '16.0.20326.20278',
      server_role: 'WebFrontEnd',
      action: 'skip',
      source: 'farm_id',
      candidates: [
        { device_id: 31, name: 'sp-wfe2-a' },
        { device_id: 32, name: 'sp-wfe2-b' },
      ],
    },
  ],
  version: {
    build: '16.0.20326.20278',
    product: 'se',
    version_status: 'supported',
    support: null,
  },
  sql_instances: [{ binding_id: 61, label: 'SQL1 / SQL Server (MSSQLSERVER)', content_dbs: 2 }],
  web_apps: [
    { id: 'intranet_example_test', host: 'intranet.example.test', checks: 4, member_checks: 2 },
  ],
  counts: {},
  ...extra,
});
const bindPreview = (s: SharePointPreview | null): BindingPreview => ({
  template_id: 'sharepoint_farm',
  template_version: 1,
  params: {},
  detected_version: null,
  version_status: null,
  infra_kind_change: null,
  queries: [],
  sensors: [],
  sets: [],
  views: [],
  dashboards: [],
  collection_status_sensor: true,
  warnings: [],
  support: null,
  sharepoint: s,
});

const FARM_TEMPLATE = {
  id: 'sharepoint_farm',
  name: 'SharePoint farm',
  params: [
    {
      key: 'web_apps',
      type: 'object_list',
      label: { en: 'Web applications', he: 'יישומי אינטרנט' },
      item_key: 'id',
      max_items: 64,
      default: [],
      fields: [
        { key: 'id', type: 'string', label: 'Id', required: true },
        { key: 'host', type: 'string', label: 'Host', required: true, max_len: 253 },
        { key: 'path', type: 'string', label: 'Path', default: '/' },
        {
          key: 'scheme',
          type: 'enum',
          label: 'Scheme',
          values: ['https', 'http'],
          default: 'https',
          required: true,
        },
        { key: 'port', type: 'integer', label: 'Port', min: 1, max: 65535 },
        { key: 'via_farm', type: 'boolean', label: 'Through the farm address', default: true },
        { key: 'via_members', type: 'boolean', label: 'On each member', default: true },
        { key: 'cert', type: 'boolean', label: 'Certificate', default: true },
        { key: 'warning_ms', type: 'integer', label: 'Yellow above (ms)', min: 0, default: 0 },
        { key: 'down_ms', type: 'integer', label: 'Red above (ms)', min: 0, default: 0 },
      ],
    },
    {
      key: 'sql_instances',
      type: 'binding_list',
      template: 'mssql_instance',
      max_items: 16,
      default: [],
      label: { en: 'SQL Server instances', he: 'מופעי SQL Server' },
    },
    {
      key: 'content_db_pattern',
      type: 'string',
      default: '(?i)content',
      label: { en: 'Content database pattern', he: 'תבנית מסדי תוכן' },
    },
  ],
  queries: [],
  views: [],
  instance_sets: [],
  sensors: [],
};
const MSSQL_BINDING = {
  id: 61,
  device: { id: 40, name: 'SQL1', host: 'sql1.example.test' },
  template_id: 'mssql_instance',
  template_name: { en: 'SQL Server', he: 'SQL Server' },
  template_version: 1,
  instance_key: 'MSSQLSERVER',
  state: 'active',
  feature_on: true,
  version_status: 'supported',
  label: 'SQL1 / SQL Server (MSSQLSERVER)',
};
const dbRow = (label: string, i: number) => ({
  instance_id: i,
  device_id: 40,
  cells: { label },
  status: 'up',
  since: null,
});

type Over = (
  m: string,
  url: string,
  body: unknown,
) => { status: number; body?: unknown } | undefined;
function routes(
  over: Over,
  {
    lang = 'en',
    on = true,
    settings = {},
  }: { lang?: 'en' | 'he'; on?: boolean; settings?: object } = {},
) {
  return (m: string, url: string, body: unknown) => {
    const o = over(m, url, body);
    if (o) return o;
    if (url.startsWith('/api/setup/status'))
      return { status: 200, body: { setup_required: false } };
    if (url.startsWith('/api/auth/me'))
      return { status: 200, body: { user: { ...adminUser, language: lang } } };
    if (url.startsWith('/api/settings/public'))
      return {
        status: 200,
        body: { default_language: lang, features: { infra_applications: on, infra_servers: on } },
      };
    if (url === '/api/settings')
      return { status: 200, body: { infra_param_list_max_items: 64, ...settings } };
    if (url === '/api/devices/8' && m === 'GET')
      return { status: 200, body: { id: 8, group_id: 4, name: 'spfarm' } };
    if (url.startsWith('/api/devices/8/bindings') && m === 'GET')
      return { status: 200, body: { items: [] } };
    if (url === '/api/device-templates/sharepoint_farm')
      return { status: 200, body: FARM_TEMPLATE };
    if (url.startsWith('/api/device-templates'))
      return {
        status: 200,
        body: {
          items: [
            {
              id: 'sharepoint_farm',
              name: 'SharePoint farm',
              schema: 2,
              requires: { feature: 'infra_applications' },
            },
            {
              id: 'sharepoint_server',
              name: 'SharePoint server',
              schema: 2,
              requires: { feature: 'infra_applications' },
            },
            {
              id: 'mssql_instance',
              name: 'SQL Server',
              schema: 2,
              requires: { feature: 'infra_applications' },
            },
          ],
        },
      };
    if (url.startsWith('/api/bindings?template=sharepoint_server'))
      return {
        status: 200,
        body: {
          items: [
            {
              ...MSSQL_BINDING,
              id: 51,
              device: { id: 21, name: 'SP-APP1', host: 'h' },
              template_id: 'sharepoint_server',
            },
          ],
          total: 1,
          next_cursor: null,
        },
      };
    if (url.startsWith('/api/infra/servers'))
      return {
        status: 200,
        body: {
          items: [
            { device_id: 21, device_name: 'SP-APP1' },
            { device_id: 22, device_name: 'SP-WFE1' },
          ],
          next_cursor: null,
        },
      };
    if (
      url.startsWith('/api/bindings?template=mssql_instance') ||
      url.startsWith('/api/bindings?ids=61')
    )
      return { status: 200, body: { items: [MSSQL_BINDING], total: 1, next_cursor: null } };
    if (url.startsWith('/api/bindings/61/views/databases'))
      return {
        status: 200,
        body: {
          rows: ['WSS_Content_A', 'SP_Content_B', 'SharePoint_Config', 'master'].map(dbRow),
          total: 4,
          next_cursor: null,
        },
      };
    if (url.startsWith('/api/tree')) return { status: 200, body: { groups: [], ungrouped: [] } };
    return undefined;
  };
}
const isDry = (c: Call) =>
  c.method === 'POST' &&
  c.url === '/api/devices/8/bindings' &&
  (c.body as { dry_run: boolean }).dry_run;
const isApply = (c: Call) =>
  c.method === 'POST' &&
  c.url === '/api/devices/8/bindings' &&
  !(c.body as { dry_run: boolean }).dry_run;
const MEMBERS = '/api/infra/sharepoint/77/members';

function flow(
  previews: { status: number; body?: unknown }[],
  apply: { status: number; body?: unknown } = { status: 201, body: { id: 77 } },
  opts: Parameters<typeof routes>[1] = {},
) {
  let d = 0;
  return mockFetch(
    routes((m, url, body) => {
      if (m === 'POST' && url === MEMBERS)
        return { status: 200, body: { linked: 1, created: 1, bound: 3, skipped: 1 } };
      if (m !== 'POST' || url !== '/api/devices/8/bindings') return undefined;
      if ((body as { dry_run: boolean }).dry_run)
        return previews[Math.min(d++, previews.length - 1)];
      return apply;
    }, opts),
  );
}
const ok = (p: SharePointPreview) => ({ status: 200, body: bindPreview(p) });

const render = () =>
  rtlRender(
    <DashWrap>
      <BindingsTab deviceId={8} />
    </DashWrap>,
  );
async function openFarm() {
  fireEvent.click(await screen.findByTestId('bind-open'));
  const dlg = await screen.findByTestId('bind-dialog');
  const sel = within(dlg).getByTestId('bind-template') as HTMLSelectElement;
  await waitFor(() => expect(sel.options.length).toBe(4));
  fireEvent.change(sel, { target: { value: 'sharepoint_farm' } });
  await within(dlg).findByTestId('olist');
  return dlg;
}
async function chooseSeed(dlg: HTMLElement, id = '21') {
  const seed = (await within(dlg).findByTestId('sp-seed-select')) as HTMLSelectElement;
  await waitFor(() => expect(seed.querySelectorAll('option').length).toBe(3));
  fireEvent.change(seed, { target: { value: id } });
}
const field = (item: HTMLElement, key: string) =>
  within(item).getByTestId(`olist-field-${key}`) as HTMLInputElement;
async function addWebApp(dlg: HTMLElement, url = 'https://intranet.example.test') {
  fireEvent.click(within(dlg).getByTestId('olist-add'));
  const items = within(dlg).getAllByTestId('olist-item');
  const item = items[items.length - 1];
  fireEvent.change(within(item).getByTestId('sp-web-paste-input'), { target: { value: url } });
  fireEvent.click(within(item).getByTestId('sp-web-paste-fill'));
  return item;
}

beforeEach(async () => {
  stubViewport(1280);
  await i18n.changeLanguage('en');
});
afterEach(async () => {
  vi.unstubAllGlobals();
  await i18n.changeLanguage('en');
});

describe('[infra-S7] S7-F1 pure', () => {
  it('NL-V: the vhost is a DNS host name only (no IP, scheme, port, path, userinfo, whitespace)', () => {
    expect(vhostError('intranet.example.test')).toBeNull();
    expect(vhostError('sp-hr')).toBeNull();
    expect(vhostError('intranet.example.test.')).toBeNull();
    expect(vhostError('https://intranet.example.test')).toBe('scheme');
    expect(vhostError('user@intranet.example.test')).toBe('userinfo');
    expect(vhostError('intranet.example.test:443')).toBe('port');
    expect(vhostError('intranet.example.test/sites')).toBe('path');
    expect(vhostError('intranet .example.test')).toBe('space');
    expect(vhostError('intranet.example.test\r\nX: 1')).toBe('space');
    expect(vhostError('10.0.0.5')).toBe('ip');
    expect(vhostError('[fe80::1]')).toBe('ip');
    expect(vhostError('fe80::1')).toBe('ip');
    expect(vhostError(`${'a'.repeat(63)}.`.repeat(4) + 'test')).toBe('too_long');
    expect(vhostError('-bad.example.test')).toBe('invalid');
    expect(vhostError('under_score.example.test')).toBe('invalid');
    expect(vhostError('')).toBeNull();
  });

  it('a pasted URL fills host / scheme / port / path; userinfo, other schemes and IPs are refused', () => {
    expect(parseWebAppUrl('https://Intranet.Example.test:8443/sites/hr?x=1#top')).toEqual({
      ok: true,
      host: 'intranet.example.test',
      scheme: 'https',
      port: '8443',
      path: '/sites/hr?x=1',
    });
    expect(parseWebAppUrl('http://intranet.example.test')).toEqual({
      ok: true,
      host: 'intranet.example.test',
      scheme: 'http',
      port: '',
      path: '/',
    });
    // no scheme → https; the scheme's own port is left empty
    expect(parseWebAppUrl('my.example.test:443/x')).toMatchObject({
      ok: true,
      scheme: 'https',
      port: '',
      path: '/x',
    });
    expect(parseWebAppUrl('https://user:pw@intranet.example.test/')).toEqual({
      ok: false,
      error: 'userinfo',
    });
    expect(parseWebAppUrl('ftp://intranet.example.test/')).toEqual({ ok: false, error: 'scheme' });
    expect(parseWebAppUrl('https://10.1.2.3/')).toEqual({ ok: false, error: 'ip' });
    expect(parseWebAppUrl('https://[::1]/')).toEqual({ ok: false, error: 'ip' });
    expect(parseWebAppUrl('')).toEqual({ ok: false, error: 'invalid' });
    expect(webAppUrl({ host: 'a.example.test', scheme: 'http', port: '8080', path: '/x' })).toBe(
      'http://a.example.test:8080/x',
    );
  });

  it('row checks: the host as a vhost; the red bound in effect not below the yellow one (0 = the setting)', () => {
    const s = { warning: 2000, down: 10000 };
    expect(webAppRowErrors({ host: 'a.example.test', warning_ms: '0', down_ms: '' }, s)).toEqual(
      {},
    );
    expect(webAppRowErrors({ host: '10.0.0.1', warning_ms: '0', down_ms: '0' }, s)).toEqual({
      host: 's7.web.err.ip',
    });
    // own yellow 12 000 above the setting's red 10 000
    expect(
      webAppRowErrors({ host: 'a.example.test', warning_ms: '12000', down_ms: '0' }, s),
    ).toEqual({
      down_ms: 's7.web.err.downBelowWarning',
    });
  });

  it('bodies: the seed and names; every server in the member confirm with its binds', () => {
    expect(sharePointBindBody({ seedDeviceId: 21, addByName: [] })).toEqual({ seed_device_id: 21 });
    expect(sharePointBindBody({ seedDeviceId: 21, addByName: ['a.example.test'] })).toEqual({
      seed_device_id: 21,
      add_by_name: ['a.example.test'],
    });
    const rows = spPreview().servers;
    const init = initialSharePointMembers(rows);
    // the proposal as is: the unmatched typed name is skipped (nothing created)
    expect(sharePointMembersBody(rows, init, 4)).toEqual([
      {
        server: 'SP-APP1',
        action: 'link',
        device_id: 21,
        bind: ['windows_server', 'sharepoint_server'],
      },
      { server: 'sp-app3.example.test', action: 'skip', bind: [] },
      { server: 'SP-WFE2', action: 'skip', bind: [] },
    ]);
    // create chosen explicitly: sent with the group and its binds
    const chosen = {
      ...init,
      'sp-app3.example.test': {
        ...init['sp-app3.example.test'],
        action: 'create' as const,
        bindWindows: true,
        bindSharePoint: true,
      },
    };
    expect(sharePointMembersBody(rows, chosen, 4)[1]).toEqual({
      server: 'sp-app3.example.test',
      action: 'create',
      group_id: 4,
      bind: ['windows_server', 'sharepoint_server'],
    });
    expect(
      addNames(['a.example.test'], 'B.example.test, 10.0.0.1 a.example.test bad_name'),
    ).toEqual({
      names: ['a.example.test', 'b.example.test'],
      bad: ['10.0.0.1', 'bad_name'],
    });
    expect(
      addNames([], Array.from({ length: 60 }, (_, i) => `s${i}.example.test`).join(' ')).names,
    ).toHaveLength(50);
  });

  it('the content pattern in the browser: (?i) becomes the i flag; what JS cannot follow is null', () => {
    expect(patternRegExp('(?i)content')!.test('WSS_Content_A')).toBe(true);
    expect(patternRegExp('content')!.test('WSS_Content_A')).toBe(false);
    expect(patternRegExp('(?U)x')).toBeNull();
    expect(patternRegExp('(')).toBeNull();
  });
});

describe('[infra-S7] S7-F1 sharepoint bind', () => {
  it('seed, names, web app pasted, SQL instance picked, live count; preview; members after the binding', async () => {
    const calls = flow([ok(spPreview())]);
    render();
    const dlg = await openFarm();
    const run = within(dlg).getByTestId('bind-preview-run') as HTMLButtonElement;
    // no seed yet
    await waitFor(() => expect(within(dlg).getByTestId('sp-seed')).toBeInTheDocument());
    expect(run.disabled).toBe(true);
    // NL-1: no credential is typed for the seed
    expect(within(dlg).getByTestId('sp-seed-nocred')).toHaveTextContent('no user name or password');
    await chooseSeed(dlg);
    // the bound SharePoint server first, then other Windows servers (SP-APP1 listed once)
    const groups = within(dlg).getByTestId('sp-seed-select').querySelectorAll('optgroup');
    expect([...groups].map((g) => g.textContent)).toEqual(['SP-APP1', 'SP-WFE1']);
    // add by name: DNS names only, the API's limit said
    fireEvent.change(within(dlg).getByTestId('sp-name-input'), {
      target: { value: 'sp-app3.example.test 10.0.0.9' },
    });
    fireEvent.click(within(dlg).getByTestId('sp-name-add'));
    expect(
      within(dlg)
        .getAllByTestId('sp-name')
        .map((n) => n.textContent),
    ).toEqual(['sp-app3.example.test×']);
    expect(within(dlg).getByTestId('sp-name-bad')).toHaveTextContent('10.0.0.9');
    expect(within(dlg).getByTestId('sp-name-limit')).toHaveTextContent('1 of at most 50');
    // a web application from a pasted URL
    const item = await addWebApp(dlg, 'https://intranet.example.test:8443/sites/hr');
    expect(field(item, 'host').value).toBe('intranet.example.test');
    expect(field(item, 'port').value).toBe('8443');
    expect(field(item, 'path').value).toBe('/sites/hr');
    expect((within(item).getByTestId('olist-field-scheme') as HTMLSelectElement).value).toBe(
      'https',
    );
    expect(field(item, 'id').value).toBe('intranet_example_test');
    // the SQL instance from the S5 binding picker, with the live count of the content pattern
    const picker = (await within(dlg).findByTestId('blist-picker')) as HTMLSelectElement;
    await waitFor(() => expect(picker.options.length).toBe(2));
    fireEvent.change(picker, { target: { value: '61' } });
    await waitFor(() =>
      expect(within(dlg).getByTestId('blist-item')).toHaveTextContent(
        'SQL1 / SQL Server (MSSQLSERVER)',
      ),
    );
    const live = await within(dlg).findByTestId('sp-cdb-live');
    await waitFor(() => expect(live).toHaveAttribute('data-count', '2'));
    expect(live).toHaveTextContent('2 of 4 stored databases match now.');
    // the pattern changed: counted again in the browser, no request
    const before = calls.length;
    const pattern = within(dlg).getByDisplayValue('(?i)content');
    fireEvent.change(pattern, { target: { value: '(?i)^wss_' } });
    await waitFor(() => expect(live).toHaveAttribute('data-count', '1'));
    expect(calls.slice(before).some((c) => c.url.includes('/views/'))).toBe(false);
    fireEvent.change(pattern, { target: { value: '(?i)content' } });

    await waitFor(() => expect(run.disabled).toBe(false));
    fireEvent.click(run);
    const blk = await within(dlg).findByTestId('sp-bind');
    expect(calls.find(isDry)!.body).toEqual({
      template_id: 'sharepoint_farm',
      params: {
        web_apps: [
          {
            id: 'intranet_example_test',
            host: 'intranet.example.test',
            path: '/sites/hr',
            scheme: 'https',
            port: 8443,
            via_farm: true,
            via_members: true,
            cert: true,
            warning_ms: 0,
            down_ms: 0,
          },
        ],
        sql_instances: [61],
        content_db_pattern: '(?i)content',
      },
      sharepoint: { seed_device_id: 21, add_by_name: ['sp-app3.example.test'] },
      dry_run: true,
    });
    expect(within(blk).getByTestId('sp-bind-farm-id')).toHaveTextContent(
      '6f1c2a10-1111-4222-8333-944455556666',
    );
    expect(within(blk).getByTestId('sp-bind-version')).toHaveTextContent(
      'SharePoint Server Subscription Edition',
    );
    expect(within(blk).getByTestId('version-badge')).toHaveAttribute('data-status', 'supported');
    // the typed name matches no device: proposed skip, and the row says so
    expect(within(blk).getByTestId('sp-counts')).toHaveTextContent('Link 1 · create 0 · skip 2');
    const rows = within(blk).getAllByTestId('sp-server');
    expect(within(rows[1]).getByTestId('sp-source')).toHaveAttribute('data-source', 'by_name');
    expect(rows[1]).toHaveAttribute('data-action', 'skip');
    expect(within(rows[1]).getByTestId('sp-skipped')).toHaveTextContent(
      'No matching device: not added unless you choose “Create a device”.',
    );
    expect(within(rows[2]).queryByTestId('sp-skipped')).toBeNull();
    // the admin chooses create
    fireEvent.change(within(rows[1]).getByTestId('sp-action'), { target: { value: 'create' } });
    expect(within(rows[1]).queryByTestId('sp-skipped')).toBeNull();
    expect(within(blk).getByTestId('sp-counts')).toHaveTextContent('Link 1 · create 1 · skip 1');
    expect(within(rows[2]).getByTestId('sp-ambiguous')).toBeInTheDocument();
    expect(within(blk).getByTestId('sp-bind-webapp')).toHaveTextContent(
      'intranet.example.test4 requests per pass · 2 on member servers',
    );
    expect(within(blk).getByTestId('sp-bind-sql-row')).toHaveTextContent(
      '2 content databases (pattern applied)',
    );
    const cap = within(blk).getByTestId('sp-bind-member-cap');
    expect(cap).toHaveAttribute('data-over', 'false');
    expect(cap).toHaveTextContent(
      '4 requests per pass in all, 2 of them to member servers; at most 400',
    );
    expect(within(cap).getByTestId('sp-bind-member-cap-setting')).toHaveAttribute(
      'href',
      '/settings?tab=features#infra-limit-infra_each_member_requests_max',
    );
    // the new server monitored for Windows only
    fireEvent.click(
      within(rows[1]).getByLabelText('Monitor SharePoint (SharePoint server template)'),
    );
    fireEvent.click(within(dlg).getByTestId('bind-apply'));
    await waitFor(() => expect(calls.some((c) => c.url === MEMBERS)).toBe(true));
    expect((calls.find(isApply)!.body as { sharepoint: unknown }).sharepoint).toEqual({
      seed_device_id: 21,
      add_by_name: ['sp-app3.example.test'],
    });
    expect(calls.find((c) => c.url === MEMBERS)!.body).toEqual({
      items: [
        {
          server: 'SP-APP1',
          action: 'link',
          device_id: 21,
          bind: ['windows_server', 'sharepoint_server'],
        },
        { server: 'sp-app3.example.test', action: 'create', group_id: 4, bind: ['windows_server'] },
        { server: 'SP-WFE2', action: 'skip', bind: [] },
      ],
      // ee1cc71: the typed names of the preview go with the items
      add_by_name: ['sp-app3.example.test'],
    });
    expect(calls.findIndex((c) => c.url === MEMBERS)).toBeGreaterThan(calls.findIndex(isApply));
  });

  it('NL-V: the vhost explained; an IP, scheme, port or path in the host blocks the preview', async () => {
    flow([ok(spPreview())]);
    render();
    const dlg = await openFarm();
    await chooseSeed(dlg);
    // the list says no credentials are sent; no credential or profile field anywhere
    expect(within(dlg).getByTestId('sp-web-nocred')).toHaveTextContent(
      'these checks send no user name, password or client certificate',
    );
    expect(within(dlg).getByTestId('sp-web-vhost')).toHaveTextContent(
      "The Host / SNI name; the connection still goes to the device's address.",
    );
    const item = await addWebApp(dlg);
    expect(within(item).getByTestId('sp-web-host-hint')).toHaveTextContent(
      "The Host / SNI name; the connection still goes to the device's address.",
    );
    expect(dlg.querySelector('input[type="password"]')).toBeNull();
    expect(within(dlg).queryByText(/profile/i)).toBeNull();
    const run = within(dlg).getByTestId('bind-preview-run') as HTMLButtonElement;
    await waitFor(() => expect(run.disabled).toBe(false));
    const cases: [string, string][] = [
      ['10.0.0.5', 'A host name, not an IP address.'],
      ['https://intranet.example.test', 'remove the scheme'],
      ['intranet.example.test:8443', 'put the port in the Port field'],
      ['intranet.example.test/sites', 'put the path in the Path field'],
      ['admin@intranet.example.test', 'no user name or password'],
      ['intranet example', 'no spaces or line breaks'],
    ];
    for (const [v, msg] of cases) {
      fireEvent.change(field(item, 'host'), { target: { value: v } });
      const err = within(item).getByTestId('olist-field-error');
      expect(err).toHaveAttribute('data-field', 'host');
      expect(err).toHaveTextContent(msg);
      expect(run.disabled).toBe(true);
    }
    fireEvent.change(field(item, 'host'), { target: { value: 'intranet.example.test' } });
    expect(within(item).queryByTestId('olist-field-error')).toBeNull();
    expect(run.disabled).toBe(false);
  });

  it('a pasted URL with a user name or password is refused: no credentials are sent', async () => {
    flow([ok(spPreview())]);
    render();
    const dlg = await openFarm();
    fireEvent.click(within(dlg).getByTestId('olist-add'));
    const item = within(dlg).getAllByTestId('olist-item')[0];
    fireEvent.paste(within(item).getByTestId('sp-web-paste-input'), {
      clipboardData: { getData: () => 'https://admin:secret@intranet.example.test/' },
    });
    const e = within(item).getByTestId('sp-web-paste-error');
    expect(e).toHaveAttribute('data-error', 'userinfo');
    expect(e).toHaveTextContent('No credentials are sent to web applications');
    expect(field(item, 'host').value).toBe('');
    // a paste of a plain address fills at once
    fireEvent.paste(within(item).getByTestId('sp-web-paste-input'), {
      clipboardData: { getData: () => 'http://hr.example.test/' },
    });
    expect(field(item, 'host').value).toBe('hr.example.test');
    expect((within(item).getByTestId('olist-field-scheme') as HTMLSelectElement).value).toBe(
      'http',
    );
    expect(within(item).getByTestId('sp-web-cert-http')).toHaveTextContent('only for https');
  });

  it('"0 = the setting": the per-URL bounds name their setting and say the value in effect', async () => {
    flow([ok(spPreview())], undefined, {
      settings: {
        infra_sharepoint_web_app_warning_ms: 1500,
        infra_sharepoint_web_app_down_ms: 9000,
      },
    });
    render();
    const dlg = await openFarm();
    const item = await addWebApp(dlg);
    const [w, d] = within(item).getAllByTestId('sp-web-bound');
    await waitFor(() => expect(w).toHaveTextContent('(1,500 ms)'));
    expect(w).toHaveTextContent(
      '0 or empty = the setting SharePoint web application slow (yellow) (1,500 ms): slower turns yellow. · now 1,500 ms from the setting',
    );
    expect(within(w).getByTestId('sp-web-bound-setting')).toHaveAttribute(
      'href',
      '/settings?tab=features#infra-limit-infra_sharepoint_web_app_warning_ms',
    );
    expect(d).toHaveTextContent('SharePoint web application slow (red) (9,000 ms)');
    fireEvent.change(field(item, 'warning_ms'), { target: { value: '3000' } });
    expect(within(item).getAllByTestId('sp-web-bound')[0]).toHaveAttribute('data-follows', 'false');
    expect(within(item).getAllByTestId('sp-web-bound')[0]).toHaveTextContent(
      'now 3,000 ms for this address',
    );
    // own red below own yellow: refused at the row
    fireEvent.change(field(item, 'down_ms'), { target: { value: '2000' } });
    expect(within(item).getByTestId('olist-field-error')).toHaveTextContent(
      'The red bound in effect is below the yellow one.',
    );
  });

  it('farm identity not readable: membership by hand, with the seed step and reason', async () => {
    flow([
      ok(
        spPreview({
          farm_id: null,
          farm_id_note: 'unreadable',
          servers: [],
          seed_error: {
            step: 'read',
            reason: 'access_denied',
            message_l10n: { en: 'Access denied', he: 'הגישה נדחתה' },
          },
        }),
      ),
    ]);
    render();
    const dlg = await openFarm();
    await chooseSeed(dlg);
    fireEvent.click(within(dlg).getByTestId('bind-preview-run'));
    const n = await within(dlg).findByTestId('sp-bind-nofarm');
    expect(n).toHaveAttribute('data-note', 'unreadable');
    expect(n).toHaveTextContent('add the servers by hand');
    expect(within(n).getByTestId('sp-bind-seed-error')).toHaveTextContent(
      'Reading failed: Access denied',
    );
    expect(within(dlg).getByTestId('sp-bind-noservers')).toBeInTheDocument();
  });

  it('member checks over the setting: the member part against the cap (bfdf4d4), with the setting', async () => {
    flow([
      ok(
        spPreview({
          web_apps: [{ id: 'a', host: 'a.example.test', checks: 500, member_checks: 450 }],
        }),
      ),
    ]);
    render();
    const dlg = await openFarm();
    await chooseSeed(dlg);
    fireEvent.click(within(dlg).getByTestId('bind-preview-run'));
    const cap = await within(dlg).findByTestId('sp-bind-member-cap');
    expect(cap).toHaveAttribute('data-over', 'true');
    expect(cap).toHaveTextContent('450 member requests per pass (500 in all): more than the 400');
    expect(cap).toHaveTextContent('Member checks per farm pass');
  });

  it('a total over the cap with the member part under it is not a warning', async () => {
    flow([
      ok(
        spPreview({
          web_apps: [{ id: 'a', host: 'a.example.test', checks: 450, member_checks: 300 }],
        }),
      ),
    ]);
    render();
    const dlg = await openFarm();
    await chooseSeed(dlg);
    fireEvent.click(within(dlg).getByTestId('bind-preview-run'));
    const cap = await within(dlg).findByTestId('sp-bind-member-cap');
    expect(cap).toHaveAttribute('data-over', 'false');
    expect(cap).toHaveAttribute('data-member', '300');
  });

  it('probe: off by default (no web-application request); on → `sharepoint.probe: true`', async () => {
    const calls = flow([ok(spPreview()), ok(spPreview())]);
    render();
    const dlg = await openFarm();
    await chooseSeed(dlg);
    expect(within(dlg).getByTestId('sp-probe-hint')).toHaveTextContent('no credentials');
    fireEvent.click(within(dlg).getByTestId('bind-preview-run'));
    await within(dlg).findByTestId('sp-bind');
    expect((calls.filter(isDry)[0].body as { sharepoint: object }).sharepoint).toEqual({
      seed_device_id: 21,
    });
    fireEvent.click(within(dlg).getByLabelText('Also check the web applications once now'));
    fireEvent.click(within(dlg).getByTestId('bind-preview-run'));
    await waitFor(() => expect(calls.filter(isDry)).toHaveLength(2));
    expect((calls.filter(isDry)[1].body as { sharepoint: object }).sharepoint).toEqual({
      seed_device_id: 21,
      probe: true,
    });
  });

  it('a 422 at the seed (e.g. the farm device itself) is said at the seed picker', async () => {
    flow([
      {
        status: 422,
        body: {
          error: {
            code: 'validation_error',
            message: 'invalid',
            details: [
              {
                loc: ['body', 'sharepoint', 'seed_device_id'],
                msg: 'the seed cannot be the farm device',
              },
            ],
          },
        },
      },
    ]);
    render();
    const dlg = await openFarm();
    await chooseSeed(dlg);
    fireEvent.click(within(dlg).getByTestId('bind-preview-run'));
    expect(await within(dlg).findByTestId('sp-seed-field-error')).toHaveTextContent(
      'the seed cannot be the farm device',
    );
  });

  it('422 seed_not_sharepoint_server at the seed; 409 sharepoint_farm_bound names the device, no members', async () => {
    const calls = flow(
      [
        {
          status: 422,
          body: { error: { code: 'seed_not_sharepoint_server', message: 'no', details: null } },
        },
        ok(spPreview()),
      ],
      {
        status: 409,
        body: {
          error: { code: 'sharepoint_farm_bound', message: 'bound', details: [{ device_id: 55 }] },
        },
      },
    );
    render();
    const dlg = await openFarm();
    await chooseSeed(dlg);
    fireEvent.click(within(dlg).getByTestId('bind-preview-run'));
    expect(await within(dlg).findByTestId('sp-seed-error')).toHaveTextContent(
      'Choose another server',
    );
    expect(within(dlg).queryByText('no')).toBeNull();
    await chooseSeed(dlg, '22');
    fireEvent.click(within(dlg).getByTestId('bind-preview-run'));
    await within(dlg).findByTestId('sp-bind');
    fireEvent.click(within(dlg).getByTestId('bind-apply'));
    const b = await within(dlg).findByTestId('sp-farm-bound');
    expect(within(b).getByRole('link', { name: 'Open that device' })).toHaveAttribute(
      'href',
      '/devices/55',
    );
    expect(calls.some((c) => c.url === MEMBERS)).toBe(false);
  });

  // [1.11 stage D] "feature OFF: nothing of S7 is requested" is gone with the Applications switch:
  // the SharePoint template is always available (BindingListField.test.tsx: an area flag false
  // changes nothing).
  it('Hebrew at phone width: the block and the vhost hint in Hebrew, names LTR', async () => {
    stubViewport(390);
    flow([ok(spPreview())], undefined, { lang: 'he' });
    render();
    await waitFor(() => expect(i18n.language).toBe('he'));
    const dlg = await openFarm();
    expect(within(dlg).getByTestId('sp-web-vhost')).toHaveTextContent(
      'שם ה-Host / SNI; החיבור עדיין נעשה לכתובת של ההתקן.',
    );
    await chooseSeed(dlg);
    const item = await addWebApp(dlg, 'https://10.0.0.1/');
    expect(within(item).getByTestId('sp-web-paste-error')).toHaveTextContent('לא בכתובת IP');
    fireEvent.change(field(item, 'host'), { target: { value: '10.0.0.1' } });
    expect(within(item).getByTestId('olist-field-error')).toHaveTextContent(
      'שם מארח, לא כתובת IP.',
    );
    fireEvent.change(field(item, 'host'), { target: { value: 'intranet.example.test' } });
    fireEvent.click(within(dlg).getByTestId('bind-preview-run'));
    const blk = await within(dlg).findByTestId('sp-bind');
    expect(blk).toHaveTextContent('שרתי SharePoint');
    expect(blk).toHaveTextContent('בקשות בכל סבב');
    expect(within(blk).getAllByTestId('sp-server')[0].querySelector('bdi')).toHaveAttribute(
      'dir',
      'ltr',
    );
    expect(within(blk).getByTestId('sp-bind-farm-id').querySelector('bdi')).toHaveAttribute(
      'dir',
      'ltr',
    );
    // the unmatched typed name: skipped by default, said in Hebrew
    expect(
      within(within(blk).getAllByTestId('sp-server')[1]).getByTestId('sp-skipped'),
    ).toHaveTextContent('אין התקן מתאים: לא יתווסף אלא אם תבחרו “יצירת התקן”.');
    expect(within(blk).getByTestId('sp-counts')).toHaveTextContent('קישור 1 · יצירה 0 · דילוג 2');
  });
});
