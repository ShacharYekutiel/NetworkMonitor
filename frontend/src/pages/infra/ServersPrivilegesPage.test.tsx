// [infra-S3] S3-F4: the Windows servers' rights list and the bulk accept, contract-mocked (api.md
// § [infra-S3] `GET /api/infra/servers?state=`, `POST /api/infra/servers/privileges/accept-bulk`,
// owner item 9): the state filter goes into the query; only excess servers with a digest and no
// current acceptance can be chosen; the dialog lists the chosen servers with their digests before
// the explicit step; the click sends exactly those pairs with `confirm: "accept_risk"`; refused
// servers are listed with their reason; viewers get no actions; OFF → the feature-off page, no
// request; menu entry only while ON; he / en, phone.
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import i18n from '../../i18n';
import type { WinrmHost } from '../../api/infraServers';
import { menuSections } from '../../lib/menu';
import { mockFetch, type Call } from '../../test/v13';
import { DashWrap, dashRoutes, stubViewport } from '../../test/dash';
import { acceptable, bulkItems, ServersPrivilegesRoute } from './ServersPrivilegesPage';

const D = (c: string) => c.repeat(64);
const host = (id: number, extra: Partial<WinrmHost> = {}): WinrmHost => ({
  device_id: id,
  device_name: `srv-${id}`,
  os: { caption: 'Microsoft Windows Server 2022 Standard', version: '10.0.20348', product_type: 3 },
  version_status: 'supported',
  support: null,
  account_kind: 'domain',
  privileges: {
    state: 'excess',
    method: 'check_access',
    excess: [{ privilege: 'member of Administrators', entities: [], more: 0 }],
    digest: D(String(id % 10)),
    checked_at: '2026-12-04T09:00:00Z',
    blocking: true,
    message_l10n: { en: 'Can change.', he: 'יכול לשנות.' },
    notes: [],
  },
  risk: { accepted: false, accepted_at: null, accepted_by: null, digest: null, current: false },
  stale: false,
  collection: null,
  ...extra,
});
const LIST = [
  host(1, {
    collection: {
      device_id: 1,
      source: 'winrm',
      state: 'blocked',
      last_success_at: null,
      last_attempt_at: null,
      error_step: 'privileges',
      error_class: 'excess_privileges',
      error: null,
      backoff_until: null,
      credential: null,
    },
  }),
  host(2),
  // accepted and current: not offered again
  host(3, {
    risk: {
      accepted: true,
      accepted_at: '2026-12-01T00:00:00Z',
      accepted_by: 'admin',
      digest: D('3'),
      current: true,
    },
  }),
];

function setup(
  o: { on?: boolean; role?: 'admin' | 'viewer'; lang?: 'en' | 'he' } = {},
  bulk?: (body: unknown) => { status: number; body?: unknown },
): Call[] {
  const base = dashRoutes({ role: o.role, lang: o.lang }, (m, url, body) => {
    if (m === 'GET' && url.startsWith('/api/infra/servers?'))
      return {
        status: 200,
        body: { items: url.includes('state=unknown') ? [] : LIST, next_cursor: null },
      };
    if (m === 'POST' && url === '/api/infra/servers/privileges/accept-bulk')
      return bulk ? bulk(body) : { status: 200, body: { accepted: [1, 2], refused: [] } };
    return undefined;
  });
  return mockFetch((m, url, body) =>
    url.startsWith('/api/settings/public')
      ? {
          status: 200,
          body: { default_language: o.lang ?? 'en', features: { infra_servers: o.on ?? true } },
        }
      : base(m, url, body),
  );
}
const show = () =>
  render(
    <DashWrap>
      <ServersPrivilegesRoute />
    </DashWrap>,
  );
const listCalls = (calls: Call[]) => calls.filter((c) => c.url.startsWith('/api/infra/servers?'));
const row = (id: number) =>
  screen.getAllByTestId('srv-row').find((r) => r.dataset.device === String(id))!;

beforeEach(async () => {
  stubViewport(1280);
  await i18n.changeLanguage('en');
});
afterEach(async () => {
  vi.unstubAllGlobals();
  await i18n.changeLanguage('en');
});

describe('[infra-S3] S3-F4 pure', () => {
  it('acceptable: excess with a digest and no current acceptance; the items are the digests shown', () => {
    expect(LIST.map(acceptable)).toEqual([true, true, false]);
    expect(acceptable(host(4, { privileges: { ...host(4).privileges, digest: null } }))).toBe(
      false,
    );
    expect(acceptable(host(5, { privileges: { ...host(5).privileges, state: 'unknown' } }))).toBe(
      false,
    );
    expect(bulkItems(LIST)).toEqual([
      { device_id: 1, digest: D('1') },
      { device_id: 2, digest: D('2') },
    ]);
  });
  it('menu entry only while infra_servers is ON', () => {
    const keys = (servers: boolean) =>
      menuSections({ isAdmin: false, features: {}, servers }).flatMap((s) =>
        s.items.map((i) => i.key),
      );
    expect(keys(false)).not.toContain('servers');
    expect(keys(true)).toContain('servers');
  });
});

describe('[infra-S3] S3-F4 servers page', () => {
  it('OFF: the feature-off page and no request', async () => {
    const calls = setup({ on: false });
    show();
    const off = await screen.findByTestId('servers-feature-off');
    // [1.11 stage D] "not in use yet" and how it starts; no way to an area switch (removed)
    expect(off).toHaveTextContent('Windows servers are not monitored yet');
    expect(off).toHaveTextContent('link the “Windows server” template with “Apply template”');
    expect(off).not.toHaveTextContent(/feature|Settings/i);
    expect(screen.queryByRole('link')).not.toBeInTheDocument();
    expect(calls.some((c) => c.url.startsWith('/api/infra/servers'))).toBe(false);
  });

  it('the state filter goes into the query (blocked by default)', async () => {
    const calls = setup();
    show();
    await screen.findByTestId('srv-list');
    expect(new URL(listCalls(calls)[0].url, 'http://x').searchParams.get('state')).toBe('blocked');
    fireEvent.click(
      within(screen.getByTestId('srv-state')).getByRole('tab', { name: 'Rights unknown' }),
    );
    await waitFor(() =>
      expect(new URL(listCalls(calls).at(-1)!.url, 'http://x').searchParams.get('state')).toBe(
        'unknown',
      ),
    );
    expect(await screen.findByText("Every server's rights could be read.")).toBeInTheDocument();
  });

  it('selection → the list with digests → explicit step → exactly those items with confirm; refused shown', async () => {
    const calls = setup({}, () => ({
      status: 200,
      body: { accepted: [1], refused: [{ device_id: 2, reason: 'privileges_changed' }] },
    }));
    show();
    await screen.findByTestId('srv-list');
    expect((within(row(3)).getByTestId('srv-choose') as HTMLInputElement).disabled).toBe(true);
    expect(within(row(1)).getByTestId('srv-blocked')).toHaveTextContent('Collection blocked');
    const open = screen.getByTestId('srv-bulk-open') as HTMLButtonElement;
    expect(open.disabled).toBe(true);
    fireEvent.click(within(row(1)).getByTestId('srv-choose'));
    fireEvent.click(within(row(2)).getByTestId('srv-choose'));
    expect(open).toHaveTextContent('Accept the risk for 2 servers…');
    fireEvent.click(open);
    const dlg = await screen.findByTestId('srv-bulk-dialog');
    const items = within(dlg).getAllByTestId('srv-bulk-item');
    expect(items.map((i) => i.dataset.device)).toEqual(['1', '2']);
    expect(within(items[0]).getByTestId('srv-bulk-digest')).toHaveTextContent(D('1'));
    expect(items[0]).toHaveTextContent('member of Administrators');
    const go = within(dlg).getByTestId('srv-bulk-do') as HTMLButtonElement;
    expect(go.disabled).toBe(true);
    expect(calls.some((c) => c.url.endsWith('/accept-bulk'))).toBe(false);
    fireEvent.click(
      within(dlg).getByLabelText('I accept the risk for exactly these servers and rights'),
    );
    fireEvent.click(go);
    await within(dlg).findByTestId('srv-bulk-result');
    expect(calls.find((c) => c.url.endsWith('/accept-bulk'))!.body).toEqual({
      items: [
        { device_id: 1, digest: D('1') },
        { device_id: 2, digest: D('2') },
      ],
      confirm: 'accept_risk',
    });
    expect(within(dlg).getByTestId('srv-bulk-accepted')).toHaveTextContent('Accepted: 1');
    const refused = within(dlg).getByTestId('srv-bulk-refused');
    expect(refused).toHaveAttribute('data-reason', 'privileges_changed');
    expect(refused).toHaveTextContent('srv-2 — the rights changed since this list was read');
  });

  it('viewer: the list, no choice and no bulk action', async () => {
    const calls = setup({ role: 'viewer' });
    show();
    await screen.findByTestId('srv-list');
    await act(async () => {});
    expect(screen.queryByTestId('srv-choose')).toBeNull();
    expect(screen.queryByTestId('srv-bulk-bar')).toBeNull();
    expect(calls.some((c) => c.method === 'POST')).toBe(false);
  });

  it('Hebrew at phone width', async () => {
    stubViewport(390);
    setup({ lang: 'he' });
    show();
    await waitFor(() => expect(i18n.language).toBe('he'));
    await screen.findByTestId('srv-list');
    expect(screen.getByText('שרתי Windows: הרשאות החשבון')).toBeInTheDocument();
    fireEvent.click(within(row(1)).getByTestId('srv-choose'));
    expect(screen.getByTestId('srv-bulk-open')).toHaveTextContent('קבלת הסיכון עבור שרת אחד…');
  });
});
