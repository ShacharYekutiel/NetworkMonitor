// [ops] The top-bar button, the panel (popover and phone sheet), the completion toasts,
// OperationProgress and the account section.
import { afterEach, beforeAll, beforeEach, describe, expect, it, vi } from 'vitest';
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { MemoryRouter, useLocation } from 'react-router';
import { useState, type ReactNode } from 'react';
import i18n from '../../i18n';
import type { Operation, OperationKind, OperationSummary } from '../../api/operations';
import { qkOps } from '../../api/operations';
import { AuthProvider } from '../../hooks/auth';
import { resetOwnScreens, useOwnScreen } from '../../hooks/operations';
import { applyLiveMessage, InvalidationBatcher } from '../../lib/liveCache';
import { resetOperationsLive } from '../../lib/operationsCache';
import { formatDateTime } from '../../lib/format';
import { adminUser, mockFetch, type Call } from '../../test/v13';
import { ToastProvider } from '../toast';
import { OperationsButton } from './OperationsButton';
import { OperationProgress } from './OperationProgress';
import { OperationToasts } from './OperationToasts';
import { OperationsPrefsCard } from './OperationsPrefs';
import { DialogProgress, useOperationDialog } from './OperationDialog';

const ZERO: OperationSummary = {
  running: 0,
  queued: 0,
  unseen: 0,
  unseen_failed: 0,
  unseen_partial: 0,
};

function op(
  id: number,
  extra: Partial<Operation> = {},
  kind: OperationKind = 'sensors.bulk_delete',
): Operation {
  return {
    id,
    kind,
    origin: 'user',
    params: { sensors: 10 },
    target: null,
    state: 'succeeded',
    progress: { done: 10, total: 10, unit: 'sensors' },
    counters: { deleted: 10 },
    failures_total: 0,
    failures_stored: 0,
    results_total: 0,
    results_stored: 0,
    warnings: [],
    warnings_total: 0,
    error_code: null,
    error: null,
    result: null,
    file: null,
    cancellable: false,
    cancel_requested: false,
    rerun: false,
    created_at: '2026-12-03T08:00:00Z',
    started_at: '2026-12-03T08:00:00Z',
    updated_at: '2026-12-03T08:00:05Z',
    finished_at: '2026-12-03T08:00:05Z',
    seen: false,
    dismissed: false,
    ...extra,
  };
}
const running = (id: number, extra: Partial<Operation> = {}, kind?: OperationKind) =>
  op(
    id,
    {
      state: 'running',
      finished_at: null,
      cancellable: true,
      progress: { done: 4, total: 10, unit: 'sensors' },
      counters: {},
      ...extra,
    },
    kind,
  );

type Opts = {
  summary?: OperationSummary;
  active?: Operation[];
  finished?: Operation[];
  prefs?: Record<string, unknown>;
  failList?: boolean;
  detail?: Operation;
};

function routes(o: Opts) {
  return (method: string, url: string) => {
    if (method === 'GET' && url.startsWith('/api/setup/status'))
      return { status: 200, body: { setup_required: false } };
    if (url.startsWith('/api/auth/me')) {
      return { status: 200, body: { user: { ...adminUser, preferences: o.prefs ?? {} } } };
    }
    if (method === 'GET' && url.startsWith('/api/operations/summary'))
      return { status: 200, body: o.summary ?? ZERO };
    if (method === 'GET' && url.startsWith('/api/operations?')) {
      if (o.failList)
        return { status: 500, body: { error: { code: 'internal_error', message: 'x' } } };
      const view = new URL(url, 'http://x').searchParams.get('view');
      const items = view === 'active' ? (o.active ?? []) : (o.finished ?? []);
      return {
        status: 200,
        body: { items, total: items.length, page: 1, page_size: 20, summary: o.summary ?? ZERO },
      };
    }
    if (method === 'POST' && (url === '/api/operations/seen' || url === '/api/operations/dismiss'))
      return { status: 200, body: { summary: o.summary ?? ZERO, dismissed: 1 } };
    if (method === 'POST' && /\/api\/operations\/\d+\/cancel$/.test(url) && o.detail)
      return { status: 202, body: { ...o.detail, cancel_requested: true } };
    if (method === 'GET' && o.detail && url === `/api/operations/${o.detail.id}`)
      return { status: 200, body: o.detail };
    return undefined;
  };
}

function Where() {
  const l = useLocation();
  return <span data-testid="where">{l.pathname + l.search}</span>;
}

let qc: QueryClient;
function mount(ui: ReactNode, o: Opts = {}, path = '/'): Call[] {
  const calls = mockFetch(routes(o));
  qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(
    <QueryClientProvider client={qc}>
      <ToastProvider>
        <MemoryRouter initialEntries={[path]}>
          <AuthProvider>
            {ui}
            <Where />
          </AuthProvider>
        </MemoryRouter>
      </ToastProvider>
    </QueryClientProvider>,
  );
  return calls;
}

function viewport(width: number) {
  vi.stubGlobal('matchMedia', (q: string) => {
    const min = /min-width:\s*(\d+)px/.exec(q);
    return {
      matches: min ? width >= Number(min[1]) : false,
      media: q,
      addEventListener: () => {},
      removeEventListener: () => {},
    };
  });
}

function frame(o: Operation) {
  const batch = new InvalidationBatcher(qc);
  act(() =>
    applyLiveMessage(
      qc,
      { type: 'operation.update', ts: '', data: { id: o.id, operation: o } },
      batch,
    ),
  );
  batch.dispose();
}

beforeAll(async () => {
  await i18n.changeLanguage('en');
});
beforeEach(() => {
  resetOwnScreens();
  viewport(1280);
});
afterEach(() => {
  vi.unstubAllGlobals();
  vi.useRealTimers();
});

describe('[ops] top-bar button', () => {
  it('shows the running count, the ring and the exact accessible name', async () => {
    mount(<OperationsButton />, { summary: { ...ZERO, running: 2, unseen: 1 } });
    const btn = await screen.findByRole('button', {
      name: 'My operations, 2 running, 1 finished not seen',
    });
    expect(btn).toHaveAttribute('aria-haspopup', 'dialog');
    expect(btn).toHaveAttribute('aria-expanded', 'false');
    expect(screen.getByTestId('ops-badge')).toHaveTextContent('2');
    expect(screen.getByTestId('ops-ring')).toBeInTheDocument();
    expect(screen.queryByTestId('ops-dot')).toBeNull();
  });

  it('99+ is visual only; the name keeps the exact number', async () => {
    mount(<OperationsButton />, { summary: { ...ZERO, running: 140, queued: 10 } });
    await screen.findByRole('button', { name: 'My operations, 150 running' });
    expect(screen.getByTestId('ops-badge')).toHaveTextContent('99+');
  });

  it('nothing running and unseen failures: a red dot, no badge, no ring', async () => {
    mount(<OperationsButton />, { summary: { ...ZERO, unseen: 3, unseen_failed: 1 } });
    await waitFor(() => expect(screen.getByTestId('ops-dot')).toHaveAttribute('data-dot', 'down'));
    expect(screen.queryByTestId('ops-badge')).toBeNull();
    expect(screen.queryByTestId('ops-ring')).toBeNull();
  });
});

describe('[ops] panel', () => {
  it('popover: running + finished, marks seen, Esc closes and returns the focus', async () => {
    const calls = mount(<OperationsButton />, {
      summary: { ...ZERO, running: 1, unseen: 1 },
      active: [running(5)],
      finished: [op(4, { finished_at: '2026-12-03T08:10:00Z' }), op(3, { seen: true })],
    });
    const btn = await screen.findByTestId('ops-button');
    fireEvent.click(btn);
    const panel = await screen.findByRole('dialog', { name: 'My operations' });
    expect(panel).toHaveAttribute('data-mode', 'popover');
    expect(btn).toHaveAttribute('aria-expanded', 'true');
    expect(btn).toHaveAttribute('aria-controls', panel.id);
    await waitFor(() => expect(within(panel).getAllByTestId('op-card')).toHaveLength(3));
    const bar = within(panel).getByRole('progressbar');
    expect(bar).toHaveAttribute('aria-valuenow', '4');
    expect(bar).toHaveAttribute('aria-valuemax', '10');
    await waitFor(() =>
      expect(calls.find((c) => c.url === '/api/operations/seen')?.body).toEqual({
        finished_before: '2026-12-03T08:10:00Z',
      }),
    );
    // the new one keeps its mark while the panel is open
    expect(within(panel).getAllByTestId('op-card')[1]).toHaveAttribute('data-fresh', 'true');
    fireEvent.keyDown(document, { key: 'Escape' });
    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull());
    expect(btn).toHaveFocus();
  });

  it('[infra-S7] a finished tree.move card shows its move warnings in the notice words', async () => {
    const vh = (id: number, name: string) => ({
      code: 'vhost_credential_not_sent',
      message: `device ${name} has a check with vhost: its http_api credential is not sent`,
      params: { device_id: id, device: name },
    });
    mount(<OperationsButton />, {
      summary: { ...ZERO, unseen: 1 },
      finished: [
        op(
          7,
          { warnings: [vh(3, 'sp-farm'), vh(4, 'sp-web'), vh(5, 'sp-app')], warnings_total: 9 },
          'tree.move',
        ),
        op(6),
      ],
    });
    fireEvent.click(await screen.findByTestId('ops-button'));
    const panel = await screen.findByRole('dialog', { name: 'My operations' });
    await waitFor(() => expect(within(panel).getAllByTestId('op-card')).toHaveLength(2));
    const [moved, other] = within(panel).getAllByTestId('op-card');
    const text = (within(moved).getByTestId('op-warnings').textContent ?? '').replace(/[⁨⁩]/g, '');
    // two names, then the rest of warnings_total counted
    expect(text).toBe(
      "Credentials won't be sent to: sp-farm, sp-web (+7 more): they have a site-name (vhost) check.",
    );
    expect(within(other).queryByTestId('op-warnings')).toBeNull();
  });

  it('dismiss one and "Clear finished"', async () => {
    const calls = mount(<OperationsButton />, {
      finished: [op(4, { finished_at: '2026-12-03T08:10:00Z' }), op(3)],
    });
    fireEvent.click(await screen.findByTestId('ops-button'));
    const panel = await screen.findByRole('dialog');
    await waitFor(() => expect(within(panel).getAllByTestId('op-card')).toHaveLength(2));
    fireEvent.click(within(panel).getAllByTestId('op-dismiss')[1]);
    await waitFor(() =>
      expect(calls.find((c) => c.url === '/api/operations/dismiss')?.body).toEqual({ ids: [3] }),
    );
    await waitFor(() => expect(within(panel).getAllByTestId('op-card')).toHaveLength(1));
    fireEvent.click(within(panel).getByTestId('op-clear'));
    await waitFor(() =>
      expect(calls.filter((c) => c.url === '/api/operations/dismiss')[1]?.body).toEqual({
        finished_before: '2026-12-03T08:10:00Z',
      }),
    );
  });

  it('empty, and an outside click closes it', async () => {
    mount(<OperationsButton />);
    fireEvent.click(await screen.findByTestId('ops-button'));
    expect(await screen.findByTestId('op-empty')).toHaveTextContent(/Nothing here yet/);
    fireEvent.mouseDown(document.body);
    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull());
  });

  it('a failed load shows an inline retry', async () => {
    mount(<OperationsButton />, { failList: true });
    fireEvent.click(await screen.findByTestId('ops-button'));
    expect((await screen.findAllByTestId('op-retry')).length).toBeGreaterThan(0);
  });

  it('shows "Live updates paused" while the socket is not open', async () => {
    mount(<OperationsButton />);
    fireEvent.click(await screen.findByTestId('ops-button'));
    expect(await screen.findByTestId('op-offline')).toHaveTextContent(
      'Live updates paused, reconnecting…',
    );
  });

  it('phone: the modal sheet closes on Escape and stays open on a click inside it', async () => {
    viewport(390);
    mount(<OperationsButton />, { finished: [op(4)] });
    const btn = await screen.findByTestId('ops-button');
    fireEvent.click(btn);
    const sheet = await screen.findByRole('dialog', { name: 'My operations' });
    fireEvent.mouseDown(await within(sheet).findByTestId('op-card'));
    expect(screen.getByRole('dialog')).toBe(sheet);
    fireEvent.keyDown(document, { key: 'Escape' });
    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull());
    expect(btn).toHaveFocus();
  });

  it('phone: a sheet with a close button and the focus trapped', async () => {
    viewport(390);
    mount(<OperationsButton />, { finished: [op(4)] });
    const btn = await screen.findByTestId('ops-button');
    fireEvent.click(btn);
    const sheet = await screen.findByRole('dialog', { name: 'My operations' });
    expect(sheet).toHaveAttribute('data-mode', 'sheet');
    expect(sheet).toHaveAttribute('aria-modal', 'true');
    await within(sheet).findByTestId('op-card');
    const close = within(sheet).getByTestId('op-close');
    const showAll = within(sheet).getByTestId('op-show-all');
    // jsdom has no layout: make every element "visible" for the trap
    Object.defineProperty(HTMLElement.prototype, 'offsetParent', {
      configurable: true,
      get() {
        return document.body;
      },
    });
    showAll.focus();
    fireEvent.keyDown(sheet, { key: 'Tab' });
    expect(close).toHaveFocus();
    fireEvent.keyDown(sheet, { key: 'Tab', shiftKey: true });
    expect(showAll).toHaveFocus();
    delete (HTMLElement.prototype as { offsetParent?: unknown }).offsetParent;
    fireEvent.click(close);
    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull());
    expect(btn).toHaveFocus();
  });
});

describe('[ops] completion toasts', () => {
  beforeEach(() => {
    // the fixtures were created before this "page load": only frames that saw them run count
    resetOperationsLive(undefined, Date.parse('2026-12-03T09:00:00Z'));
  });

  async function liveFinish(o: Operation, path = '/', opts: Opts = {}, extra?: ReactNode) {
    const calls = mount(
      <>
        <OperationToasts />
        <OperationsButton />
        {extra}
      </>,
      opts,
      path,
    );
    await screen.findByTestId('ops-button');
    await waitFor(() => expect(calls.some((c) => c.url.startsWith('/api/auth/me'))).toBe(true));
    await act(async () => {
      await new Promise((r) => setTimeout(r, 0));
    });
    frame({ ...o, state: 'running', finished_at: null });
    frame(o);
    return calls;
  }

  it('a live finish toasts with "Open"; a refetched finish never does', async () => {
    const o = op(
      9,
      {
        result: { type: 'group', id: 3, key: null, available: true, reason: null },
      },
      'discovery.import',
    );
    await liveFinish({ ...o, params: { items: 4 }, counters: { created: 4 } });
    const toast = await screen.findByText('Import of 4 discovered hosts finished: 4 created');
    fireEvent.click(within(toast.parentElement!).getByTestId('toast-action'));
    expect(screen.getByTestId('where')).toHaveTextContent('/groups/3');
    // an operation we never saw running (learned by a refetch / an old one): nothing
    frame(op(10, { counters: { deleted: 1 } }));
    await new Promise((r) => setTimeout(r, 700));
    expect(screen.queryByText(/Delete 10 sensors/)).toBeNull();
  });

  it('on its own screen: no toast, marked seen, not announced', async () => {
    const scan = op(
      11,
      {
        params: { profile_name: 'HQ' },
        counters: { new: 2 },
        result: { type: 'discovery_scan', id: 57, key: null, available: true, reason: null },
      },
      'discovery.scan',
    );
    const calls = await liveFinish(scan, '/discovery/scans/57');
    await waitFor(() =>
      expect(calls.find((c) => c.url === '/api/operations/seen')?.body).toEqual({ ids: [11] }),
    );
    await new Promise((r) => setTimeout(r, 700));
    expect(screen.queryByText(/Discovery scan: HQ finished/)).toBeNull();
  });

  it('on its own screen with toast_own_screen: the toast is shown', async () => {
    const scan = op(
      12,
      {
        params: { profile_name: 'HQ' },
        result: { type: 'discovery_scan', id: 57, key: null, available: true, reason: null },
      },
      'discovery.scan',
    );
    await liveFinish(scan, '/discovery/scans/57', {
      prefs: { 'operations.toast_own_screen': true },
    });
    expect(await screen.findByText('Discovery scan: HQ finished')).toBeInTheDocument();
  });

  it('a dialog registered with useOwnScreen suppresses the toast', async () => {
    function Dialog() {
      useOwnScreen(13);
      return null;
    }
    await liveFinish(op(13), '/', {}, <Dialog />);
    await new Promise((r) => setTimeout(r, 700));
    expect(screen.queryByText(/Delete 10 sensors/)).toBeNull();
  });

  it('"failures": a success is only announced, a failure toasts', async () => {
    await liveFinish(op(14), '/', { prefs: { 'operations.toast': 'failures' } });
    await waitFor(
      () => expect(screen.getByTestId('ops-live')).toHaveTextContent('Delete 10 sensors finished'),
      { timeout: 3000 },
    );
    expect(screen.queryByRole('status')).toBeNull();
    frame(running(15));
    frame(op(15, { state: 'failed', error: 'boom' }));
    expect(await screen.findByText('Delete 10 sensors failed: 10 deleted')).toBeInTheDocument();
  });

  it("1.9.1 § 6: a finished export's toast says until when it can be downloaded", async () => {
    const until = new Date(Date.now() + 23 * 3_600_000).toISOString();
    await liveFinish(
      op(
        16,
        {
          params: {},
          counters: {},
          file: {
            name: 'audit.csv',
            media_type: 'text/csv',
            size: 9,
            state: 'ready',
            expires_at: until,
          },
        },
        'export.audit_csv',
      ),
    );
    expect(await screen.findByText(/Available until/)).toHaveTextContent(formatDateTime(until));
  });

  it('[1.10.0 search] QA: a flow-records export finished on /flows toasts with Download', async () => {
    await liveFinish(
      op(
        17,
        {
          params: { filter: 'port = 3343' },
          counters: { rows: 2 },
          file: {
            name: 'flow-records-20261210T1410Z-20261210T1425Z.csv',
            media_type: 'text/csv',
            size: 9,
            state: 'ready',
            expires_at: null,
          },
        },
        'export.flow_records_csv',
      ),
      '/flows?scope=cloud&q=port+%3D+3343',
    );
    expect(await screen.findByText(/Flow records export/)).toBeInTheDocument();
    expect(await screen.findByRole('button', { name: 'Download' })).toBeInTheDocument();
  });

  it('a burst becomes one merged toast', async () => {
    mount(<OperationToasts />);
    await waitFor(() => expect(qc).toBeDefined());
    await act(async () => {
      await new Promise((r) => setTimeout(r, 50));
    });
    for (const id of [21, 22, 23, 24, 25]) {
      frame(running(id));
      frame(op(id));
    }
    expect(await screen.findByText('5 operations finished')).toBeInTheDocument();
  });
});

describe('[ops] 1.9.1 § 5: no toast over the own dialog when the finish beats it', () => {
  beforeEach(() => {
    resetOperationsLive(undefined, Date.parse('2026-12-03T09:00:00Z'));
  });

  // a fast operation: created and finished just now, its start frame coalesced away
  const fast = (id: number) => {
    const now = new Date().toISOString();
    return op(id, {
      created_at: now,
      started_at: now,
      updated_at: now,
      finished_at: now,
    });
  };

  function Probe() {
    const [open, setOpen] = useState(true);
    const d = useOperationDialog(open);
    return (
      <div>
        <button onClick={() => d.run('sensors.bulk_delete', { sensor_ids: [1] })}>go</button>
        <button onClick={() => setOpen(false)}>close</button>
        {open && <DialogProgress dialog={d} onClose={() => setOpen(false)} />}
      </div>
    );
  }

  /** Mounts the toasts and the dialog; POST /api/operations answers `started` once released. */
  async function setup(done: Operation, prefs: Record<string, unknown> = {}) {
    // the start response is older than the finish frame (the frame's state wins in the cache)
    const started: Operation = {
      ...done,
      state: 'queued',
      finished_at: null,
      updated_at: new Date(Date.parse(done.updated_at) - 1000).toISOString(),
    };
    const base = routes({ prefs });
    mockFetch((m, url) =>
      m === 'POST' && url === '/api/operations'
        ? { status: 202, body: { operation: started, replayed: false } }
        : m === 'GET' && url === `/api/operations/${started.id}`
          ? { status: 200, body: done }
          : base(m, url),
    );
    const inner = globalThis.fetch;
    let release!: () => void;
    const gate = new Promise<void>((r) => (release = r));
    const posted = { current: false };
    vi.stubGlobal('fetch', async (input: RequestInfo | URL, init?: RequestInit) => {
      if (String(input) === '/api/operations' && init?.method === 'POST') {
        posted.current = true;
        await gate;
      }
      return inner(input, init);
    });
    qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    render(
      <QueryClientProvider client={qc}>
        <ToastProvider>
          <MemoryRouter>
            <AuthProvider>
              <OperationToasts />
              <Probe />
            </AuthProvider>
          </MemoryRouter>
        </ToastProvider>
      </QueryClientProvider>,
    );
    await screen.findByText('go');
    await act(async () => {
      await new Promise((r) => setTimeout(r, 50));
    });
    return { posted, release };
  }

  const TOAST = /Delete 10 sensors finished/;

  it('a finish frame before the POST response: no toast (preference off)', async () => {
    const done = fast(40);
    const { posted, release } = await setup(done);
    fireEvent.click(screen.getByText('go'));
    await waitFor(() => expect(posted.current).toBe(true));
    frame(done); // the server finished before its HTTP reply reached us
    await act(async () => release());
    await waitFor(() =>
      expect(screen.getByTestId('op-progress').getAttribute('data-op-state')).toBe('succeeded'),
    );
    await act(async () => {
      await new Promise((r) => setTimeout(r, 700));
    });
    expect(screen.queryByText(TOAST)).toBeNull();
  });

  it('a finish frame before the POST response: a toast with toast_own_screen on', async () => {
    const done = fast(41);
    const { posted, release } = await setup(done, { 'operations.toast_own_screen': true });
    fireEvent.click(screen.getByText('go'));
    await waitFor(() => expect(posted.current).toBe(true));
    frame(done);
    await act(async () => release());
    expect(await screen.findByText(TOAST)).toBeInTheDocument();
  });

  it('a finish frame after the response, before the dialog registered: no toast', async () => {
    const done = fast(42);
    const { release } = await setup(done);
    // the frame arrives the moment the start succeeded, before React renders the progress body
    const unsub = qc.getMutationCache().subscribe((e) => {
      if (e.type === 'updated' && e.action.type === 'success') {
        unsub();
        const batch = new InvalidationBatcher(qc);
        applyLiveMessage(
          qc,
          { type: 'operation.update', ts: '', data: { id: done.id, operation: done } },
          batch,
        );
        batch.dispose();
      }
    });
    fireEvent.click(screen.getByText('go'));
    await act(async () => release());
    await waitFor(() =>
      expect(screen.getByTestId('op-progress').getAttribute('data-op-state')).toBe('succeeded'),
    );
    await act(async () => {
      await new Promise((r) => setTimeout(r, 700));
    });
    expect(screen.queryByText(TOAST)).toBeNull();
  });

  it('after the dialog closed, other operations toast as before', async () => {
    const done = fast(43);
    const { posted, release } = await setup(done);
    fireEvent.click(screen.getByText('go'));
    await waitFor(() => expect(posted.current).toBe(true));
    frame(done);
    await act(async () => release());
    await waitFor(() => expect(screen.getByTestId('op-progress')).toBeInTheDocument());
    fireEvent.click(screen.getByText('close'));
    frame(fast(44));
    expect(await screen.findByText(TOAST)).toBeInTheDocument();
    expect(screen.getAllByText(TOAST)).toHaveLength(1);
  });
});

describe('[ops] OperationProgress', () => {
  it('bar, cancel, continue in background, and at the end onFinished once + seen', async () => {
    const r = running(30);
    const onBackground = vi.fn();
    const onFinished = vi.fn();
    const calls = mount(
      <OperationProgress id={30} onBackground={onBackground} onFinished={onFinished} />,
      { detail: r },
    );
    const bar = await screen.findByRole('progressbar');
    expect(bar).toHaveAttribute('aria-valuenow', '4');
    expect(screen.getByTestId('op-progress-text')).toHaveTextContent('4 of 10 sensors');
    fireEvent.click(screen.getByTestId('op-background'));
    expect(onBackground).toHaveBeenCalledTimes(1);
    fireEvent.click(screen.getByTestId('op-cancel')); // bulk delete: no confirmation
    await waitFor(() =>
      expect(calls.some((c) => c.method === 'POST' && c.url === '/api/operations/30/cancel')).toBe(
        true,
      ),
    );
    expect(await screen.findByTestId('op-cancelling')).toBeDisabled();
    frame(op(30, { state: 'partial', failures_total: 4210, counters: { deleted: 6, gone: 0 } }));
    await waitFor(() => expect(onFinished).toHaveBeenCalledTimes(1));
    expect(screen.getByTestId('op-failures-link')).toHaveAttribute('href', '/operations/30');
    expect(screen.getByText('4,210 failed')).toBeInTheDocument();
    await waitFor(() =>
      expect(calls.find((c) => c.url === '/api/operations/seen')?.body).toEqual({ ids: [30] }),
    );
    frame(op(30, { state: 'partial', failures_total: 4210, seen: true }));
    expect(onFinished).toHaveBeenCalledTimes(1);
    expect(screen.queryByTestId('op-background')).toBeNull();
  });

  it('cancelling a scan asks first', async () => {
    const r = running(31, {}, 'discovery.scan');
    const calls = mount(<OperationProgress id={31} />, { detail: r });
    fireEvent.click(await screen.findByTestId('op-cancel'));
    const dlg = await screen.findByRole('dialog');
    expect(dlg).toHaveTextContent('The scan stops now.');
    expect(calls.some((c) => c.url.endsWith('/cancel'))).toBe(false);
    fireEvent.click(within(dlg).getByText('Cancel the operation'));
    await waitFor(() => expect(calls.some((c) => c.url.endsWith('/31/cancel'))).toBe(true));
  });

  it('a finished export offers its download', async () => {
    const e = op(
      32,
      {
        file: {
          name: 'audit.csv',
          media_type: 'text/csv',
          size: 2048,
          state: 'ready',
          expires_at: null,
        },
        counters: { rows: 3 },
      },
      'export.audit_csv',
    );
    mount(<OperationProgress id={32} />, { detail: e });
    const dl = await screen.findByTestId('op-download');
    expect(dl).toHaveAttribute('href', '/api/operations/32/file');
    expect(dl).toHaveTextContent('audit.csv');
    // used in the cache by the panel too
    expect(qc.getQueryData(qkOps.detail(32))).toBeTruthy();
  });
});

describe('[ops] account section', () => {
  it('saves the toast preference in the account', async () => {
    const calls = mount(<OperationsPrefsCard />);
    const tabs = await screen.findByRole('tablist', { name: 'Completion messages' });
    await waitFor(() => expect(calls.some((c) => c.url.startsWith('/api/auth/me'))).toBe(true));
    await act(async () => {
      await new Promise((r) => setTimeout(r, 0));
    });
    fireEvent.click(within(tabs).getByRole('tab', { name: 'Only problems' }));
    await waitFor(
      () =>
        expect(
          calls.find((c) => c.method === 'PATCH' && c.url.startsWith('/api/auth/me'))?.body,
        ).toEqual({ preferences: { 'operations.toast': 'failures' } }),
      { timeout: 2000 },
    );
    expect(localStorage.getItem('operations.toast')).toBeNull();
  });
});
