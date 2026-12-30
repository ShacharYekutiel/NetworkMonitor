// [infra-S1] [infra-S2] [infra-S3] Cards follow the collection state live (QA defect on S2-F3):
// after "Accept the risk" the answer still says "blocked" (collection starts afterwards); the later
// `infra.collection` frame must make the card read its source again. Unit: each source's frame and
// the `config.changed` entities invalidate the card queries. Integration: the ONTAP cluster card
// leaves "Collection is blocked" on a simulated frame sequence (accept → infra.collection ok).
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { QueryClient } from '@tanstack/react-query';
import i18n from '../i18n';
import type { StorageSource } from '../api/infraStorage';
import type { WsMessage } from '../api/types';
import { adminUser, mockFetch } from '../test/v13';
import { DashWrap, stubViewport } from '../test/dash';
import { ClusterCard } from '../components/infra/storage/ClusterCard';
import { applyLiveMessage, InvalidationBatcher } from './liveCache';

const frame = (type: string, data: object) => ({ type, ts: '', data }) as unknown as WsMessage;
function keysOf(msg: WsMessage): string[] {
  const qc = new QueryClient();
  const spy = vi.spyOn(qc, 'invalidateQueries');
  const batch = new InvalidationBatcher(qc, 10_000);
  applyLiveMessage(qc, msg, batch);
  batch.flush();
  batch.dispose();
  return spy.mock.calls.map((c) => JSON.stringify(c[0]?.queryKey));
}
const coll = (source: string, state = 'ok') => ({
  device_id: 80,
  source,
  state,
  last_success_at: null,
  last_attempt_at: null,
  error_step: null,
  error_class: null,
  error: null,
  backoff_until: null,
  credential: null,
});

describe('infra.collection and config.changed → card queries', () => {
  it('storage_api → the storage cards', () => {
    expect(keysOf(frame('infra.collection', coll('storage_api')))).toEqual(['["infra","storage"]']);
  });
  it('vsphere → the vCenter cards (not the VM list)', () => {
    expect(keysOf(frame('infra.collection', coll('vsphere')))).toEqual([
      '["infra","vsphere","sources"]',
      '["infra","vsphere","source"]',
    ]);
  });
  it('winrm → the Windows host of that device, the servers list, the cluster cards', () => {
    expect(keysOf(frame('infra.collection', coll('winrm')))).toEqual([
      '["infra","servers","host",80]',
      '["infra","servers","list"]',
      '["infra","clusters"]',
    ]);
  });
  it('config.changed infra_cluster_source → the cluster cards', () => {
    expect(
      keysOf(
        frame('config.changed', { entity: 'infra_cluster_source', id: 31, action: 'updated' }),
      ),
    ).toEqual(['["infra","clusters"]', '["tree"]']);
  });
  it('another source → nothing', () => {
    expect(keysOf(frame('infra.collection', coll('db_query')))).toEqual([]);
  });
  it('config.changed infra_vsphere_source / infra_winrm_host', () => {
    expect(
      keysOf(
        frame('config.changed', { entity: 'infra_vsphere_source', id: 12, action: 'updated' }),
      ),
    ).toEqual(['["infra","vsphere"]', '["tree"]']);
    expect(
      keysOf(frame('config.changed', { entity: 'infra_winrm_host', id: 7, action: 'updated' })),
    ).toEqual(['["infra","servers","host",7]', '["infra","servers","list"]', '["tree"]']);
  });
});

const D1 = 'a'.repeat(64);
const source = (state: 'blocked' | 'ok', accepted: boolean): StorageSource =>
  ({
    binding_id: 12,
    device_id: 80,
    device_name: 'cluster1',
    vendor: 'netapp',
    cluster: { name: 'cluster1', uuid: 'u', version: '9.12.1' },
    version_status: 'supported',
    support: null,
    account: { scope: 'cluster', svm: null },
    privileges: {
      state: 'excess',
      method: 'ontap_role',
      excess: [{ privilege: 'role admin (predefined)', entities: [], more: 0 }],
      digest: D1,
      checked_at: '2026-12-04T08:00:00Z',
      blocking: true,
      message_l10n: { en: 'Can change.', he: 'יכול לשנות.' },
      notes: [],
    },
    risk: accepted
      ? {
          accepted: true,
          accepted_at: '2026-12-04T09:00:00Z',
          accepted_by: 'admin',
          digest: D1,
          current: true,
        }
      : { accepted: false, accepted_at: null, accepted_by: null, digest: null, current: false },
    counts: {},
    capped: [],
    stale: false,
    collection: coll('storage_api', state),
  }) as unknown as StorageSource;

beforeEach(async () => {
  stubViewport(1280);
  await i18n.changeLanguage('en');
});
afterEach(async () => {
  vi.unstubAllGlobals();
  await i18n.changeLanguage('en');
});

describe('[infra-S2] the cluster card follows the collection state live (QA defect)', () => {
  it('accept → still blocked in the answer → infra.collection ok → the blocked line goes', async () => {
    // the server: the accept answer still says blocked; collection then starts
    let current = source('blocked', false);
    mockFetch((m, url) => {
      if (url.startsWith('/api/setup/status'))
        return { status: 200, body: { setup_required: false } };
      if (url.startsWith('/api/auth/me')) return { status: 200, body: { user: adminUser } };
      if (url.startsWith('/api/settings/public'))
        return { status: 200, body: { default_language: 'en', features: { infra_storage: true } } };
      if (url === '/api/infra/storage/12/privileges/accept' && m === 'POST') {
        current = source('blocked', true);
        return { status: 200, body: current };
      }
      if (url === '/api/infra/storage/12' && m === 'GET') return { status: 200, body: current };
      if (url === '/api/infra/storage') return { status: 200, body: { items: [current] } };
      if (url.startsWith('/api/devices/80/bindings')) return { status: 200, body: { items: [] } };
      return undefined;
    });
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    render(
      <DashWrap qc={qc}>
        <ClusterCard initial={current} />
      </DashWrap>,
    );
    expect(await screen.findByTestId('sto-blocked')).toBeInTheDocument();
    fireEvent.click(screen.getByTestId('sto-accept'));
    const dlg = await screen.findByTestId('sto-accept-dialog');
    fireEvent.click(within(dlg).getByRole('checkbox'));
    fireEvent.click(within(dlg).getByTestId('sto-accept-do'));
    await waitFor(() => expect(screen.queryByTestId('sto-accept-dialog')).toBeNull());
    // the accept answer: accepted, still blocked
    expect(screen.getByTestId('sto-blocked')).toBeInTheDocument();
    // collection starts; the server sends the state change
    current = source('ok', true);
    const batch = new InvalidationBatcher(qc, 10_000);
    applyLiveMessage(qc, frame('infra.collection', coll('storage_api', 'ok')), batch);
    batch.flush();
    await waitFor(() => expect(screen.queryByTestId('sto-blocked')).toBeNull());
    batch.dispose();
  });
});
