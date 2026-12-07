// [infra-S6] S6-F3: the Exchange organisation card, contract-mocked (api.md § [infra-S6] ExchangeOrg,
// `…/cmdlets`, `…/privileges/*`, `…/members/preview` + `…/members`): versions and support, members and
// notices, DAGs, databases not on their preferred server (item 26), queues (item 24), certificates
// (item 25), the management cmdlets — OFF text with the global toggle off, the opt-in with the fixed
// command list (never editable), the explicit confirm, `no_psrp_credential`, the blocked state, accept
// (digest) / withdraw / opt-out —, members re-confirm from the stored set; viewers no actions; OFF no
// request; he / en, phone.
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import i18n from '../../../i18n';
import {
  EXCHANGE_CMDLETS,
  type ExchangeCmdlets,
  type ExchangeOrg,
} from '../../../api/infraExchange';
import type { PrivilegeReport } from '../../../api/infraVsphere';
import { adminUser, mockFetch } from '../../../test/v13';
import { DashWrap, stubViewport, viewerUser } from '../../../test/dash';
import { OrgCards } from './OrgCard';
import { AuthResolved, waitForAuth } from '../testAuth';

const DIGEST = 'c'.repeat(64);
const priv = (extra: Partial<PrivilegeReport> = {}): PrivilegeReport => ({
  state: 'read_only',
  method: 'exchange_rbac',
  excess: [],
  digest: null,
  checked_at: null,
  blocking: false,
  message_l10n: { en: 'Only the approved commands.', he: 'רק הפקודות המאושרות.' },
  notes: [],
  ...extra,
});
const cmdlets = (extra: Partial<ExchangeCmdlets> = {}): ExchangeCmdlets => ({
  feature_on: true,
  opt_in: false,
  opt_in_by: null,
  opt_in_at: null,
  credential: true,
  privileges: priv(),
  risk: { accepted: false, accepted_at: null, accepted_by: null, digest: null, current: false },
  serving_server: null,
  server_failures: [],
  ...extra,
});
const org = (extra: Partial<ExchangeOrg> = {}): ExchangeOrg => ({
  binding_id: 70,
  device_id: 8,
  device_name: 'exorg',
  org: { name: 'Example Org', guid: 'g' },
  version_status: 'supported',
  support: null,
  versions: [{ version: '15.2.2562.17', servers: 2, version_status: 'supported', support: null }],
  members: [
    { device_id: 21, name: 'ex01', removed: false, version: '15.2.2562.17' },
    { device_id: 22, name: 'ex02', removed: true, version: null },
  ],
  member_notices: [{ server: 'EX03', change: 'new', at: '2026-12-04T08:00:00Z' }],
  dags: [{ name: 'DAG1', servers: 2, cluster_binding_id: null }],
  databases_not_preferred: [{ database: 'DB1', mounted_on: 'EX02', preferred: 'EX01' }],
  certificates_expiring: [
    { device_id: 21, port: 443, days_left: 12, subject_cn: 'mail.example.test' },
  ],
  queues: [{ device_id: 21, total: 140, poison: 2 }],
  cmdlets: cmdlets(),
  stale: false,
  collection: null,
  ...extra,
});

type Over = (
  m: string,
  url: string,
  body: unknown,
) => { status: number; body?: unknown } | undefined;
function setup(
  o: { on?: boolean; viewer?: boolean; lang?: 'en' | 'he'; org?: ExchangeOrg } = {},
  over?: Over,
) {
  const s = o.org ?? org();
  return mockFetch((m, url, body) => {
    const x = over?.(m, url, body);
    if (x) return x;
    if (url.startsWith('/api/setup/status'))
      return { status: 200, body: { setup_required: false } };
    if (url.startsWith('/api/auth/me'))
      return {
        status: 200,
        body: { user: { ...(o.viewer ? viewerUser : adminUser), language: o.lang ?? 'en' } },
      };
    if (url.startsWith('/api/settings/public'))
      return {
        status: 200,
        body: { default_language: o.lang ?? 'en', features: { infra_applications: o.on ?? true } },
      };
    if (url === '/api/devices/8/bindings')
      return { status: 200, body: { items: [{ id: 70, template_id: 'exchange_org' }] } };
    if (url === '/api/devices/8')
      return { status: 200, body: { id: 8, group_id: 4, name: 'exorg' } };
    if (url === '/api/infra/exchange/70' && m === 'GET') return { status: 200, body: s };
    return undefined;
  });
}
const show = async () => {
  const r = render(
    <DashWrap>
      <OrgCards deviceId={8} />
      <AuthResolved />
    </DashWrap>,
  );
  // admin controls appear once the session is known (see ../testAuth.tsx)
  await waitForAuth();
  return r;
};

beforeEach(async () => {
  stubViewport(1280);
  await i18n.changeLanguage('en');
});
afterEach(async () => {
  vi.unstubAllGlobals();
  await i18n.changeLanguage('en');
});

describe('[infra-S6] S6-F3 organisation card', () => {
  it('OFF: no card, no request', async () => {
    const calls = setup({ on: false });
    await show();
    await waitFor(() =>
      expect(calls.some((c) => c.url.startsWith('/api/settings/public'))).toBe(true),
    );
    await act(async () => {});
    expect(screen.queryByTestId('ex-card')).toBeNull();
    expect(
      calls.some((c) => c.url.includes('/bindings') || c.url.startsWith('/api/infra/exchange')),
    ).toBe(false);
  });

  it('versions, members and notices, DAGs, not-preferred databases, queues, certificates', async () => {
    setup();
    await show();
    const card = await screen.findByTestId('ex-card');
    expect(
      screen.getByRole('heading', { name: 'Exchange organisation Example Org' }),
    ).toBeInTheDocument();
    expect(within(card).getByTestId('ex-versions')).toHaveTextContent(/15.2.2562.17\s*2 servers/);
    const ms = within(card).getAllByTestId('ex-member');
    expect(ms[1]).toHaveAttribute('data-removed', 'true');
    expect(ms[1]).toHaveTextContent('removed from Exchange');
    expect(within(card).getByTestId('ex-notices')).toHaveTextContent(
      'New server in the organisation: EX03',
    );
    expect(within(card).getByTestId('ex-dag')).toHaveTextContent(
      'its Windows cluster is not monitored',
    );
    expect(within(card).getByTestId('ex-notpreferred-row')).toHaveTextContent(
      'DB1 runs on EX02 (preferred: EX01)',
    );
    expect(within(card).getByTestId('ex-queue')).toHaveTextContent(
      'ex01: 140 messages queued, 2 in the poison queue',
    );
    expect(within(card).getByTestId('ex-cert')).toHaveTextContent(
      'mail.example.test · ex01:443 · expires in 12 days',
    );
  });

  it('owner finding: the organisation device that is one of its servers is a member (marked), its queues and certificates shown', async () => {
    setup({
      org: org({
        members: [
          { device_id: 8, name: 'exorg', removed: false, version: '15.2.2562.17', self: true },
          { device_id: 21, name: 'ex01', removed: false, version: '15.2.2562.17', self: false },
        ],
        queues: [{ device_id: 8, total: 7, poison: 0 }],
        certificates_expiring: [
          { device_id: 8, port: 25, days_left: 5, subject_cn: 'smtp.example.test' },
        ],
      }),
    });
    await show();
    const card = await screen.findByTestId('ex-card');
    const ms = within(card).getAllByTestId('ex-member');
    expect(ms).toHaveLength(2);
    expect(ms[0]).toHaveAttribute('data-self', 'true');
    expect(within(ms[0]).getByTestId('ex-member-self')).toHaveTextContent('this device');
    expect(within(ms[1]).queryByTestId('ex-member-self')).toBeNull();
    expect(within(card).getByTestId('ex-queue')).toHaveTextContent('exorg: 7 messages queued');
    expect(within(card).getByTestId('ex-cert')).toHaveTextContent('smtp.example.test · exorg:25');
  });

  it('cmdlets with the global toggle off: the OFF text, a link for admins, no opt-in', async () => {
    setup({ org: org({ cmdlets: cmdlets({ feature_on: false }) }) });
    await show();
    const c = await screen.findByTestId('ex-cmdlets');
    expect(c).toHaveAttribute('data-state', 'feature_off');
    expect(within(c).getByTestId('ex-cmdlets-off')).toHaveTextContent(
      'Off: the management cmdlets are turned off',
    );
    expect(within(c).getByRole('link', { name: 'Settings › Features' })).toBeInTheDocument();
    expect(within(c).queryByTestId('ex-optin')).toBeNull();
  });

  it.each(['en', 'he'] as const)(
    'cmdlets stored ON while Applications is OFF (feature_state inactive): the inactive text (%s)',
    async (lang) => {
      setup({
        lang,
        org: org({ cmdlets: cmdlets({ feature_on: false, feature_state: 'inactive' }) }),
      });
      await show();
      await waitFor(() => expect(i18n.language).toBe(lang));
      const c = await screen.findByTestId('ex-cmdlets');
      expect(c).toHaveAttribute('data-state', 'feature_inactive');
      expect(within(c).getByTestId('ex-cmdlets-off')).toHaveTextContent(
        i18n.t('infra.s6.card.featureInactive', { lng: lang }),
      );
      expect(within(c).queryByTestId('ex-optin')).toBeNull();
    },
  );

  it('opt-in: the fixed command list (not editable), the risk, an explicit confirm; the body carries the confirm', async () => {
    const calls = setup({}, (m, url) =>
      m === 'PUT' && url === '/api/infra/exchange/70/cmdlets'
        ? {
            status: 200,
            body: cmdlets({ opt_in: true, opt_in_by: 'admin', opt_in_at: '2026-12-04T10:00:00Z' }),
          }
        : undefined,
    );
    await show();
    const c = await screen.findByTestId('ex-cmdlets');
    expect(c).toHaveAttribute('data-state', 'not_opted');
    fireEvent.click(within(c).getByTestId('ex-optin'));
    const dlg = await screen.findByTestId('ex-optin-dialog');
    const list = within(dlg).getByTestId('ex-cmdlets-list');
    expect(
      within(list)
        .getAllByRole('listitem')
        .map((li) => li.textContent),
    ).toEqual([...EXCHANGE_CMDLETS]);
    expect(within(list).queryByRole('textbox')).toBeNull();
    expect(within(list).queryByRole('checkbox')).toBeNull();
    expect(within(dlg).getByTestId('ex-optin-risk')).toHaveTextContent('Risk:');
    const go = within(dlg).getByTestId('ex-optin-do');
    expect(go).toBeDisabled();
    fireEvent.click(within(dlg).getByRole('checkbox'));
    fireEvent.click(go);
    await waitFor(() => expect(calls.some((x) => x.method === 'PUT')).toBe(true));
    expect(calls.find((x) => x.method === 'PUT')!.body).toEqual({
      enabled: true,
      confirm: 'enable_cmdlets',
    });
    expect(await within(c).findByTestId('ex-cmdlets-on')).toHaveTextContent('by admin');
  });

  it('opt-in refused without a psrp credential: said in the dialog', async () => {
    setup({}, (m, url) =>
      m === 'PUT' && url === '/api/infra/exchange/70/cmdlets'
        ? {
            status: 422,
            body: { error: { code: 'no_psrp_credential', message: 'x', details: null } },
          }
        : undefined,
    );
    await show();
    fireEvent.click(await screen.findByTestId('ex-optin'));
    const dlg = await screen.findByTestId('ex-optin-dialog');
    fireEvent.click(within(dlg).getByRole('checkbox'));
    fireEvent.click(within(dlg).getByTestId('ex-optin-do'));
    expect(await within(dlg).findByTestId('ex-optin-nocred')).toHaveTextContent(
      'Exchange PowerShell credential',
    );
  });

  it('blocked: the line; accept sends the digest with the explicit step; withdraw and opt-out ask first', async () => {
    const blocked = cmdlets({
      opt_in: true,
      opt_in_by: 'admin',
      opt_in_at: '2026-12-04T10:00:00Z',
      privileges: priv({
        state: 'excess',
        blocking: true,
        digest: DIGEST,
        excess: [{ privilege: 'Set-Mailbox', entities: [], more: 0 }],
      }),
      serving_server: { device_id: 21, name: 'ex01' },
    });
    const accepted = {
      ...blocked,
      risk: {
        accepted: true,
        accepted_at: '2026-12-04T11:00:00Z',
        accepted_by: 'admin',
        digest: DIGEST,
        current: true,
      },
    };
    const calls = setup({ org: org({ cmdlets: blocked }) }, (m, url) => {
      if (m === 'POST' && url === '/api/infra/exchange/70/privileges/accept')
        return { status: 200, body: accepted };
      if (m === 'DELETE' && url === '/api/infra/exchange/70/privileges/accept')
        return { status: 200, body: blocked };
      if (m === 'PUT' && url === '/api/infra/exchange/70/cmdlets')
        return { status: 200, body: cmdlets() };
      return undefined;
    });
    await show();
    const c = await screen.findByTestId('ex-cmdlets');
    expect(c).toHaveAttribute('data-state', 'blocked');
    expect(within(c).getByTestId('ex-cmdlets-blocked')).toHaveTextContent('Collection waits');
    expect(within(c).getByTestId('ex-serving')).toHaveTextContent('Served through: ex01');
    fireEvent.click(within(c).getByTestId('ex-accept'));
    const dlg = await screen.findByTestId('ex-accept-dialog');
    expect(within(dlg).getByTestId('ex-accept-do')).toBeDisabled();
    fireEvent.click(within(dlg).getByRole('checkbox'));
    fireEvent.click(within(dlg).getByTestId('ex-accept-do'));
    await waitFor(() =>
      expect(calls.some((x) => x.url.endsWith('/privileges/accept') && x.method === 'POST')).toBe(
        true,
      ),
    );
    expect(calls.find((x) => x.url.endsWith('/privileges/accept'))!.body).toEqual({
      digest: DIGEST,
      confirm: 'accept_risk',
    });
    expect(await within(c).findByTestId('ex-accepted')).toHaveTextContent('admin');
    fireEvent.click(within(c).getByTestId('ex-withdraw'));
    expect(calls.some((x) => x.method === 'DELETE')).toBe(false);
    fireEvent.click(
      within(await screen.findByTestId('ex-withdraw-dialog')).getByTestId('ex-withdraw-do'),
    );
    await waitFor(() => expect(calls.some((x) => x.method === 'DELETE')).toBe(true));
    // the DELETE is recorded when it starts; its dialog closes when it has answered (until then the
    // dialog covers the card, and its button is busy)
    await waitFor(() => expect(screen.queryByTestId('ex-withdraw-dialog')).toBeNull());
    fireEvent.click(await within(c).findByTestId('ex-optout'));
    expect(calls.some((x) => x.method === 'PUT')).toBe(false);
    fireEvent.click(
      within(await screen.findByTestId('ex-optout-dialog')).getByTestId('ex-optout-do'),
    );
    await waitFor(() => expect(calls.some((x) => x.method === 'PUT')).toBe(true));
    expect(calls.find((x) => x.method === 'PUT')!.body).toEqual({ enabled: false });
    expect(await within(c).findByTestId('ex-cmdlets-notopted')).toBeInTheDocument();
  });

  it('members re-confirm: rows from the stored set (no dry run), the bind editor, POST members with the group', async () => {
    const calls = setup({}, (m, url) => {
      if (m === 'GET' && url === '/api/infra/exchange/70/members/preview')
        return {
          status: 200,
          body: {
            items: [
              {
                name: 'EX01',
                dns_name: 'ex01.example.test',
                version: null,
                roles: [],
                dag: null,
                device_id: 21,
                action: 'link',
                candidates: [],
              },
              {
                name: 'EX03',
                dns_name: 'ex03.example.test',
                version: null,
                roles: [],
                dag: null,
                device_id: null,
                // a server with no device (e.g. one that appeared later): proposed skip
                action: 'skip',
                candidates: [],
              },
            ],
          },
        };
      if (m === 'POST' && url === '/api/infra/exchange/70/members')
        return { status: 200, body: { linked: 1, created: 1, bound: 2, skipped: 0 } };
      return undefined;
    });
    await show();
    fireEvent.click(await screen.findByTestId('ex-members-open'));
    const dlg = await screen.findByTestId('ex-members-dialog');
    const rows = await within(dlg).findAllByTestId('exchange-server');
    // offered, not added: skip with its line until the admin chooses create
    expect(within(dlg).getByTestId('exchange-counts')).toHaveTextContent(
      'Link 1 · create 0 · skip 1',
    );
    expect(within(rows[1]).getByTestId('exchange-skipped')).toBeInTheDocument();
    fireEvent.change(within(rows[1]).getByTestId('exchange-action'), {
      target: { value: 'create' },
    });
    expect(within(dlg).getByTestId('exchange-counts')).toHaveTextContent(
      'Link 1 · create 1 · skip 0',
    );
    await waitFor(() => expect(within(dlg).getByTestId('ex-members-do')).not.toBeDisabled());
    fireEvent.click(within(dlg).getByTestId('ex-members-do'));
    await waitFor(() =>
      expect(calls.some((x) => x.url === '/api/infra/exchange/70/members')).toBe(true),
    );
    expect(calls.find((x) => x.url === '/api/infra/exchange/70/members')!.body).toEqual({
      items: [
        {
          server: 'EX01',
          action: 'link',
          device_id: 21,
          bind: ['exchange_server', 'exchange_endpoints'],
        },
        {
          server: 'EX03',
          action: 'create',
          group_id: 4,
          bind: ['exchange_server', 'exchange_endpoints'],
        },
      ],
    });
    expect(calls.some((x) => x.url === '/api/devices/8/bindings' && x.method === 'POST')).toBe(
      false,
    );
    expect(
      await screen.findByText('Servers confirmed: 1 linked, 1 created, 0 skipped.'),
    ).toBeInTheDocument();
  });

  it("members re-confirm: a created server waits for the organisation device's group (never sent without it)", async () => {
    const calls = setup({}, (m, url) =>
      m === 'GET' && url === '/api/infra/exchange/70/members/preview'
        ? {
            status: 200,
            body: {
              items: [
                {
                  name: 'EX03',
                  dns_name: 'ex03.example.test',
                  version: null,
                  roles: [],
                  dag: null,
                  device_id: null,
                  action: 'skip',
                  candidates: [],
                },
              ],
            },
          }
        : m === 'POST' && url === '/api/infra/exchange/70/members'
          ? { status: 200, body: { linked: 0, created: 1, bound: 1, skipped: 0 } }
          : undefined,
    );
    // the organisation device (its group) answers only when the test says so
    let release!: () => void;
    const held = new Promise<void>((r) => (release = r));
    const inner = globalThis.fetch;
    vi.stubGlobal('fetch', async (input: RequestInfo | URL, init?: RequestInit) => {
      if (String(input) === '/api/devices/8') await held;
      return inner(input, init);
    });
    await show();
    fireEvent.click(await screen.findByTestId('ex-members-open'));
    const dlg = await screen.findByTestId('ex-members-dialog');
    const [row] = await within(dlg).findAllByTestId('exchange-server');
    // proposed skip (no device); the admin chooses create
    fireEvent.change(within(row).getByTestId('exchange-action'), { target: { value: 'create' } });
    await act(async () => {
      await new Promise((r) => setTimeout(r, 30));
    });
    // the rows are there, the group is not: confirm waits
    expect(within(dlg).getByTestId('ex-members-do')).toBeDisabled();
    release();
    await waitFor(() => expect(within(dlg).getByTestId('ex-members-do')).not.toBeDisabled());
    fireEvent.click(within(dlg).getByTestId('ex-members-do'));
    await waitFor(() =>
      expect(calls.some((x) => x.url === '/api/infra/exchange/70/members')).toBe(true),
    );
    expect(calls.find((x) => x.url === '/api/infra/exchange/70/members')!.body).toEqual({
      items: [
        {
          server: 'EX03',
          action: 'create',
          group_id: 4,
          bind: ['exchange_server', 'exchange_endpoints'],
        },
      ],
    });
  });

  it('viewer: the card and the states, no actions', async () => {
    setup({ viewer: true });
    await show();
    await waitForAuth('viewer'); // absent controls below mean "viewer", not "loading"
    const card = await screen.findByTestId('ex-card');
    expect(within(card).getByTestId('ex-cmdlets-notopted')).toBeInTheDocument();
    expect(within(card).queryByRole('button')).toBeNull();
  });

  it('Hebrew at phone width', async () => {
    stubViewport(390);
    setup({ lang: 'he' });
    await show();
    await waitFor(() => expect(i18n.language).toBe('he'));
    const card = await screen.findByTestId('ex-card');
    expect(within(card).getByTestId('ex-notpreferred-row')).toHaveTextContent('DB1 רץ ב-EX02');
    expect(within(card).getByTestId('ex-cmdlets')).toHaveTextContent('פקודות ניהול (אפשרות B)');
  });
});
