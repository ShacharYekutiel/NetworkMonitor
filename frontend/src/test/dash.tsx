// [dash-D1] Test helpers for the dashboard builder (Vitest only; never imported by the app).
import type { ReactNode } from 'react';
import { vi } from 'vitest';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { MemoryRouter, Route, Routes } from 'react-router';
import { AuthProvider } from '../hooks/auth';
import { ToastProvider } from '../components/toast';
import { ThemeProvider } from '../hooks/theme';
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
    /** the account preferences (PATCH /api/auth/me merges into them, null removes a key) */
    prefs?: Record<string, unknown>;
  },
  more?: FetchRoute,
): FetchRoute {
  const prefs: Record<string, unknown> = { ...(opts.prefs ?? {}) };
  const user = () => ({
    ...(opts.role === 'viewer' ? viewerUser : adminUser),
    language: opts.lang ?? 'en',
    preferences: { ...prefs },
  });
  return (method, url, body) => {
    if (method === 'GET' && url.startsWith('/api/setup/status'))
      return { status: 200, body: { setup_required: false } };
    if (method === 'GET' && url.startsWith('/api/auth/me'))
      return { status: 200, body: { user: user() } };
    if (method === 'PATCH' && url.startsWith('/api/auth/me')) {
      const p = (body as { preferences?: Record<string, unknown> }).preferences ?? {};
      for (const [k, v] of Object.entries(p)) {
        if (v === null) delete prefs[k];
        else prefs[k] = v;
      }
      return { status: 200, body: { user: user() } };
    }
    if (url.startsWith('/api/settings/public'))
      return {
        status: 200,
        body: {
          default_language: opts.lang ?? 'en',
          features: { dashboards: !!opts.dashboards, user_teams: !!opts.teams },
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
    <ThemeProvider>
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
    </ThemeProvider>
  );
}

export type HCall = { method: string; url: string; body: unknown; headers: Record<string, string> };

/** Like mockFetch, but records the request headers too (If-Match). */
export function mockFetchHeaders(route: FetchRoute): HCall[] {
  const calls: HCall[] = [];
  vi.stubGlobal(
    'fetch',
    vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = typeof input === 'string' ? input : input.toString();
      const method = (init?.method ?? 'GET').toUpperCase();
      const body = init?.body ? JSON.parse(String(init.body)) : undefined;
      const headers = { ...((init?.headers as Record<string, string>) ?? {}) };
      calls.push({ method, url, body, headers });
      const r = route(method, url, body) ?? {
        status: 404,
        body: { error: { code: 'not_found', message: 'nf', details: null } },
      };
      return new Response(r.body === undefined ? null : JSON.stringify(r.body), {
        status: r.status,
        headers: { 'Content-Type': 'application/json' },
      });
    }),
  );
  return calls;
}

/** window.matchMedia answering `(min-width: N)` for a viewport of `width` px. */
export function stubViewport(width: number): void {
  vi.stubGlobal('matchMedia', (q: string) => {
    const m = /min-width:\s*(\d+)px/.exec(q);
    return {
      matches: m ? width >= Number(m[1]) : false,
      media: q,
      addEventListener: () => undefined,
      removeEventListener: () => undefined,
    };
  });
}
