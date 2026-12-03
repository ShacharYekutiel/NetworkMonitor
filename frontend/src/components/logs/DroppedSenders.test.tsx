// [1.8.1] Senders of dropped unknown-source messages (docs/api.md [1.8.1] / [2b-3] Ingest status).
import { afterEach, beforeAll, describe, expect, it, vi } from 'vitest';
import { render, screen, within } from '@testing-library/react';
import i18n from '../../i18n';
import { authRoutes, mockFetch, Wrap } from '../../test/v13';
import { UnknownSourcesView } from './UnknownSourcesView';
import { DroppedSendersLine } from '../features/IngestStatus';
import type { IngestStatus } from '../../api/types';

beforeAll(async () => {
  await i18n.changeLanguage('en');
});
afterEach(async () => {
  vi.unstubAllGlobals();
  await i18n.changeLanguage('en');
});

const us = (policy: 'store' | 'drop', n: number) => ({
  policy,
  dropped_senders: n,
  dropped_senders_24h: n,
  pending: 0,
  max_senders: 1000,
  evicted: 0,
});

describe('[1.8.1] dropped senders', () => {
  it('the status line only with the drop policy and senders in the last 24 h; links to Unknown sources', async () => {
    const { rerender } = render(
      <Wrap>
        <DroppedSendersLine d={{ unknown_sources: us('drop', 3) } as unknown as IngestStatus} />
      </Wrap>,
    );
    const line = screen.getByTestId('dropped-senders-line');
    expect(line).toHaveTextContent('3 unknown senders are being dropped (last 24 h).');
    expect(within(line).getByRole('link').getAttribute('href')).toBe('/logs?tab=unknown');
    rerender(
      <Wrap>
        <DroppedSendersLine d={{ unknown_sources: us('store', 3) } as unknown as IngestStatus} />
      </Wrap>,
    );
    expect(screen.queryByTestId('dropped-senders-line')).toBeNull();
    rerender(
      <Wrap>
        <DroppedSendersLine d={{ unknown_sources: us('drop', 0) } as unknown as IngestStatus} />
      </Wrap>,
    );
    expect(screen.queryByTestId('dropped-senders-line')).toBeNull();
    await i18n.changeLanguage('he');
    rerender(
      <Wrap>
        <DroppedSendersLine d={{ unknown_sources: us('drop', 5) } as unknown as IngestStatus} />
      </Wrap>,
    );
    expect(screen.getByTestId('dropped-senders-line')).toHaveTextContent(
      '5 שולחים לא מוכרים נזרקים (24 השעות האחרונות).',
    );
  });

  it('Unknown sources: intro with the drop policy, a Dropped badge, dropped counts apart, first seen', async () => {
    mockFetch((m, u) => {
      const a = authRoutes(m, u);
      if (a) return a;
      if (u.startsWith('/api/settings/public'))
        return { status: 200, body: { features: { syslog: true, traps: true } } };
      if (u.startsWith('/api/ingest/status'))
        return { status: 200, body: { receivers: [], unknown_sources: us('drop', 1) } };
      if (u.startsWith('/api/ingest/unknown-sources'))
        return {
          status: 200,
          body: {
            items: [
              {
                source_ip: '10.20.30.40',
                syslog_count: 0,
                trap_count: 0,
                first_seen: new Date(Date.now() - 3600_000).toISOString(),
                last_seen: new Date().toISOString(),
                last_hostname: '',
                ignored: false,
                dropped: true,
                dropped_syslog_count: 12,
                dropped_trap_count: 1,
              },
            ],
          },
        };
      return undefined;
    });
    render(
      <Wrap auth>
        <UnknownSourcesView />
      </Wrap>,
    );
    expect(await screen.findByTestId('unknown-drop-intro')).toHaveTextContent(
      'cannot be recovered',
    );
    const row = await screen.findByTestId('unknown-source-row');
    expect(row.getAttribute('data-dropped')).toBe('true');
    expect(within(row).getByTestId('unknown-dropped-badge')).toHaveTextContent('Dropped');
    const counts = within(row).getAllByTestId('unknown-dropped-count');
    expect(counts.map((c) => c.textContent)).toEqual(['12 dropped', '1 dropped']);
    expect(counts[0].getAttribute('title')).toBe('12 messages dropped, not stored');
    expect(screen.getByText('First seen')).toBeTruthy();
    expect(row).toHaveTextContent('1 hour ago');
  });
});
