// [infra-S4] S4-F4: the settings row `infra_cluster_node_retry_s` (while infrastructure is in use —
// [1.11 stage D] no area switch — and the server has the key) and the event list's node tag on `Cluster` vendor events
// (`vendor.subject`), nothing on other rows; he / en.
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { render, screen, waitFor, within } from '@testing-library/react';
import i18n from '../../../i18n';
import type { NmEvent, Settings } from '../../../api/types';
import { adminUser, authRoutes, mockFetch, Wrap, type Route } from '../../../test/v13';
import { DashWrap, dashRoutes } from '../../../test/dash';
import { EventsPage } from '../../../pages/EventsPage';
import { InfraFeatureSection } from '../settings/InfraFeatureSection';
import { clusterEventNode } from './VendorNodeTag';

const limitRow = (key: string) =>
  document.querySelector(`[data-limit="${key}"]`) as HTMLElement | null;
const ev = (id: number, message: string, vendor: object | null): NmEvent =>
  ({
    id,
    time: '2026-12-04T08:00:00Z',
    kind: 'infra_vendor_event',
    sensor_id: 70,
    device_id: 90,
    group_id: 1,
    sensor_name: 'Cluster events',
    device_name: 'cl1',
    old_status: null,
    new_status: 'warning',
    message,
    in_maintenance: false,
    vendor,
  }) as unknown as NmEvent;
const EVENTS = [
  ev(1, 'Cluster warning FailoverClustering on NODE2: Cluster resource "SQL IP" failed.', {
    channel: 'System',
    source: 'Microsoft-Windows-FailoverClustering',
    name: null,
    subject: 'NODE2',
    level: 'warning',
  }),
  ev(2, 'System error Disk on srv1: bad block.', {
    channel: 'System',
    source: 'Disk',
    name: null,
    subject: 'srv1',
    level: 'error',
  }),
];

beforeEach(async () => {
  await i18n.changeLanguage('en');
});
afterEach(async () => {
  vi.unstubAllGlobals();
  await i18n.changeLanguage('en');
});

describe('[infra-S4] S4-F4 settings row', () => {
  const show = (s: object) =>
    render(
      <DashWrap>
        <InfraFeatureSection settings={s as Settings} />
      </DashWrap>,
    );
  it('in use with the key: the row with its reason; an older server without it: none', () => {
    mockFetch(dashRoutes({}, () => undefined));
    const { unmount } = show({
      feature_infra_servers_enabled: true,
      infra_cluster_node_retry_s: 300,
    });
    expect(limitRow('infra_cluster_node_retry_s')).toHaveTextContent('Cluster node retry');
    expect(limitRow('infra_cluster_node_retry_s')).toHaveTextContent(
      'the next node in the order collects',
    );
    expect(within(limitRow('infra_cluster_node_retry_s')!).getByRole('spinbutton')).toHaveValue(
      300,
    );
    unmount();
    // [1.11 stage D] no area filter: the row shows whatever area put infrastructure in use
    const b = show({ feature_infra_storage_enabled: true, infra_cluster_node_retry_s: 300 });
    expect(limitRow('infra_cluster_node_retry_s')).not.toBeNull();
    b.unmount();
    show({ feature_infra_servers_enabled: true });
    expect(limitRow('infra_cluster_node_retry_s')).toBeNull();
  });
});

describe('[infra-S4] S4-F4 event list node', () => {
  it('pure: only Cluster vendor events with a subject', () => {
    expect(clusterEventNode(EVENTS[0])).toBe('NODE2');
    expect(clusterEventNode(EVENTS[1])).toBeNull();
    expect(clusterEventNode({ ...EVENTS[0], kind: 'status_change' } as NmEvent)).toBeNull();
    expect(clusterEventNode(ev(3, 'Cluster warning x', null))).toBeNull();
  });

  const routes =
    (lang: 'en' | 'he'): Route =>
    (m, url) => {
      if (url.startsWith('/api/auth/me'))
        return {
          status: 200,
          body: {
            user: { ...adminUser, language: lang },
          },
        };
      const a = authRoutes(m, url);
      if (a) return a;
      if (url.startsWith('/api/settings/public'))
        return { status: 200, body: { default_language: lang, features: { infra_servers: true } } };
      if (url.startsWith('/api/events'))
        return { status: 200, body: { items: EVENTS, total: 2, page: 1, page_size: 50 } };
      if (url.startsWith('/api/tree')) return { status: 200, body: { groups: [] } };
      return undefined;
    };

  it('the node tag on the Cluster event only (en / he)', async () => {
    for (const lang of ['en', 'he'] as const) {
      mockFetch(routes(lang));
      await i18n.changeLanguage(lang);
      const { unmount } = render(
        <Wrap auth>
          <EventsPage />
        </Wrap>,
      );
      await waitFor(() => expect(screen.getAllByTestId('event-entry')).toHaveLength(2));
      const tags = screen.getAllByTestId('event-cluster-node');
      expect(tags).toHaveLength(1);
      expect(tags[0]).toHaveTextContent(lang === 'en' ? 'Node NODE2' : 'צומת NODE2');
      unmount();
      vi.unstubAllGlobals();
    }
  });
});
