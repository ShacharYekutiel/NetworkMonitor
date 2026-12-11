// [1.10.0] ש7 poll robustness: the "stuck" marker (glyph + word, never colour alone, en / he),
// cleared by a fresh check; the monitoring-load banner lists checks that do not finish and results
// that were not saved (api.md § [1.10.0] Poll robustness).
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { act, fireEvent, render, screen, within } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { MemoryRouter } from 'react-router';
import i18n from '../i18n';
import { qk } from '../api/endpoints';
import type { InfraLoad } from '../api/infra';
import type { Sensor, WsMessage } from '../api/types';
import { AuthProvider } from '../hooks/auth';
import { applyLiveMessage, InvalidationBatcher, withoutStuck } from '../lib/liveCache';
import { adminUser, mkSensor, mockFetch, Wrap } from '../test/v13';
import { LoadBanner, loadBannerShown } from './infra/LoadBanner';
import { SensorTable } from './SensorTable';
import { isStuck, StuckMarker, WriteFailedMarker } from './StuckMarker';
import { ToastProvider } from './toast';

const SINCE = '2026-12-10T09:03:00Z';

beforeEach(async () => {
  await i18n.changeLanguage('en');
});
afterEach(async () => {
  vi.unstubAllGlobals();
  await i18n.changeLanguage('en');
});

describe('[1.10.0] stuck marker', () => {
  it('only `stuck: true` counts', () => {
    expect(isStuck({})).toBe(false); // not stuck / older server: no key
    expect(isStuck({ stuck: false })).toBe(false);
    expect(isStuck({ stuck: true })).toBe(true);
  });

  it('en and he: glyph plus word and a plain explanation; nothing when not stuck', async () => {
    const { unmount } = render(<StuckMarker sensor={{ stuck: true, stuck_since: SINCE }} />);
    const el = screen.getByTestId('sensor-stuck');
    expect(el.querySelector('svg')).not.toBeNull();
    expect(el.textContent).toContain('Stuck');
    expect(el.getAttribute('title')).toMatch(
      /^Stuck: not checked as scheduled since .+\. The status shown may be out of date\.$/,
    );
    unmount();
    await i18n.changeLanguage('he');
    const r = render(<StuckMarker sensor={{ stuck: true, stuck_since: SINCE }} compact />);
    const he = screen.getByTestId('sensor-stuck');
    expect(he.querySelector('svg')).not.toBeNull();
    expect(he.textContent).toContain('תקוע');
    expect(he.getAttribute('title')).toMatch(/^תקוע: לא נבדק כמתוכנן מאז .+ייתכן שהסטטוס/);
    r.unmount();
    render(<StuckMarker sensor={{}} />);
    expect(screen.queryByTestId('sensor-stuck')).toBeNull();
  });

  it('the sensor table shows it next to the unchanged status badge', () => {
    mockFetch(() => undefined);
    render(
      <Wrap>
        <SensorTable
          sensors={[
            mkSensor(1, 'Ping', { status: 'up', stuck: true, stuck_since: SINCE }),
            mkSensor(2, 'HTTP', { status: 'up' }),
          ]}
        />
      </Wrap>,
    );
    const marks = screen.getAllByTestId('sensor-stuck');
    expect(marks).toHaveLength(1);
    const row = marks[0].closest('tr');
    expect(row?.textContent).toContain('Ping');
    expect(row?.textContent).toContain('Up'); // the status itself is kept
    expect(row?.textContent).toContain('Stuck');
  });

  it('a fresh check (sensor.update) removes the marker from the cache', async () => {
    const qc = new QueryClient();
    const s = mkSensor(3, 'Ping', { stuck: true, stuck_since: SINCE });
    qc.setQueryData<Sensor>(qk.sensor(3), s);
    const batch = new InvalidationBatcher(qc, 0);
    const msg = {
      type: 'sensor.update',
      ts: '',
      data: {
        id: 3,
        device_id: 7,
        status: 'up',
        status_message: '',
        status_changed: false,
        last_check_at: '2026-12-10T10:00:00Z',
        channels: [],
      },
    } as unknown as WsMessage;
    await act(async () => {
      applyLiveMessage(qc, msg, batch);
      batch.flush();
    });
    const got = qc.getQueryData<Sensor>(qk.sensor(3));
    expect(got && 'stuck' in got).toBe(false);
    expect(got && 'stuck_since' in got).toBe(false);
    expect(got?.last_check_at).toBe('2026-12-10T10:00:00Z');
    const plain = mkSensor(4, 'x');
    expect(withoutStuck(plain)).toBe(plain); // unchanged object when there is nothing to drop
  });
});

describe('[1.10.0] load banner: checks that do not finish, results not saved', () => {
  const load = (extra: Partial<InfraLoad> = {}): InfraLoad => ({
    state: 'ok',
    lag_p50_s: 0.1,
    lag_p95_s: 0.4,
    lag_max_s: 1,
    runs_per_s: 3,
    result_queue: 0,
    result_queue_max: 10000,
    rows_per_s: 2,
    write_failures: 0,
    stretched_sensors: 0,
    slowest: [],
    since: '2026-12-02T10:00:00Z',
    stuck_runs: [],
    poll_write_timeouts: { recent: 0, total: 0, lock: 0, statement: 0, last_at: null },
    ...extra,
  });

  it('shown for stuck runs or recent unsaved results only; old give-ups alone do not', () => {
    expect(loadBannerShown(load())).toBe(false);
    const older: Partial<InfraLoad> = load();
    delete older.stuck_runs;
    delete older.poll_write_timeouts;
    expect(loadBannerShown(older as InfraLoad)).toBe(false); // older server
    expect(
      loadBannerShown(
        load({
          stuck_runs: [
            { sensor_id: 5, name: 'Ping', device_name: 'sw', running_s: 300, limit_s: 180 },
          ],
        }),
      ),
    ).toBe(true);
    expect(
      loadBannerShown(
        load({
          poll_write_timeouts: { recent: 1, total: 1, lock: 1, statement: 0, last_at: null },
        }),
      ),
    ).toBe(true);
    expect(
      loadBannerShown(
        load({
          poll_write_timeouts: { recent: 0, total: 4, lock: 4, statement: 0, last_at: null },
        }),
      ),
    ).toBe(false);
  });

  it('lists the stuck checks with their running time', async () => {
    const body = load({
      stuck_runs: [
        { sensor_id: 5, name: 'Core ping', device_name: 'core-sw', running_s: 312, limit_s: 180 },
      ],
      poll_write_timeouts: { recent: 2, total: 2, lock: 2, statement: 0, last_at: null },
    });
    mockFetch((_m, url) => {
      if (url.startsWith('/api/setup/status'))
        return { status: 200, body: { setup_required: false } };
      if (url.startsWith('/api/auth/me')) return { status: 200, body: { user: adminUser } };
      if (url.startsWith('/api/settings/public'))
        return {
          status: 200,
          body: { default_language: 'en', features: { infra_applications: true } },
        };
      if (url === '/api/infra/load') return { status: 200, body };
      return undefined;
    });
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    render(
      <QueryClientProvider client={qc}>
        <ToastProvider>
          <MemoryRouter>
            <AuthProvider>
              <LoadBanner />
            </AuthProvider>
          </MemoryRouter>
        </ToastProvider>
      </QueryClientProvider>,
    );
    const b = await screen.findByTestId('load-banner');
    expect(b.textContent).toContain('Results could not be saved');
    expect(screen.getByTestId('load-banner-stuck').textContent).toContain(
      '1 check has been running much longer than its timeout',
    );
    expect(screen.getByTestId('load-banner-not-saved').textContent).toContain(
      '2 check results were not saved in the last 5 minutes',
    );
    const more = within(b).getByRole('button', { name: 'Show the check' });
    expect(more.getAttribute('aria-controls')).toBe('load-banner-stuck');
    fireEvent.click(more);
    const list = screen.getByTestId('load-banner-stuck-list');
    expect(within(list).getByRole('link').getAttribute('href')).toBe('/sensors/5');
    expect(list.textContent).toContain('Core ping');
    expect(list.textContent).toContain('running 312 s (timeout and margin 180 s)');
  });
});

describe('[1.10.0] last result not saved (sensor page)', () => {
  it('en and he: glyph plus words; nothing without the key; a saved check drops it', async () => {
    const at = '2026-12-10T09:05:00Z';
    const { unmount } = render(<WriteFailedMarker sensor={{ last_write_failed_at: at }} />);
    const el = screen.getByTestId('sensor-write-failed');
    expect(el.querySelector('svg')).not.toBeNull();
    expect(el.textContent).toContain('Last result not saved');
    expect(el.getAttribute('title')).toMatch(
      /^Last result not saved: the check at .+ ran, but its result could not be saved because the database was busy\. The sensor runs again at its next time\.$/,
    );
    unmount();
    await i18n.changeLanguage('he');
    const r = render(<WriteFailedMarker sensor={{ last_write_failed_at: at }} />);
    expect(screen.getByTestId('sensor-write-failed').textContent).toContain(
      'התוצאה האחרונה לא נשמרה',
    );
    r.unmount();
    render(<WriteFailedMarker sensor={{}} />);
    expect(screen.queryByTestId('sensor-write-failed')).toBeNull();
    const s = mkSensor(5, 'Ping', { last_write_failed_at: at });
    expect('last_write_failed_at' in withoutStuck(s)).toBe(false);
  });
});
