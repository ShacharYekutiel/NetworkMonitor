// [infra-S6] S6-F4: the event list's Exchange prefix label — an `infra_vendor_event` row with the
// prefix `Exchange` carries "Exchange server <name>" (from `vendor.subject`), through the existing
// VendorNodeTag slot; EventsPage itself is unchanged. Every other row renders exactly as before: a
// non-vendor row's markup is compared with the same row rendered without any infra event around it.
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { render, screen, waitFor, within } from '@testing-library/react';
import i18n from '../../../i18n';
import type { NmEvent } from '../../../api/types';
import { adminUser, authRoutes, mockFetch, Wrap, type Route } from '../../../test/v13';
import { EventsPage } from '../../../pages/EventsPage';
import { exchangeEventServer, VendorNodeTag } from '../cluster/VendorNodeTag';

const base = {
  time: '2026-12-04T08:00:00Z',
  sensor_id: 70,
  device_id: 90,
  group_id: 1,
  sensor_name: 'Exchange events',
  device_name: 'ex01',
  old_status: null,
  new_status: 'warning',
  in_maintenance: false,
};
const exEv = {
  ...base,
  id: 1,
  kind: 'infra_vendor_event',
  message: 'Exchange warning MSExchangeTransport on EX01: queue delayed.',
  vendor: {
    channel: 'Application',
    source: 'MSExchangeTransport',
    name: null,
    subject: 'EX01',
    level: 'warning',
  },
} as unknown as NmEvent;
const plain = {
  ...base,
  id: 2,
  kind: 'status_change',
  sensor_name: 'Ping',
  device_name: 'sw1',
  message: 'Ping is down',
  old_status: 'up',
  new_status: 'down',
} as unknown as NmEvent;

const routes =
  (items: NmEvent[], lang: 'en' | 'he' = 'en'): Route =>
  (m, url) => {
    if (url.startsWith('/api/auth/me'))
      return { status: 200, body: { user: { ...adminUser, language: lang } } };
    const a = authRoutes(m, url);
    if (a) return a;
    if (url.startsWith('/api/settings/public'))
      return {
        status: 200,
        body: { default_language: lang, features: { infra_applications: true } },
      };
    if (url.startsWith('/api/events'))
      return { status: 200, body: { items, total: items.length, page: 1, page_size: 50 } };
    if (url.startsWith('/api/tree')) return { status: 200, body: { groups: [] } };
    return undefined;
  };

beforeEach(async () => {
  await i18n.changeLanguage('en');
});
afterEach(async () => {
  vi.unstubAllGlobals();
  await i18n.changeLanguage('en');
});

describe('[infra-S6] S6-F4 Exchange events in the event list', () => {
  it('only Exchange vendor rows with a subject', () => {
    expect(exchangeEventServer(exEv)).toBe('EX01');
    expect(exchangeEventServer(plain)).toBeNull();
    expect(exchangeEventServer({ ...exEv, message: 'Cluster warning x' } as NmEvent)).toBeNull();
    expect(
      exchangeEventServer({ ...exEv, vendor: { subject: null } } as unknown as NmEvent),
    ).toBeNull();
    const { container } = render(<VendorNodeTag ev={plain} />);
    expect(container.innerHTML).toBe('');
  });

  it('the label on the Exchange row (en / he); the non-vendor row renders byte-identical', async () => {
    // the non-vendor row alone: today's markup
    mockFetch(routes([plain]));
    const alone = render(
      <Wrap auth>
        <EventsPage />
      </Wrap>,
    );
    await waitFor(() => expect(screen.getAllByTestId('event-entry')).toHaveLength(1));
    const before = screen.getAllByTestId('event-entry')[0].outerHTML;
    alone.unmount();
    vi.unstubAllGlobals();
    for (const lang of ['en', 'he'] as const) {
      await i18n.changeLanguage(lang);
      mockFetch(routes([exEv, plain], lang));
      const v = render(
        <Wrap auth>
          <EventsPage />
        </Wrap>,
      );
      await waitFor(() => expect(screen.getAllByTestId('event-entry')).toHaveLength(2));
      const rows = screen.getAllByTestId('event-entry');
      const tag = within(rows[0]).getByTestId('event-exchange-server');
      expect(tag).toHaveTextContent(lang === 'en' ? 'Exchange server EX01' : 'שרת Exchange EX01');
      expect(tag.querySelector('bdi')).toHaveAttribute('dir', 'ltr');
      expect(within(rows[1]).queryByTestId('event-exchange-server')).toBeNull();
      if (lang === 'en') expect(rows[1].outerHTML).toBe(before);
      v.unmount();
      vi.unstubAllGlobals();
    }
  });
});
