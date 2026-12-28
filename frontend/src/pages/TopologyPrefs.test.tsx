// [prefs] The topology map's view options follow the account.
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { MemoryRouter } from 'react-router';
import i18n from '../i18n';
import { ToastProvider } from '../components/toast';
import { AuthProvider } from '../hooks/auth';
import { ThemeProvider } from '../hooks/theme';
import { TopologyPage } from './TopologyPage';
import { expectEveryFieldHasHelp, HelpOn } from '../test/help';

vi.mock('../components/TopologyChart', () => ({
  TopologyChart: () => <div data-testid="topology-chart" />,
}));

let account: Record<string, unknown>;
let requests: { method: string; url: string; body: unknown }[];

const group = (id: number, name: string) => ({
  id,
  name,
  parent_id: null,
  status: 'up',
  status_counts: {},
  children: [],
  devices: [],
});

function stub() {
  vi.stubGlobal(
    'fetch',
    vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = typeof input === 'string' ? input : input.toString();
      const method = (init?.method ?? 'GET').toUpperCase();
      const body = init?.body ? JSON.parse(String(init.body)) : undefined;
      requests.push({ method, url, body });
      const json = (b: unknown, status = 200) =>
        new Response(JSON.stringify(b), {
          status,
          headers: { 'Content-Type': 'application/json' },
        });
      if (url.startsWith('/api/setup/status')) return json({ setup_required: false });
      if (url.startsWith('/api/auth/me')) {
        if (method === 'PATCH')
          for (const [k, v] of Object.entries((body as { preferences: object }).preferences))
            if (v === null) delete account[k];
            else account[k] = v;
        return json({
          user: {
            id: 3,
            username: 'v',
            email: null,
            role: 'viewer',
            language: 'en',
            is_active: true,
            last_login_at: null,
            created_at: '',
            preferences: { ...account },
          },
        });
      }
      if (url.startsWith('/api/tree'))
        return json({ groups: [group(1, 'Core'), group(2, 'Edge')] });
      if (url.startsWith('/api/topology/layout')) return json({ positions: [] });
      if (url.startsWith('/api/topology'))
        return json({ nodes: [], links: [], last_refresh: null, refresh_running: false });
      if (url.startsWith('/api/devices'))
        return json({ items: [], total: 0, page: 1, page_size: 50 });
      return json({ error: { code: 'not_found', message: 'nf', details: null } }, 404);
    }),
  );
}

function renderPage() {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={qc}>
      <ThemeProvider>
        <ToastProvider>
          <MemoryRouter>
            <AuthProvider>
              <TopologyPage />
            </AuthProvider>
          </MemoryRouter>
        </ToastProvider>
      </ThemeProvider>
    </QueryClientProvider>,
  );
}

const box = (name: string) => screen.getByRole('checkbox', { name }) as HTMLInputElement;
const topologyGets = () =>
  requests.filter((r) => r.method === 'GET' && /^\/api\/topology(\?|$)/.test(r.url));

beforeEach(async () => {
  await i18n.changeLanguage('en');
  localStorage.clear();
  account = {};
  requests = [];
  stub();
});
afterEach(() => vi.unstubAllGlobals());

describe('[prefs] topology view options', () => {
  it('defaults: neighbours off, stale on, traffic off, all groups', async () => {
    renderPage();
    await waitFor(() => expect(box(i18n.t('topology.includeStale'))).toBeChecked());
    expect(box(i18n.t('topology.showNeighbors'))).not.toBeChecked();
    expect(box(i18n.t('topology.showTraffic'))).not.toBeChecked();
    await waitFor(() => expect(topologyGets().length).toBeGreaterThan(0));
    expect(topologyGets()[0].url).not.toContain('group_id');
  });

  it('shows the account options and saves a change to the account', async () => {
    account = { 'topology.neighbors': true, 'topology.stale': false, 'topology.group': 2 };
    renderPage();
    await waitFor(() => expect(box(i18n.t('topology.showNeighbors'))).toBeChecked());
    expect(box(i18n.t('topology.includeStale'))).not.toBeChecked();
    await waitFor(() =>
      expect(topologyGets().some((r) => r.url.includes('group_id=2'))).toBe(true),
    );
    fireEvent.click(box(i18n.t('topology.showTraffic')));
    expect(box(i18n.t('topology.showTraffic'))).toBeChecked();
    await waitFor(() => expect(account['topology.traffic']).toBe(true));
    expect(localStorage.getItem('netmon.topology.traffic')).toBeNull();
  });

  it('a saved group that no longer exists falls back to all groups without an error', async () => {
    account = { 'topology.group': 99 };
    renderPage();
    await waitFor(() => expect(topologyGets().length).toBeGreaterThan(0));
    // the map never asked for the missing group
    expect(topologyGets().every((r) => !r.url.includes('group_id'))).toBe(true);
    await waitFor(() => expect(account).toEqual({}));
    expect(screen.queryByRole('alert')).toBeNull();
    expect((screen.getByRole('combobox') as HTMLSelectElement).value).toBe('');
  });

  it("adopts this browser's old options once", async () => {
    localStorage.setItem('netmon.topology.neighbors', 'true');
    localStorage.setItem('netmon.topology.group', '1');
    renderPage();
    await waitFor(() => expect(box(i18n.t('topology.showNeighbors'))).toBeChecked());
    await waitFor(() =>
      expect(account).toEqual({ 'topology.neighbors': true, 'topology.group': 1 }),
    );
  });
});

describe('[help] topology view options have their (i) help', () => {
  it('group, stale links, neighbours, traffic', async () => {
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    const { container } = render(
      <QueryClientProvider client={qc}>
        <ThemeProvider>
          <ToastProvider>
            <MemoryRouter>
              <AuthProvider>
                <HelpOn>
                  <TopologyPage />
                </HelpOn>
              </AuthProvider>
            </MemoryRouter>
          </ToastProvider>
        </ThemeProvider>
      </QueryClientProvider>,
    );
    await waitFor(() => expect(box(i18n.t('topology.includeStale'))).toBeChecked());
    expect(expectEveryFieldHasHelp(container)).toEqual({ fields: 4, covered: 4 });
  });
});
