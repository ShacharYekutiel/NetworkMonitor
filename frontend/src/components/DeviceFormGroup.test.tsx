// The device form opened before the group tree had loaded: the first group becomes the target as
// soon as the tree arrives (Save was disabled with an empty group before).
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { MemoryRouter } from 'react-router';
import i18n, { setLanguage } from '../i18n';
import { AuthProvider } from '../hooks/auth';
import { ThemeProvider } from '../hooks/theme';
import { ToastProvider } from './toast';
import { DeviceFormModal } from './EntityForms';

const counts = { up: 0, warning: 0, down: 0, paused: 0, unknown: 0, unreachable: 0, total: 0 };
const group = (id: number, name: string) => ({
  id,
  name,
  parent_id: null,
  status: 'up',
  status_counts: counts,
  children: [],
  devices: [],
});
const TREE = { groups: [group(5, 'Default'), group(6, 'Edge')] };

let releaseTree: () => void = () => undefined;
let posts: Record<string, unknown>[] = [];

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
        await treeReady; // the tree answers only after the form was opened
        return json(200, TREE);
      }
      if (url.startsWith('/api/devices') && init?.method === 'POST') {
        const body = JSON.parse(String(init.body)) as Record<string, unknown>;
        posts.push(body);
        return json(201, { id: 9, ...body });
      }
      return json(200, { items: [], total: 0, page: 1, page_size: 1000 });
    }),
  );
});
afterEach(() => vi.unstubAllGlobals());

// the target-group select; since 1.8.0 the form also has "Group alerts per device" (alert grouping)
const GROUP = /^Group(?! alerts)/;

function renderForm(groupId?: number) {
  render(
    <QueryClientProvider
      client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}
    >
      <ThemeProvider>
        <ToastProvider>
          <MemoryRouter>
            <AuthProvider>
              <DeviceFormModal open onClose={() => undefined} groupId={groupId} />
            </AuthProvider>
          </MemoryRouter>
        </ToastProvider>
      </ThemeProvider>
    </QueryClientProvider>,
  );
}

describe('device form: the target group when the tree loads late', () => {
  it('opened before the tree arrived, the first group is chosen and Save sends it', async () => {
    renderForm();
    const dlg = await screen.findByRole('dialog');
    fireEvent.change(within(dlg).getByRole('textbox', { name: /^Name/ }), {
      target: { value: 'sw1' },
    });
    fireEvent.change(within(dlg).getByRole('textbox', { name: /^Host/ }), {
      target: { value: '10.0.0.1' },
    });
    expect(within(dlg).getByRole('button', { name: 'Save' })).toBeDisabled();
    await act(async () => releaseTree());
    await waitFor(() => expect(within(dlg).getByRole('button', { name: 'Save' })).toBeEnabled());
    expect((within(dlg).getByRole('combobox', { name: GROUP }) as HTMLSelectElement).value).toBe(
      '5',
    );
    fireEvent.click(within(dlg).getByRole('button', { name: 'Save' }));
    await waitFor(() => expect(posts).toHaveLength(1));
    expect(posts[0]).toMatchObject({ name: 'sw1', host: '10.0.0.1', group_id: 5 });
  });

  it('a contextual group wins over the first one', async () => {
    renderForm(6);
    const dlg = await screen.findByRole('dialog');
    await act(async () => releaseTree());
    await waitFor(() =>
      expect((within(dlg).getByRole('combobox', { name: GROUP }) as HTMLSelectElement).value).toBe(
        '6',
      ),
    );
  });
});
