// [prefs] useAccountPref: optimistic update, coalesced PATCH, rollback, one-time adoption
// of the browser's earlier per-browser value, convergence on focus, signed-out fallback, theme hint.
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { MemoryRouter } from 'react-router';
import type { ReactNode } from 'react';
import type { User } from '../api/types';
import i18n from '../i18n';
import { ToastProvider } from '../components/toast';
import { ADOPTION_OWNER_KEY, adoptedKey, asBool, readJson, writeJson } from '../lib/prefs';
import { AuthProvider, useAuth } from './auth';
import { useAccountPref, useLogsLive } from './prefs';
import { THEME_HINT_KEY, THEME_KEY, ThemeProvider, useTheme } from './theme';

type Call = { method: string; url: string; body: unknown };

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

const isObj = (v: unknown): v is Record<string, unknown> =>
  typeof v === 'object' && v !== null && !Array.isArray(v);

/** RFC 7386, as the server applies it */
function mergePatch(target: unknown, patch: unknown): Record<string, unknown> {
  const out: Record<string, unknown> = isObj(target) ? { ...target } : {};
  for (const [k, v] of Object.entries(patch as Record<string, unknown>))
    if (v === null) delete out[k];
    else out[k] = isObj(v) ? mergePatch(out[k], v) : v;
  return out;
}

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
      if (url.startsWith('/api/auth/logout')) return new Response(null, { status: 204 });
      if (url.startsWith('/api/auth/me')) {
        calls.push({ method, url, body });
        if (method === 'PATCH') {
          if (failPatch)
            return json(500, { error: { code: 'internal_error', message: 'x', details: null } });
          const p = (body as { preferences: Record<string, unknown> }).preferences;
          // [1.9] /api/auth/me/preferences: a JSON merge patch; /api/auth/me: a value per key
          if (url.startsWith('/api/auth/me/preferences')) account = mergePatch(account, p);
          else
            for (const [k, v] of Object.entries(p))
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
  it('a change pending when the provider unmounts is still sent, and nothing touches React after', async () => {
    const view = await mount();
    const errors = vi.spyOn(console, 'error').mockImplementation(() => undefined);
    try {
      fireEvent.click(screen.getByText('stale'));
      view.unmount(); // before the debounce: the change must not be dropped
      await waitFor(() => expect(patches()).toHaveLength(1));
      expect(patches()[0].body).toEqual({ preferences: { 'topology.stale': false } });
      await new Promise((r) => setTimeout(r, 400)); // the request settles after the unmount
      expect(patches()).toHaveLength(1);
      expect(errors).not.toHaveBeenCalled();
    } finally {
      errors.mockRestore();
    }
  });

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
    // the theme is kept as this browser's render hint ([1.7.0] its own key, not the legacy one)
    expect(localStorage.getItem(THEME_HINT_KEY)).toBe('dark');
    expect(localStorage.getItem(THEME_KEY)).toBeNull();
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
    // [1.7.0] adopted: the old browser values are gone, this browser's adoption belongs to user 7
    expect(localStorage.getItem('netmon.topology.stale')).toBeNull();
    expect(localStorage.getItem('netmon.logs.live')).toBeNull();
    expect(readJson(ADOPTION_OWNER_KEY)).toEqual({ user: 7 });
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

  it('[1.7.0] adoption happens once per browser: another user never inherits the old values', async () => {
    localStorage.setItem('netmon.topology.traffic', 'true');
    // a 1.6.0 browser: user 7 already went through the adoption (per-user marker only)
    localStorage.setItem(adoptedKey(7), JSON.stringify(['topology.stale']));
    userId = 8;
    await mount();
    expect(text('traffic')).toBe('false');
    await new Promise((r) => setTimeout(r, 400));
    expect(patches()).toEqual([]);
    expect(account).toEqual({});
    expect(readJson(ADOPTION_OWNER_KEY)).toEqual({ user: 7 });
  });

  it('[1.7.0] the first account after the upgrade claims the old values; the next one gets none', async () => {
    localStorage.setItem('netmon.topology.traffic', 'true');
    localStorage.setItem(THEME_KEY, 'dark');
    account = { 'topology.traffic': false }; // user 7 has its own value: nothing to adopt there
    const view = await mount();
    expect(text('traffic')).toBe('false');
    await waitFor(() => expect(account.theme).toBe('dark'));
    expect(localStorage.getItem('netmon.topology.traffic')).toBeNull(); // removed all the same
    view.unmount();
    userId = 8;
    account = {};
    calls = [];
    localStorage.setItem('netmon.topology.traffic', 'true'); // even if it came back somehow
    await mount();
    expect(text('traffic')).toBe('false');
    await new Promise((r) => setTimeout(r, 400));
    expect(patches()).toEqual([]);
  });

  it("[1.7.0] owner defect: the previous user's theme never reaches a new account (logout, login)", async () => {
    account = { theme: 'light' };
    function Switch() {
      const { logout, signedIn, user } = useAuth();
      return (
        <>
          <span data-testid="who">{user ? user.id : 'none'}</span>
          <button onClick={() => void logout()}>logout</button>
          <button
            onClick={() => {
              userId = 8;
              account = {};
              signedIn(me().user as User);
            }}
          >
            login8
          </button>
        </>
      );
    }
    // every render of the pair (account, theme shown): checked as a whole, not at one moment
    const seen: string[] = [];
    function Record() {
      const { user } = useAuth();
      const { choice } = useTheme();
      seen.push(`${user ? user.id : 'none'}:${choice}`);
      return null;
    }
    render(
      wrap(
        <>
          <Probe />
          <Switch />
          <Record />
        </>,
      ),
    );
    await waitFor(() => expect(text('theme')).toBe('light'));
    expect(localStorage.getItem(THEME_HINT_KEY)).toBe('light'); // the paint hint
    fireEvent.click(screen.getByText('logout'));
    await waitFor(() => expect(text('who')).toBe('none'));
    // signed out: the cache is gone and the login page shows the system theme - from the very
    // first render without the account on (never 'none:light', not even for one render)
    expect(localStorage.getItem(THEME_HINT_KEY)).toBeNull();
    expect(localStorage.getItem(THEME_KEY)).toBeNull();
    expect(text('theme')).toBe('system');
    const after = seen.slice(seen.indexOf('7:light'));
    const signedOut = after.filter((x) => x.startsWith('none:'));
    expect(signedOut.length).toBeGreaterThan(0);
    expect(signedOut.filter((x) => x !== 'none:system')).toEqual([]);
    calls = [];
    fireEvent.click(screen.getByText('login8'));
    await waitFor(() => expect(text('who')).toBe('8'));
    await new Promise((r) => setTimeout(r, 400));
    expect(patches()).toEqual([]);
    expect(account).toEqual({});
    expect(text('theme')).toBe('system');
  });

  it('[1.7.0] the paint hint alone (no legacy value) is never adopted, even by the owner', async () => {
    localStorage.setItem(THEME_HINT_KEY, 'dark');
    await mount();
    await new Promise((r) => setTimeout(r, 400));
    expect(patches()).toEqual([]);
    expect(account).toEqual({});
    expect(text('theme')).toBe('system');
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
    expect(localStorage.getItem(THEME_KEY)).toBeNull(); // adopted: the legacy key is gone
    // another browser: its hint says light, the account says dark
    localStorage.clear();
    localStorage.setItem(THEME_HINT_KEY, 'light');
    await mount();
    await waitFor(() => expect(text('theme')).toBe('dark'));
    expect(localStorage.getItem(THEME_HINT_KEY)).toBe('dark');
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

// [1.9] Owner decision 9: a change sends only the changed key, and of an object value only the
// changed fields (PATCH /api/auth/me/preferences, a JSON merge patch), so another window's change
// to another key or another field of the same key is never overwritten.
type LogView = { sort?: { col: string; dir: string }; hidden?: string[] };
const asView = (v: unknown) => (isObj(v) ? (v as LogView) : undefined);

function ViewProbe() {
  const [view, setView] = useAccountPref<LogView>(
    'notification_log.view',
    {},
    {
      normalize: asView,
    },
  );
  const [tree, setTree] = useAccountPref<Record<string, boolean>>(
    'tree.expanded',
    {},
    {
      normalize: (v) => (isObj(v) ? (v as Record<string, boolean>) : undefined),
    },
  );
  return (
    <div>
      <span data-testid="view">{JSON.stringify(view)}</span>
      <span data-testid="tree">{JSON.stringify(tree)}</span>
      <button onClick={() => setView((v) => ({ ...v, hidden: [...(v.hidden ?? []), 'channel'] }))}>
        hide
      </button>
      <button onClick={() => setView((v) => ({ hidden: v.hidden }))}>unsort</button>
      <button onClick={() => setView((v) => ({ ...v }))}>same</button>
      <button onClick={() => setTree((t) => ({ ...t, g9: true }))}>open</button>
    </div>
  );
}

async function mountView() {
  render(wrap(<ViewProbe />));
  await waitFor(() => expect(calls.some((c) => c.method === 'GET')).toBe(true));
  await act(async () => {
    await new Promise((r) => setTimeout(r, 0));
  });
}

describe('[1.9] decision 9: only the changed preference is saved', () => {
  it("sends only the changed field of an object value, and keeps another window's change", async () => {
    account = {
      'notification_log.view': { sort: { col: 'time', dir: 'asc' }, hidden: ['rule'] },
      'tree.expanded': { g1: true },
      theme: 'dark',
    };
    await mountView();
    // another window changes the sort and the tree meanwhile (this window has not seen it)
    account = {
      ...account,
      'notification_log.view': { sort: { col: 'channel', dir: 'desc' }, hidden: ['rule'] },
      'tree.expanded': { g1: true, d4: false },
    };
    fireEvent.click(screen.getByText('hide'));
    fireEvent.click(screen.getByText('open'));
    await waitFor(() => expect(patches()).toHaveLength(1));
    expect(patches()[0].url).toBe('/api/auth/me/preferences');
    expect(patches()[0].body).toEqual({
      preferences: {
        'notification_log.view': { hidden: ['rule', 'channel'] },
        'tree.expanded': { g9: true },
      },
    });
    // both windows' changes survive, and this window now shows the merged answer
    expect(account).toEqual({
      'notification_log.view': {
        sort: { col: 'channel', dir: 'desc' },
        hidden: ['rule', 'channel'],
      },
      'tree.expanded': { g1: true, d4: false, g9: true },
      theme: 'dark',
    });
    await waitFor(() =>
      expect(JSON.parse(text('view') ?? '')).toEqual({
        sort: { col: 'channel', dir: 'desc' },
        hidden: ['rule', 'channel'],
      }),
    );
    expect(JSON.parse(text('tree') ?? '')).toEqual({ g1: true, d4: false, g9: true });
  });

  it('a removed field is sent as null; an unchanged value sends nothing', async () => {
    account = { 'notification_log.view': { sort: { col: 'time', dir: 'asc' }, hidden: ['rule'] } };
    await mountView();
    fireEvent.click(screen.getByText('same'));
    await new Promise((r) => setTimeout(r, 400));
    expect(patches()).toEqual([]);
    fireEvent.click(screen.getByText('unsort'));
    await waitFor(() => expect(patches()).toHaveLength(1));
    expect(patches()[0].body).toEqual({ preferences: { 'notification_log.view': { sort: null } } });
    expect(account).toEqual({ 'notification_log.view': { hidden: ['rule'] } });
  });

  it('the answer to one request does not clobber a key changed after it was sent', async () => {
    account = { 'notification_log.view': { hidden: [] } };
    await mountView();
    fireEvent.click(screen.getByText('hide'));
    await waitFor(() => expect(patches()).toHaveLength(1));
    // changed while the first request is in flight: its answer lacks g9
    fireEvent.click(screen.getByText('open'));
    expect(JSON.parse(text('tree') ?? '')).toEqual({ g9: true });
    await waitFor(() => expect(patches()).toHaveLength(2));
    expect(patches()[1].body).toEqual({ preferences: { 'tree.expanded': { g9: true } } });
    expect(JSON.parse(text('tree') ?? '')).toEqual({ g9: true });
    expect(JSON.parse(text('view') ?? '')).toEqual({ hidden: ['channel'] });
  });
});
