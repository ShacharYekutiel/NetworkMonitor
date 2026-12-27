// [infra-S5] S5-F4: the AG device offer (owner item 22; api.md § [infra-S5] `POST
// /api/infra/sql/{binding_id}/ag/{ag}/device`), confirm-only: offered [1.11 stage D: in the SQL Server
// setup of the link, after a check — there is no instance card any more] next to an
// AG without a device (admins only), the dialog shows the AG, the listener as host and the replica's
// group (nothing to edit), the click sends `{group_id}` only, 201 → the replicas linked; 409 conflict
// → "already exists", the card read again; an AG without a listener cannot be created; he / en, phone.
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import i18n from '../../../i18n';
import type { SqlSource } from '../../../api/infraSql';
import { adminUser, mockFetch } from '../../../test/v13';
import { DashWrap, stubViewport, viewerUser } from '../../../test/dash';
import { SqlLinkSetup } from './SqlLinkSetup';
import { AuthResolved, waitForAuth } from '../testAuth';

const src = (extra: Partial<SqlSource> = {}): SqlSource => ({
  binding_id: 5,
  device_id: 8,
  device_name: 'sql01',
  about: null,
  version_status: 'supported',
  support: null,
  topology: 'ag_replica',
  fci_owner_node: null,
  privileges: {
    state: 'read_only',
    method: 'sql_permissions',
    excess: [],
    digest: null,
    checked_at: null,
    blocking: false,
    message_l10n: { en: '', he: '' },
    notes: [],
  },
  risk: { accepted: false, accepted_at: null, accepted_by: null, digest: null, current: false },
  ag: [
    { ag: 'AG Sales', device_id: null, listener: 'sales-lsn.example.test' },
    { ag: 'AG-HR', device_id: 42, listener: 'hr-lsn.example.test' },
    { ag: 'AG-NoLsn', device_id: null, listener: null },
  ],
  stale: false,
  collection: null,
  ...extra,
});

type Over = (
  m: string,
  url: string,
  body: unknown,
) => { status: number; body?: unknown } | undefined;
function setup(o: { viewer?: boolean; lang?: 'en' | 'he' } = {}, over?: Over) {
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
        body: { default_language: o.lang ?? 'en', features: { infra_applications: true } },
      };
    if (url === '/api/devices/8/bindings')
      return { status: 200, body: { items: [{ id: 5, template_id: 'mssql_instance' }] } };
    if (m === 'POST' && url === '/api/infra/sql/5/privileges/check')
      return { status: 200, body: src() };
    if (url === '/api/devices/8')
      return { status: 200, body: { id: 8, group_id: 3, name: 'sql01' } };
    if (url === '/api/groups/3') return { status: 200, body: { id: 3, name: 'Databases' } };
    if (url.startsWith('/api/sensors?'))
      return { status: 200, body: { items: [], total: 0, page: 1, page_size: 1000 } };
    return undefined;
  });
}
const show = async () => {
  const r = render(
    <DashWrap>
      <SqlLinkSetup bindingId={5} />
      <AuthResolved />
    </DashWrap>,
  );
  // admin controls appear once the session is known (see ../testAuth.tsx)
  await waitForAuth();
  // no read of the instance (H1): the panel shows the answer of "Check now"
  fireEvent.click(await screen.findByTestId('sql-check'));
  return r;
};
const AG_URL = '/api/infra/sql/5/ag/AG%20Sales/device';

beforeEach(async () => {
  stubViewport(1280);
  await i18n.changeLanguage('en');
});
afterEach(async () => {
  vi.unstubAllGlobals();
  await i18n.changeLanguage('en');
});

describe('[infra-S5] S5-F4 AG device offer', () => {
  it('offered only next to an AG without a device; confirm-only; the body is the replica group', async () => {
    const calls = setup({}, (m, url) =>
      m === 'POST' && url === AG_URL
        ? { status: 201, body: { device_id: 50, linked_replicas: 2 } }
        : undefined,
    );
    await show();
    const items = await screen.findAllByTestId('sql-ag-item');
    expect(within(items[0]).getByTestId('sql-ag-offer')).toBeInTheDocument();
    expect(within(items[1]).queryByTestId('sql-ag-offer')).toBeNull();
    fireEvent.click(within(items[0]).getByTestId('sql-ag-offer'));
    const dlg = await screen.findByTestId('sql-ag-dialog');
    expect(within(dlg).getByTestId('sql-ag-host')).toHaveTextContent('sales-lsn.example.test');
    await waitFor(() =>
      expect(within(dlg).getByTestId('sql-ag-group')).toHaveTextContent('Databases'),
    );
    // nothing to edit
    expect(within(dlg).queryByRole('textbox')).toBeNull();
    expect(within(dlg).queryByRole('combobox')).toBeNull();
    expect(calls.some((c) => c.url === AG_URL)).toBe(false); // only the check so far
    fireEvent.click(within(dlg).getByTestId('sql-ag-create'));
    await waitFor(() => expect(calls.some((c) => c.url === AG_URL)).toBe(true));
    expect(calls.find((c) => c.url === AG_URL)!.body).toEqual({ group_id: 3 });
    await waitFor(() => expect(screen.queryByTestId('sql-ag-dialog')).toBeNull());
    expect(await screen.findByText('Device created; 2 replicas linked.')).toBeInTheDocument();
  });

  it('409 conflict: "already exists", the check run again, no second try', async () => {
    let reads = 0;
    setup({}, (m, url) => {
      if (m === 'POST' && url === '/api/infra/sql/5/privileges/check') {
        reads++;
        return { status: 200, body: src() };
      }
      if (m === 'POST' && url === AG_URL)
        return {
          status: 409,
          body: { error: { code: 'conflict', message: 'exists', details: null } },
        };
      return undefined;
    });
    await show();
    const items = await screen.findAllByTestId('sql-ag-item');
    fireEvent.click(within(items[0]).getByTestId('sql-ag-offer'));
    const dlg = await screen.findByTestId('sql-ag-dialog');
    await waitFor(() => expect(within(dlg).getByTestId('sql-ag-create')).not.toBeDisabled());
    const before = reads;
    fireEvent.click(within(dlg).getByTestId('sql-ag-create'));
    expect(await within(dlg).findByTestId('sql-ag-exists')).toHaveTextContent('already exists');
    expect(within(dlg).getByTestId('sql-ag-create')).toBeDisabled();
    await waitFor(() => expect(reads).toBeGreaterThan(before));
  });

  it('no listener: no host, cannot be created', async () => {
    setup();
    await show();
    const items = await screen.findAllByTestId('sql-ag-item');
    fireEvent.click(within(items[2]).getByTestId('sql-ag-offer'));
    const dlg = await screen.findByTestId('sql-ag-dialog');
    expect(within(dlg).getByTestId('sql-ag-nolistener')).toBeInTheDocument();
    expect(within(dlg).getByTestId('sql-ag-create')).toBeDisabled();
  });

  it('viewer: no setup panel at all (nothing to check or offer)', async () => {
    setup({ viewer: true });
    render(
      <DashWrap>
        <SqlLinkSetup bindingId={5} />
        <AuthResolved />
      </DashWrap>,
    );
    await waitForAuth('viewer'); // absent controls below mean "viewer", not "loading"
    expect(screen.queryByTestId('link-setup-sql')).toBeNull();
    expect(screen.queryByTestId('sql-ag-offer')).toBeNull();
  });

  it('Hebrew at phone width', async () => {
    stubViewport(390);
    setup({ lang: 'he' });
    await show();
    await waitFor(() => expect(i18n.language).toBe('he'));
    const items = await screen.findAllByTestId('sql-ag-item');
    fireEvent.click(within(items[0]).getByTestId('sql-ag-offer'));
    const dlg = await screen.findByTestId('sql-ag-dialog');
    expect(dlg).toHaveTextContent('התקן קבוצת זמינות');
    expect(within(dlg).getByTestId('sql-ag-host').querySelector('bdi')).toHaveAttribute(
      'dir',
      'ltr',
    );
  });
});
