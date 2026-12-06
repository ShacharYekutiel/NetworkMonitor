// [1.8.1] owner test round, second pass (390px): the problem rows squeezed the device / sensor names
// to 0-4px, the "Showing 20 of N" line was cut with an ellipsis, and "device tree" / "Events page"
// in it were plain text. The layout itself is checked in the browser (E2E 116); here: the links,
// the wording in both languages, and that the row no longer truncates.
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { Route as RRoute, Routes } from 'react-router';
import i18n from '../i18n';
import { DashboardPage } from './Dashboard';
import { ShellContext } from '../components/shell/shellContext';
import { adminUser, authRoutes, mkSensor, mockFetch, Wrap, type Route } from '../test/v13';
import type { Dashboard } from '../api/types';

const zero = { up: 0, warning: 0, down: 0, paused: 0, unknown: 0, unreachable: 0, total: 0 };

function dash(listed: number, count: number): Dashboard {
  return {
    sensor_counts: { ...zero, up: 45, down: 150, warning: 5, total: 200 },
    device_counts: { ...zero, total: 40 },
    group_count: 3,
    recent_events: [],
    problem_sensors: Array.from({ length: listed }, (_, i) =>
      mkSensor(i + 1, `Ping ${i + 1}`, { status: 'down', status_message: 'timeout' }),
    ),
    problem_count: count,
    acknowledged_sensors: [],
    acknowledged_count: 0,
    unreachable_devices: [],
    maintenance: { active_window_ids: [], device_count: 0 },
    severity_counts: null,
    severity_counts_unacknowledged: null,
  };
}

const routes =
  (d: Dashboard, language = 'en'): Route =>
  (method, url) => {
    if (method === 'GET' && url.startsWith('/api/auth/me'))
      return { status: 200, body: { user: { ...adminUser, language } } };
    const a = authRoutes(method, url);
    if (a) return a;
    if (url.startsWith('/api/settings/public'))
      return { status: 200, body: { default_language: 'en', features: {} } };
    if (url.startsWith('/api/dashboard')) return { status: 200, body: d };
    if (url.startsWith('/api/tree')) return { status: 200, body: { groups: [] } };
    return undefined;
  };

function renderHome(openMenu = vi.fn(), language = 'en') {
  mockFetch(routes(dash(20, 155), language));
  render(
    <Wrap auth>
      <ShellContext.Provider value={{ openMenu, closeMenu: vi.fn() }}>
        <Routes>
          <RRoute path="/" element={<DashboardPage />} />
          <RRoute path="/events" element={<p>events page</p>} />
        </Routes>
      </ShellContext.Provider>
    </Wrap>,
  );
  return openMenu;
}

beforeEach(async () => {
  await i18n.changeLanguage('en');
});
afterEach(async () => {
  vi.unstubAllGlobals();
  await i18n.changeLanguage('en');
});

describe('[1.8.1] Home "Showing 20 of N" row', () => {
  it('English: the sentence reads as before; "device tree" opens the menu on Inventory', async () => {
    const openMenu = renderHome();
    const more = await screen.findByTestId('problems-more');
    expect(more.textContent).toContain('The rest are in the device tree and on the Events page.');
    const tree = within(more).getByRole('button', { name: 'device tree' });
    fireEvent.click(tree);
    expect(openMenu).toHaveBeenCalledWith('inventory');
    // wraps, never an ellipsis
    expect(more.querySelector('.truncate')).toBeNull();
  });

  it('English: "Events page" is a router link to /events', async () => {
    renderHome();
    const more = await screen.findByTestId('problems-more');
    const link = within(more).getByRole('link', { name: 'Events page' });
    expect(link.getAttribute('href')).toBe('/events');
    fireEvent.click(link);
    expect(await screen.findByText('events page')).toBeTruthy();
  });

  it('Hebrew: natural wording, the same two links', async () => {
    const openMenu = renderHome(vi.fn(), 'he');
    const more = await screen.findByTestId('problems-more');
    await waitFor(() => expect(document.documentElement.dir).toBe('rtl'));
    expect(more.textContent).toContain('השאר מופיעים בעץ ההתקנים ובדף האירועים.');
    fireEvent.click(within(more).getByRole('button', { name: 'בעץ ההתקנים' }));
    expect(openMenu).toHaveBeenCalledWith('inventory');
    expect(within(more).getByRole('link', { name: 'בדף האירועים' }).getAttribute('href')).toBe(
      '/events',
    );
  });

  it('both languages carry the same link tags', () => {
    for (const lng of ['en', 'he']) {
      const raw = i18n.getResource(lng, 'translation', 'home.problemsMore') as string;
      expect(raw.match(/<\/?\w+>/g)).toEqual(['<tree>', '</tree>', '<events>', '</events>']);
    }
  });
});

describe('[1.8.1] Home problem rows at phone width', () => {
  it('the names stack and the trailing items move under the text below sm', async () => {
    renderHome();
    const rows = await screen.findAllByTestId('problem-row');
    expect(rows).toHaveLength(20);
    const row = rows[0];
    expect(row.className).toContain('max-sm:flex-wrap');
    const [device, sensor] = within(row)
      .getAllByRole('link')
      .filter((a) => /^\/(devices|sensors)\//.test(a.getAttribute('href') ?? ''));
    // an ellipsis only when a name alone is wider than the row
    expect(device.className).toContain('max-w-full');
    expect(sensor.className).toContain('max-w-full');
    expect(device.parentElement!.className).toContain('max-sm:flex-col');
    const msg = within(row).getByTestId('problem-message');
    expect(msg.textContent).toBe('timeout');
    expect(msg.className).toContain('max-sm:whitespace-normal');
  });
});
