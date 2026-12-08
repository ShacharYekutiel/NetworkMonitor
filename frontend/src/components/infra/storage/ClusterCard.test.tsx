// [infra-S2] S2-F3: the ONTAP cluster card, contract-mocked (api.md § [infra-S2] `StorageSource`,
// `GET /api/infra/storage[/{id}]`, privileges check / accept / withdraw): version and support phase,
// account scope, each privilege state, accept with the explicit step (digest + confirm literal) and
// 409 privileges_changed, withdraw behind a confirm dialog, the S1 warning mark, blocked / stale
// states, counts with capped sets, links to the binding's tables, feature OFF → no card and no
// request, viewers without actions; he / en, phone.
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import i18n from '../../../i18n';
import type { StorageSource } from '../../../api/infraStorage';
import type { PrivilegeReport } from '../../../api/infraVsphere';
import { adminUser, mockFetch, type Call } from '../../../test/v13';
import { DashWrap, stubViewport, viewerUser } from '../../../test/dash';
import { ClusterCard, ClusterCards } from './ClusterCard';
import { AuthResolved, waitForAuth } from '../testAuth';

const D1 = 'a'.repeat(64);
const D2 = 'b'.repeat(64);
const priv = (extra: Partial<PrivilegeReport> = {}): PrivilegeReport => ({
  state: 'read_only',
  method: 'ontap_role',
  excess: [],
  digest: null,
  checked_at: '2026-12-03T08:00:00Z',
  blocking: false,
  message_l10n: { en: 'Read rights only.', he: 'הרשאות קריאה בלבד.' },
  notes: ['broad_read'],
  ...extra,
});
const excess = (digest = D1, blocking = true) =>
  priv({
    state: 'excess',
    excess: [{ privilege: 'role admin (predefined)', entities: ['http'], more: 0 }],
    digest,
    blocking,
    notes: [],
    message_l10n: { en: '1 right beyond read.', he: 'הרשאה אחת מעבר לקריאה.' },
  });
const VOL_CAP = {
  set: 'volumes',
  set_id: 31,
  limit: 'set_max' as const,
  matching: 4200,
  max_instances: 500,
  ceiling: 2000,
  setting: 'infra_set_max_instances' as const,
};
const NOT_ACCEPTED = {
  accepted: false,
  accepted_at: null,
  accepted_by: null,
  digest: null,
  current: false,
};
const src = (extra: Partial<StorageSource> = {}): StorageSource => ({
  binding_id: 12,
  device_id: 80,
  device_name: 'cluster1',
  vendor: 'netapp',
  cluster: { name: 'cluster1', uuid: '00000000-0000-4000-8000-000000000001', version: '9.12.1' },
  version_status: 'supported',
  support: {
    range: '>=9.12.1,<9.13',
    phase: 'limited',
    phase_ends: '2028-02-28',
    support_ends: '2028-02-28',
    ended: false,
    days_left: 452,
    notice: false,
  },
  account: { scope: 'cluster', svm: null },
  privileges: priv(),
  risk: NOT_ACCEPTED,
  counts: {
    volumes: 5000,
    nodes: 2,
    aggregates: 4,
    luns: 10,
    disks: 48,
    svms: 3,
    ports: 8,
    lifs: 6,
    snapmirror: 2,
  },
  capped: [VOL_CAP],
  stale: false,
  collection: {
    device_id: 80,
    source: 'storage_api',
    state: 'ok',
    last_success_at: '2026-12-03T09:00:00Z',
    last_attempt_at: '2026-12-03T09:00:00Z',
    error_step: null,
    error_class: null,
    error: null,
    backoff_until: null,
    credential: null,
  },
  ...extra,
});
const binding = {
  id: 12,
  device_id: 80,
  template_id: 'netapp_ontap',
  template_name: { en: 'NetApp ONTAP', he: 'ONTAP של NetApp' },
  template_version: 1,
  template_source: 'builtin',
  instance_key: '',
  params: {},
  state: 'active',
  detected_version: '9.12.1',
  version_status: 'supported',
  queries: [],
  sensor_count: 10,
  set_count: 9,
  view_ids: ['volumes', 'snapmirror'],
  created_at: '2026-12-01T00:00:00Z',
  updated_at: '2026-12-01T00:00:00Z',
};

type Over = (
  m: string,
  url: string,
  body: unknown,
) => { status: number; body?: unknown } | undefined;
function routes(
  o: { on?: boolean; role?: 'viewer'; lang?: 'en' | 'he'; source?: StorageSource },
  over?: Over,
) {
  return (m: string, url: string, body: unknown) => {
    const x = over?.(m, url, body);
    if (x) return x;
    if (url.startsWith('/api/setup/status'))
      return { status: 200, body: { setup_required: false } };
    if (url.startsWith('/api/auth/me'))
      return {
        status: 200,
        body: {
          user: { ...(o.role === 'viewer' ? viewerUser : adminUser), language: o.lang ?? 'en' },
        },
      };
    if (url.startsWith('/api/settings/public'))
      return {
        status: 200,
        body: { default_language: o.lang ?? 'en', features: { infra_storage: o.on ?? true } },
      };
    if (url === '/api/infra/storage')
      return {
        status: 200,
        body: {
          items: [o.source ?? src(), src({ binding_id: 13, device_id: 81, device_name: 'other' })],
        },
      };
    if (url === '/api/infra/storage/12' && m === 'GET')
      return { status: 200, body: o.source ?? src() };
    if (url.startsWith('/api/devices/80/bindings'))
      return { status: 200, body: { items: [binding] } };
    if (url === '/api/device-templates/netapp_ontap')
      return {
        status: 200,
        body: {
          id: 'netapp_ontap',
          name: { en: 'NetApp ONTAP', he: 'ONTAP של NetApp' },
          params: [],
          queries: [],
          views: [
            { id: 'volumes', title: { en: 'Volumes', he: 'כרכים' }, set: 'volumes', columns: [] },
            {
              id: 'snapmirror',
              title: { en: 'SnapMirror', he: 'SnapMirror' },
              set: 'snapmirror',
              columns: [],
            },
          ],
          instance_sets: [],
          sensors: [],
        },
      };
    if (url.startsWith('/api/tree')) return { status: 200, body: { groups: [], ungrouped: [] } };
    return undefined;
  };
}
const sent = (calls: Call[], path: string, method = 'POST') =>
  calls.filter((c) => c.method === method && c.url === path);

const renderCard = async (s = src()) => {
  const r = render(
    <DashWrap>
      <ClusterCard initial={s} />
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

describe('[infra-S2] S2-F3 cluster card', () => {
  it('feature OFF: no card and no storage request', async () => {
    const calls = mockFetch(routes({ on: false }));
    render(
      <DashWrap>
        <ClusterCards deviceId={80} />
        <AuthResolved />
      </DashWrap>,
    );
    await waitForAuth();
    await waitFor(() =>
      expect(calls.some((c) => c.url.startsWith('/api/settings/public'))).toBe(true),
    );
    await new Promise((r) => setTimeout(r, 30));
    expect(screen.queryByTestId('sto-card')).toBeNull();
    expect(calls.some((c) => c.url.startsWith('/api/infra/'))).toBe(false);
  });

  it('a 409 feature_disabled (switched off meanwhile): no card', async () => {
    mockFetch(
      routes({}, (_m, url) =>
        url === '/api/infra/storage'
          ? {
              status: 409,
              body: {
                error: {
                  code: 'feature_disabled',
                  message: 'x',
                  details: [{ feature: 'infra_storage' }],
                },
              },
            }
          : undefined,
      ),
    );
    render(
      <DashWrap>
        <ClusterCards deviceId={80} />
        <AuthResolved />
      </DashWrap>,
    );
    await waitForAuth();
    await new Promise((r) => setTimeout(r, 50));
    expect(screen.queryByTestId('sto-card')).toBeNull();
    expect(screen.queryByText('x')).toBeNull();
  });

  it('ON: only this device; name, version, support phase, account, broad_read; counts with the capped set; view links', async () => {
    mockFetch(routes({}));
    render(
      <DashWrap>
        <ClusterCards deviceId={80} />
        <AuthResolved />
      </DashWrap>,
    );
    await waitForAuth();
    const card = await screen.findByTestId('sto-card');
    expect(screen.getAllByTestId('sto-card')).toHaveLength(1);
    expect(within(card).getByTestId('sto-cluster')).toHaveTextContent('cluster1');
    expect(within(card).getByTestId('sto-version')).toHaveTextContent('ONTAP 9.12.1');
    expect(within(card).getByTestId('version-badge')).toHaveAttribute('data-status', 'supported');
    expect(within(card).getByTestId('support-text')).toHaveTextContent(
      'limited support (fixes for critical issues only) — until',
    );
    expect(within(card).getByTestId('storage-account')).toHaveTextContent('Cluster account');
    expect(within(card).getByTestId('priv-note')).toHaveAttribute('data-note', 'broad_read');
    const counts = within(card).getAllByTestId('sto-count');
    expect(counts.map((c) => c.getAttribute('data-set'))).toEqual([
      'nodes',
      'aggregates',
      'volumes',
      'luns',
      'disks',
      'svms',
      'ports',
      'lifs',
      'snapmirror',
    ]);
    expect(counts[2]).toHaveTextContent('Volumes5,000');
    expect(counts[2]).toHaveAttribute('data-capped', 'true');
    const cap = within(card).getByTestId('sto-cap');
    expect(cap).toHaveAttribute('data-limit', 'set_max');
    expect(cap).toHaveTextContent("Volumes: 4,200 match the rules, the list's own limit is 500");
    expect(within(cap).getByTestId('sto-cap-setting')).toHaveAttribute(
      'href',
      '/settings?tab=features#infra-limit-infra_set_max_instances',
    );
    expect(within(cap).getByTestId('sto-cap-edit')).toBeInTheDocument();
    const links = await within(card).findAllByTestId('sto-view-link');
    expect(links.map((l) => l.getAttribute('href'))).toEqual([
      '/?tab=views#infra-view-12-volumes',
      '/?tab=views#infra-view-12-snapmirror',
    ]);
    await waitFor(() => expect(links[0]).toHaveTextContent('Volumes'));
    expect(within(card).queryByTestId('sto-mark')).toBeNull();
    expect(within(card).queryByTestId('sto-accept')).toBeNull();
  });

  it('blocked: the blocked line (not the stale one) and the accept action', async () => {
    mockFetch(routes({}));
    const blocked = src({
      privileges: excess(),
      stale: true,
      collection: { ...src().collection!, state: 'blocked', error_class: 'excess_privileges' },
    });
    await renderCard(blocked);
    expect(await screen.findByTestId('sto-blocked')).toHaveTextContent('Collection is blocked');
    expect(screen.queryByTestId('sto-stale')).toBeNull();
    expect(screen.getByTestId('vs-priv-blocking')).toHaveAttribute('data-blocking', 'true');
    expect(screen.getByTestId('sto-accept')).toBeInTheDocument();
  });

  it('stale (collection not ok): the stale line', async () => {
    mockFetch(routes({}));
    await renderCard(src({ stale: true, collection: { ...src().collection!, state: 'failed' } }));
    expect(await screen.findByTestId('sto-stale')).toHaveTextContent('may be out of date');
  });

  it('excess: accept needs the explicit step, sends digest + confirm literal; the mark then stays', async () => {
    const accepted = src({
      privileges: excess(D1, false),
      risk: {
        accepted: true,
        accepted_at: '2026-12-03T09:00:00Z',
        accepted_by: 'admin',
        digest: D1,
        current: true,
      },
    });
    const calls = mockFetch(
      routes({ source: src({ privileges: excess() }) }, (m, url) =>
        m === 'POST' && url === '/api/infra/storage/12/privileges/accept'
          ? { status: 200, body: accepted }
          : undefined,
      ),
    );
    await renderCard(src({ privileges: excess() }));
    fireEvent.click(await screen.findByTestId('sto-accept'));
    const dlg = await screen.findByTestId('sto-accept-dialog');
    const go = within(dlg).getByTestId('sto-accept-do') as HTMLButtonElement;
    expect(go.disabled).toBe(true);
    fireEvent.click(
      within(dlg).getByRole('checkbox', { name: 'I accept the risk for exactly these rights' }),
    );
    expect(go.disabled).toBe(false);
    fireEvent.click(go);
    await waitFor(() => expect(screen.queryByTestId('sto-accept-dialog')).toBeNull());
    expect(sent(calls, '/api/infra/storage/12/privileges/accept')[0].body).toEqual({
      digest: D1,
      confirm: 'accept_risk',
    });
    const mark = await screen.findByTestId('sto-mark');
    expect(mark).toHaveAttribute('data-mark', 'excess_privileges_accepted');
    expect(mark).toHaveTextContent('Risk accepted by admin');
    expect(screen.queryByTestId('sto-accept')).toBeNull();
    expect(screen.getByTestId('sto-withdraw')).toBeInTheDocument();
  });

  it('accept answered 409 privileges_changed: the source is read again and the step must be given again', async () => {
    let reads = 0;
    const calls = mockFetch(
      routes({}, (m, url) => {
        if (m === 'POST' && url === '/api/infra/storage/12/privileges/accept')
          return {
            status: 409,
            body: {
              error: { code: 'privileges_changed', message: 'changed', details: [{ digest: D2 }] },
            },
          };
        if (m === 'GET' && url === '/api/infra/storage/12') {
          reads++;
          return { status: 200, body: src({ privileges: excess(D2) }) };
        }
        return undefined;
      }),
    );
    await renderCard(src({ privileges: excess() }));
    fireEvent.click(await screen.findByTestId('sto-accept'));
    const dlg = await screen.findByTestId('sto-accept-dialog');
    fireEvent.click(within(dlg).getByRole('checkbox'));
    fireEvent.click(within(dlg).getByTestId('sto-accept-do'));
    expect(await within(dlg).findByTestId('sto-accept-changed')).toBeInTheDocument();
    expect(within(dlg).getByRole('checkbox')).not.toBeChecked();
    expect(within(dlg).queryByText('changed')).toBeNull();
    await waitFor(() => expect(reads).toBeGreaterThan(0));
    fireEvent.click(within(dlg).getByRole('checkbox'));
    fireEvent.click(within(dlg).getByTestId('sto-accept-do'));
    await waitFor(() =>
      expect(sent(calls, '/api/infra/storage/12/privileges/accept')).toHaveLength(2),
    );
    expect(sent(calls, '/api/infra/storage/12/privileges/accept')[1].body).toEqual({
      digest: D2,
      confirm: 'accept_risk',
    });
  });

  it('withdraw asks first (cancel sends nothing), then DELETE; blocked again', async () => {
    const accepted = src({
      privileges: excess(D1, false),
      risk: {
        accepted: true,
        accepted_at: '2026-12-03T09:00:00Z',
        accepted_by: 'admin',
        digest: D1,
        current: true,
      },
    });
    const calls = mockFetch(
      routes({ source: accepted }, (m, url) =>
        m === 'DELETE' && url === '/api/infra/storage/12/privileges/accept'
          ? {
              status: 200,
              body: src({
                privileges: excess(),
                collection: { ...src().collection!, state: 'blocked' },
              }),
            }
          : undefined,
      ),
    );
    await renderCard(accepted);
    fireEvent.click(await screen.findByTestId('sto-withdraw'));
    let dlg = await screen.findByTestId('sto-withdraw-dialog');
    fireEvent.click(within(dlg).getByRole('button', { name: 'Cancel' }));
    await waitFor(() => expect(screen.queryByTestId('sto-withdraw-dialog')).toBeNull());
    expect(sent(calls, '/api/infra/storage/12/privileges/accept', 'DELETE')).toHaveLength(0);
    fireEvent.click(screen.getByTestId('sto-withdraw'));
    dlg = await screen.findByTestId('sto-withdraw-dialog');
    fireEvent.click(within(dlg).getByTestId('sto-withdraw-do'));
    await waitFor(() =>
      expect(sent(calls, '/api/infra/storage/12/privileges/accept', 'DELETE')).toHaveLength(1),
    );
    expect(await screen.findByTestId('sto-blocked')).toBeInTheDocument();
    expect(screen.getByTestId('sto-accept')).toBeInTheDocument();
  });

  it('an old acceptance that does not cover today: said, accept offered again', async () => {
    mockFetch(routes({}));
    await renderCard(
      src({
        privileges: excess(D2),
        risk: {
          accepted: true,
          accepted_at: '2026-12-01T09:00:00Z',
          accepted_by: 'admin',
          digest: D1,
          current: false,
        },
      }),
    );
    expect(await screen.findByTestId('sto-accept-old')).toBeInTheDocument();
    expect(screen.getByTestId('sto-accept')).toBeInTheDocument();
    expect(screen.getByTestId('sto-withdraw')).toBeInTheDocument();
  });

  it('unknown: the warning mark "could not be read", check runs a fresh check', async () => {
    const calls = mockFetch(
      routes({}, (m, url) =>
        m === 'POST' && url === '/api/infra/storage/12/privileges/check'
          ? { status: 200, body: src() }
          : undefined,
      ),
    );
    await renderCard(src({ privileges: priv({ state: 'unknown', method: 'none', notes: [] }) }));
    expect(await screen.findByTestId('sto-mark')).toHaveAttribute(
      'data-mark',
      'privileges_unknown',
    );
    fireEvent.click(screen.getByTestId('sto-check'));
    await waitFor(() =>
      expect(sent(calls, '/api/infra/storage/12/privileges/check')).toHaveLength(1),
    );
    await waitFor(() => expect(screen.queryByTestId('sto-mark')).toBeNull());
  });

  it("set_max with a stored set: the list's limit is changed through PATCH /api/infra/sets/{id}, up to the ceiling", async () => {
    const calls = mockFetch(
      routes({}, (m, url) =>
        m === 'PATCH' && url === '/api/infra/sets/31'
          ? { status: 200, body: { id: 31 } }
          : undefined,
      ),
    );
    await renderCard();
    fireEvent.click(await screen.findByTestId('sto-cap-edit'));
    const dlg = await screen.findByTestId('sto-setmax-dialog');
    const input = within(dlg).getByTestId('sto-setmax-input') as HTMLInputElement;
    expect(input.value).toBe('4200');
    const save = within(dlg).getByTestId('sto-setmax-save') as HTMLButtonElement;
    fireEvent.change(input, { target: { value: '2001' } });
    expect(save.disabled).toBe(true);
    fireEvent.change(input, { target: { value: '2000' } });
    expect(save.disabled).toBe(false);
    fireEvent.click(save);
    await waitFor(() => expect(sent(calls, '/api/infra/sets/31', 'PATCH')).toHaveLength(1));
    expect(sent(calls, '/api/infra/sets/31', 'PATCH')[0].body).toEqual({ max_instances: 2000 });
    await waitFor(() => expect(screen.queryByTestId('sto-setmax-dialog')).toBeNull());
  });

  it('query_rows: the list is incomplete; the rows setting is named; no per-set edit', async () => {
    mockFetch(routes({}));
    await renderCard(
      src({
        capped: [
          {
            set: 'luns',
            set_id: 32,
            limit: 'query_rows',
            matching: null,
            max_instances: 5000,
            ceiling: 5000,
            setting: 'infra_query_max_rows',
          },
        ],
      }),
    );
    const cap = await screen.findByTestId('sto-cap');
    expect(cap).toHaveTextContent(
      'LUNs: the array answered more rows than the limit of 5,000 rows per query',
    );
    expect(within(cap).getByTestId('sto-cap-setting')).toHaveAttribute(
      'href',
      '/settings?tab=features#infra-limit-infra_query_max_rows',
    );
    expect(within(cap).queryByTestId('sto-cap-edit')).toBeNull();
  });

  it('viewers: no check / accept / withdraw', async () => {
    mockFetch(routes({ role: 'viewer' }));
    await renderCard(src({ privileges: excess() }));
    await waitForAuth('viewer'); // absent controls below mean "viewer", not "loading"
    await screen.findByTestId('sto-card');
    await new Promise((r) => setTimeout(r, 30));
    expect(screen.queryByTestId('sto-check')).toBeNull();
    expect(screen.queryByTestId('sto-accept')).toBeNull();
    expect(screen.queryByTestId('sto-withdraw')).toBeNull();
    // the cap is explained, but viewers get no edit and no settings link
    const cap = screen.getByTestId('sto-cap');
    expect(within(cap).queryByTestId('sto-cap-edit')).toBeNull();
    expect(within(cap).queryByTestId('sto-cap-setting')).toBeNull();
    expect(cap).toHaveTextContent('an administrator can change it');
  });

  it('Hebrew at phone width: the card in Hebrew, version isolated as LTR', async () => {
    stubViewport(390);
    await i18n.changeLanguage('he');
    mockFetch(routes({ lang: 'he' }));
    await renderCard(src({ privileges: excess() }));
    const card = await screen.findByTestId('sto-card');
    expect(screen.getByText('ONTAP של NetApp')).toBeInTheDocument();
    expect(within(card).getByTestId('sto-version')).toHaveAttribute('dir', 'ltr');
    expect(within(card).getByTestId('sto-cap')).toHaveTextContent('המגבלה של הרשימה עצמה היא 500');
    expect(within(card).getByTestId('sto-accept')).toHaveTextContent('לאשר את הסיכון');
  });
});
