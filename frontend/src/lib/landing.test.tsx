import { afterEach, beforeAll, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { MemoryRouter, useLocation } from 'react-router';
import i18n from '../i18n';
import { ToastProvider } from '../components/toast';
import { AuthProvider, useAuth } from '../hooks/auth';
import { ThemeProvider } from '../hooks/theme';
import { AppRoutes } from '../router';
import { isAdminOnlyPath, landingPath } from './landing';

beforeAll(async () => {
  await i18n.changeLanguage('en');
});
afterEach(() => vi.unstubAllGlobals());

describe('[1.7.0] landing page after sign-in', () => {
  it('admin-only pages send a viewer to the dashboard', () => {
    expect(isAdminOnlyPath('/settings')).toBe(true);
    expect(isAdminOnlyPath('/settings?tab=features')).toBe(true);
    expect(isAdminOnlyPath('/discovery/scans/3')).toBe(true);
    expect(isAdminOnlyPath('/settingsx')).toBe(false);
    expect(isAdminOnlyPath('/devices/3')).toBe(false);
    expect(landingPath('/settings', 'viewer')).toBe('/');
    expect(landingPath('/settings', 'admin')).toBe('/settings');
    expect(landingPath('/devices/3?tab=ports', 'viewer')).toBe('/devices/3?tab=ports');
    expect(landingPath(undefined, 'admin')).toBe('/');
    expect(landingPath('/login', 'admin')).toBe('/');
  });
});

const user = (id: number, role: string) => ({
  id,
  username: `u${id}`,
  email: null,
  role,
  language: 'en',
  is_active: true,
  last_login_at: null,
  created_at: '',
  preferences: {},
});

function Where() {
  const loc = useLocation();
  const { logout } = useAuth();
  return (
    <>
      <span data-testid="where">{loc.pathname}</span>
      <span data-testid="from">
        {String((loc.state as { from?: string } | null)?.from ?? 'none')}
      </span>
      <button onClick={() => void logout()}>do-logout</button>
    </>
  );
}

describe('[1.7.0] logout forgets the page the previous user was on', () => {
  it('admin on /settings logs out; a viewer signing in lands on the dashboard', async () => {
    let signedIn: ReturnType<typeof user> | null = user(1, 'admin');
    vi.stubGlobal(
      'fetch',
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = typeof input === 'string' ? input : input.toString();
        const method = (init?.method ?? 'GET').toUpperCase();
        const json = (status: number, b: unknown) =>
          new Response(JSON.stringify(b), {
            status,
            headers: { 'Content-Type': 'application/json' },
          });
        if (url.startsWith('/api/setup/status')) return json(200, { setup_required: false });
        if (url.startsWith('/api/auth/logout')) {
          signedIn = null;
          return new Response(null, { status: 204 });
        }
        if (url.startsWith('/api/auth/login') && method === 'POST') {
          signedIn = user(2, 'viewer');
          return json(200, { user: signedIn });
        }
        if (url.startsWith('/api/auth/me'))
          return signedIn
            ? json(200, { user: signedIn })
            : json(401, { error: { code: 'unauthenticated', message: 'x', details: null } });
        return json(404, { error: { code: 'not_found', message: 'nf', details: null } });
      }),
    );
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    render(
      <QueryClientProvider client={qc}>
        <ThemeProvider>
          <ToastProvider>
            <MemoryRouter initialEntries={['/settings']}>
              <AuthProvider>
                <Where />
                <AppRoutes />
              </AuthProvider>
            </MemoryRouter>
          </ToastProvider>
        </ThemeProvider>
      </QueryClientProvider>,
    );
    await waitFor(() => expect(screen.getByTestId('where')).toHaveTextContent('/settings'));
    fireEvent.click(screen.getByText('do-logout'));
    await waitFor(() => expect(screen.getByTestId('where')).toHaveTextContent('/login'));
    expect(screen.getByTestId('from')).toHaveTextContent('none');
    fireEvent.change(await screen.findByLabelText(/Username/), { target: { value: 'viewer' } });
    fireEvent.change(screen.getByLabelText(/Password/), { target: { value: 'pw' } });
    fireEvent.click(screen.getByRole('button', { name: 'Sign in' }));
    await waitFor(() => expect(screen.getByTestId('where')).toHaveTextContent(/^\/$/));
  });
});

describe('a viewer opening an admin-only page directly', () => {
  it.each(['en', 'he'] as const)(
    '/settings shows the message and a link back to the dashboard (%s)',
    async (lang) => {
      await i18n.changeLanguage(lang);
      const viewer = { ...user(2, 'viewer'), language: lang };
      vi.stubGlobal(
        'fetch',
        vi.fn(async (input: RequestInfo | URL) => {
          const url = typeof input === 'string' ? input : input.toString();
          const json = (status: number, b: unknown) =>
            new Response(JSON.stringify(b), {
              status,
              headers: { 'Content-Type': 'application/json' },
            });
          if (url.startsWith('/api/setup/status')) return json(200, { setup_required: false });
          if (url.startsWith('/api/auth/me')) return json(200, { user: viewer });
          return json(404, { error: { code: 'not_found', message: 'nf', details: null } });
        }),
      );
      const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
      render(
        <QueryClientProvider client={qc}>
          <ThemeProvider>
            <ToastProvider>
              <MemoryRouter initialEntries={['/settings']}>
                <AuthProvider>
                  <Where />
                  <AppRoutes />
                </AuthProvider>
              </MemoryRouter>
            </ToastProvider>
          </ThemeProvider>
        </QueryClientProvider>,
      );
      const box = await screen.findByTestId('forbidden');
      expect(box).toHaveTextContent(i18n.t('errors.forbidden'));
      const back = screen.getByRole('link', { name: i18n.t('errors.backToDashboard') });
      expect(back.textContent).toBe(lang === 'he' ? 'חזרה ללוח הבקרה' : 'Back to the dashboard');
      fireEvent.click(back);
      await waitFor(() => expect(screen.getByTestId('where')).toHaveTextContent(/^\/$/));
      await i18n.changeLanguage('en');
    },
  );
});
