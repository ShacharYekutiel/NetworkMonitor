// [infra-S4] S4-F1: the bind dialog's `cluster` block, contract-mocked (api.md § [infra-S4] bind body
// `cluster: {seed_device_id, nodes?}`, `BindingPreview.cluster`): the seed picker before the dry
// run, `seed_not_cluster_node` said at the picker, the node preview (state, match, ambiguous never
// linkable, existing not offered), the body shape with the group, the `windows_server` template and
// only changed overrides, "confirm later" → `nodes: null`; he / en, phone.
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import i18n from '../../../i18n';
import type { BindingPreview } from '../../../api/infra';
import type { ClusterNodeItem, ClusterPreview } from '../../../api/infraClusters';
import { adminUser, mockFetch, type Call } from '../../../test/v13';
import { DashWrap, stubViewport } from '../../../test/dash';
import { BindingsTab } from './BindingsTab';
import { clusterBindBody, clusterNodeActions, initialClusterChoice } from './ClusterBindBlock';

const node = (x: Partial<ClusterNodeItem> & { name: string }): ClusterNodeItem => ({
  state: 'up',
  device_id: null,
  match: null,
  ambiguous: false,
  proposed: 'create',
  collecting: null,
  privilege_state: null,
  os_version: '10.0.20348',
  ...x,
});
const NODES: ClusterNodeItem[] = [
  node({ name: 'NODE1', device_id: 21, proposed: 'existing' }),
  node({
    name: 'NODE2',
    match: { device_id: 22, device_name: 'node2', by: 'dns' },
    proposed: 'link',
  }),
  node({
    name: 'NODE3',
    state: 'paused',
    match: { device_id: 23, device_name: 'node3-a', by: 'name' },
    ambiguous: true,
  }),
  node({ name: 'NODE4', state: 'down' }),
];
const clPreview = (x: Partial<ClusterPreview> = {}): ClusterPreview => ({
  about: {
    name: 'CL1',
    fqdn: 'cl1.example.test',
    functional_level: 11,
    quorum_type: 'NodeAndFileShareMajority',
    os_version: '10.0.20348',
    node_count: 4,
  },
  about_error: null,
  seed_device_id: 21,
  nodes: NODES,
  counts: { roles: { rows: 3, with_sensor: 3, capped: false, cap: null } },
  ...x,
});
const preview = (c: ClusterPreview | null): BindingPreview => ({
  template_id: 'windows_failover_cluster',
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
  cluster: c,
});
const SERVERS = [21, 22].map((id) => ({
  device_id: id,
  device_name: `node${id - 20}`,
  os: { caption: null, version: null, product_type: 3 },
  version_status: null,
  support: null,
  account_kind: 'domain',
  privileges: {
    state: 'read_only',
    method: 'check_access',
    excess: [],
    digest: null,
    checked_at: null,
    blocking: false,
    message_l10n: null,
    notes: [],
  },
  risk: { accepted: false, accepted_at: null, accepted_by: null, digest: null, current: false },
  cluster_member:
    id === 21
      ? { cluster_device_id: 90, cluster_name: 'CL1' }
      : { cluster_device_id: null, cluster_name: null },
  stale: false,
  collection: null,
}));

type Over = (
  m: string,
  url: string,
  body: unknown,
) => { status: number; body?: unknown } | undefined;
function setup(o: { lang?: 'en' | 'he'; cluster?: ClusterPreview | null } = {}, over?: Over) {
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
    if (url.startsWith('/api/infra/servers?'))
      return { status: 200, body: { items: SERVERS, next_cursor: null } };
    if (url.startsWith('/api/devices/90/bindings') && m === 'GET')
      return { status: 200, body: { items: [] } };
    if (url === '/api/device-templates/windows_failover_cluster')
      return {
        status: 200,
        body: {
          id: 'windows_failover_cluster',
          name: 'Failover cluster',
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
        body: { items: [{ id: 'windows_failover_cluster', name: 'Failover cluster', schema: 2 }] },
      };
    if (m === 'POST' && url === '/api/devices/90/bindings')
      return (body as { dry_run: boolean }).dry_run
        ? { status: 200, body: preview(o.cluster === undefined ? clPreview() : o.cluster) }
        : { status: 201, body: { id: 1 } };
    if (url.startsWith('/api/tree'))
      return {
        status: 200,
        body: {
          groups: [{ id: 3, name: 'Cluster nodes', children: [], devices: [] }],
          ungrouped: [],
        },
      };
    return undefined;
  });
}
const show = () =>
  render(
    <DashWrap>
      <BindingsTab deviceId={90} />
    </DashWrap>,
  );
const posts = (calls: Call[], dry: boolean) =>
  calls.filter(
    (c) =>
      c.method === 'POST' &&
      c.url === '/api/devices/90/bindings' &&
      (c.body as { dry_run: boolean }).dry_run === dry,
  );
async function openWithSeed(seed = '21') {
  fireEvent.click(await screen.findByTestId('bind-open'));
  const dlg = await screen.findByTestId('bind-dialog');
  const sel = within(dlg).getByTestId('bind-template') as HTMLSelectElement;
  await waitFor(() => expect(sel.options.length).toBe(2));
  fireEvent.change(sel, { target: { value: 'windows_failover_cluster' } });
  const seedSel = (await within(dlg).findByTestId('cluster-seed-select')) as HTMLSelectElement;
  await waitFor(() => expect(seedSel.options.length).toBe(3));
  const run = within(dlg).getByTestId('bind-preview-run') as HTMLButtonElement;
  expect(run.disabled).toBe(true);
  fireEvent.change(seedSel, { target: { value: seed } });
  await waitFor(() => expect(run.disabled).toBe(false));
  return dlg;
}

beforeEach(async () => {
  stubViewport(1280);
  await i18n.changeLanguage('en');
});
afterEach(async () => {
  vi.unstubAllGlobals();
  await i18n.changeLanguage('en');
});

describe('[infra-S4] S4-F1 pure', () => {
  it('actions: existing none, ambiguous never link', () => {
    expect(clusterNodeActions(NODES[0])).toEqual([]);
    expect(clusterNodeActions(NODES[1])).toEqual(['link', 'create', 'skip']);
    expect(clusterNodeActions(NODES[2])).toEqual(['create', 'skip']);
  });
  it('body: seed only for the dry run; nodes with group, template and changed overrides; later → null', () => {
    const c = {
      ...initialClusterChoice(21),
      groupId: 3,
      overrides: { NODE2: 'skip' as const, NODE3: 'link' as const, NODE4: 'create' as const },
    };
    expect(clusterBindBody(c, null)).toEqual({ seed_device_id: 21 });
    expect(clusterBindBody(c, clPreview())).toEqual({
      seed_device_id: 21,
      nodes: { group_id: 3, templates: ['windows_server'], overrides: { NODE2: 'skip' } },
    });
    expect(clusterBindBody({ ...c, serverTemplate: false, overrides: {} }, clPreview())).toEqual({
      seed_device_id: 21,
      nodes: { group_id: 3 },
    });
    expect(clusterBindBody({ ...c, nodesNow: false }, clPreview())).toEqual({
      seed_device_id: 21,
      nodes: null,
    });
  });
});

describe('[infra-S4] S4-F1 bind dialog', () => {
  it('seed candidates: asked members first; the cluster name, or "in a cluster, not set up yet"', async () => {
    const calls = setup();
    show();
    const dlg = await openWithSeed();
    const q = calls.find((c) => c.url.startsWith('/api/infra/servers?'))!;
    expect(new URL(q.url, 'http://x').searchParams.get('sort')).toBe('cluster_member');
    const opts = [
      ...(within(dlg).getByTestId('cluster-seed-select') as HTMLSelectElement).options,
    ].map((o) => o.textContent);
    expect(opts).toEqual([
      'Choose a server…',
      'node1 — in cluster CL1',
      'node2 — in a cluster, not set up yet',
    ]);
  });

  it('seed → dry run with `cluster.seed_device_id`; node preview; apply with the node choice', async () => {
    const calls = setup();
    show();
    const dlg = await openWithSeed();
    fireEvent.click(within(dlg).getByTestId('bind-preview-run'));
    const blk = await within(dlg).findByTestId('cluster-bind');
    expect((posts(calls, true)[0].body as { cluster: unknown }).cluster).toEqual({
      seed_device_id: 21,
    });
    expect(within(blk).getByTestId('cluster-bind-about')).toHaveTextContent('cl1.example.test');
    expect(within(blk).getByTestId('cluster-bind-about')).toHaveTextContent('4 nodes');
    const rows = within(blk).getAllByTestId('cluster-node');
    const row = (n: string) => rows.find((r) => r.dataset.name === n)!;
    expect(within(row('NODE1')).getByTestId('cluster-node-existing')).toBeInTheDocument();
    expect(within(row('NODE3')).getByTestId('cluster-node-ambiguous')).toBeInTheDocument();
    expect(
      within(within(row('NODE3')).getByTestId('cluster-node-action')).queryByRole('option', {
        name: 'Link to the existing device',
      }),
    ).toBeNull();
    expect(within(row('NODE3')).getByTestId('cluster-node-state')).toHaveAttribute(
      'data-state',
      'paused',
    );
    expect(within(row('NODE2')).getByTestId('cluster-node-action')).toHaveValue('link');
    fireEvent.change(within(row('NODE4')).getByTestId('cluster-node-action'), {
      target: { value: 'skip' },
    });
    const apply = within(dlg).getByTestId('bind-apply') as HTMLButtonElement;
    expect(apply.disabled).toBe(true); // a group is needed to set up the nodes now
    await waitFor(() =>
      expect(
        within(within(blk).getByTestId('cluster-nodes-group')).getByRole('option', {
          name: /Cluster nodes/,
        }),
      ).toBeInTheDocument(),
    );
    fireEvent.change(within(within(blk).getByTestId('cluster-nodes-group')).getByRole('combobox'), {
      target: { value: '3' },
    });
    fireEvent.click(apply);
    await waitFor(() => expect(posts(calls, false)).toHaveLength(1));
    expect(posts(calls, false)[0].body).toMatchObject({
      template_id: 'windows_failover_cluster',
      cluster: {
        seed_device_id: 21,
        nodes: { group_id: 3, templates: ['windows_server'], overrides: { NODE4: 'skip' } },
      },
    });
  });

  it('confirm later: `nodes: null`, no group needed', async () => {
    const calls = setup();
    show();
    const dlg = await openWithSeed();
    fireEvent.click(within(dlg).getByTestId('bind-preview-run'));
    const blk = await within(dlg).findByTestId('cluster-bind');
    fireEvent.click(within(blk).getByLabelText('Set up the node devices now'));
    expect(within(blk).getByTestId('cluster-nodes-later')).toBeInTheDocument();
    fireEvent.click(within(dlg).getByTestId('bind-apply'));
    await waitFor(() => expect(posts(calls, false)).toHaveLength(1));
    expect((posts(calls, false)[0].body as { cluster: unknown }).cluster).toEqual({
      seed_device_id: 21,
      nodes: null,
    });
  });

  it('seed_not_cluster_node: said at the seed picker, not as a raw error', async () => {
    setup({}, (m, url, body) =>
      m === 'POST' && url === '/api/devices/90/bindings' && (body as { dry_run: boolean }).dry_run
        ? {
            status: 422,
            body: {
              error: { code: 'seed_not_cluster_node', message: 'not a node', details: null },
            },
          }
        : undefined,
    );
    show();
    const dlg = await openWithSeed('22');
    fireEvent.click(within(dlg).getByTestId('bind-preview-run'));
    expect(await within(dlg).findByTestId('cluster-seed-error')).toHaveTextContent(
      'This server is not a member of a failover cluster',
    );
    expect(within(dlg).queryByText('not a node')).toBeNull();
  });

  it('nothing read: the reason (not_cluster_node)', async () => {
    setup({
      cluster: clPreview({
        about: null,
        nodes: [],
        about_error: { step: 'query', reason: 'not_cluster_node', message_l10n: null as never },
      }),
    });
    show();
    const dlg = await openWithSeed();
    fireEvent.click(within(dlg).getByTestId('bind-preview-run'));
    expect(await within(dlg).findByTestId('cluster-bind-about-error')).toHaveTextContent(
      'not a member of a failover cluster',
    );
  });

  it('Hebrew at phone width', async () => {
    stubViewport(390);
    setup({ lang: 'he' });
    show();
    await waitFor(() => expect(i18n.language).toBe('he'));
    const dlg = await openWithSeed();
    fireEvent.click(within(dlg).getByTestId('bind-preview-run'));
    const blk = await within(dlg).findByTestId('cluster-bind');
    expect(blk).toHaveTextContent('אשכול כשל');
    expect(blk).toHaveTextContent('מושהה');
    expect(within(blk).getAllByTestId('cluster-node')[0].querySelector('bdi')).toHaveAttribute(
      'dir',
      'ltr',
    );
  });
});
