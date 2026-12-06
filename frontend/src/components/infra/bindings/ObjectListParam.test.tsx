// [infra-S3] S3-F6: list-of-objects parameters, contract-mocked (architecture § IT.8.5a; api.md
// § [infra-S3] IT.8.5a rows): the editor (add / remove / reorder, id proposal, item errors at their
// index, duplicate id, the cap naming `infra_param_list_max_items`), the typed apply body, the
// server's item errors at their row, the removed-items choice on a params change (`removed_items`),
// the companion offer's body (`companions`), the `not_bound` widget state; he / en, phone.
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import i18n from '../../../i18n';
import type { Binding, BindingPreview, TemplateParam } from '../../../api/infra';
import type { DashWidget } from '../../../api/dashboards';
import { adminUser, mockFetch, type Call } from '../../../test/v13';
import { DashWrap, stubViewport } from '../../../test/dash';
import { WidgetState } from '../../dash/WidgetFrame';
import { BindingsTab } from './BindingsTab';
import {
  editRow,
  itemsBody,
  listCap,
  listErrors,
  moveRow,
  proposeId,
  removedItems,
  rowsText,
  serverListErrors,
} from './objectList';
import { ApiError } from '../../../api/client';

const COUNTERS: TemplateParam = {
  key: 'counters',
  type: 'object_list',
  label: { en: 'Counters', he: 'מונים' },
  item_key: 'id',
  max_items: 32,
  default: [],
  fields: [
    { key: 'id', type: 'string', label: 'Id', required: true },
    { key: 'name', type: 'string', label: { en: 'Name', he: 'שם' }, required: true, max_len: 40 },
    { key: 'object', type: 'string', label: 'Object', required: true },
    { key: 'warning', type: 'number', label: 'Warning', min: 0, max: 100 },
    { key: 'instances', type: 'string_list', label: 'Instances' },
    { key: 'enabled', type: 'boolean', label: 'Enabled', default: true },
  ],
};
const PATHS: TemplateParam = {
  key: 'paths',
  type: 'object_list',
  label: 'Web addresses',
  item_key: 'id',
  fields: [
    { key: 'id', type: 'string', label: 'Id', required: true },
    { key: 'path', type: 'string', label: 'Path', required: true },
    { key: 'port', type: 'integer', label: 'Port', min: 1, max: 65535 },
  ],
};
const preview = (): BindingPreview => ({
  template_id: 'windows_app_generic',
  template_version: 1,
  params: {},
  detected_version: '10.0.20348',
  version_status: 'supported',
  infra_kind_change: null,
  queries: [],
  sensors: [],
  sets: [],
  views: [],
  dashboards: [],
  collection_status_sensor: true,
  warnings: [],
  vsphere: null,
  storage: null,
  winrm: null,
});
const binding = (): Binding =>
  ({
    id: 41,
    device_id: 8,
    template_id: 'windows_app_generic',
    template_name: { en: 'Service on Windows', he: 'שירות ב-Windows' },
    template_version: 1,
    template_source: 'builtin',
    instance_key: '',
    params: {
      counters: [
        { id: 'cpu_q', name: 'CPU queue', object: 'System', enabled: true },
        { id: 'pages', name: 'Pages', object: 'Memory', enabled: true },
      ],
    },
    state: 'active',
    feature_on: true,
    detected_version: null,
    detected_facts: null,
    detected_at: null,
    version_status: null,
    queries: [],
    upgrade_available: null,
    sensor_count: 2,
    set_count: 0,
    view_ids: [],
    created_at: '2026-12-04T00:00:00Z',
    updated_at: '2026-12-04T00:00:00Z',
  }) as Binding;

type Over = (
  m: string,
  url: string,
  body: unknown,
) => { status: number; body?: unknown } | undefined;
function setup(
  o: { lang?: 'en' | 'he'; setting?: number; bindings?: Binding[] } = {},
  over?: Over,
) {
  return mockFetch((m, url, body) => {
    const x = over?.(m, url, body);
    if (x) return x;
    if (url.startsWith('/api/setup/status'))
      return { status: 200, body: { setup_required: false } };
    if (url.startsWith('/api/auth/me'))
      return { status: 200, body: { user: { ...adminUser, language: o.lang ?? 'en' } } };
    if (url.startsWith('/api/settings/public'))
      return {
        status: 200,
        body: { default_language: o.lang ?? 'en', features: { infra_servers: true } },
      };
    if (url === '/api/settings')
      return { status: 200, body: { infra_param_list_max_items: o.setting ?? 64 } };
    if (url.startsWith('/api/devices/8/bindings') && m === 'GET')
      return { status: 200, body: { items: o.bindings ?? [] } };
    if (url === '/api/device-templates/windows_app_generic')
      return {
        status: 200,
        body: {
          id: 'windows_app_generic',
          name: 'Service on Windows',
          params: [COUNTERS],
          queries: [],
          views: [],
          instance_sets: [],
          sensors: [],
        },
      };
    if (url === '/api/device-templates/http_paths')
      return {
        status: 200,
        body: {
          id: 'http_paths',
          name: 'Web addresses',
          params: [PATHS],
          queries: [],
          views: [],
          instance_sets: [],
          sensors: [],
        },
      };
    if (url.startsWith('/api/device-templates'))
      return {
        status: 200,
        body: {
          items: [
            { id: 'windows_app_generic', name: 'Service on Windows', schema: 2 },
            { id: 'http_paths', name: 'Web addresses', schema: 2 },
          ],
        },
      };
    if (m === 'POST' && url === '/api/devices/8/bindings')
      return (body as { dry_run: boolean }).dry_run
        ? {
            status: 200,
            body: {
              ...preview(),
              companions: (
                (body as { companions?: { template_id: string }[] }).companions ?? []
              ).map((c) => ({ ...preview(), template_id: c.template_id })),
            },
          }
        : { status: 201, body: { id: 1 } };
    if (url.startsWith('/api/tree')) return { status: 200, body: { groups: [], ungrouped: [] } };
    return undefined;
  });
}
const show = () =>
  render(
    <DashWrap>
      <BindingsTab deviceId={8} />
    </DashWrap>,
  );
const isApply = (c: Call) =>
  c.method === 'POST' &&
  c.url === '/api/devices/8/bindings' &&
  !(c.body as { dry_run: boolean }).dry_run;
async function openBind() {
  fireEvent.click(await screen.findByTestId('bind-open'));
  const dlg = await screen.findByTestId('bind-dialog');
  const sel = within(dlg).getByTestId('bind-template') as HTMLSelectElement;
  await waitFor(() => expect(sel.options.length).toBe(3));
  fireEvent.change(sel, { target: { value: 'windows_app_generic' } });
  await within(dlg).findByTestId('olist');
  return dlg;
}
const field = (item: HTMLElement, key: string) =>
  within(item).getByTestId(`olist-field-${key}`) as HTMLInputElement;

beforeEach(async () => {
  stubViewport(1280);
  await i18n.changeLanguage('en');
});
afterEach(async () => {
  vi.unstubAllGlobals();
  await i18n.changeLanguage('en');
});

describe('[infra-S3] S3-F6 pure', () => {
  it('id proposal: slug of the name, unique, ≤ 24', () => {
    expect(proposeId('CPU queue length', [])).toBe('cpu_queue_length');
    expect(proposeId('CPU queue', ['cpu_queue'])).toBe('cpu_queue_2');
    expect(proposeId('42 disks', [])).toBe('disks');
    expect(proposeId('Ω', [])).toBe('item');
    expect(proposeId('a'.repeat(40), []).length).toBe(24);
  });
  it('the id follows the name until edited by hand', () => {
    let rows: Record<string, string>[] = [{ id: '', name: '', object: '' }];
    rows = editRow(COUNTERS, rows, 0, 'name', 'Disk time');
    expect(rows[0].id).toBe('disk_time');
    rows = editRow(COUNTERS, rows, 0, 'name', 'Disk time 2');
    expect(rows[0].id).toBe('disk_time_2');
    rows = editRow(COUNTERS, rows, 0, 'id', 'mine');
    rows = editRow(COUNTERS, rows, 0, 'name', 'Other');
    expect(rows[0].id).toBe('mine');
    expect(moveRow([{ a: '1' }, { a: '2' }], 1, -1)).toEqual([{ a: '2' }, { a: '1' }]);
  });
  it('errors at their index: required, id format, duplicate, range; the cap', () => {
    const rows = [
      { id: 'a', name: 'A', object: 'X', warning: '150' },
      { id: 'a', name: 'B', object: '', warning: '' },
      { id: '9x', name: 'C', object: 'Y', warning: 'x' },
    ];
    const e = listErrors(COUNTERS, rows, 2);
    expect(e.items[0]).toEqual({ warning: 'range' });
    expect(e.items[1]).toEqual({ id: 'duplicate', object: 'required' });
    expect(e.items[2]).toEqual({ id: 'id', warning: 'number' });
    expect(e.cap).toBe(true);
    expect(listCap(COUNTERS, 10)).toBe(10);
    expect(listCap(COUNTERS, 64)).toBe(32);
    expect(listCap(PATHS, null)).toBe(64);
  });
  it('the typed body: numbers, lists, booleans; empty optional left out', () => {
    const t = rowsText([
      { id: 'a', name: 'A', object: 'X', warning: '5', instances: 'C:\nD:', enabled: 'false' },
    ]);
    expect(itemsBody(COUNTERS, t)).toEqual([
      { id: 'a', name: 'A', object: 'X', warning: 5, instances: ['C:', 'D:'], enabled: false },
    ]);
  });
  it('removed items by id; the server errors at their row and the cap detail', () => {
    expect(
      removedItems([COUNTERS], binding().params, { counters: [{ id: 'cpu_q' }, { id: 'new' }] }),
    ).toEqual([{ key: 'counters', ids: ['pages'] }]);
    const err = new ApiError(422, 'validation_error', 'bad', [
      { loc: ['body', 'params', 'counters', 1, 'object'], msg: 'invalid class name: X' },
      {
        loc: ['body', 'params', 'counters'],
        msg: 'too many',
        cap: 64,
        setting: 'infra_param_list_max_items',
      } as never,
    ]);
    expect(serverListErrors(err, 'counters')).toEqual({
      items: { '1.object': 'invalid class name: X' },
      cap: { cap: 64, setting: 'infra_param_list_max_items' },
      list: null,
    });
  });
});

describe('[infra-S3] S3-F6 bind dialog', () => {
  it('add rows, id proposed, reorder, remove; the apply body carries typed items', async () => {
    const calls = setup();
    show();
    const dlg = await openBind();
    fireEvent.click(within(dlg).getByTestId('olist-add'));
    fireEvent.click(within(dlg).getByTestId('olist-add'));
    let items = within(dlg).getAllByTestId('olist-item');
    fireEvent.change(field(items[0], 'name'), { target: { value: 'CPU queue' } });
    fireEvent.change(field(items[0], 'object'), { target: { value: 'System' } });
    fireEvent.change(field(items[1], 'name'), { target: { value: 'Pages' } });
    fireEvent.change(field(items[1], 'object'), { target: { value: 'Memory' } });
    fireEvent.change(field(items[1], 'warning'), { target: { value: '80' } });
    items = within(dlg).getAllByTestId('olist-item');
    expect(field(items[0], 'id').value).toBe('cpu_queue');
    fireEvent.click(within(items[1]).getByTestId('olist-up'));
    items = within(dlg).getAllByTestId('olist-item');
    expect(field(items[0], 'id').value).toBe('pages');
    fireEvent.click(within(dlg).getByTestId('bind-preview-run'));
    await within(dlg).findByTestId('bind-preview');
    fireEvent.click(within(dlg).getByTestId('bind-apply'));
    await waitFor(() => expect(calls.some(isApply)).toBe(true));
    expect((calls.find(isApply)!.body as { params: unknown }).params).toEqual({
      counters: [
        { id: 'pages', name: 'Pages', object: 'Memory', warning: 80, enabled: true },
        { id: 'cpu_queue', name: 'CPU queue', object: 'System', enabled: true },
      ],
    });
  });

  it('a duplicate id is shown at its row and blocks the preview', async () => {
    setup();
    show();
    const dlg = await openBind();
    fireEvent.click(within(dlg).getByTestId('olist-add'));
    fireEvent.click(within(dlg).getByTestId('olist-add'));
    const items = within(dlg).getAllByTestId('olist-item');
    for (const it of items) {
      fireEvent.change(field(it, 'id'), { target: { value: 'same' } });
      fireEvent.change(field(it, 'name'), { target: { value: 'N' } });
      fireEvent.change(field(it, 'object'), { target: { value: 'O' } });
    }
    const errs = within(dlg).getAllByTestId('olist-field-error');
    expect(errs).toHaveLength(1);
    expect(errs[0]).toHaveAttribute('data-index', '1');
    expect(errs[0]).toHaveTextContent('Another item has this id.');
    expect((within(dlg).getByTestId('bind-preview-run') as HTMLButtonElement).disabled).toBe(true);
  });

  it('the cap: add stops at min(max_items, setting) and names the setting to raise', async () => {
    setup({ setting: 2 });
    show();
    const dlg = await openBind();
    const add = within(dlg).getByTestId('olist-add') as HTMLButtonElement;
    await waitFor(() => expect(within(dlg).getByTestId('olist')).toHaveTextContent('(0 / 2)'));
    fireEvent.click(add);
    fireEvent.click(add);
    expect(add.disabled).toBe(true);
    const cap = within(dlg).getByTestId('olist-cap');
    expect(cap).toHaveTextContent('At most 2 items.');
    expect(within(cap).getByTestId('olist-cap-setting')).toHaveAttribute(
      'href',
      '/settings?tab=features#infra-limit-infra_param_list_max_items',
    );
    expect(within(cap).getByTestId('olist-cap-setting')).toHaveTextContent(
      'Items per list parameter',
    );
  });

  it("the server's item error is shown at its row", async () => {
    setup({}, (m, url, body) =>
      m === 'POST' && url === '/api/devices/8/bindings' && (body as { dry_run: boolean }).dry_run
        ? {
            status: 422,
            body: {
              error: {
                code: 'validation_error',
                message: 'invalid',
                details: [
                  {
                    loc: ['body', 'params', 'counters', 0, 'object'],
                    msg: 'invalid class name: Sys tem',
                  },
                ],
              },
            },
          }
        : undefined,
    );
    show();
    const dlg = await openBind();
    fireEvent.click(within(dlg).getByTestId('olist-add'));
    const it0 = within(dlg).getAllByTestId('olist-item')[0];
    fireEvent.change(field(it0, 'name'), { target: { value: 'A' } });
    fireEvent.change(field(it0, 'object'), { target: { value: 'Sys tem' } });
    fireEvent.click(within(dlg).getByTestId('bind-preview-run'));
    const e = await within(dlg).findByTestId('olist-field-error');
    expect(e).toHaveAttribute('data-field', 'object');
    expect(e).toHaveTextContent('invalid class name: Sys tem');
  });

  it('companion offer: `companions` in the dry run (its preview shown) and the apply', async () => {
    const calls = setup();
    show();
    const dlg = await openBind();
    const comp = within(dlg).getByTestId('bind-companion');
    fireEvent.click(within(comp).getByLabelText('Also check web addresses on this server'));
    const list = await within(comp).findByTestId('olist');
    fireEvent.click(within(list).getByTestId('olist-add'));
    const it0 = within(list).getAllByTestId('olist-item')[0];
    fireEvent.change(field(it0, 'path'), { target: { value: '/health' } });
    fireEvent.change(field(it0, 'id'), { target: { value: 'health' } });
    fireEvent.click(within(dlg).getByTestId('bind-preview-run'));
    // the main preview and the companion's own
    await waitFor(() => expect(within(dlg).getAllByTestId('bind-preview')).toHaveLength(2));
    // the dry run carries the companion and its preview is shown before apply (0654ed3)
    const dry = calls.find(
      (c) => c.method === 'POST' && (c.body as { dry_run?: boolean }).dry_run,
    )!;
    expect((dry.body as { companions: unknown }).companions).toEqual([
      { template_id: 'http_paths', params: { paths: [{ id: 'health', path: '/health' }] } },
    ]);
    const cp = await within(dlg).findByTestId('bind-companion-preview');
    expect(cp).toHaveAttribute('data-template', 'http_paths');
    expect(cp).toHaveTextContent('Web addresses (companion)');
    fireEvent.click(within(dlg).getByTestId('bind-apply'));
    await waitFor(() => expect(calls.some(isApply)).toBe(true));
    expect((calls.find(isApply)!.body as { companions: unknown }).companions).toEqual([
      { template_id: 'http_paths', params: { paths: [{ id: 'health', path: '/health' }] } },
    ]);
  });
});

describe('[infra-S3] S3-F6 params change', () => {
  it('removing an item asks keep / pause / delete (pause by default) and sends removed_items', async () => {
    const calls = setup({ bindings: [binding()] }, (m, url) =>
      m === 'PATCH' && url === '/api/bindings/41' ? { status: 200, body: binding() } : undefined,
    );
    show();
    fireEvent.click(await screen.findByTestId('params-edit-open'));
    const dlg = await screen.findByTestId('params-edit-dialog');
    const items = await within(dlg).findAllByTestId('olist-item');
    expect(field(items[1], 'id').value).toBe('pages');
    fireEvent.click(within(items[1]).getByTestId('olist-remove'));
    fireEvent.click(within(dlg).getByTestId('params-edit-save'));
    const ask = await screen.findByTestId('removed-items-dialog');
    expect(
      within(ask)
        .getAllByTestId('removed-item')
        .map((x) => x.dataset.id),
    ).toEqual(['pages']);
    expect(within(ask).getByLabelText(/Pause their sensors/)).toBeChecked();
    expect(calls.some((c) => c.method === 'PATCH')).toBe(false);
    fireEvent.click(within(ask).getByLabelText(/Delete their sensors and history/));
    fireEvent.click(within(ask).getByTestId('removed-items-do'));
    await waitFor(() => expect(calls.some((c) => c.method === 'PATCH')).toBe(true));
    expect(calls.find((c) => c.method === 'PATCH')!.body).toEqual({
      params: { counters: [{ id: 'cpu_q', name: 'CPU queue', object: 'System', enabled: true }] },
      removed_items: 'delete',
    });
  });
});

describe('[infra-S3] S3-F6 not_bound widget', () => {
  const w = { id: 'w1', type: 'value' } as unknown as DashWidget;
  it('he / en: "Not set up on this server", never an error', async () => {
    setup();
    const { unmount } = render(
      <DashWrap>
        <WidgetState
          widget={w}
          result={
            { state: 'unavailable', reason: 'not_bound', reason_detail: 'http_paths' } as never
          }
          ctx={{ canEdit: false, variables: [] }}
        />
      </DashWrap>,
    );
    expect(await screen.findByTestId('widget-not-bound')).toHaveTextContent(
      'Not set up on this server',
    );
    expect(screen.queryByTestId('widget-error')).toBeNull();
    unmount();
    stubViewport(390);
    setup({ lang: 'he' });
    await i18n.changeLanguage('he');
    render(
      <DashWrap>
        <WidgetState
          widget={w}
          result={
            { state: 'unavailable', reason: 'not_bound', reason_detail: 'http_paths' } as never
          }
          ctx={{ canEdit: false, variables: [], phone: true }}
        />
      </DashWrap>,
    );
    expect(await screen.findByTestId('widget-not-bound')).toHaveTextContent('לא הוגדר בשרת זה');
  });

  it('Hebrew at phone width: the list editor in Hebrew', async () => {
    stubViewport(390);
    setup({ lang: 'he' });
    show();
    await waitFor(() => expect(i18n.language).toBe('he'));
    const dlg = await openBind();
    expect(within(dlg).getByTestId('olist-add')).toHaveTextContent('הוספת פריט');
    expect(within(dlg).getByTestId('bind-companion')).toHaveTextContent(
      'לבדוק גם כתובות אינטרנט בשרת הזה',
    );
  });
});
