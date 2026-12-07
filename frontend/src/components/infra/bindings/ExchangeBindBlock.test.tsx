// [infra-S6] S6-F2: the bind dialog's `exchange` block, contract-mocked (api.md § [infra-S6]
// `BindingPreview.exchange`, `POST /api/infra/exchange/{binding_id}/members`): the organisation,
// versions with support, DAGs and databases, the servers with link / create / skip (an ambiguous
// match skipped with its candidates, one choosable), per-server bind choices, the member confirm sent
// after the binding with the organisation's group for new devices, 409 exchange_org_bound naming
// the device, the reason when nothing could be read, the `exchange_endpoints` companion offer on
// `exchange_server`; he / en, phone.
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import {
  act,
  fireEvent,
  render as rtlRender,
  screen,
  waitFor,
  within,
} from '@testing-library/react';
import i18n from '../../../i18n';
import type { BindingPreview } from '../../../api/infra';
import type { ExchangePreview } from '../../../api/infraExchange';
import { adminUser, mockFetch, type Call } from '../../../test/v13';
import { DashWrap, stubViewport } from '../../../test/dash';
import { clickWhenReady } from '../../../test/race';
import { BindingsTab } from './BindingsTab';
import { exchangeMembersBody, initialExchangeChoice } from './ExchangeBindBlock';

const exPreview = (extra: Partial<ExchangePreview> = {}): ExchangePreview => ({
  org: { name: 'Example Org', guid: 'g-1' },
  org_error: null,
  servers: [
    {
      name: 'EX01',
      dns_name: 'ex01.example.test',
      version: '15.2.2562.17',
      roles: ['Mailbox'],
      dag: 'DAG1',
      device_id: 21,
      action: 'link',
      candidates: [],
    },
    {
      name: 'EX02',
      dns_name: 'ex02.example.test',
      version: '15.2.2562.17',
      roles: ['Mailbox'],
      dag: 'DAG1',
      device_id: null,
      // no device: the server proposes skip (owner decision; create only when chosen)
      action: 'skip',
      candidates: [],
    },
    {
      name: 'EX03',
      dns_name: 'ex03.example.test',
      version: '15.2.1748.10',
      roles: ['Mailbox'],
      dag: null,
      device_id: null,
      action: 'skip',
      candidates: [
        { device_id: 31, name: 'ex03-a' },
        { device_id: 32, name: 'ex03-b' },
      ],
    },
  ],
  dags: [{ name: 'DAG1', servers: 2 }],
  databases: 12,
  versions: [
    { version: '15.2.2562.17', servers: 2, version_status: 'supported', support: null },
    { version: '15.2.1748.10', servers: 1, version_status: 'best_effort', support: null },
  ],
  counts: { databases: { rows: 12, with_sensor: 0, capped: false, cap: null } },
  ...extra,
});
const bindPreview = (
  e: ExchangePreview | null,
  extra: Partial<BindingPreview> = {},
): BindingPreview => ({
  template_id: 'exchange_org',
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
  vsphere: null,
  storage: null,
  winrm: null,
  exchange: e,
  ...extra,
});

type Over = (
  m: string,
  url: string,
  body: unknown,
) => { status: number; body?: unknown } | undefined;
function routes(over: Over, lang: 'en' | 'he' = 'en') {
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
        body: { default_language: lang, features: { infra_applications: true } },
      };
    if (url === '/api/devices/8' && m === 'GET')
      return { status: 200, body: { id: 8, group_id: 4, name: 'exorg' } };
    if (url.startsWith('/api/devices/8/bindings') && m === 'GET')
      return { status: 200, body: { items: [] } };
    for (const id of ['exchange_org', 'exchange_server', 'exchange_endpoints'])
      if (url === `/api/device-templates/${id}`)
        return {
          status: 200,
          body: {
            id,
            name: id,
            params: [],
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
            { id: 'exchange_org', name: 'Exchange organisation', schema: 2 },
            { id: 'exchange_server', name: 'Exchange server', schema: 2 },
            { id: 'exchange_endpoints', name: 'Exchange endpoints', schema: 2 },
          ],
        },
      };
    if (url.startsWith('/api/tree')) return { status: 200, body: { groups: [], ungrouped: [] } };
    return undefined;
  };
}
const isApply = (c: Call) =>
  c.method === 'POST' &&
  c.url === '/api/devices/8/bindings' &&
  !(c.body as { dry_run: boolean }).dry_run;
const MEMBERS = '/api/infra/exchange/77/members';

async function openPreview(template = 'exchange_org') {
  fireEvent.click(await screen.findByTestId('bind-open'));
  const dlg = await screen.findByTestId('bind-dialog');
  const sel = within(dlg).getByTestId('bind-template') as HTMLSelectElement;
  await waitFor(() => expect(sel.options.length).toBe(4));
  fireEvent.change(sel, { target: { value: template } });
  await waitFor(() =>
    expect((within(dlg).getByTestId('bind-preview-run') as HTMLButtonElement).disabled).toBe(false),
  );
  fireEvent.click(within(dlg).getByTestId('bind-preview-run'));
  await within(dlg).findByTestId('bind-preview');
  return dlg;
}
const render = () =>
  rtlRender(
    <DashWrap>
      <BindingsTab deviceId={8} />
    </DashWrap>,
  );
function flow(
  previews: BindingPreview[],
  apply: { status: number; body?: unknown }[],
  lang?: 'en' | 'he',
  members: { status: number; body?: unknown } = {
    status: 200,
    body: { linked: 1, created: 1, bound: 2, skipped: 1 },
  },
) {
  let d = 0;
  let a = 0;
  return mockFetch(
    routes((m, url, body) => {
      if (m === 'POST' && url === MEMBERS) return members;
      if (m !== 'POST' || url !== '/api/devices/8/bindings') return undefined;
      if ((body as { dry_run: boolean }).dry_run)
        return { status: 200, body: previews[Math.min(d++, previews.length - 1)] };
      return apply[Math.min(a++, apply.length - 1)];
    }, lang),
  );
}

beforeEach(async () => {
  stubViewport(1280);
  await i18n.changeLanguage('en');
});
afterEach(async () => {
  vi.unstubAllGlobals();
  await i18n.changeLanguage('en');
});

describe('[infra-S6] S6-F2 pure', () => {
  it('members body: every server; link with its device, create with the group, skip without binds', () => {
    const p = exPreview();
    const init = initialExchangeChoice(p);
    // the proposal as is: the unmatched EX02 is skipped (nothing created)
    expect(exchangeMembersBody(p, init, 4)).toEqual([
      {
        server: 'EX01',
        action: 'link',
        device_id: 21,
        bind: ['exchange_server', 'exchange_endpoints'],
      },
      { server: 'EX02', action: 'skip', bind: [] },
      { server: 'EX03', action: 'skip', bind: [] },
    ]);
    // create chosen explicitly: sent with the group
    const chosen = {
      ...init,
      EX02: { action: 'create' as const, device_id: null, bindServer: true, bindEndpoints: true },
    };
    expect(exchangeMembersBody(p, chosen, 4)[1]).toEqual({
      server: 'EX02',
      action: 'create',
      group_id: 4,
      bind: ['exchange_server', 'exchange_endpoints'],
    });
  });
});

describe('[infra-S6] S6-F2 exchange bind block', () => {
  it('organisation, versions with support, DAGs, databases, servers; apply then the member confirm', async () => {
    const calls = flow([bindPreview(exPreview())], [{ status: 201, body: { id: 77 } }]);
    render();
    const dlg = await openPreview();
    const blk = await within(dlg).findByTestId('exchange-bind');
    expect(within(blk).getByTestId('exchange-bind-org')).toHaveTextContent(
      'Exchange organisation: Example Org',
    );
    const vs = within(blk).getAllByTestId('exchange-version');
    expect(vs).toHaveLength(2);
    expect(within(vs[1]).getByTestId('version-badge')).toHaveAttribute(
      'data-status',
      'best_effort',
    );
    expect(within(blk).getByTestId('exchange-summary')).toHaveTextContent(
      '1 DAG (DAG1) · 12 databases',
    );
    // the unmatched EX02 is proposed skip: nothing created unless chosen
    expect(within(blk).getByTestId('exchange-counts')).toHaveTextContent(
      'Link 1 · create 0 · skip 2',
    );
    const rows = within(blk).getAllByTestId('exchange-server');
    expect(within(rows[2]).getByTestId('exchange-ambiguous')).toBeInTheDocument();
    expect(rows[1]).toHaveAttribute('data-action', 'skip');
    expect(within(rows[1]).getByTestId('exchange-skipped')).toHaveTextContent(
      'not added unless you choose “Create a device”',
    );
    // EX02 created (chosen), without its endpoints check
    fireEvent.change(within(rows[1]).getByTestId('exchange-action'), {
      target: { value: 'create' },
    });
    expect(rows[1]).toHaveAttribute('data-action', 'create');
    expect(within(rows[1]).queryByTestId('exchange-skipped')).toBeNull();
    expect(within(blk).getByTestId('exchange-counts')).toHaveTextContent(
      'Link 1 · create 1 · skip 1',
    );
    fireEvent.click(within(rows[1]).getByLabelText('Also check its endpoints and certificates'));
    fireEvent.click(within(dlg).getByTestId('bind-apply'));
    await waitFor(() => expect(calls.some((c) => c.url === MEMBERS)).toBe(true));
    expect(calls.find(isApply)!.body).toEqual({
      template_id: 'exchange_org',
      params: {},
      dry_run: false,
    });
    expect(calls.find((c) => c.url === MEMBERS)!.body).toEqual({
      items: [
        {
          server: 'EX01',
          action: 'link',
          device_id: 21,
          bind: ['exchange_server', 'exchange_endpoints'],
        },
        { server: 'EX02', action: 'create', group_id: 4, bind: ['exchange_server'] },
        { server: 'EX03', action: 'skip', bind: [] },
      ],
    });
    // members go after the binding
    expect(calls.findIndex((c) => c.url === MEMBERS)).toBeGreaterThan(calls.findIndex(isApply));
  });

  it("Apply waits for the organisation device's group when a server is created (never sent without it)", async () => {
    const calls = flow([bindPreview(exPreview())], [{ status: 201, body: { id: 77 } }]);
    // the organisation device (its group) answers only when the test says so
    let release!: () => void;
    const held = new Promise<void>((r) => (release = r));
    const inner = globalThis.fetch;
    vi.stubGlobal('fetch', async (input: RequestInfo | URL, init?: RequestInit) => {
      if (String(input) === '/api/devices/8') await held;
      return inner(input, init);
    });
    render();
    const dlg = await openPreview();
    await within(dlg).findByTestId('exchange-bind');
    // EX02 is proposed skip; the admin chooses create
    fireEvent.change(
      within((await within(dlg).findAllByTestId('exchange-server'))[1]).getByTestId(
        'exchange-action',
      ),
      { target: { value: 'create' } },
    );
    await act(async () => {
      await new Promise((r) => setTimeout(r, 30));
    });
    // EX02 is created: Apply waits for the group
    expect(within(dlg).getByTestId('bind-apply')).toBeDisabled();
    release();
    await waitFor(() => expect(within(dlg).getByTestId('bind-apply')).not.toBeDisabled());
    fireEvent.click(within(dlg).getByTestId('bind-apply'));
    await waitFor(() => expect(calls.some((c) => c.url === MEMBERS)).toBe(true));
    expect(
      (calls.find((c) => c.url === MEMBERS)!.body as { items: { server: string }[] }).items.find(
        (i) => i.server === 'EX02',
      ),
    ).toMatchObject({ action: 'create', group_id: 4 });
  });

  it('owner decision: an unmatched server is skipped by default and says so, en / he; nothing created unless chosen', async () => {
    const calls = flow([bindPreview(exPreview())], [{ status: 201, body: { id: 77 } }]);
    render();
    const dlg = await openPreview();
    const rows = await within(dlg).findAllByTestId('exchange-server');
    // only the unmatched row says it (the linked row and the ambiguous one with its own text do not)
    expect(within(rows[0]).queryByTestId('exchange-skipped')).toBeNull();
    expect(within(rows[2]).queryByTestId('exchange-skipped')).toBeNull();
    expect(within(rows[1]).getByTestId('exchange-skipped')).toHaveTextContent(
      'No matching device: not added unless you choose “Create a device”.',
    );
    await act(async () => {
      await i18n.changeLanguage('he');
    });
    expect(within(rows[1]).getByTestId('exchange-skipped')).toHaveTextContent(
      'אין התקן מתאים: לא יתווסף אלא אם תבחרו “יצירת התקן”.',
    );
    expect(within(dlg).getByTestId('exchange-counts')).toHaveTextContent(
      'קישור 1 · יצירה 0 · דילוג 2',
    );
    await act(async () => {
      await i18n.changeLanguage('en');
    });
    // applied as proposed: EX02 sent as skip, no create
    fireEvent.click(within(dlg).getByTestId('bind-apply'));
    await waitFor(() => expect(calls.some((c) => c.url === MEMBERS)).toBe(true));
    const items = (calls.find((c) => c.url === MEMBERS)!.body as { items: { action: string }[] })
      .items;
    expect(items.map((i) => i.action)).toEqual(['link', 'skip', 'skip']);
  });

  it('an ambiguous server linked needs a candidate chosen; then it is sent', async () => {
    const calls = flow([bindPreview(exPreview())], [{ status: 201, body: { id: 77 } }]);
    render();
    const dlg = await openPreview();
    const row = (await within(dlg).findAllByTestId('exchange-server'))[2];
    fireEvent.change(within(row).getByTestId('exchange-action'), { target: { value: 'link' } });
    expect(within(dlg).getByTestId('bind-apply')).toBeDisabled();
    fireEvent.change(within(row).getByTestId('exchange-candidate'), { target: { value: '32' } });
    expect(within(dlg).getByTestId('bind-apply')).not.toBeDisabled();
    fireEvent.click(within(dlg).getByTestId('bind-apply'));
    await waitFor(() => expect(calls.some((c) => c.url === MEMBERS)).toBe(true));
    expect((calls.find((c) => c.url === MEMBERS)!.body as { items: unknown[] }).items[2]).toEqual({
      server: 'EX03',
      action: 'link',
      device_id: 32,
      bind: ['exchange_server', 'exchange_endpoints'],
    });
  });

  it("owner finding: the organisation device as its own server is linked (no create); the server's own warning, en / he", async () => {
    const [ex01, , ex03] = exPreview().servers;
    const servers = [
      { ...ex01, device_id: 8, self: true },
      {
        ...ex03,
        candidates: [{ device_id: 31, name: 'ex03' }],
        warning_l10n: {
          en: 'ex03 matches EX03 by its short name only, but its DNS name ex03.lab.test is not ex03.example.test: not linked.',
          he: 'ex03 תואם את EX03 לפי השם הקצר בלבד: לא קושר.',
        },
      },
    ];
    const calls = flow([bindPreview(exPreview({ servers }))], [{ status: 201, body: { id: 77 } }]);
    render();
    const dlg = await openPreview();
    const blk = await within(dlg).findByTestId('exchange-bind');
    expect(within(blk).getByTestId('exchange-counts')).toHaveTextContent(
      'Link 1 · create 0 · skip 1',
    );
    const rows = within(blk).getAllByTestId('exchange-server');
    expect(within(rows[0]).getByTestId('exchange-self')).toHaveTextContent('organisation’s own');
    expect(within(rows[1]).getByTestId('exchange-ambiguous')).toHaveTextContent(
      'by its short name only',
    );
    await act(async () => {
      await i18n.changeLanguage('he');
    });
    expect(within(rows[1]).getByTestId('exchange-ambiguous')).toHaveTextContent('לפי השם הקצר');
    expect(within(rows[0]).getByTestId('exchange-self')).toHaveTextContent('של הארגון עצמו');
    await act(async () => {
      await i18n.changeLanguage('en');
    });
    // exchange_server is what makes the organisation device a member: locked on
    const own = within(rows[0]).getByLabelText('Monitor this server (Exchange server template)');
    expect(own).toBeChecked();
    expect(own).toBeDisabled();
    fireEvent.click(within(dlg).getByTestId('bind-apply'));
    await waitFor(() => expect(calls.some((c) => c.url === MEMBERS)).toBe(true));
    expect((calls.find((c) => c.url === MEMBERS)!.body as { items: unknown[] }).items).toEqual([
      {
        server: 'EX01',
        action: 'link',
        device_id: 8,
        bind: ['exchange_server', 'exchange_endpoints'],
      },
      { server: 'EX03', action: 'skip', bind: [] },
    ]);
  });

  it('409 exchange_org_bound names the device that has it; no member confirm', async () => {
    const calls = flow(
      [bindPreview(exPreview())],
      [
        {
          status: 409,
          body: {
            error: { code: 'exchange_org_bound', message: 'bound', details: [{ device_id: 55 }] },
          },
        },
      ],
    );
    render();
    const dlg = await openPreview();
    fireEvent.click(within(dlg).getByTestId('bind-apply'));
    const n = await within(dlg).findByTestId('exchange-org-bound');
    expect(within(n).getByRole('link', { name: 'Open that device' })).toHaveAttribute(
      'href',
      '/devices/55',
    );
    expect(calls.some((c) => c.url === MEMBERS)).toBe(false);
  });

  it('members refused after the binding: the binding stays, a toast says where to confirm', async () => {
    flow([bindPreview(exPreview())], [{ status: 201, body: { id: 77 } }], 'en', {
      status: 422,
      body: { error: { code: 'unknown_server', message: 'unknown server EX09', details: null } },
    });
    render();
    const dlg = await openPreview();
    fireEvent.click(within(dlg).getByTestId('bind-apply'));
    expect(await screen.findByText(/its servers were not linked/)).toBeInTheDocument();
  });

  it('nothing read: the directory reason', async () => {
    flow(
      [
        bindPreview(
          exPreview({
            org: null,
            servers: [],
            versions: [],
            dags: [],
            databases: 0,
            org_error: { step: 'bind', reason: 'bind_failed', message_l10n: null as never },
          }),
        ),
      ],
      [{ status: 201, body: { id: 77 } }],
    );
    render();
    const dlg = await openPreview();
    const e = await within(dlg).findByTestId('exchange-bind-org-error');
    expect(e).toHaveAttribute('data-reason', 'bind_failed');
    expect(e).toHaveTextContent('The bind failed');
  });

  it('exchange_server offers the endpoints companion with its own text', async () => {
    flow(
      [bindPreview(null, { template_id: 'exchange_server' })],
      [{ status: 201, body: { id: 78 } }],
    );
    render();
    fireEvent.click(await screen.findByTestId('bind-open'));
    const dlg = await screen.findByTestId('bind-dialog');
    const sel = within(dlg).getByTestId('bind-template') as HTMLSelectElement;
    await waitFor(() => expect(sel.options.length).toBe(4));
    fireEvent.change(sel, { target: { value: 'exchange_server' } });
    const c = await within(dlg).findByTestId('bind-companion');
    expect(c).toHaveTextContent("Also check this server's endpoints and certificates");
  });

  it('Apply right after the preview arrives sends the body built at the click (clickWhenReady)', async () => {
    const calls = flow([bindPreview(exPreview())], [{ status: 201, body: { id: 77 } }]);
    render();
    fireEvent.click(await screen.findByTestId('bind-open'));
    const dlg = await screen.findByTestId('bind-dialog');
    const sel = within(dlg).getByTestId('bind-template') as HTMLSelectElement;
    await waitFor(() => expect(sel.options.length).toBe(4));
    fireEvent.change(sel, { target: { value: 'exchange_org' } });
    await waitFor(() =>
      expect((within(dlg).getByTestId('bind-preview-run') as HTMLButtonElement).disabled).toBe(
        false,
      ),
    );
    const done = clickWhenReady(
      () => !!within(dlg).queryByTestId('exchange-bind'),
      () => within(dlg).getByTestId('bind-apply'),
    );
    fireEvent.click(within(dlg).getByTestId('bind-preview-run'));
    await done;
    await waitFor(() => expect(calls.some((c) => c.url === MEMBERS)).toBe(true));
    expect((calls.find((c) => c.url === MEMBERS)!.body as { items: unknown[] }).items).toHaveLength(
      3,
    );
  });

  it('Hebrew at phone width: the block in Hebrew, names LTR', async () => {
    stubViewport(390);
    flow([bindPreview(exPreview())], [{ status: 201, body: { id: 77 } }], 'he');
    render();
    await waitFor(() => expect(i18n.language).toBe('he'));
    const dlg = await openPreview();
    const blk = await within(dlg).findByTestId('exchange-bind');
    expect(blk).toHaveTextContent('שרתי Exchange');
    expect(within(blk).getAllByTestId('exchange-server')[0].querySelector('bdi')).toHaveAttribute(
      'dir',
      'ltr',
    );
  });
});
