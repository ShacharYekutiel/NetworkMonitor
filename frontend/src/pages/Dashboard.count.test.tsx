// [1.8.1] owner test round: during an outage with 155 sensors down the Home headline said
// "20 need attention" (the length of the capped problem list). It shows problem_count.
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { render, screen, within } from '@testing-library/react';
import i18n from '../i18n';
import { DashboardPage } from './Dashboard';
import { authRoutes, mkSensor, mockFetch, Wrap, type Route } from '../test/v13';
import type { Dashboard } from '../api/types';
import { applyAckToDashboard } from '../lib/liveCache';

const zero = { up: 0, warning: 0, down: 0, paused: 0, unknown: 0, unreachable: 0, total: 0 };

function dash(listed: number, count: number | undefined): Dashboard {
  return {
    sensor_counts: { ...zero, up: 45, down: 150, warning: 5, total: 200 },
    device_counts: { ...zero, total: 40 },
    group_count: 3,
    recent_events: [],
    problem_sensors: Array.from({ length: listed }, (_, i) =>
      mkSensor(i + 1, `Ping ${i + 1}`, { status: 'down' }),
    ),
    ...(count === undefined ? {} : { problem_count: count }),
    acknowledged_sensors: [],
    acknowledged_count: 0,
    unreachable_devices: [],
    maintenance: { active_window_ids: [], device_count: 0 },
    severity_counts: null,
    severity_counts_unacknowledged: null,
  };
}

function routes(d: Dashboard): Route {
  return (method, url) => {
    const a = authRoutes(method, url);
    if (a) return a;
    if (url.startsWith('/api/settings/public'))
      return { status: 200, body: { default_language: 'en', features: {} } };
    if (url.startsWith('/api/dashboard')) return { status: 200, body: d };
    if (url.startsWith('/api/tree')) return { status: 200, body: { groups: [] } };
    return undefined;
  };
}

beforeEach(async () => {
  await i18n.changeLanguage('en');
});
afterEach(() => vi.unstubAllGlobals());

describe('[1.8.1] Home problem count', () => {
  it('155 problems, 20 listed: the headline says 155, the list says it shows 20 of 155', async () => {
    mockFetch(routes(dash(20, 155)));
    render(
      <Wrap auth>
        <DashboardPage />
      </Wrap>,
    );
    const h1 = await screen.findByRole('heading', { level: 1 });
    expect(h1.textContent).toContain('155');
    expect(h1.textContent).toContain('need attention');
    expect(h1.textContent).not.toMatch(/\b20\b/);
    expect(await screen.findAllByTestId('problem-row')).toHaveLength(20);
    expect(within(screen.getByTestId('problems-more')).getByText('Showing 20 of 155')).toBeTruthy();
  });

  it('Hebrew wording of the "showing" row', () => {
    expect(i18n.t('home.problemsShown', { shown: 20, total: 155, lng: 'he' })).toBe(
      'מוצגים 20 מתוך 155',
    );
  });

  it('an older server without problem_count: the list length, no "showing" row', async () => {
    mockFetch(routes(dash(3, undefined)));
    render(
      <Wrap auth>
        <DashboardPage />
      </Wrap>,
    );
    const h1 = await screen.findByRole('heading', { level: 1 });
    expect(h1.textContent).toContain('3');
    expect(await screen.findAllByTestId('problem-row')).toHaveLength(3);
    expect(screen.queryByTestId('problems-more')).toBeNull();
  });

  it('acknowledging / clearing moves the exact count with the lists', () => {
    const d = dash(20, 155);
    const ack = {
      user_id: 1,
      username: 'admin',
      at: '2026-12-03T10:00:00Z',
      comment: 'on it',
      status: 'down' as const,
    } as unknown as NonNullable<Dashboard['problem_sensors'][number]['acknowledgement']>;
    const d1 = applyAckToDashboard(d, 1, ack);
    expect(d1.problem_count).toBe(154);
    expect(d1.problem_sensors).toHaveLength(19);
    const d2 = applyAckToDashboard(d1, 1, null);
    expect(d2.problem_count).toBe(155);
    // no count from the server: none invented
    expect(applyAckToDashboard(dash(3, undefined), 1, ack).problem_count).toBeUndefined();
  });
});
