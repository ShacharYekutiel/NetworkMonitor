// [ws-burst] x [dash-D1] / [infra-*] (1.9.0 integration): a `resync` frame refetches the infra line's
// queries too. Before the outbox, a burst closed the socket (1008) and the reconnect's refetch reached
// every live query; the socket now stays open, so the `resync` refetch must reach the same ones:
// dashboards (builder data, the kiosk's dashboard), infra cards and views, not only network pages.
// Only the one-off probes / searches of lib/liveResync NOT_LIVE are left alone (never network-scoped).
import { afterEach, describe, expect, it, vi } from 'vitest';
import { render, screen, waitFor } from '@testing-library/react';
import { QueryClient, QueryClientProvider, useQuery } from '@tanstack/react-query';
import { MemoryRouter } from 'react-router';
import { qkDash } from '../api/dashboards';
import { qkInfra } from '../api/infra';
import { AuthProvider } from './auth';
import { LiveProvider } from './live';

class FakeWs {
  static OPEN = 1;
  static all: FakeWs[] = [];
  readyState = 0;
  sent: string[] = [];
  onopen: (() => void) | null = null;
  onclose: ((e: { code: number }) => void) | null = null;
  onmessage: ((e: { data: string }) => void) | null = null;
  onerror: (() => void) | null = null;
  constructor() {
    FakeWs.all.push(this);
  }
  send(s: string) {
    this.sent.push(s);
  }
  close() {}
  open() {
    this.readyState = 1;
    this.onopen?.();
  }
}

const counts: Record<string, number> = {};
function Probe({ name, qk }: { name: string; qk: readonly unknown[] }) {
  const q = useQuery({
    queryKey: qk,
    queryFn: async () => (counts[name] = (counts[name] ?? 0) + 1),
    staleTime: Infinity,
  });
  return <span data-testid={name}>{String(q.data ?? '')}</span>;
}

afterEach(() => {
  vi.unstubAllGlobals();
  FakeWs.all = [];
  for (const k of Object.keys(counts)) delete counts[k];
});

describe('[ws-burst] resync reaches the infra line', () => {
  it('a resync frame refetches dashboard data, an infra card and an infra view (the socket stays open)', async () => {
    vi.stubGlobal('WebSocket', FakeWs);
    vi.stubGlobal(
      'fetch',
      vi.fn(async (input: RequestInfo | URL) => {
        const url = typeof input === 'string' ? input : input.toString();
        const json = (body: unknown) =>
          new Response(JSON.stringify(body), {
            status: 200,
            headers: { 'Content-Type': 'application/json' },
          });
        if (url.startsWith('/api/setup/status')) return json({ setup_required: false });
        if (url.startsWith('/api/auth/me'))
          return json({
            user: { id: 1, username: 'admin', role: 'admin', language: 'en', is_active: true },
          });
        if (url.startsWith('/api/settings/public'))
          return json({ default_language: 'en', features: {} });
        return json({});
      }),
    );
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    render(
      <QueryClientProvider client={qc}>
        <MemoryRouter>
          <AuthProvider>
            <LiveProvider>
              <Probe name="dashboard" qk={qkDash.data(5, 3, {})} />
              <Probe name="infraCard" qk={qkInfra.collection(9)} />
              <Probe name="infraView" qk={qkInfra.view(4, 'vms', {})} />
              <Probe name="search" qk={['mac-search', { q: 'aa' }]} />
            </LiveProvider>
          </AuthProvider>
        </MemoryRouter>
      </QueryClientProvider>,
    );
    await waitFor(() => expect(FakeWs.all).toHaveLength(1));
    const ws = FakeWs.all[0];
    ws.open();
    await waitFor(() =>
      expect(['dashboard', 'infraCard', 'infraView', 'search'].map((n) => counts[n])).toEqual([
        1, 1, 1, 1,
      ]),
    );
    ws.onmessage?.({
      data: JSON.stringify({ type: 'resync', ts: '', data: { reason: 'overflow', dropped: 12 } }),
    });
    await waitFor(() => expect(counts.dashboard).toBe(2));
    await waitFor(() => expect(counts.infraCard).toBe(2));
    await waitFor(() => expect(counts.infraView).toBe(2));
    expect(counts.search).toBe(1); // a search the user ran is not repeated
    expect(FakeWs.all).toHaveLength(1); // no reconnect: the same socket
    expect(screen.getByTestId('dashboard')).toHaveTextContent('2');
  });
});
