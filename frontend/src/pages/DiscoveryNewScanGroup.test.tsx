import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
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
        await treeReady; // the tree answers after the form was filled in and submitted
        return json(200, TREE);
      }
      if (url.startsWith('/api/discovery/scans') && init?.method === 'POST') {
        posts.push(JSON.parse(String(init.body)));
        return json(409, {
          error: {
            code: 'scan_running',
            message: 'A discovery scan is already running',
            details: [{ scan_id: 7 }],
          },
        });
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

describe('[E2E 16] New scan: the target group when the tree loads late', () => {
  it('Start scan waits for the group, then posts it and shows the 409 scan_running', async () => {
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
    fireEvent.change(await screen.findByRole('textbox', { name: /^Targets/ }), {
      target: { value: '127.0.0.21' },
    });
    const startBtn = screen.getByRole('button', { name: /^Start scan/ });
    // Before the fix the button was enabled here and a click returned silently (no request,
    // no message), leaving the user (and E2E spec 16) waiting for a reaction that never came.
    expect(startBtn).toBeDisabled();
    fireEvent.click(startBtn);
    await act(async () => releaseTree());
    await waitFor(() => expect(startBtn).toBeEnabled());
    expect(posts).toHaveLength(0);
    fireEvent.click(startBtn);
    await waitFor(() => expect(posts).toHaveLength(1));
    expect(posts[0]).toMatchObject({ targets: ['127.0.0.21'], group_id: 5 });
    expect(await screen.findByText(/already running/i)).toBeVisible();
  });
});
