// [infra-S4] S4-F2: the failover cluster card, contract-mocked (api.md § [infra-S4] `ClusterSource`,
// node order / unlink / nodes confirm): facts, "collected via node X" and the failed-via line, node
// states / collecting / privilege state, node failures with times, the order editor (buttons,
// Alt+arrows, drag) sending the permutation, unlink behind a confirm, new nodes → confirm body,
// viewers without actions, OFF → no request; he / en, phone.
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import i18n from '../../../i18n';
import type { ClusterNodeItem, ClusterSource } from '../../../api/infraClusters';
import { adminUser, mockFetch, type Call } from '../../../test/v13';
import { DashWrap, stubViewport, viewerUser } from '../../../test/dash';
import { FailoverClusterCards } from './ClusterCard';
import { moveItem, orderedMembers } from './NodeOrder';
import { AuthResolved, waitForAuth } from '../testAuth';

const node = (x: Partial<ClusterNodeItem> & { name: string }): ClusterNodeItem => ({
  state: 'up',
  device_id: null,
  match: null,
  ambiguous: false,
  proposed: 'existing',
  collecting: true,
  privilege_state: 'read_only',
  os_version: '10.0.20348',
  ...x,
});
const src = (x: Partial<ClusterSource> = {}): ClusterSource => ({
  binding_id: 31,
  device_id: 90,
  device_name: 'cl1',
  cluster: {
    name: 'CL1',
    fqdn: 'cl1.example.test',
    functional_level: 11,
    quorum_type: 'NodeAndFileShareMajority',
  },
  version_status: 'supported',
  support: null,
  nodes: [
    node({ name: 'NODE1', device_id: 21 }),
    node({ name: 'NODE2', device_id: 22, state: 'paused' }),
    node({
      name: 'NODE3',
      device_id: 23,
      state: 'down',
      collecting: false,
      privilege_state: 'excess',
    }),
    node({
      name: 'NODE4',
      device_id: null,
      proposed: 'create',
      collecting: null,
      privilege_state: null,
    }),
  ],
  node_order: [22, 21, 23],
  collection_device: { id: 22, name: 'NODE2' },
  node_failures: [
    { device_id: 23, at: '2026-12-04T09:00:00Z', step: 'connect', class: 'unreachable' },
  ],
  new_nodes: 1,
  evicted_with_device: 0,
  stale: false,
  collection: {
    device_id: 90,
    source: 'winrm',
    state: 'ok',
    last_success_at: '2026-12-04T09:05:00Z',
    last_attempt_at: '2026-12-04T09:05:00Z',
    error_step: null,
    error_class: null,
    error: null,
    backoff_until: null,
    credential: null,
    via_device_id: 22,
    via_device_name: 'NODE2',
  },
  ...x,
});

type Over = (
  m: string,
  url: string,
  body: unknown,
) => { status: number; body?: unknown } | undefined;
function setup(
  o: { on?: boolean; viewer?: boolean; lang?: 'en' | 'he'; source?: ClusterSource } = {},
  over?: Over,
) {
  const s = o.source ?? src();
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
        body: { default_language: o.lang ?? 'en', features: { infra_servers: o.on ?? true } },
      };
    if (url === '/api/infra/clusters') return { status: 200, body: { items: [s] } };
    if (url === '/api/infra/clusters/31' && m === 'GET') return { status: 200, body: s };
    if (url === '/api/infra/clusters/31/node-order' && m === 'PUT')
      return {
        status: 200,
        body: { ...s, node_order: (body as { device_ids: number[] }).device_ids },
      };
    if (url === '/api/infra/clusters/31/nodes/23/unlink' && m === 'POST')
      return { status: 200, body: { ...s, nodes: s.nodes.filter((n) => n.device_id !== 23) } };
    if (url === '/api/infra/clusters/31/nodes/preview')
      return {
        status: 200,
        body: {
          items: [
            node({ name: 'NODE1', device_id: 21 }),
            node({
              name: 'NODE4',
              proposed: 'create',
              match: { device_id: 44, device_name: 'node4', by: 'dns' },
            }),
            node({
              name: 'NODE5',
              proposed: 'create',
              ambiguous: true,
              match: { device_id: 45, device_name: 'node5-a', by: 'name' },
            }),
          ],
        },
      };
    if (url === '/api/infra/clusters/31/nodes/confirm' && m === 'POST')
      return {
        status: 200,
        body: { created: 1, linked: 1, skipped: 0, source: { ...s, new_nodes: 0 } },
      };
    if (url.startsWith('/api/tree'))
      return {
        status: 200,
        body: { groups: [{ id: 3, name: 'Nodes', children: [], devices: [] }], ungrouped: [] },
      };
    return undefined;
  });
}
const show = async () => {
  const r = render(
    <DashWrap>
      <FailoverClusterCards deviceId={90} />
      <AuthResolved />
    </DashWrap>,
  );
  // admin controls appear once the session is known (see ../testAuth.tsx)
  await waitForAuth();
  return r;
};
const ids = () => screen.getAllByTestId('cluster-order-item').map((x) => Number(x.dataset.id));
const nodeRow = (n: string) =>
  screen.getAllByTestId('cluster-card-node').find((r) => r.dataset.name === n)!;
const put = (calls: Call[]) =>
  calls.filter((c) => c.method === 'PUT' && c.url.endsWith('/node-order'));

beforeEach(async () => {
  stubViewport(1280);
  await i18n.changeLanguage('en');
});
afterEach(async () => {
  vi.unstubAllGlobals();
  await i18n.changeLanguage('en');
});

describe('[infra-S4] S4-F2 pure', () => {
  it('stored order first, other members after by name; moves', () => {
    const m = [
      { id: 21, name: 'NODE1' },
      { id: 22, name: 'NODE2' },
      { id: 24, name: 'A-NEW' },
    ];
    expect(orderedMembers([22, 99, 21], m).map((x) => x.id)).toEqual([22, 21, 24]);
    expect(moveItem([1, 2, 3], 0, 2)).toEqual([2, 3, 1]);
    expect(moveItem([1, 2, 3], 0, 5)).toEqual([1, 2, 3]);
  });
});

describe('[infra-S4] S4-F2 cluster card', () => {
  it('OFF: no card, no request', async () => {
    const calls = setup({ on: false });
    await show();
    await waitFor(() =>
      expect(calls.some((c) => c.url.startsWith('/api/settings/public'))).toBe(true),
    );
    await act(async () => {});
    expect(screen.queryByTestId('cluster-card')).toBeNull();
    expect(calls.some((c) => c.url.startsWith('/api/infra/clusters'))).toBe(false);
  });

  it('facts, via node, node states / collecting / privilege, failures with time, new nodes', async () => {
    setup();
    await show();
    const card = await screen.findByTestId('cluster-card');
    expect(within(card).getByTestId('cluster-facts')).toHaveTextContent('cl1.example.test');
    expect(within(card).getByTestId('cluster-quorum')).toHaveTextContent(
      'NodeAndFileShareMajority',
    );
    expect(within(card).getByTestId('cluster-collection')).toHaveTextContent(
      'Collected via node NODE2',
    );
    expect(within(nodeRow('NODE2')).getByTestId('cluster-node-state')).toHaveAttribute(
      'data-state',
      'paused',
    );
    expect(within(nodeRow('NODE3')).getByTestId('cluster-node-collecting')).toHaveTextContent(
      'cannot collect now',
    );
    expect(within(nodeRow('NODE3')).getByTestId('cluster-node-priv')).toHaveAttribute(
      'data-state',
      'excess',
    );
    expect(within(nodeRow('NODE4')).getByTestId('cluster-node-not-device')).toBeInTheDocument();
    expect(within(card).getByTestId('cluster-failure')).toHaveTextContent(
      'NODE3 — failed at “connect” (unreachable)',
    );
    expect(within(card).getByTestId('cluster-new-nodes')).toHaveTextContent(
      'One node of the cluster is not set up as a device yet.',
    );
  });

  it('failed via node: the line names the node and the reason', async () => {
    setup({
      source: src({
        collection: {
          ...src().collection!,
          state: 'failed',
          error: 'node2: authentication failed (paused 1 h); node1: unreachable',
        },
      }),
    });
    await show();
    const line = await screen.findByTestId('cluster-collection');
    expect(line).toHaveAttribute('data-state', 'failed');
    expect(line).toHaveTextContent(
      'Collection through node NODE2 failed: node2: authentication failed',
    );
  });

  it('order editor: buttons, Alt+arrows and drag build the permutation that is sent', async () => {
    const calls = setup();
    await show();
    await screen.findByTestId('cluster-node-order');
    expect(ids()).toEqual([22, 21, 23]);
    const save = screen.getByTestId('cluster-order-save') as HTMLButtonElement;
    expect(save.disabled).toBe(true);
    fireEvent.click(
      within(screen.getAllByTestId('cluster-order-item')[2]).getByTestId('cluster-order-up'),
    );
    expect(ids()).toEqual([22, 23, 21]);
    fireEvent.keyDown(screen.getAllByTestId('cluster-order-item')[0], {
      key: 'ArrowDown',
      altKey: true,
    });
    expect(ids()).toEqual([23, 22, 21]);
    const items = screen.getAllByTestId('cluster-order-item');
    fireEvent.dragStart(items[2]);
    fireEvent.dragOver(items[0]);
    fireEvent.drop(items[0]);
    expect(ids()).toEqual([21, 23, 22]);
    fireEvent.click(save);
    await waitFor(() => expect(put(calls)).toHaveLength(1));
    expect(put(calls)[0].body).toEqual({ device_ids: [21, 23, 22] });
    await waitFor(() =>
      expect((screen.getByTestId('cluster-order-save') as HTMLButtonElement).disabled).toBe(true),
    );
    expect(ids()).toEqual([21, 23, 22]);
  });

  it('unlink asks first; then only the membership goes', async () => {
    const calls = setup();
    await show();
    await screen.findByTestId('cluster-card');
    fireEvent.click(within(nodeRow('NODE3')).getByTestId('cluster-node-unlink'));
    expect(calls.some((c) => c.url.endsWith('/unlink'))).toBe(false);
    const dlg = await screen.findByRole('dialog');
    expect(dlg).toHaveTextContent('Only the membership is removed');
    fireEvent.click(within(dlg).getByRole('button', { name: 'Unlink…' }));
    await waitFor(() =>
      expect(
        calls.some(
          (c) => c.method === 'POST' && c.url === '/api/infra/clusters/31/nodes/23/unlink',
        ),
      ).toBe(true),
    );
  });

  it('new nodes: the preview, ambiguous not linkable, the confirm body', async () => {
    const calls = setup();
    await show();
    fireEvent.click(await screen.findByTestId('cluster-nodes-open'));
    const dlg = await screen.findByTestId('cluster-nodes-dialog');
    const rows = await within(dlg).findAllByTestId('cluster-confirm-node');
    const n5 = rows.find((r) => r.dataset.name === 'NODE5')!;
    expect(within(n5).queryByRole('option', { name: 'Link to the existing device' })).toBeNull();
    const n4 = rows.find((r) => r.dataset.name === 'NODE4')!;
    fireEvent.change(within(n4).getByTestId('cluster-node-action'), { target: { value: 'link' } });
    await waitFor(() =>
      expect(
        within(within(dlg).getByTestId('cluster-nodes-group')).getByRole('option', {
          name: /Nodes/,
        }),
      ).toBeInTheDocument(),
    );
    fireEvent.change(within(within(dlg).getByTestId('cluster-nodes-group')).getByRole('combobox'), {
      target: { value: '3' },
    });
    fireEvent.click(within(dlg).getByTestId('cluster-nodes-confirm'));
    await waitFor(() => expect(calls.some((c) => c.url.endsWith('/nodes/confirm'))).toBe(true));
    expect(calls.find((c) => c.url.endsWith('/nodes/confirm'))!.body).toEqual({
      group_id: 3,
      templates: ['windows_server'],
      overrides: { NODE4: 'link' },
    });
  });

  it('viewer: the card, no actions', async () => {
    setup({ viewer: true });
    await show();
    await waitForAuth('viewer'); // absent controls below mean "viewer", not "loading"
    await screen.findByTestId('cluster-card');
    await act(async () => {});
    expect(screen.queryByTestId('cluster-node-unlink')).toBeNull();
    expect(screen.queryByTestId('cluster-nodes-open')).toBeNull();
    expect(screen.queryByTestId('cluster-order-save')).toBeNull();
    expect(screen.getAllByTestId('cluster-order-item')[0]).not.toHaveAttribute('draggable', 'true');
  });

  it('Hebrew at phone width', async () => {
    stubViewport(390);
    setup({ lang: 'he' });
    await show();
    await waitFor(() => expect(i18n.language).toBe('he'));
    const card = await screen.findByTestId('cluster-card');
    expect(within(card).getByTestId('cluster-collection')).toHaveTextContent(
      'נאסף דרך הצומת NODE2',
    );
    expect(within(card).getByTestId('cluster-node-order')).toHaveTextContent('סדר האיסוף');
  });
});
