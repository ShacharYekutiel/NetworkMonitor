// [infra-S4] S4-F3: a cluster node's server page lines, contract-mocked (`WinrmHost.cluster_member`,
// 6e3d396; `ClusterSource.nodes[].collecting`): the strip "Member of cluster X — collecting: yes /
// no" linking to the cluster device; the banner only for a cluster node with no cluster binding yet
// (both values null), never otherwise; its flow (new cluster device → the bind dialog with the
// cluster template and this server as seed); viewers without the action; he / en, phone.
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import i18n from '../../../i18n';
import type { WinrmHost } from '../../../api/infraServers';
import { adminUser, mockFetch, type Call } from '../../../test/v13';
import { DashWrap, stubViewport, viewerUser } from '../../../test/dash';
import { ClusterMemberStrip, SetupClusterBanner } from './ClusterMember';

const host = (cm: WinrmHost['cluster_member']): WinrmHost =>
  ({
    device_id: 21,
    device_name: 'node1',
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
    cluster_member: cm,
    stale: false,
    collection: null,
  }) as unknown as WinrmHost;

function setup(
  o: { viewer?: boolean; lang?: 'en' | 'he'; collecting?: boolean; fact?: boolean | null } = {},
) {
  return mockFetch((m, url, body) => {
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
        body: { default_language: o.lang ?? 'en', features: { infra_servers: true } },
      };
    if (url.startsWith('/api/devices/21/bindings'))
      return {
        status: 200,
        body: {
          items: [
            {
              id: 5,
              device_id: 21,
              template_id: 'windows_server',
              detected_facts:
                o.fact === undefined || o.fact === null ? {} : { cluster_member: o.fact },
            },
          ],
        },
      };
    if (url === '/api/infra/clusters')
      return {
        status: 200,
        body: {
          items: [
            {
              binding_id: 31,
              device_id: 90,
              device_name: 'cl1',
              cluster: { name: 'CL1', fqdn: null, functional_level: null, quorum_type: null },
              nodes: [
                {
                  name: 'NODE1',
                  state: 'up',
                  device_id: 21,
                  match: null,
                  ambiguous: false,
                  proposed: 'existing',
                  collecting: o.collecting ?? true,
                  privilege_state: 'read_only',
                  os_version: null,
                },
              ],
              node_order: [21],
              collection_device: { id: 21, name: 'NODE1' },
              node_failures: [],
              new_nodes: 0,
              evicted_with_device: 0,
              stale: false,
              collection: null,
            },
          ],
        },
      };
    if (m === 'DELETE' && url === '/api/devices/95') return { status: 204 };
    if (m === 'POST' && url === '/api/devices')
      return { status: 201, body: { id: 95, ...(body as object) } };
    if (url.startsWith('/api/infra/servers?'))
      return {
        status: 200,
        body: { items: [host({ cluster_device_id: null, cluster_name: null })], next_cursor: null },
      };
    if (url.startsWith('/api/device-templates/windows_failover_cluster'))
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
    if (m === 'POST' && url === '/api/devices/95/bindings')
      return {
        status: 422,
        body: { error: { code: 'seed_not_cluster_node', message: 'x', details: null } },
      };
    if (url.startsWith('/api/tree'))
      return {
        status: 200,
        body: { groups: [{ id: 3, name: 'Clusters', children: [], devices: [] }], ungrouped: [] },
      };
    return undefined;
  });
}
const show = (h: WinrmHost) =>
  render(
    <DashWrap>
      <ClusterMemberStrip host={h} />
      <SetupClusterBanner host={h} />
    </DashWrap>,
  );

beforeEach(async () => {
  stubViewport(1280);
  await i18n.changeLanguage('en');
});
afterEach(async () => {
  vi.unstubAllGlobals();
  await i18n.changeLanguage('en');
});

describe('[infra-S4] S4-F3 node strip and banner', () => {
  it('member of a set-up cluster: the strip with the link and "collecting: yes"; no banner', async () => {
    setup();
    show(host({ cluster_device_id: 90, cluster_name: 'CL1' }));
    const strip = await screen.findByTestId('cluster-member-strip');
    expect(within(strip).getByRole('link', { name: 'CL1' })).toHaveAttribute('href', '/devices/90');
    expect(await within(strip).findByTestId('cluster-member-collecting')).toHaveTextContent(
      'collecting for the cluster: yes · serves the cluster now',
    );
    expect(screen.queryByTestId('cluster-setup-banner')).toBeNull();
  });

  it('collecting: no', async () => {
    setup({ collecting: false });
    show(host({ cluster_device_id: 90, cluster_name: 'CL1' }));
    expect(await screen.findByTestId('cluster-member-collecting')).toHaveAttribute(
      'data-collecting',
      'false',
    );
  });

  it('not a known cluster node: neither strip nor banner, no cluster request', async () => {
    const calls = setup();
    show(host(null));
    await waitFor(() => expect(calls.some((c) => c.url.startsWith('/api/auth/me'))).toBe(true));
    expect(screen.queryByTestId('cluster-member-strip')).toBeNull();
    expect(screen.queryByTestId('cluster-setup-banner')).toBeNull();
    expect(calls.some((c: Call) => c.url.startsWith('/api/infra/clusters'))).toBe(false);
  });

  it('in a cluster, not set up: the banner → a new cluster device → the bind dialog with this seed', async () => {
    const calls = setup();
    show(host({ cluster_device_id: null, cluster_name: null }));
    expect(screen.getByTestId('cluster-setup-banner')).toHaveTextContent(
      'Its cluster is not monitored yet.',
    );
    fireEvent.click(await screen.findByTestId('cluster-setup-open'));
    const dlg = await screen.findByTestId('cluster-setup-dialog');
    fireEvent.change(within(dlg).getByTestId('cluster-setup-name'), { target: { value: 'CL1' } });
    fireEvent.change(within(dlg).getByTestId('cluster-setup-host'), {
      target: { value: 'cl1.example.test' },
    });
    await waitFor(() =>
      expect(
        within(within(dlg).getByTestId('cluster-setup-group')).getByRole('option', {
          name: /Clusters/,
        }),
      ).toBeInTheDocument(),
    );
    fireEvent.change(within(within(dlg).getByTestId('cluster-setup-group')).getByRole('combobox'), {
      target: { value: '3' },
    });
    fireEvent.click(within(dlg).getByTestId('cluster-setup-next'));
    const bind = await screen.findByTestId('bind-dialog');
    expect(calls.find((c) => c.method === 'POST' && c.url === '/api/devices')!.body).toEqual({
      name: 'CL1',
      host: 'cl1.example.test',
      group_id: 3,
      infra_kind: 'service',
    });
    await waitFor(() =>
      expect(within(bind).getByTestId('bind-template')).toHaveValue('windows_failover_cluster'),
    );
    const seed = (await within(bind).findByTestId('cluster-seed-select')) as HTMLSelectElement;
    await waitFor(() => expect(seed.value).toBe('21'));
    const run = within(bind).getByTestId('bind-preview-run') as HTMLButtonElement;
    await waitFor(() => expect(run.disabled).toBe(false));
    fireEvent.click(run);
    await waitFor(() => expect(calls.some((c) => c.url === '/api/devices/95/bindings')).toBe(true));
    expect(
      (calls.find((c) => c.url === '/api/devices/95/bindings')!.body as { cluster: unknown })
        .cluster,
    ).toEqual({
      seed_device_id: 21,
    });
  });

  async function toBindDialog(calls: Call[]) {
    show(host({ cluster_device_id: null, cluster_name: null }));
    fireEvent.click(await screen.findByTestId('cluster-setup-open'));
    const dlg = await screen.findByTestId('cluster-setup-dialog');
    fireEvent.change(within(dlg).getByTestId('cluster-setup-name'), { target: { value: 'CL1' } });
    fireEvent.change(within(dlg).getByTestId('cluster-setup-host'), {
      target: { value: 'cl1.example.test' },
    });
    await waitFor(() =>
      expect(
        within(within(dlg).getByTestId('cluster-setup-group')).getByRole('option', {
          name: /Clusters/,
        }),
      ).toBeInTheDocument(),
    );
    fireEvent.change(within(within(dlg).getByTestId('cluster-setup-group')).getByRole('combobox'), {
      target: { value: '3' },
    });
    fireEvent.click(within(dlg).getByTestId('cluster-setup-next'));
    const bind = await screen.findByTestId('bind-dialog');
    expect(calls.some((c) => c.method === 'POST' && c.url === '/api/devices')).toBe(true);
    return bind;
  }

  it('closed without applying after creating the device: delete (the default) deletes it', async () => {
    const calls = setup();
    const bind = await toBindDialog(calls);
    fireEvent.click(within(bind).getByRole('button', { name: 'Cancel' }));
    const left = await screen.findByTestId('cluster-setup-left');
    expect(left).toHaveTextContent('The device “CL1” was created for the cluster');
    const del = within(left).getByTestId('cluster-setup-delete');
    expect(del).toHaveFocus();
    fireEvent.click(del);
    await waitFor(() =>
      expect(calls.some((c) => c.method === 'DELETE' && c.url === '/api/devices/95')).toBe(true),
    );
    await waitFor(() => expect(screen.queryByTestId('cluster-setup-left')).toBeNull());
  });

  it('closed without applying: keeping the device is allowed (no delete)', async () => {
    const calls = setup();
    const bind = await toBindDialog(calls);
    fireEvent.click(within(bind).getByRole('button', { name: 'Cancel' }));
    fireEvent.click(
      within(await screen.findByTestId('cluster-setup-left')).getByTestId('cluster-setup-keep'),
    );
    await waitFor(() => expect(screen.queryByTestId('cluster-setup-left')).toBeNull());
    expect(calls.some((c) => c.method === 'DELETE')).toBe(false);
  });

  it('the fact (detected_facts.cluster_member === true) alone shows the banner', async () => {
    setup({ fact: true });
    show(host(null));
    expect(await screen.findByTestId('cluster-setup-banner')).toBeInTheDocument();
  });

  it('fact true but a cluster binding already binds the server: no banner', async () => {
    setup({ fact: true });
    show(host({ cluster_device_id: 90, cluster_name: 'CL1' }));
    await screen.findByTestId('cluster-member-strip');
    await new Promise((r) => setTimeout(r, 30));
    expect(screen.queryByTestId('cluster-setup-banner')).toBeNull();
  });

  it('fact false or absent, no host signal: no banner', async () => {
    for (const fact of [false, null]) {
      const calls = setup({ fact });
      const { unmount } = show(host(null));
      await waitFor(() =>
        expect(calls.some((c) => c.url.startsWith('/api/devices/21/bindings'))).toBe(true),
      );
      await new Promise((r) => setTimeout(r, 30));
      expect(screen.queryByTestId('cluster-setup-banner')).toBeNull();
      unmount();
      vi.unstubAllGlobals();
    }
  });

  it('viewer: the banner text, no action', async () => {
    setup({ viewer: true });
    show(host({ cluster_device_id: null, cluster_name: null }));
    expect(await screen.findByTestId('cluster-setup-banner')).toBeInTheDocument();
    await waitFor(() => expect(screen.queryByTestId('cluster-setup-open')).toBeNull());
  });

  it('Hebrew at phone width', async () => {
    stubViewport(390);
    setup({ lang: 'he' });
    show(host({ cluster_device_id: 90, cluster_name: 'CL1' }));
    await waitFor(() => expect(i18n.language).toBe('he'));
    expect(await screen.findByTestId('cluster-member-strip')).toHaveTextContent('חבר באשכול');
  });
});
