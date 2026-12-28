// [1.10 fix] A re-apply identifies a table row by its label: the apply result's messages for a
// sensor that followed its renumbered row, a duplicate kept because a user changed it and a sensor
// that could not move are translated (en / he); the sync card says when sensors could not follow
// their row instead of only "0 added, 0 gone".
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { render, screen } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { MemoryRouter } from 'react-router';
import i18n from '../../i18n';
import { ToastProvider } from '../toast';
import { mockFetch } from '../../test/v13';
import { stubViewport } from '../../test/dash';
import type { TemplateSyncItem } from '../../api/templateSync';
import type { SkippedSensor } from '../../api/types';
import { SkippedList } from '../Templates';
import { TemplateSyncCard } from './TemplateSyncCard';

const SKIPPED: SkippedSensor[] = [
  { name: 'Clients Home (na)', type: 'snmp_custom', reason: 'exists', message: 'Followed its row' },
  {
    name: 'Clients Guest (na)',
    type: 'snmp_custom',
    reason: 'exists',
    message: 'Duplicate of sensor #41, changed by a user: not removed',
  },
  {
    name: 'Clients Guest (ng)',
    type: 'snmp_custom',
    reason: 'exists',
    message: 'Its row is at another index now, which another sensor keeps: not moved',
  },
  { name: 'Ping', type: 'ping', reason: 'exists', message: 'something else' },
  // [1.10 fix] a row deleted on the device / back again
  {
    name: 'Clients Guest (ng)',
    type: 'snmp_custom',
    reason: 'exists',
    message: 'No longer present on the device: paused',
  },
  {
    name: 'Clients IoT (ng)',
    type: 'snmp_custom',
    reason: 'exists',
    message: 'Present on the device again: resumed',
  },
];

const ITEM: TemplateSyncItem = {
  template_id: 'unifi_ap',
  name: 'UniFi access point',
  syncable: true,
  enabled: true,
  last_sync_at: new Date().toISOString(),
  last_result: { added: 0, missing: 0, stuck: 3 },
  ignored: 0,
  new: [],
  missing: [],
};

function card() {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={qc}>
      <ToastProvider>
        <MemoryRouter>
          <TemplateSyncCard deviceId={7} />
        </MemoryRouter>
      </ToastProvider>
    </QueryClientProvider>,
  );
}

beforeEach(async () => {
  stubViewport(1280);
  await i18n.changeLanguage('en');
});
afterEach(async () => {
  vi.unstubAllGlobals();
  await i18n.changeLanguage('en');
});

describe('[1.10 fix] table rows by label on re-apply', () => {
  it('translates the row messages of the apply result (en)', () => {
    const v = render(<SkippedList skipped={SKIPPED} />);
    const text = v.container.textContent ?? '';
    expect(text).toContain('follows its row by name');
    expect(text).toContain('same row as sensor #41');
    expect(text).toContain('kept by another sensor: not moved');
    expect(text).toContain('something else'); // any other message as before
    expect(text).not.toContain('Followed its row');
    expect(text).toContain('its row is no longer on the device: paused (not deleted');
    expect(text).toContain('its row is on the device again: resumed');
    expect(text).not.toContain('No longer present on the device: paused');
  });

  it('translates the row messages of the apply result (he)', async () => {
    await i18n.changeLanguage('he');
    const v = render(<SkippedList skipped={SKIPPED} />);
    const text = v.container.textContent ?? '';
    expect(text).toContain('עובר עם השורה שלו לפי השם');
    expect(text).toContain('כמו חיישן #41');
    expect(text).toContain('שחיישן אחר תופס');
    expect(text).toContain('השורה שלו כבר לא קיימת במכשיר');
    expect(text).toContain('השורה שלו חזרה למכשיר');
  });

  it.each([
    ['en', 'sensors could not follow their row'],
    ['he', 'חיישנים לא עברו עם השורה שלהם'],
  ])('the sync card says when sensors could not follow their row (%s)', async (lang, want) => {
    await i18n.changeLanguage(lang);
    mockFetch((_m, url) =>
      url === '/api/devices/7/template-sync' ? { status: 200, body: { items: [ITEM] } } : undefined,
    );
    card();
    expect((await screen.findByTestId('tsync-stuck')).textContent).toContain(want);
  });

  it.each([
    ['en', 'If this stays, delete the other sensor.'],
    ['he', 'אם ההודעה נשארת, יש למחוק את החיישן האחר.'],
  ])(
    '[1.10 fix] the stuck line says what to do when a re-apply does not help (%s)',
    async (lang, want) => {
      await i18n.changeLanguage(lang);
      mockFetch((_m, url) =>
        url === '/api/devices/7/template-sync'
          ? { status: 200, body: { items: [ITEM] } }
          : undefined,
      );
      card();
      expect((await screen.findByTestId('tsync-stuck')).textContent).toContain(want);
    },
  );

  it('no line when every sensor followed its row', async () => {
    mockFetch((_m, url) =>
      url === '/api/devices/7/template-sync'
        ? {
            status: 200,
            body: { items: [{ ...ITEM, last_result: { added: 0, missing: 0, stuck: 0 } }] },
          }
        : undefined,
    );
    card();
    await screen.findByTestId('tsync-row-unifi_ap');
    expect(screen.queryByTestId('tsync-stuck')).toBeNull();
  });
});
