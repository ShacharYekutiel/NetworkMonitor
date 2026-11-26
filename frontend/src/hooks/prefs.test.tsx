// [prefs] useAccountPref: optimistic update, coalesced PATCH, rollback, one-time adoption
// of the browser's earlier per-browser value, convergence on focus, signed-out fallback, theme hint.
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { MemoryRouter } from 'react-router';
import type { ReactNode } from 'react';
import i18n from '../i18n';
import { ToastProvider } from '../components/toast';
import { adoptedKey, asBool, readJson, writeJson } from '../lib/prefs';
import { AuthProvider, useAuth } from './auth';
import { useAccountPref, useLogsLive } from './prefs';
import { THEME_KEY, ThemeProvider, useTheme } from './theme';

type Call = { method: string; body: unknown };

let account: Record<string, unknown>;
let userId: number;
let failPatch: boolean;
let calls: Call[];

const me = () => ({
  user: {
    id: userId,
    username: `u${userId}`,
    email: null,
    role: 'viewer',
    language: 'en',
    is_active: true,
    last_login_at: null,
    created_at: '',
    preferences: { ...account },
  },
});

function stub() {
  vi.stubGlobal(
    'fetch',
    vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = typeof input === 'string' ? input : input.toString();
      const method = (init?.method ?? 'GET').toUpperCase();
      const body = init?.body ? JSON.parse(String(init.body)) : undefined;
      const json = (status: number, b: unknown) =>
        new Response(JSON.stringify(b), {
          status,
          headers: { 'Content-Type': 'application/json' },
        });
      if (url.startsWith('/api/setup/status')) return json(200, { setup_required: false });
      if (url.startsWith('/api/auth/me')) {
        calls.push({ method, body });
        if (method === 'PATCH') {
          if (failPatch)
            return json(500, { error: { code: 'internal_error', message: 'x', details: null } });
          for (const [k, v] of Object.entries((body as { preferences: object }).preferences))
            if (v === null) delete account[k];
            else account[k] = v;
        }
        return json(200, me());
      }
      return json(404, { error: { code: 'not_found', message: 'nf', details: null } });
    }),
  );
}

const patches = () => calls.filter((c) => c.method === 'PATCH');

function wrap(children: ReactNode) {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return (
    <QueryClientProvider client={qc}>
      <ThemeProvider>
        <ToastProvider>
          <MemoryRouter>
            <AuthProvider>{children}</AuthProvider>
          </MemoryRouter>
        </ToastProvider>
      </ThemeProvider>
    </QueryClientProvider>
  );
}

const legacyOf = (key: string) => ({
  normalize: asBool,
  legacy: {
    read: () => asBool(readJson(key)),
    write: (v: boolean) => writeJson(key, v),
  },
});

function Probe() {
  const [stale, setStale] = useAccountPref(
    'topology.stale',
    true,
    legacyOf('netmon.topology.stale'),
  );
  const [traffic, setTraffic] = useAccountPref(
    'topology.traffic',
    false,
    legacyOf('netmon.topology.traffic'),
  );
  const [live, setLive] = useLogsLive();
  const { choice, setChoice } = useTheme();
  return (
    <div>
      <span data-testid="stale">{String(stale)}</span>
      <span data-testid="traffic">{String(traffic)}</span>
      <span data-testid="live">{String(live)}</span>
      <span data-testid="theme">{choice}</span>
      <button onClick={() => setStale((v) => !v)}>stale</button>
      <button onClick={() => setTraffic((v) => !v)}>traffic</button>
      <button onClick={() => setLive(true)}>live</button>
      <button onClick={() => setChoice('dark')}>dark</button>
    </div>
  );
}

const text = (id: string) => screen.getByTestId(id).textContent;

/** Rendered and signed in (the account's values are shown). */
async function mount() {
  const view = render(wrap(<Probe />));
  await waitFor(() => expect(calls.some((c) => c.method === 'GET')).toBe(true));
  await act(async () => {
    await new Promise((r) => setTimeout(r, 0));
  });
  return view;
}

beforeEach(async () => {
  await i18n.changeLanguage('en');
  localStorage.clear();
  account = {};
  userId = 7;
  failPatch = false;
  calls = [];
  stub();
});
afterEach(() => {
  vi.unstubAllGlobals();
});

describe('[prefs] useAccountPref', () => {
  it('shows the defaults of an empty account and sends nothing', async () => {
    await mount();
    expect(text('stale')).toBe('true');
    expect(text('traffic')).toBe('false');
    expect(text('live')).toBe('false');
    expect(text('theme')).toBe('system');
    await new Promise((r) => setTimeout(r, 400));
    expect(patches()).toEqual([]);
  });

  it('shows the account values', async () => {
    account = { 'topology.stale': false, 'logs.live': true, theme: 'dark' };
    await mount();
    expect(text('stale')).toBe('false');
    expect(text('live')).toBe('true');
    await waitFor(() => expect(text('theme')).toBe('dark'));
    // the theme is kept as this browser's render hint
    expect(localStorage.getItem(THEME_KEY)).toBe('dark');
  });

  it('updates at once and coalesces quick changes into one PATCH', async () => {
    await mount();
    fireEvent.click(screen.getByText('stale'));
    fireEvent.click(screen.getByText('traffic'));
    fireEvent.click(screen.getByText('stale'));
    fireEvent.click(screen.getByText('stale'));
    expect(text('stale')).toBe('false');
    expect(text('traffic')).toBe('true');
    await waitFor(() => expect(patches()).toHaveLength(1));
    expect(patches()[0].body).toEqual({
      preferences: { 'topology.stale': false, 'topology.traffic': true },
    });
    expect(account).toEqual({ 'topology.stale': false, 'topology.traffic': true });
    expect(text('stale')).toBe('false');
    // nothing is written to this browser's storage while signed in
    expect(localStorage.getItem('netmon.topology.stale')).toBeNull();
  });

  it('a change made while a PATCH is in flight is sent after it (never in parallel)', async () => {
    await mount();
    fireEvent.click(screen.getByText('stale'));
    await waitFor(() => expect(patches()).toHaveLength(1));
    fireEvent.click(screen.getByText('stale'));
    await waitFor(() => expect(patches()).toHaveLength(2));
    expect(patches()[1].body).toEqual({ preferences: { 'topology.stale': true } });
    await waitFor(() => expect(account['topology.stale']).toBe(true));
    expect(text('stale')).toBe('true');
  });

  it('a change made just before the page unloads is sent at once (keepalive)', async () => {
    await mount();
    const fetchMock = vi.mocked(fetch);
    fireEvent.click(screen.getByText('live'));
    act(() => {
      window.dispatchEvent(new Event('pagehide'));
    });
    expect(patches()).toHaveLength(1);
    expect(patches()[0].body).toEqual({ preferences: { 'logs.live': true } });
    const init = fetchMock.mock.calls.find((c) => c[1]?.method === 'PATCH')?.[1];
    expect(init?.keepalive).toBe(true);
  });

  it('rolls back with a toast when the PATCH fails', async () => {
    account = { 'topology.traffic': true };
    await mount();
    failPatch = true;
    fireEvent.click(screen.getByText('traffic'));
    expect(text('traffic')).toBe('false');
    await waitFor(() => expect(text('traffic')).toBe('true'));
    expect(await screen.findByRole('status')).toHaveTextContent(
      'Could not save your view settings',
    );
    expect(account).toEqual({ 'topology.traffic': true });
  });

  it('adopts the browser value once into an account without one', async () => {
    localStorage.setItem('netmon.topology.stale', 'false');
    localStorage.setItem('netmon.logs.live', 'true');
    const view = await mount();
    // shown at once (no flash of the default), saved to the account in one request
    expect(text('stale')).toBe('false');
    expect(text('live')).toBe('true');
    await waitFor(() => expect(account).toEqual({ 'topology.stale': false, 'logs.live': true }));
    expect(patches()).toHaveLength(1);
    const marked = JSON.parse(localStorage.getItem(adoptedKey(7)) ?? '[]') as string[];
    expect(marked).toEqual(expect.arrayContaining(['topology.stale', 'logs.live', 'theme']));
    view.unmount();

    // the account loses the key (e.g. reset elsewhere): the browser value is not read again
    account = {};
    calls = [];
    await mount();
    expect(text('stale')).toBe('true');
    expect(text('live')).toBe('false');
    await new Promise((r) => setTimeout(r, 400));
    expect(patches()).toEqual([]);
  });

  it('a failed adoption keeps the browser value, is not marked and is offered again', async () => {
    localStorage.setItem('netmon.topology.stale', 'false');
    failPatch = true;
    const view = await mount();
    await waitFor(() => expect(patches()).toHaveLength(1));
    await act(async () => {
      await new Promise((r) => setTimeout(r, 50));
    });
    expect(text('stale')).toBe('false'); // still the browser value, not the default
    expect(readJson(adoptedKey(7))).not.toContain('topology.stale');
    expect(account).toEqual({});
    view.unmount();
    // the next page load offers it again, and this time it lands
    failPatch = false;
    calls = [];
    await mount();
    expect(text('stale')).toBe('false');
    await waitFor(() => expect(account).toEqual({ 'topology.stale': false }));
    await waitFor(() => expect(readJson(adoptedKey(7))).toContain('topology.stale'));
  });

  it('shows at most one failure toast per session', async () => {
    await mount();
    failPatch = true;
    fireEvent.click(screen.getByText('traffic'));
    await waitFor(() => expect(patches()).toHaveLength(1));
    await waitFor(() => expect(screen.getAllByRole('status')).toHaveLength(1));
    fireEvent.click(screen.getByText('stale'));
    await waitFor(() => expect(patches()).toHaveLength(2));
    await act(async () => {
      await new Promise((r) => setTimeout(r, 50));
    });
    expect(screen.getAllByRole('status')).toHaveLength(1);
    expect(text('stale')).toBe('true');
  });

  it('a User without preferences (users API) keeps the account preferences', async () => {
    account = { 'topology.traffic': true };
    function SetFromUsersApi() {
      const { user, setUser } = useAuth();
      return (
        <button
          onClick={() => {
            const { preferences: _drop, ...rest } = user!;
            void _drop;
            setUser({ ...rest, email: 'x@y.zz' });
          }}
        >
          users-api
        </button>
      );
    }
    render(
      wrap(
        <>
          <Probe />
          <SetFromUsersApi />
        </>,
      ),
    );
    await waitFor(() => expect(text('traffic')).toBe('true'));
    fireEvent.click(screen.getByText('users-api'));
    expect(text('traffic')).toBe('true');
  });

  it('an account value wins over the browser value (nothing adopted)', async () => {
    localStorage.setItem('netmon.topology.stale', 'false');
    account = { 'topology.stale': true };
    await mount();
    expect(text('stale')).toBe('true');
    await new Promise((r) => setTimeout(r, 400));
    expect(patches()).toEqual([]);
    expect(JSON.parse(localStorage.getItem(adoptedKey(7)) ?? '[]')).toContain('topology.stale');
  });

  it('adoption is per account: another user of this browser adopts its own copy', async () => {
    localStorage.setItem('netmon.topology.traffic', 'true');
    localStorage.setItem(adoptedKey(7), JSON.stringify(['topology.traffic']));
    userId = 8;
    await mount();
    expect(text('traffic')).toBe('true');
    await waitFor(() => expect(account).toEqual({ 'topology.traffic': true }));
  });

  it('adopts the theme hint into an account without a theme; the account theme wins', async () => {
    localStorage.setItem(THEME_KEY, 'light');
    const view = await mount();
    await waitFor(() => expect(account).toEqual({ theme: 'light' }));
    expect(text('theme')).toBe('light');
    fireEvent.click(screen.getByText('dark'));
    expect(text('theme')).toBe('dark');
    await waitFor(() => expect(account.theme).toBe('dark'));
    view.unmount();
    // another browser: its hint says light, the account says dark
    localStorage.clear();
    localStorage.setItem(THEME_KEY, 'light');
    await mount();
    await waitFor(() => expect(text('theme')).toBe('dark'));
    expect(localStorage.getItem(THEME_KEY)).toBe('dark');
  });

  it('converges with another browser when the window regains focus', async () => {
    await mount();
    expect(text('traffic')).toBe('false');
    account = { 'topology.traffic': true };
    await new Promise((r) => setTimeout(r, 2100)); // focus re-reads are throttled
    act(() => {
      window.dispatchEvent(new Event('focus'));
    });
    await waitFor(() => expect(text('traffic')).toBe('true'));
  });

  it('without the providers (signed out) keeps the old per-browser behaviour', () => {
    localStorage.setItem('netmon.topology.stale', 'false');
    function Bare() {
      const [v, set] = useAccountPref('topology.stale', true, legacyOf('netmon.topology.stale'));
      return <button onClick={() => set(!v)}>{String(v)}</button>;
    }
    render(<Bare />);
    expect(screen.getByRole('button')).toHaveTextContent('false');
    fireEvent.click(screen.getByRole('button'));
    expect(screen.getByRole('button')).toHaveTextContent('true');
    expect(localStorage.getItem('netmon.topology.stale')).toBe('true');
  });
});
