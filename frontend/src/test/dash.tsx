// [dash-D1] Test helpers for the dashboard builder (Vitest only; never imported by the app).
import type { ReactNode } from 'react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { MemoryRouter, Route, Routes } from 'react-router';
import { AuthProvider } from '../hooks/auth';
import { ToastProvider } from '../components/toast';
import { adminUser, type Route as FetchRoute } from './v13';

export const viewerUser = { ...adminUser, id: 2, username: 'viewer', role: 'viewer' };

/** Auth boot + public settings with the given infra toggles, then `more`. */
export function dashRoutes(
  opts: {
    dashboards?: boolean;
    teams?: boolean;
    role?: 'admin' | 'viewer';
    /** the account language (the auth boot switches the UI to it) */
    lang?: 'en' | 'he';
  },
  more?: FetchRoute,
): FetchRoute {
  return (method, url, body) => {
    if (method === 'GET' && url.startsWith('/api/setup/status'))
      return { status: 200, body: { setup_required: false } };
    if (method === 'GET' && url.startsWith('/api/auth/me'))
      return {
        status: 200,
        body: {
          user: {
            ...(opts.role === 'viewer' ? viewerUser : adminUser),
            language: opts.lang ?? 'en',
          },
        },
      };
    if (url.startsWith('/api/settings/public'))
      return {
        status: 200,
        body: {
          default_language: opts.lang ?? 'en',
          features: { dashboards: !!opts.dashboards, teams: !!opts.teams },
        },
      };
    return more?.(method, url, body);
  };
}

/** Providers + a router at `path`, rendering `element` at the route `pattern`. */
export function DashWrap({
  children,
  path = '/',
  pattern = '*',
  qc,
}: {
  children: ReactNode;
  path?: string;
  pattern?: string;
  qc?: QueryClient;
}) {
  const client = qc ?? new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return (
    <QueryClientProvider client={client}>
      <ToastProvider>
        <MemoryRouter initialEntries={[path]}>
          <AuthProvider>
            <Routes>
              <Route path={pattern} element={children} />
            </Routes>
          </AuthProvider>
        </MemoryRouter>
      </ToastProvider>
    </QueryClientProvider>
  );
}
