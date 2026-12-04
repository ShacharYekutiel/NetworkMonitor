// [infra-F0] F0-F1 parity: with every infra toggle OFF (and for a device without `infra_kind`) the
// device page renders the same DOM as before the server page was added. The snapshots were written
// from the page before F0-F1 touched it.
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { render, screen, waitFor } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { MemoryRouter, Route, Routes } from 'react-router';
import i18n from '../i18n';
import { AuthProvider } from '../hooks/auth';
import { ToastProvider } from '../components/toast';
import { DevicePage } from './DevicePage';
import { adminUser, mkSensor, mockFetch } from '../test/v13';

const zero = { up: 0, warning: 0, down: 0, paused: 0, unknown: 0, unreachable: 0, total: 0 };
const device = (extra: Record<string, unknown> = {}) => ({
  id: 7,
  group_id: 1,
  name: 'srv-db1',
  host: '10.0.0.7',
  description: 'Database',
  enabled: true,
  snmp_credentials: null,
  effective_snmp_source: 'default',
  effective_snmp_group_id: null,
  sort_order: 0,
  status: 'up',
  status_counts: { ...zero, up: 2, total: 2 },
  dependency: { mode: 'inherit', device_id: null },
  effective_dependency: null,
  in_maintenance: false,
  maintenance: null,
  identity: null,
  port_inventory: 'auto',
  arp_collect: 'auto',
  ports_effective: false,
  arp_effective: false,
  effective_class: 'server',
  created_at: '2026-11-01T00:00:00Z',
  updated_at: '2026-11-01T00:00:00Z',
  ...extra,
});

function routes(
  lang: 'en' | 'he',
  dev: Record<string, unknown>,
  features: Record<string, boolean>,
) {
  return (_m: string, url: string) => {
    if (url.startsWith('/api/setup/status'))
      return { status: 200, body: { setup_required: false } };
    if (url.startsWith('/api/auth/me'))
      return { status: 200, body: { user: { ...adminUser, language: lang } } };
    if (url.startsWith('/api/settings/public'))
      return { status: 200, body: { default_language: lang, features } };
    if (url === '/api/devices/7') return { status: 200, body: dev };
    if (url.startsWith('/api/sensors?'))
      return {
        status: 200,
        body: {
          items: [
            mkSensor(1, 'Ping', { device_id: 7, device_name: 'srv-db1' }),
            mkSensor(2, 'CPU', { device_id: 7, device_name: 'srv-db1', type: 'snmp_cpu' }),
          ],
          total: 2,
          page: 1,
          page_size: 1000,
        },
      };
    if (url.startsWith('/api/events?'))
      return { status: 200, body: { items: [], total: 0, page: 1, page_size: 20 } };
    if (url.startsWith('/api/sensor-types')) return { status: 200, body: { items: [] } };
    if (url.startsWith('/api/device-templates')) return { status: 200, body: { items: [] } };
    if (url.startsWith('/api/tree')) return { status: 200, body: { groups: [] } };
    return undefined;
  };
}

const stable = (html: string) => html.replace(/«r[0-9a-z]+»|:r[0-9a-z]+:|_r_[0-9a-z]+_/g, '«id»');

async function renderPage(
  lang: 'en' | 'he',
  dev: Record<string, unknown>,
  features: Record<string, boolean>,
) {
  mockFetch(routes(lang, dev, features));
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  const view = render(
    <QueryClientProvider client={qc}>
      <ToastProvider>
        <MemoryRouter initialEntries={['/devices/7']}>
          <AuthProvider>
            <Routes>
              <Route path="/devices/:id" element={<DevicePage />} />
            </Routes>
          </AuthProvider>
        </MemoryRouter>
      </ToastProvider>
    </QueryClientProvider>,
  );
  await screen.findByRole('heading', { level: 1 });
  await waitFor(() => expect(qc.isFetching()).toBe(0));
  await new Promise((r) => setTimeout(r, 0));
  return view;
}

beforeEach(async () => {
  await i18n.changeLanguage('en');
});
afterEach(async () => {
  vi.unstubAllGlobals();
  await i18n.changeLanguage('en');
});

describe('[infra-F0] DevicePage DOM parity (F0-F1)', () => {
  it.each(['en', 'he'] as const)('a device without infra_kind (%s)', async (lang) => {
    const { container } = await renderPage(lang, device(), { timeline: true });
    expect(stable(container.innerHTML)).toMatchSnapshot();
  });

  it('a server device while every infra toggle is OFF', async () => {
    const { container } = await renderPage('en', device({ infra_kind: 'server' }), {});
    expect(stable(container.innerHTML)).toMatchSnapshot();
  });
});
