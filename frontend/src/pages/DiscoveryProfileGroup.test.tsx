import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { MemoryRouter } from 'react-router';
import i18n, { setLanguage } from '../i18n';
import { AuthProvider } from '../hooks/auth';
import { ThemeProvider } from '../hooks/theme';
import { ToastProvider } from '../components/toast';
import { DiscoveryPage } from './DiscoveryPage';

const counts = { up: 0, warning: 0, down: 0, paused: 0, unknown: 0, unreachable: 0, total: 0 };
const TREE = {
  groups: [
    {
      id: 5,
      name: 'Default',
      parent_id: null,
      status: 'up',
      status_counts: counts,
      children: [],
      devices: [],
    },
  ],
};

let releaseTree: () => void = () => undefined;
let posts: unknown[] = [];

beforeEach(async () => {
  posts = [];
  setLanguage('en', false);
  await i18n.changeLanguage('en');
  const treeReady = new Promise<void>((r) => (releaseTree = r));
  vi.stubGlobal(
    'fetch',
    vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = typeof input === 'string' ? input : input.toString();
      const json = (status: number, body: unknown) =>
        new Response(JSON.stringify(body), {
          status,
          headers: { 'Content-Type': 'application/json' },
        });
      if (url.startsWith('/api/setup/status')) return json(200, { setup_required: false });
      if (url.startsWith('/api/auth/me'))
        return json(200, {
          user: { id: 1, username: 'admin', role: 'admin', language: 'en', is_active: true },
        });
      if (url.startsWith('/api/settings/public'))
        return json(200, { default_language: 'en', features: {} });
      if (url.startsWith('/api/tree')) {
        await treeReady; // the tree answers only after the dialog was opened
        return json(200, TREE);
      }
      if (url.startsWith('/api/discovery/profiles') && init?.method === 'POST') {
        const body = JSON.parse(String(init.body));
        posts.push(body);
        return json(201, { id: 1, ...body, last_run_at: null, last_scan_id: null });
      }
      if (url.startsWith('/api/discovery/') || url.startsWith('/api/notification-channels'))
        return json(200, { items: [], total: 0, page: 1, page_size: 1000 });
      return json(200, { items: [] });
    }),
  );
});
afterEach(() => {
  vi.unstubAllGlobals();
});

describe('[1.6.0] discovery profile: the target group when the tree loads late', () => {
  it('opened before the tree arrived, Save still sends the first group', async () => {
    render(
      <QueryClientProvider
        client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}
      >
        <ThemeProvider>
          <ToastProvider>
            <MemoryRouter>
              <AuthProvider>
                <DiscoveryPage />
              </AuthProvider>
            </MemoryRouter>
          </ToastProvider>
        </ThemeProvider>
      </QueryClientProvider>,
    );
    fireEvent.click(await screen.findByRole('button', { name: /Add profile/ }));
    const dlg = await screen.findByRole('dialog');
    fireEvent.change(within(dlg).getByRole('textbox', { name: /^Name/ }), {
      target: { value: 'Lab' },
    });
    fireEvent.change(within(dlg).getByRole('textbox', { name: /^Targets/ }), {
      target: { value: '10.0.0.1' },
    });
    await act(async () => releaseTree());
    await waitFor(() =>
      expect(
        (within(dlg).getByRole('combobox', { name: /^Target group/ }) as HTMLSelectElement).value,
      ).toBe('5'),
    );
    fireEvent.click(within(dlg).getByRole('button', { name: 'Save' }));
    await waitFor(() => expect(posts).toHaveLength(1));
    expect(posts[0]).toMatchObject({ name: 'Lab', group_id: 5, targets: ['10.0.0.1'] });
  });
});
